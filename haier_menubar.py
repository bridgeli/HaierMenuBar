# -*- coding: utf-8 -*-
"""
海尔智家 · macOS 菜单栏控制器
- 通过海尔云端(U+云)登录、拉取设备、WebSocket 实时状态与开关控制
- 密码只保存在本机 macOS 钥匙串(Keychain),不上传到任何第三方
协议参考开源项目 sfairy/ha_haier (Home Assistant 海尔集成)
"""
import asyncio
import base64
import fcntl
import hashlib
import json
import logging
import os
import random
import subprocess
import threading
import time
import uuid
import zlib
from functools import partial
from urllib.parse import urlparse

import aiohttp
import rumps
from AppKit import (NSImage, NSColor, NSFont, NSAttributedString,
                    NSMutableAttributedString, NSTextAttachment, NSTextAttachmentCell,
                    NSFontAttributeName, NSForegroundColorAttributeName,
                    NSBaselineOffsetAttributeName)

BASE_DIR = os.path.expanduser('~/HaierMenuBar')
CONFIG_PATH = os.path.join(BASE_DIR, 'config.json')
LOG_PATH = os.path.join(BASE_DIR, 'haier_menubar.log')

logging.basicConfig(filename=LOG_PATH, level=logging.INFO,
                    format='%(asctime)s %(levelname)s %(message)s')
log = logging.getLogger('haier')

# ---------------- 海尔云端协议常量 ----------------
APP_ID = 'MB-UZHSH-0001'
APP_KEY = '5dfca8714eb26e3a776e58a8273c8752'
LOGIN_API = 'https://zj.haier.net/api-gw/oauthserver/account/v1/login'
REFRESH_API = 'https://zj.haier.net/api-gw/oauthserver/account/v1/refreshToken'
DEVICES_API = 'https://uws.haier.net/uds/v1/protected/deviceinfos'
MODEL_API = 'https://uws.haier.net/shadow/v1/devdigitalmodels'
WS_ASSIGN_API = 'https://uws.haier.net/gmsWS/wsag/assign'

KC_SERVICE = 'HaierMenuBar'

# 对用户无意义/危险的属性,不显示不可控
EXCLUDED_ATTRS = {
    'getAllProperty', 'stopCurrentAlarm', 'getAllAlarm', 'clientId', 'token',
    'vboxId', 'uniqueId', 'messageVersion', 'scheduleVersion', 'authVersion',
    'hardVersion', 'softVersion', 'updateStatus', 'otaControl', 'date', 'time',
    'location', 'currentMediaName', 'playProgress', 'playTime',
}
# 菜单内属性排序优先级
ATTR_PRIORITY = {'onOffStatus': 0, 'playStatus': 1, 'playControl': 2,
                 'volume': 3, 'playMode': 4, 'runningMode': 5}


def rand_str(n=32):
    return ''.join(random.choice('abcdef1234567890') for _ in range(n))


def as_bool(v):
    return str(v).strip().lower() in ('true', '1', 'on', 'yes', 'open')


# ---------------- 钥匙串 ----------------
def kc_save(account, value):
    subprocess.run(['security', 'add-generic-password', '-U',
                    '-s', KC_SERVICE, '-a', account, '-w', value],
                   check=True, capture_output=True)


def kc_load(account):
    r = subprocess.run(['security', 'find-generic-password',
                        '-s', KC_SERVICE, '-a', account, '-w'],
                       capture_output=True, text=True)
    return r.stdout.rstrip('\n') if r.returncode == 0 else None


def kc_delete(account):
    subprocess.run(['security', 'delete-generic-password',
                    '-s', KC_SERVICE, '-a', account],
                   capture_output=True)


def load_config():
    try:
        with open(CONFIG_PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg):
    with open(CONFIG_PATH, 'w') as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)


# ---------------- 云端客户端 ----------------
class AuthError(Exception):
    def __init__(self, msg, code=''):
        super().__init__(msg)
        self.code = str(code)
        self.msg = str(msg)

    @property
    def is_auth(self):
        m = self.msg.lower()
        return (self.code in ('10401', '401', '20003', '20004', '43040', '43041')
                or any(k in m for k in ('token', '令牌', '授权', '登录', '密码', '用户名', 'unauthorized')))

    @property
    def bad_credentials(self):
        return any(k in self.msg for k in ('密码', '用户名', '不存在'))


class HaierCloud:
    def __init__(self, session, client_id):
        self.session = session
        self.client_id = client_id
        self.token = ''

    def _headers(self, api, body=''):
        ts = str(int(time.time() * 1000))
        seq = time.strftime('%Y%m%d%H%M%S') + str(random.randint(100000, 999999))
        content = (urlparse(api).path
                   + str(body).replace('\t', '').replace('\r', '')
                   .replace('\n', '').replace(' ', '')
                   + APP_ID + APP_KEY + ts)
        sign = hashlib.sha256(content.encode('utf-8')).hexdigest()
        return {'accessToken': self.token, 'appId': APP_ID, 'appKey': APP_KEY,
                'clientId': self.client_id, 'sequenceId': seq, 'sign': sign,
                'timestamp': ts, 'timezone': '+8', 'language': 'zh-CN',
                'Content-Type': 'application/json'}

    @staticmethod
    def _check(resp):
        if 'retCode' in resp and resp['retCode'] != '00000':
            raise AuthError('云端返回: %s (%s)' % (resp.get('retInfo', ''), resp['retCode']),
                            resp['retCode'])

    async def _post(self, api, payload):
        body = json.dumps(payload)
        async with self.session.post(api, headers=self._headers(api, body),
                                     data=body, timeout=aiohttp.ClientTimeout(total=20)) as r:
            resp = await r.json(content_type=None)
        self._check(resp)
        return resp

    async def _get(self, api):
        async with self.session.get(api, headers=self._headers(api),
                                    timeout=aiohttp.ClientTimeout(total=20)) as r:
            resp = await r.json(content_type=None)
        self._check(resp)
        return resp

    async def login(self, phone, password):
        resp = await self._post(LOGIN_API, {'username': phone, 'password': password})
        ti = resp['data']['tokenInfo']
        self.token = ti['accountToken']
        return ti

    async def refresh(self, refresh_token):
        resp = await self._post(REFRESH_API, {'refreshToken': refresh_token})
        ti = resp['data']['tokenInfo']
        self.token = ti['accountToken']
        return ti

    async def get_devices(self):
        resp = await self._get(DEVICES_API)
        return resp.get('deviceinfos', [])

    async def get_models(self, device_ids):
        """逐台获取数字模型(含当前值)。云端限制批量数量,必须单台请求。"""
        out = {}
        sem = asyncio.Semaphore(4)

        async def one(dev_id):
            async with sem:
                try:
                    resp = await self._post(MODEL_API, {'deviceInfoList': [{'deviceId': dev_id}]})
                    raw = (resp.get('detailInfo') or {}).get(dev_id)
                    if raw:
                        out[dev_id] = json.loads(raw)['attributes']
                except Exception as e:
                    log.warning('拉取 %s 模型失败: %s', dev_id, e)

        await asyncio.gather(*(one(d) for d in device_ids))
        return out

    async def get_ws_addr(self):
        resp = await self._post(WS_ASSIGN_API,
                                {'clientId': self.client_id, 'token': self.token})
        return resp['agAddr'].replace('http://', 'wss://').replace('https://', 'wss://')


def parse_attr(a):
    """把云端属性解析成 UI 可用的结构;返回 None 表示不展示"""
    name = a.get('name', '')
    if name in EXCLUDED_ATTRS or 'value' not in a or a.get('value') is None:
        return None
    desc = a.get('desc') or name
    writable = bool(a.get('writable'))
    vr = a.get('valueRange') or {}
    vtype = str(vr.get('type', '')).upper()
    info = {'desc': desc, 'value': str(a['value']), 'writable': writable, 'kind': 'info'}

    if vtype == 'LIST':
        dl = vr.get('dataList') or []
        vals = {str(x.get('data', '')).lower(): x for x in dl}
        if writable and len(dl) == 2 and set(vals) in ({'true', 'false'}, {'1', '0'}, {'0', '1'}):
            # 二值开关:true/false 发布尔值,0/1 发原始值
            if set(vals) == {'true', 'false'}:
                on_v, off_v = True, False
                on_item, off_item = vals['true'], vals['false']
            else:
                on_item, off_item = vals['1'], vals['0']
                on_v, off_v = on_item.get('data'), off_item.get('data')
            info.update(kind='toggle', on_value=on_v, off_value=off_v,
                        on_label=on_item.get('desc') or '开',
                        off_label=off_item.get('desc') or '关')
            return info
        if writable and len(dl) >= 2:
            opts = [{'data': x.get('data'), 'desc': str(x.get('desc') or x.get('data'))}
                    for x in dl if '复位' not in str(x.get('desc', ''))]
            if len(opts) >= 2:
                info.update(kind='options', options=opts)
                return info
        # 只读 LIST:翻译成中文描述
        cur = vals.get(str(a['value']).lower())
        if cur and cur.get('desc'):
            info['value'] = str(cur['desc'])
        return info

    if vtype == 'STEP' and writable:
        ds = vr.get('dataStep') or {}
        try:
            info.update(kind='step', min=float(ds.get('minValue', 0)),
                        max=float(ds.get('maxValue', 100)), step=float(ds.get('step', 1)))
            return info
        except Exception:
            pass
    return info


# 菜单排序:音箱、客厅窗帘、卧室窗帘、卧室灯 在前,其余居中,网关最后
NAME_PRIORITY = ['智能音箱', '智能音响', '客厅窗帘', '卧室窗帘', '卧室灯', '阳台灯']


# ---------------- 共享状态 ----------------
class SharedState:
    def __init__(self):
        self.lock = threading.Lock()
        self.dirty = True
        self.status = '正在启动…'
        self.logged_in = False
        self.connected = False
        self.need_login = False
        self.devices = {}
        self.order = []

    def update(self, **kw):
        with self.lock:
            for k, v in kw.items():
                setattr(self, k, v)
            self.dirty = True

    def set_attr_value(self, dev_id, key, value):
        with self.lock:
            d = self.devices.get(dev_id)
            if d and key in d['attrs']:
                if isinstance(value, bool):
                    d['attrs'][key]['value'] = 'true' if value else 'false'
                else:
                    d['attrs'][key]['value'] = str(value)
                self.dirty = True

    def snapshot(self):
        with self.lock:
            self.dirty = False
            return (self.status, self.logged_in, self.connected, self.need_login,
                    json.loads(json.dumps({'order': self.order, 'devices': self.devices})))


STATE = SharedState()


# ---------------- 后台云端线程 ----------------
class Backend:
    def __init__(self):
        self.loop = None
        self.cmd_queue = None
        self.login_event = None
        self.client = None
        self.ws = None
        self.token_info = None
        self.token_deadline = 0
        self.action = None
        self.refresh_requested = False

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _call(self, fn, *args):
        if self.loop:
            self.loop.call_soon_threadsafe(fn, *args)

    def submit_login(self, phone, password):
        kc_save('creds', json.dumps({'phone': phone, 'password': password}))
        kc_delete('token')
        self.action = 'relogin'
        self._call(self._wake)

    def logout(self):
        kc_delete('creds'); kc_delete('token')
        self.action = 'logout'
        self._call(self._wake)

    def refresh_now(self):
        self.refresh_requested = True
        self._call(self._wake)

    def send_cmd(self, dev_id, key, value):
        if not STATE.connected:
            STATE.update(status='⚠️ 云端未连接,正在重连…请稍候再试')
            return
        STATE.set_attr_value(dev_id, key, value)
        self._call(self.cmd_queue.put_nowait, ('cmd', dev_id, key, value))

    def _wake(self):
        if self.cmd_queue:
            self.cmd_queue.put_nowait(('wake',))
        if self.login_event:
            self.login_event.set()

    def _run(self):
        try:
            asyncio.run(self._main())
        except Exception:
            log.exception('后台线程崩溃')
            STATE.update(status='❌ 后台出错,请退出重开(详见日志)')

    async def _main(self):
        self.loop = asyncio.get_running_loop()
        self.cmd_queue = asyncio.Queue()
        self.login_event = asyncio.Event()
        cfg = load_config()
        client_id = cfg.get('clientId') or uuid.uuid4().hex.upper()
        cfg['clientId'] = client_id; save_config(cfg)
        backoff = 2

        async with aiohttp.ClientSession() as session:
            self.client = HaierCloud(session, client_id)
            while True:
                self.action = None
                creds = kc_load('creds')
                saved_token = kc_load('token')
                if not creds and not saved_token:
                    STATE.update(status='未登录 · 请点击下方"登录海尔账号"',
                                 logged_in=False, connected=False, need_login=True)
                    self.login_event.clear()
                    await self.login_event.wait()
                    continue
                try:
                    await self._ensure_token(creds, saved_token)
                    STATE.update(logged_in=True, need_login=False, status='已登录,正在拉取设备…')
                    devices = await self.client.get_devices()
                    await self._publish_devices(devices)
                    if not devices:
                        STATE.update(status='⚠️ 该账号云端没有已绑定设备')
                    await self._run_ws([d['deviceId'] for d in devices])
                    backoff = 2
                except AuthError as e:
                    log.warning('云端业务错误: %s', e)
                    if e.is_auth:
                        kc_delete('token')
                        self.token_info = None
                        if e.bad_credentials and creds:
                            kc_delete('creds')
                            STATE.update(status='❌ 账号或密码错误,请重新登录',
                                         logged_in=False, connected=False, need_login=True)
                            self.login_event.clear()
                            await self.login_event.wait()
                            continue
                        STATE.update(status='⚠️ 登录态失效,重试中…', connected=False)
                    else:
                        STATE.update(status='⚠️ 云端接口异常,%ds 后重试' % backoff, connected=False)
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 120)
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    log.exception('连接异常')
                    STATE.update(status='⚠️ 网络/云端异常,%ds 后重试 (%s)' % (backoff, type(e).__name__),
                                 connected=False)
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 120)

                if self.action == 'logout':
                    self.token_info = None
                    self.client.token = ''
                    STATE.update(status='已退出登录', logged_in=False, connected=False,
                                 devices={}, order=[], need_login=True)

    async def _ensure_token(self, creds, saved_token):
        if self.token_info and time.time() < self.token_deadline:
            self.client.token = self.token_info['accountToken']
            return
        if saved_token:
            try:
                ti = json.loads(saved_token)
                if time.time() < ti.get('deadline', 0):
                    self.token_info = ti
                    self.token_deadline = ti['deadline']
                    self.client.token = ti['accountToken']
                    return
                if ti.get('refreshToken'):
                    ti = await self.client.refresh(ti['refreshToken'])
                    self._store_token(ti)
                    return
            except AuthError:
                kc_delete('token')
            except Exception:
                log.exception('读取缓存 token 失败')
        if not creds:
            raise AuthError('无可用登录凭据')
        c = json.loads(creds)
        STATE.update(status='正在登录海尔云端…')
        ti = await self.client.login(c['phone'], c['password'])
        self._store_token(ti)

    def _store_token(self, ti):
        self.token_info = ti
        self.token_deadline = time.time() + max(int(ti.get('expiresIn', 3600)) - 300, 60)
        kc_save('token', json.dumps({
            'accountToken': ti['accountToken'],
            'refreshToken': ti.get('refreshToken', ''),
            'deadline': self.token_deadline}))

    async def _publish_devices(self, devices):
        ids = [d['deviceId'] for d in devices]
        models = await self.client.get_models(ids) if ids else {}
        with STATE.lock:
            new_devs = {}
            for i, d in enumerate(devices):
                dev_id = d['deviceId']
                old = STATE.devices.get(dev_id, {})
                attrs = {}
                for a in models.get(dev_id, []):
                    parsed = parse_attr(a)
                    if parsed:
                        attrs[a['name']] = parsed
                if not attrs and old.get('attrs'):
                    attrs = old['attrs']
                new_devs[dev_id] = {
                    'name': d.get('deviceName') or d.get('name')
                            or d.get('productNameT') or dev_id,
                    'online': bool(d.get('online')),
                    'attrs': attrs, 'order': i,
                }
            def _is_gw(dev_id):
                d = new_devs[dev_id]
                nm = d['name'] or ''
                if '音箱' in nm or '音响' in nm:
                    return False
                return '主机' in nm or (not d['attrs'] and len(dev_id) == 12)

            gw_ids = {i for i in ids if _is_gw(i)}
            for i in gw_ids:
                new_devs[i]['name'] = '网关'

            def _key(dev_id):
                if dev_id in gw_ids:
                    return (2, 0, 0)
                nm = new_devs[dev_id]['name'] or ''
                for i, p in enumerate(NAME_PRIORITY):
                    if p in nm:
                        return (0, i, 0)
                return (1, 0, new_devs[dev_id]['order'])

            STATE.devices = new_devs
            STATE.order = sorted(ids, key=_key)
            STATE.dirty = True
            log.info('菜单顺序: %s', ' | '.join(new_devs[i]['name'] for i in STATE.order))

    async def _refresh_values(self, manual=False):
        try:
            devices = await self.client.get_devices()
            await self._publish_devices(devices)
            if manual:
                STATE.update(status='✅ 已连接海尔云端' if STATE.connected else '已刷新(云端连接中…)')
        except Exception:
            log.exception('刷新设备状态失败')
            if manual:
                STATE.update(status='⚠️ 刷新失败,稍后自动重试')

    async def _run_ws(self, device_ids):
        server = await self.client.get_ws_addr()
        token = self.client.token
        url = '%s/userag?token=%s&agClientId=%s' % (server, token, token)
        async with self.client.session.ws_connect(url, heartbeat=30) as ws:
            self.ws = ws
            await ws.send_str(json.dumps({
                'agClientId': token, 'topic': 'BoundDevs',
                'content': {'devs': device_ids}}))
            STATE.update(connected=True, status='✅ 已连接海尔云端')
            tasks = [asyncio.create_task(self._heartbeat(ws, token)),
                     asyncio.create_task(self._cmd_loop(ws, token)),
                     asyncio.create_task(self._periodic_refresh()),
                     asyncio.create_task(self._token_watch())]
            try:
                async for msg in ws:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        self._parse_ws(msg.data)
                    elif msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING,
                                      aiohttp.WSMsgType.ERROR):
                        break
            finally:
                self.ws = None
                STATE.update(connected=False)
                for t in tasks:
                    t.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

    async def _heartbeat(self, ws, token):
        while True:
            await asyncio.sleep(60)
            await ws.send_str(json.dumps({
                'agClientId': token, 'topic': 'HeartBeat',
                'content': {'sn': rand_str(32), 'duration': 0}}))

    async def _periodic_refresh(self):
        while True:
            await asyncio.sleep(120)
            await self._refresh_values()

    async def _token_watch(self):
        while True:
            remain = self.token_deadline - time.time()
            if remain <= 0:
                if self.ws:
                    await self.ws.close()
                return
            await asyncio.sleep(min(remain, 60))

    async def _cmd_loop(self, ws, token):
        while True:
            item = await self.cmd_queue.get()
            kind = item[0]
            if kind == 'cmd':
                _, dev_id, key, value = item
                sn = rand_str(32)
                await ws.send_str(json.dumps({
                    'agClientId': token, 'topic': 'BatchCmdReq',
                    'content': {'trace': rand_str(32), 'sn': sn, 'data': [{
                        'sn': sn, 'index': 0, 'delaySeconds': 0,
                        'subSn': sn + ':0', 'deviceId': dev_id,
                        'cmdArgs': {key: value}}]}}))
                log.info('发送控制 %s %s=%s', dev_id, key, value)
            elif kind == 'wake':
                if self.action in ('logout', 'relogin'):
                    await ws.close()
                    return
                if self.refresh_requested:
                    self.refresh_requested = False
                    await self._refresh_values(manual=True)

    def _parse_ws(self, raw):
        try:
            msg = json.loads(raw)
            topic = msg.get('topic')
            if topic == 'BatchCmdResult':
                try:
                    result = json.loads(msg['content'].get('data', '{}'))
                    if not result.get('batchResult', True):
                        log.warning('控制命令执行失败: %s', result.get('batchResultInfo'))
                        STATE.update(status='⚠️ 命令执行失败,已重新同步状态')
                        self.refresh_requested = True
                        self.cmd_queue.put_nowait(('wake',))
                except Exception:
                    log.exception('解析命令结果失败')
                return
            if topic == 'BatchCmdResp':
                if msg.get('content', {}).get('errNo', 0) != 0:
                    log.warning('云端拒绝命令: %s', raw[:300])
                    STATE.update(status='⚠️ 云端拒绝命令,已重新同步状态')
                    self.refresh_requested = True
                    self.cmd_queue.put_nowait(('wake',))
                return
            if topic != 'GenMsgDown':
                log.info('WS 其他消息: %s', raw[:500])
                return
            content = msg['content']
            data = json.loads(base64.b64decode(content['data']))
            bt = content.get('businType')
            if bt == 'DigitalModel':
                dev_id = data['dev']
                args = json.loads(zlib.decompress(base64.b64decode(data['args']),
                                                  16 + zlib.MAX_WBITS).decode('utf-8'))
                for a in args.get('attributes', []):
                    if 'value' in a:
                        STATE.set_attr_value(dev_id, a['name'], a['value'])
            elif bt in ('DevOfflineNotify', 'DevOnlineNotify'):
                with STATE.lock:
                    for dev_id in data.get('devs', []):
                        if dev_id in STATE.devices:
                            STATE.devices[dev_id]['online'] = (bt == 'DevOnlineNotify')
                    STATE.dirty = True
            else:
                log.info('WS businType=%s data=%s', bt, json.dumps(data, ensure_ascii=False)[:500])
        except Exception:
            log.exception('解析 WS 消息失败: %s', raw[:300])


BACKEND = Backend()


# ---------------- 开关灯泡图片(亮=开,灰=关) ----------------
BULB_ON = NSImage.alloc().initWithContentsOfFile_(os.path.join(BASE_DIR, 'bulb_on.png'))
BULB_OFF = NSImage.alloc().initWithContentsOfFile_(os.path.join(BASE_DIR, 'bulb_off.png'))
for _img in (BULB_ON, BULB_OFF):
    if _img:
        _img.setSize_((15, 15))


# ---------------- 菜单栏 UI ----------------
class HaierMenuBarApp(rumps.App):
    def __init__(self):
        super().__init__('🏠', quit_button=None)
        self._first_prompt_done = False
        self.timer = rumps.Timer(self._tick, 1)
        self.timer.start()

    def _tick(self, _):
        if not self._first_prompt_done:
            self._first_prompt_done = True
            if not kc_load('creds') and not kc_load('token'):
                self._login_dialog()
        if STATE.dirty:
            self._rebuild_menu()

    def _sorted_attrs(self, attrs):
        return sorted(attrs.items(), key=lambda kv: (ATTR_PRIORITY.get(kv[0], 9), kv[0]))

    def _rebuild_menu(self):
        status, logged_in, connected, need_login, snap = STATE.snapshot()
        self.menu.clear()
        self.menu.add(rumps.MenuItem(status, callback=None))
        self.menu.add(rumps.separator)

        devices = snap['devices']
        if logged_in and not snap['order']:
            self.menu.add(rumps.MenuItem('暂无已绑定设备', callback=None))
        for dev_id in snap['order']:
            d = devices.get(dev_id)
            if d:
                try:
                    self.menu.add(self._device_item(dev_id, d, connected))
                except Exception:
                    log.exception('设备菜单构建失败: %s', dev_id)
                    self.menu.add(rumps.MenuItem(
                        '%s %s' % ('🟢' if d['online'] else '⚪️', d['name']),
                        callback=None))

        self.menu.add(rumps.separator)
        self.menu.add(rumps.MenuItem('🔄 刷新状态', callback=self._on_refresh))
        if need_login or not logged_in:
            self.menu.add(rumps.MenuItem('🔑 登录海尔账号', callback=self._on_login))
        else:
            self.menu.add(rumps.MenuItem('🔑 切换账号 / 重新登录', callback=self._on_login))
            self.menu.add(rumps.MenuItem('🚪 退出登录(清除本机密码)', callback=self._on_logout))
        self.menu.add(rumps.separator)
        self.menu.add(rumps.MenuItem('退出', callback=self._on_quit))

    @staticmethod
    def _toggle_title(icon, name, label, on):
        s = NSMutableAttributedString.alloc().init()
        attrs = {NSFontAttributeName: NSFont.menuFontOfSize_(0),
                 NSForegroundColorAttributeName: NSColor.labelColor()}
        text = '%s %s · %s ' % (icon, name, label)
        s.appendAttributedString_(
            NSAttributedString.alloc().initWithString_attributes_(text, attrs))
        img = BULB_ON if on else BULB_OFF
        if img:
            attachment = NSTextAttachment.alloc().init()
            cell = NSTextAttachmentCell.alloc().initImageCell_(img)
            attachment.setAttachmentCell_(cell)
            img_str = NSMutableAttributedString.attributedStringWithAttachment_(attachment)
            img_str.addAttribute_value_range_(NSBaselineOffsetAttributeName, -2.0,
                                              (0, img_str.length()))
            s.appendAttributedString_(img_str)
        return s

    def _device_item(self, dev_id, d, connected):
        attrs = self._sorted_attrs(d['attrs'])
        toggles = [(k, a) for k, a in attrs if a['kind'] == 'toggle']
        complex_attrs = [(k, a) for k, a in attrs if a['kind'] in ('options', 'step')]
        main_key = 'onOffStatus' if 'onOffStatus' in d['attrs'] else (toggles[0][0] if toggles else None)
        icon = '🟢' if d['online'] else '⚪️'
        can = d['online'] and connected

        # 只有一个开关、没有其他复杂属性的设备(灯/窗帘):原生菜单项,点击直接切换
        # 标题:🟢 名字 · 开/关 + 灯泡图(亮=开,灰=关),与音箱行排版一致
        if len(toggles) == 1 and not complex_attrs and main_key:
            k, a = toggles[0]
            on = as_bool(a['value'])
            label = a['on_label'] if on else a['off_label']
            title = '%s %s · %s' % (icon, d['name'], label)
            cb = partial(self._on_cmd, dev_id, k,
                         a['off_value'] if on else a['on_value']) if can else None
            item = rumps.MenuItem(title, callback=cb)
            if can:
                try:
                    item._menuitem.setAttributedTitle_(
                        self._toggle_title(icon, d['name'], label, on))
                except Exception:
                    log.exception('灯泡图标题渲染失败,退回纯文字')
            return item

        main_state = ''
        if main_key and d['attrs'][main_key]['kind'] == 'toggle':
            main_state = ' · ' + ('开 💡' if as_bool(d['attrs'][main_key]['value']) else '关')
        item = rumps.MenuItem('%s %s%s' % (icon, d['name'], main_state))

        if not d['online']:
            item.add(rumps.MenuItem('设备离线,无法控制', callback=None))
        for k, a in attrs:
            if a['kind'] == 'toggle':
                on = as_bool(a['value'])
                cb_on = partial(self._on_cmd, dev_id, k, a['on_value']) if can and not on else None
                cb_off = partial(self._on_cmd, dev_id, k, a['off_value']) if can and on else None
                item.add(rumps.MenuItem(('✓ ' if on else '') + a['on_label'], callback=cb_on))
                item.add(rumps.MenuItem(('✓ ' if not on else '') + a['off_label'], callback=cb_off))
            elif a['kind'] == 'options':
                cur = next((o['desc'] for o in a['options'] if str(o['data']) == a['value']), a['value'])
                sub = rumps.MenuItem('%s: %s' % (a['desc'], cur))
                for o in a['options']:
                    selected = str(o['data']) == a['value']
                    cb = partial(self._on_cmd, dev_id, k, o['data']) if can and not selected else None
                    sub.add(rumps.MenuItem(('✓ ' if selected else '') + o['desc'], callback=cb))
                item.add(sub)
            elif a['kind'] == 'step':
                try:
                    v = float(a['value'])
                except ValueError:
                    v = a['min']
                delta = 5 if a['max'] - a['min'] > 20 else a['step']
                sub = rumps.MenuItem('%s: %s' % (a['desc'], a['value']))
                up = min(v + delta, a['max'])
                down = max(v - delta, a['min'])
                fmt = (lambda x: int(x)) if float(a['step']).is_integer() else (lambda x: x)
                sub.add(rumps.MenuItem('➕ 调高到 %s' % fmt(up),
                                       callback=partial(self._on_cmd, dev_id, k, fmt(up)) if can and up != v else None))
                sub.add(rumps.MenuItem('➖ 调低到 %s' % fmt(down),
                                       callback=partial(self._on_cmd, dev_id, k, fmt(down)) if can and down != v else None))
                item.add(sub)
        infos = [(k, a) for k, a in attrs if a['kind'] == 'info']
        for k, a in infos[:5]:
            item.add(rumps.MenuItem('%s: %s' % (a['desc'], a['value']), callback=None))
        if not attrs:
            item.add(rumps.MenuItem('网关(无控制属性)' if len(dev_id) == 12 else '无可显示属性', callback=None))
        return item

    def _on_cmd(self, dev_id, key, value, _):
        BACKEND.send_cmd(dev_id, key, value)

    def _on_refresh(self, _):
        STATE.update(status='正在刷新…')
        BACKEND.refresh_now()

    def _on_login(self, _):
        self._login_dialog()

    def _login_dialog(self):
        w1 = rumps.Window('请输入海尔智家 App 的登录手机号', '海尔智家 · 登录 (1/2)',
                          default_text='', ok='下一步', cancel='取消',
                          dimensions=(300, 24))
        r1 = w1.run()
        if not r1.clicked or not r1.text.strip():
            return
        phone = r1.text.strip()
        w2 = rumps.Window('请输入密码(仅保存在本机 macOS 钥匙串,不会外传)',
                          '海尔智家 · 登录 (2/2)', ok='登录', cancel='取消',
                          dimensions=(300, 24), secure=True)
        r2 = w2.run()
        if not r2.clicked or not r2.text:
            return
        STATE.update(status='正在登录…', need_login=False)
        BACKEND.submit_login(phone, r2.text)

    def _on_logout(self, _):
        BACKEND.logout()

    def _on_quit(self, _):
        rumps.quit_application()


def main():
    os.makedirs(BASE_DIR, exist_ok=True)
    lock_fp = open(os.path.join(BASE_DIR, '.lock'), 'w')
    try:
        fcntl.flock(lock_fp, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log.info('已有实例在运行,退出')
        return
    # 仅菜单栏显示,不占 Dock
    try:
        from AppKit import NSApplication, NSApplicationActivationPolicyAccessory
        NSApplication.sharedApplication().setActivationPolicy_(NSApplicationActivationPolicyAccessory)
    except Exception:
        log.exception('设置 Dock 隐藏失败')
    BACKEND.start()
    HaierMenuBarApp().run()


if __name__ == '__main__':
    main()

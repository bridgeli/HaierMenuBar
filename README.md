# HaierMenuBar · 海尔智家菜单栏

<img src="icon_1024.png" width="128" alt="HaierMenuBar 图标" />

一个运行在 macOS 菜单栏的**海尔智家智能家居控制器**。不用掏手机、不用走到墙面板，点一下菜单栏的 🏠 就能开关家里的灯和窗帘、控制智能音箱。

> ⚠️ **非官方项目**：基于海尔智家 App 的云端接口逆向实现，与海尔官方无关。接口随时可能变更导致失效，使用风险自担。

## 功能

- **菜单栏常驻**：不占 Dock、不占任务栏，点 🏠 展开设备菜单
- **灯 / 窗帘一键开关**：每行 `🟢 名字 · 开/关 💡`，灯泡亮黄 = 开、灰色 = 关，**单击整行即切换**，无需二级菜单
- **智能音箱完整控制**：开机/关机、播放/暂停、上一曲/下一曲、播放模式（顺序/循环/随机/单曲）、音量增减等
- **网关状态展示**
- **实时状态**：WebSocket 云端推送 + 定时刷新，手机上改了灯，菜单栏几秒内同步
- **账号安全**：密码只存 macOS 钥匙串（Keychain），不写入任何明文文件
- **开机自启**（可选，见下文）

## 环境要求

- macOS 12.0 及以上（在 macOS 15 上开发测试）
- Python 3.9+（macOS 自带的即可）
- 已绑定到海尔智家账号的智能设备（灯、窗帘、音箱等）
- 互联网连接（**仅支持云端控制**，不支持局域网直连）

## 快速开始（源码运行）

```bash
# 建议克隆到 ~/HaierMenuBar（程序的数据目录固定为 ~/HaierMenuBar）
git clone https://github.com/bridgeli/HaierMenuBar.git ~/HaierMenuBar
cd ~/HaierMenuBar

python3 -m venv venv
./venv/bin/pip install rumps aiohttp pillow pyobjc

./venv/bin/python haier_menubar.py
```

首次运行会弹出登录窗口，输入**海尔智家 App 的手机号和密码**即可。登录成功后菜单栏出现 🏠 图标。

## 编译成 macOS 应用（.app）

仓库自带构建脚本，无需 Xcode：

```bash
cd ~/HaierMenuBar
./build_app.sh                          # 生成 build/HaierMenuBar.app
cp -R build/HaierMenuBar.app ~/Applications/
```

之后可以从启动台（Launchpad）打开，或拖到任意位置运行。

**原理说明**：`.app` 是一个标准 Bundle，包含三部分——

| 文件 | 作用 |
|---|---|
| `Contents/Info.plist` | 应用元信息；`LSUIElement=true` 让它只显示在菜单栏、不占 Dock |
| `Contents/MacOS/launcher` | 启动脚本，调用 venv 里的 Python 运行主程序 |
| `Contents/Resources/AppIcon.icns` | 启动台图标 |

注意：launcher 里写的是**构建时**源码目录的绝对路径。如果移动了源码目录，重新跑一次 `./build_app.sh` 再覆盖安装即可。

**自定义图标**：替换 `icon_1024.png`（1024×1024 PNG）后重新生成 icns：

```bash
mkdir AppIcon.iconset
for s in 16 32 128 256 512; do
  sips -z $s $s icon_1024.png --out AppIcon.iconset/icon_${s}x${s}.png
  d=$((s*2)); sips -z $d $d icon_1024.png --out AppIcon.iconset/icon_${s}x${s}@2x.png
done
iconutil -c icns AppIcon.iconset -o AppIcon.icns
./build_app.sh
```

## 使用说明

### 登录与账号

- 首次启动自动弹出登录框（两步：手机号 → 密码）
- 凭据保存在 macOS 钥匙串，服务名 `HaierMenuBar`；登录 token 约 10 天有效，到期自动用 refreshToken 续期
- 菜单底部：`🔑 切换账号 / 重新登录`、`🚪 退出登录(清除本机密码)`
- 首次访问钥匙串时系统可能弹窗询问，请选择「始终允许」

### 设备菜单

- 每行格式：`🟢 名字 · 开/关 💡`（🟢 在线 / ⚪️ 离线）
- **灯、窗帘**：单击整行直接开/关
- **智能音箱**：点击展开子菜单（电源、播放/暂停、曲目、播放模式、音量等）
- **网关**：仅展示状态
- 离线设备自动置灰，不可点击
- `🔄 刷新状态`：手动从云端拉取最新设备列表与状态

### 开机自启（可选）

创建 `~/Library/LaunchAgents/cn.bridgeli.haier-menubar.plist`（把路径中的用户名换成你自己的）：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>cn.bridgeli.haier-menubar</string>
    <key>ProgramArguments</key>
    <array>
        <string>/Users/你的用户名/Applications/HaierMenuBar.app/Contents/MacOS/launcher</string>
    </array>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><false/>
    <key>ProcessType</key><string>Interactive</string>
    <key>LimitLoadToSessionType</key><string>Aqua</string>
</dict>
</plist>
```

加载 / 卸载：

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/cn.bridgeli.haier-menubar.plist   # 启用自启
launchctl bootout gui/$(id -u)/cn.bridgeli.haier-menubar                                  # 取消自启
```

## 数据与隐私

程序的数据目录固定为 `~/HaierMenuBar/`：

| 内容 | 位置 | 说明 |
|---|---|---|
| 手机号 + 密码 | macOS 钥匙串 | 加密存储，不落明文文件 |
| 登录 token | macOS 钥匙串 | 自动续期 |
| `config.json` | 数据目录 | 仅含随机生成的客户端标识 clientId，首次运行自动生成 |
| `haier_menubar.log` / `stdout.log` | 数据目录 | 运行日志，含设备 ID 等信息 |

**如果你要 fork 后公开自己的仓库**：`.gitignore` 已排除 `config.json`、日志、venv 等隐私/运行时文件，请不要手动强制提交它们。

## 注意事项

1. **非官方接口**：代码中的 `APP_ID` / `APP_KEY` 来自海尔智家官方 App（同类开源项目早已公开使用）。海尔修改接口、风控策略都可能导致本程序失效。
2. **仅云端控制**：所有指令经海尔云端转发，需要外网；断网时无法控制。
3. **设备必须已绑定**：只显示绑定在当前海尔智家账号下的设备；已解绑的设备不会出现，也无法通过本程序重新绑定。
4. **单实例**：通过 `~/HaierMenuBar/.lock` 文件锁防止重复启动。
5. **控制延迟**：点击后菜单立即乐观更新，云端确认约 1 秒内到达；若控制失败，状态会被云端推送纠正回来。
6. 本程序不会上传你的任何数据到第三方服务器，只与海尔官方云端（`zj.haier.net` / `uws.haier.net`）通信。

## 常见问题

- **菜单显示「正在登录 / 连接云端」**：稍等几秒；长时间不变点 `🔄 刷新状态`，或重新登录。
- **提示登录失效**：token 过期且续期失败，点 `🔑 切换账号 / 重新登录`。
- **设备显示离线**：检查设备电源和家里 Wi-Fi；设备重新上线后菜单会自动恢复。
- **启动台图标不更新**：`touch ~/Applications/HaierMenuBar.app` 后注销重登，或重启 Dock。

## 许可证

[MIT](LICENSE) © 2026 Bridge Li

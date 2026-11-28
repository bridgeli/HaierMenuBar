#!/bin/bash
# 构建 HaierMenuBar.app —— macOS 菜单栏应用(不占 Dock)
# 用法: ./build_app.sh && cp -R build/HaierMenuBar.app ~/Applications/
set -e
cd "$(dirname "$0")"
SRC_DIR="$(pwd)"
APP="build/HaierMenuBar.app"

if [ ! -x "$SRC_DIR/venv/bin/python" ]; then
  echo "错误: 未找到 venv,请先创建虚拟环境并安装依赖(见 README「快速开始」)" >&2
  exit 1
fi

mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
	<key>CFBundleDisplayName</key>
	<string>海尔智家菜单栏</string>
	<key>CFBundleExecutable</key>
	<string>launcher</string>
	<key>CFBundleIconFile</key>
	<string>AppIcon</string>
	<key>CFBundleIdentifier</key>
	<string>cn.bridgeli.haier-menubar</string>
	<key>CFBundleName</key>
	<string>海尔智家菜单栏</string>
	<key>CFBundlePackageType</key>
	<string>APPL</string>
	<key>CFBundleShortVersionString</key>
	<string>1.0</string>
	<key>CFBundleVersion</key>
	<string>1.0</string>
	<key>LSMinimumSystemVersion</key>
	<string>12.0</string>
	<key>LSUIElement</key>
	<true/>
	<key>NSHighResolutionCapable</key>
	<true/>
</dict>
</plist>
PLIST

# launcher 指向构建时所在目录的源码与 venv;若移动了源码目录,重新运行本脚本即可
cat > "$APP/Contents/MacOS/launcher" <<LAUNCHER
#!/bin/bash
exec "$SRC_DIR/venv/bin/python" "$SRC_DIR/haier_menubar.py" >> "$SRC_DIR/stdout.log" 2>&1
LAUNCHER
chmod +x "$APP/Contents/MacOS/launcher"

cp AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"

echo "✅ 构建完成: $APP"
echo "安装: cp -R $APP ~/Applications/   (然后从启动台打开)"

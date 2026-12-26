#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"
SRC="$SCRIPT_DIR/WxConsentHelper.swift"
APP_DIR="${1:-$PROJECT_DIR/数据/.ai/WxConsentHelper.app}"
CONTENTS="$APP_DIR/Contents"
MACOS="$CONTENTS/MacOS"
BIN="$MACOS/WxConsentHelper"

mkdir -p "$MACOS"

cat > "$CONTENTS/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key>
  <string>zh_CN</string>
  <key>CFBundleDisplayName</key>
  <string>微信快捷登录助手</string>
  <key>CFBundleExecutable</key>
  <string>WxConsentHelper</string>
  <key>CFBundleIdentifier</key>
  <string>com.selfmediaworkbench.wx-consent-helper</string>
  <key>CFBundleInfoDictionaryVersion</key>
  <string>6.0</string>
  <key>CFBundleName</key>
  <string>WxConsentHelper</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleShortVersionString</key>
  <string>1.0.0</string>
  <key>CFBundleVersion</key>
  <string>1</string>
  <key>LSMinimumSystemVersion</key>
  <string>13.0</string>
  <key>LSUIElement</key>
  <true/>
</dict>
</plist>
PLIST

/usr/bin/swiftc -O -o "$BIN" "$SRC"
/usr/bin/codesign --force --deep --sign - "$APP_DIR"
echo "Built: $APP_DIR"

#!/bin/zsh
set -eu
cd "${0:A:h}"
umask 077
app="$HOME/Applications/Token Max.app"
mkdir -p "$app/Contents/MacOS"
MACOSX_DEPLOYMENT_TARGET=14.0 swiftc -swift-version 6 -O main.swift -o TokenMax
cp TokenMax "$app/Contents/MacOS/TokenMax"
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>local.token-max.menubar</string>
<key>CFBundleName</key><string>Token Max</string>
<key>CFBundleExecutable</key><string>TokenMax</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>1.0</string>
<key>CFBundleVersion</key><string>1</string>
<key>LSUIElement</key><true/>
<key>NSHighResolutionCapable</key><true/>
</dict></plist>
PLIST
codesign --force --sign - "$app"
codesign --verify --strict "$app"

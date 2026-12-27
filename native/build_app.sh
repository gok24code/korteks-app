#!/usr/bin/env bash
set -euo pipefail

DIR="$(cd "$(dirname "$0")" && pwd)"
APP_BUNDLE="$DIR/Korteks.app"
MACOS_DIR="$APP_BUNDLE/Contents/MacOS"
RES_DIR="$APP_BUNDLE/Contents/Resources"
ICONSET_DIR="$DIR/AppIcon.iconset"
ICON_PNG="$DIR/icon_1024.png"

mkdir -p "$MACOS_DIR" "$RES_DIR/scripts" "$RES_DIR/resources"
rm -rf "$ICONSET_DIR"
mkdir -p "$ICONSET_DIR"

# Bundle backend & UI inside the .app so DMG installs work standalone for any user
cp "$DIR/../scripts/jarvis_brain_app.py" "$RES_DIR/scripts/jarvis_brain_app.py"
cp "$DIR/../scripts/safety_guard.py" "$RES_DIR/scripts/safety_guard.py"
cp "$DIR/../scripts/fast_llm.py" "$RES_DIR/scripts/fast_llm.py"
cp "$DIR/../scripts/instant_commands.py" "$RES_DIR/scripts/instant_commands.py"
cp "$DIR/../scripts/live_memory.py" "$RES_DIR/scripts/live_memory.py"
cp "$DIR/../scripts/pilot_engine.py" "$RES_DIR/scripts/pilot_engine.py"
cp "$DIR/../resources/index.html" "$RES_DIR/resources/index.html"
cp "$DIR/../resources/editor.html" "$RES_DIR/resources/editor.html"
cp "$DIR/../resources/live.html" "$RES_DIR/resources/live.html"
if [ -d "$DIR/../resources/hud" ]; then
  rm -rf "$RES_DIR/resources/hud"
  cp -R "$DIR/../resources/hud" "$RES_DIR/resources/hud"
fi

# Generate 1024x1024 precision obsidian/tungsten app icon
swift "$DIR/generate_icon.swift" "$ICON_PNG"

# Build all macOS .iconset sizes
for sz in 16 32 128 256 512; do
  sips -z "$sz" "$sz" "$ICON_PNG" --out "$ICONSET_DIR/icon_${sz}x${sz}.png" >/dev/null
  sz2=$((sz * 2))
  sips -z "$sz2" "$sz2" "$ICON_PNG" --out "$ICONSET_DIR/icon_${sz}x${sz}@2x.png" >/dev/null
done

iconutil -c icns "$ICONSET_DIR" -o "$RES_DIR/AppIcon.icns"
rm -rf "$ICONSET_DIR" "$ICON_PNG"

cat > "$APP_BUNDLE/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>
  <string>Korteks</string>
  <key>CFBundleDisplayName</key>
  <string>Korteks</string>
  <key>CFBundleIdentifier</key>
  <string>com.gok24code.korteks</string>
  <key>CFBundleVersion</key>
  <string>3.5</string>
  <key>CFBundleShortVersionString</key>
  <string>3.5</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleExecutable</key>
  <string>Korteks</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>LSMinimumSystemVersion</key>
  <string>12.0</string>
  <key>NSHighResolutionCapable</key>
  <true/>
  <key>NSMicrophoneUsageDescription</key>
  <string>Jarvis Brain sesli komutlarınızı almak için mikrofonu kullanır.</string>
  <key>NSCameraUsageDescription</key>
  <string>Korteks 3D Model İnceleyici el hareketleriyle (gesture switch) model döndürme ve parça geçişi için kamerayı yalnızca inceleme sırasında kullanır.</string>
  <key>NSSpeechRecognitionUsageDescription</key>
  <string>Jarvis Brain sesli komutlarınızı metne çevirmek için macOS Konuşma Tanıma servisini kullanır.</string>
  <key>NSAppTransportSecurity</key>
  <dict>
    <key>NSAllowsLocalNetworking</key>
    <true/>
  </dict>
</dict>
</plist>
PLIST

swiftc -O \
  -framework Cocoa \
  -framework ApplicationServices \
  -framework WebKit \
  -framework AVFoundation \
  -framework CoreVideo \
  -framework Speech \
  -framework Vision \
  "$DIR/JarvisBrainApp.swift" \
  "$DIR/LiveOverlayController.swift" \
  "$DIR/MacPilotBridge.swift" \
  -o "$MACOS_DIR/Korteks"

touch "$APP_BUNDLE"
echo "Built with voice + icon: $APP_BUNDLE"

#!/bin/bash
set -euo pipefail
trap 'echo "[!] The build stopped at line $LINENO of build.sh." >&2' ERR

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$SCRIPT_DIR"

APP_NAME="iPhone Spoofer"
BUNDLE_ID="com.iphonespoofer.app"
VERSION="$(cat VERSION)"
VENV_DIR="$SCRIPT_DIR/.venv"
DIST_DIR="$SCRIPT_DIR/dist"
APP_DIR="$DIST_DIR/$APP_NAME.app"
APP_EXE="$APP_DIR/Contents/MacOS/$APP_NAME"
DMG_NAME="iPhone-Spoofer-${VERSION}"

stop() {
    echo "[!] $1" >&2
    exit 1
}

echo "=================================================="
echo "  Building $APP_NAME v$VERSION"
echo "=================================================="
echo ""

[ "$EUID" -ne 0 ] || stop "Run this without sudo."

# ── 1. Venv ──────────────────────────────────────────────
# Homebrew's Python only makes apps for the macOS it runs on. For a release that older
# Macs can open too, name one from python.org: PYTHON=/usr/local/bin/python3.13 ./build.sh
PYTHON="${PYTHON:-$(./find_python.sh)}"
echo "    Using $("$PYTHON" --version) at $PYTHON"

VPYTHON="$VENV_DIR/bin/python3"
base_of() { "$1" -c 'import sys; print(sys.base_prefix)' 2>/dev/null || true; }
if [ -x "$VPYTHON" ] && [ "$(base_of "$VPYTHON")" = "$(base_of "$PYTHON")" ]; then
    echo "[1/5] Using existing venv"
else
    echo "[1/5] Creating virtual environment..."
    rm -rf "$VENV_DIR"
    "$PYTHON" -m venv "$VENV_DIR"
fi

# ── 2. Dependencies ─────────────────────────────────────
echo "[2/5] Installing dependencies..."
"$VPYTHON" -m pip install --disable-pip-version-check --no-cache-dir -q -r requirements.txt pyinstaller \
    || stop "Could not install what the build needs. The reason is above."
echo "      Done"

# ── 3. Clean ─────────────────────────────────────────────
echo "[3/5] Cleaning previous builds..."
rm -rf "$DIST_DIR" build *.spec

# ── 4. PyInstaller ───────────────────────────────────────
echo "[4/5] Building app bundle..."
echo "      This takes 2-5 minutes..."

# Generate icon from SVG if needed
ICON_FLAG=""
if [ -f "$SCRIPT_DIR/static/icon.svg" ] && [ ! -f "$SCRIPT_DIR/icon.icns" ]; then
    echo "      Generating app icon..."
    ICONTMP="$(mktemp -d)"
    ICONSET="$ICONTMP/AppIcon.iconset"
    mkdir -p "$ICONSET"
    qlmanage -t -s 1024 -o "$ICONTMP" "$SCRIPT_DIR/static/icon.svg" &>/dev/null
    SRC="$ICONTMP/icon.svg.png"
    for s in 16 32 64 128 256 512 1024; do
        sips -z $s $s "$SRC" --out "$ICONSET/icon_${s}x${s}.png" &>/dev/null
    done
    cp "$ICONSET/icon_32x32.png" "$ICONSET/icon_16x16@2x.png"
    cp "$ICONSET/icon_64x64.png" "$ICONSET/icon_32x32@2x.png"
    cp "$ICONSET/icon_256x256.png" "$ICONSET/icon_128x128@2x.png"
    cp "$ICONSET/icon_512x512.png" "$ICONSET/icon_256x256@2x.png"
    cp "$ICONSET/icon_1024x1024.png" "$ICONSET/icon_512x512@2x.png"
    rm -f "$ICONSET/icon_64x64.png" "$ICONSET/icon_1024x1024.png"
    iconutil -c icns "$ICONSET" -o "$SCRIPT_DIR/icon.icns" 2>/dev/null
    rm -rf "$ICONTMP"
fi
if [ -f "$SCRIPT_DIR/icon.icns" ]; then
    ICON_FLAG="--icon=$SCRIPT_DIR/icon.icns"
fi

"$VPYTHON" -m PyInstaller \
    --name "$APP_NAME" \
    --windowed \
    --onedir \
    --noconfirm \
    --clean \
    --log-level WARN \
    --osx-bundle-identifier "$BUNDLE_ID" \
    ${ICON_FLAG:+"$ICON_FLAG"} \
    --add-data "templates:templates" \
    --add-data "static:static" \
    --collect-all pymobiledevice3 \
    --recursive-copy-metadata pymobiledevice3 \
    --collect-all webview \
    --hidden-import pymobiledevice3.cli.remote \
    --hidden-import pymobiledevice3.remote.tunnel_service \
    --hidden-import webview.platforms.cocoa \
    main_app.py || stop "The build failed. The reason is above."
[ -x "$APP_EXE" ] || stop "The build made no app."

# The app needs the newest macOS that any file inside it was built for.
BUILT_FOR="$({ find "$APP_DIR" -type f \( -perm +111 -o -name '*.so' -o -name '*.dylib' \) -exec otool -l {} + 2>/dev/null || true; } \
    | awk '$1 == "cmd" { old = ($2 == "LC_VERSION_MIN_MACOSX") } $1 == "minos" || (old && $1 == "version") { print $2 }' \
    | sort -t. -k1,1n -k2,2n | tail -1)"
[ -n "$BUILT_FOR" ] || stop "Could not tell which macOS the app needs."
# The page uses dialogs that the Mac's web view has had since 12.3.
MIN_MACOS="$(printf '%s\n' "$BUILT_FOR" 12.3 | sort -t. -k1,1n -k2,2n | tail -1)"

# Write Info.plist with proper metadata
cat > "$APP_DIR/Contents/Info.plist" << PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>$APP_NAME</string>
    <key>CFBundleDisplayName</key>
    <string>$APP_NAME</string>
    <key>CFBundleIdentifier</key>
    <string>$BUNDLE_ID</string>
    <key>CFBundleVersion</key>
    <string>$VERSION</string>
    <key>CFBundleShortVersionString</key>
    <string>$VERSION</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
    <key>CFBundleExecutable</key>
    <string>$APP_NAME</string>
    <key>LSMinimumSystemVersion</key>
    <string>$MIN_MACOS</string>
    <key>CFBundleIconFile</key>
    <string>icon.icns</string>
    <key>NSHighResolutionCapable</key>
    <true/>
    <key>LSUIElement</key>
    <false/>
    <key>NSAppTransportSecurity</key>
    <dict>
        <key>NSAllowsLocalNetworking</key>
        <true/>
    </dict>
</dict>
</plist>
PLIST

# Writing Info.plist broke the signature that PyInstaller made.
codesign --force --deep --sign - "$APP_DIR" || stop "Could not sign the app."
codesign --verify --deep --strict "$APP_DIR" || stop "The app's signature is broken."

# Start the tunnel part once. Without admin rights the right answer is to ask for them,
# and anything else, such as a missing module, means the app could never connect.
TUNNEL_ANSWER="$("$APP_EXE" --tunneld 2>&1 || true)"
case "$TUNNEL_ANSWER" in
    *"AccessDeniedError"*) ;;
    *) echo "$TUNNEL_ANSWER" >&2; stop "The built app cannot start its tunnel. The reason is above." ;;
esac

echo "      App bundle created, for macOS $MIN_MACOS or newer on $(lipo -archs "$APP_EXE")"

# ── 5. DMG ───────────────────────────────────────────────
echo "[5/5] Creating DMG..."

DMG_FINAL="$DIST_DIR/$DMG_NAME.dmg"
DMG_STAGING="$DIST_DIR/dmg_staging"

# Stage files
rm -rf "$DMG_STAGING"
mkdir -p "$DMG_STAGING"
cp -R "$APP_DIR" "$DMG_STAGING/"
ln -s /Applications "$DMG_STAGING/Applications"

# Packed in a second step. In one step, newer versions of macOS make it nearly twice as large.
DMG_PLAIN="$DIST_DIR/plain.dmg"
hdiutil create -volname "$APP_NAME" -srcfolder "$DMG_STAGING" -ov -format UDRO "$DMG_PLAIN" -quiet
rm -rf "$DMG_STAGING"
hdiutil convert "$DMG_PLAIN" -ov -format ULMO -o "$DMG_FINAL" -quiet
rm "$DMG_PLAIN"

APP_SIZE=$(du -sh "$APP_DIR" | cut -f1)
DMG_SIZE=$(du -sh "$DMG_FINAL" | cut -f1)

echo ""
echo "=================================================="
echo "  Build complete!"
echo "=================================================="
echo ""
echo "  App:  $APP_DIR ($APP_SIZE)"
echo "  DMG:  $DMG_FINAL ($DMG_SIZE)"
echo ""
echo "  Test:   open '$APP_DIR'"
echo "  Share:  Send the DMG file"
echo ""

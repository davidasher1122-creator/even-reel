#!/bin/bash
# Even Reel + Video ABX installer for macOS (Apple Silicon).
# Run from this folder:  bash install.sh
set -e

HERE="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/EvenReel"
SCRIPTS="$HOME/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility"
RIFE_URL="https://github.com/nihui/rife-ncnn-vulkan/releases/download/20221029/rife-ncnn-vulkan-20221029-macos.zip"

echo "Installing Even Reel + Video ABX..."

if ! /usr/bin/python3 --version >/dev/null 2>&1; then
  echo "Python 3 is missing. macOS will offer to install the command line developer tools; accept, then run this again."
  xcode-select --install || true
  exit 1
fi

mkdir -p "$DEST/rife" "$DEST/vt"
if [ "$HERE" != "$DEST" ]; then
  cp "$HERE/analyze.py" "$HERE/engine.py" "$HERE/Even Reel.py" "$HERE/abx.py" "$HERE/Video ABX.py" "$HERE/er_platform.py" "$HERE/vt_render.swift" "$HERE/EvenReelApp.swift" "$DEST/"
fi

if [ ! -x "$DEST/venv/bin/python" ]; then
  echo "Creating the Python environment in $DEST/venv ..."
  /usr/bin/python3 -m venv "$DEST/venv"
fi
"$DEST/venv/bin/python" -m pip install --quiet --upgrade pip
"$DEST/venv/bin/python" -m pip install --quiet -r "$HERE/requirements.txt"

VT_OK=0
if command -v swiftc >/dev/null 2>&1; then
  echo "Building native Apple VideoToolbox engine (evenreel-vt) ..."
  if swiftc -O -target arm64-apple-macosx15.4 "$DEST/vt_render.swift" -o "$DEST/vt/evenreel-vt" 2>/dev/null; then
    if "$DEST/vt/evenreel-vt" --check 2>/dev/null | grep -q '"supported":true'; then
      VT_OK=1
      echo "Apple VideoToolbox frame interpolation: ENABLED"
    fi
  fi
fi

WITH_RIFE=0
for arg in "$@"; do
  [ "$arg" = "--with-rife" ] && WITH_RIFE=1
done

if [ "$VT_OK" -eq 0 ] || [ "$WITH_RIFE" -eq 1 ]; then
  if [ -z "$(find "$DEST/rife" -name rife-ncnn-vulkan -type f 2>/dev/null)" ]; then
    echo "Downloading RIFE (about 440 MB) from github.com/nihui/rife-ncnn-vulkan ..."
    curl -L --fail -o "$DEST/rife/rife.zip" "$RIFE_URL"
    (cd "$DEST/rife" && unzip -q -o rife.zip && rm rife.zip)
  fi
  RIFE_BIN="$(find "$DEST/rife" -name rife-ncnn-vulkan -type f | head -1)"
  [ -n "$RIFE_BIN" ] && chmod +x "$RIFE_BIN"
else
  echo "Skipping 440 MB RIFE download (Apple VideoToolbox active; pass --with-rife to also install RIFE fallback)."
fi

"$DEST/venv/bin/python" -c "import cv2, numpy, imageio_ffmpeg; print('Python packages OK')"

mkdir -p "$SCRIPTS"
cp "$HERE/Even Reel.py" "$SCRIPTS/Even Reel.py"
cp "$HERE/Video ABX.py" "$SCRIPTS/Video ABX.py"
rm -f "$SCRIPTS/Even Reel 2.py"

APP_DIR="/Applications"
if [ ! -w "$APP_DIR" ]; then
  APP_DIR="$HOME/Applications"
  mkdir -p "$APP_DIR"
fi

# Build the native SwiftUI macOS Even Reel.app
ER_APP="$APP_DIR/Even Reel.app"
rm -rf "$ER_APP"
if command -v swiftc >/dev/null 2>&1 && [ -f "$DEST/EvenReelApp.swift" ]; then
  echo "Building native SwiftUI Even Reel.app ..."
  mkdir -p "$ER_APP/Contents/MacOS" "$ER_APP/Contents/Resources"
  swiftc -parse-as-library -O -target arm64-apple-macosx14.0 \
    "$DEST/EvenReelApp.swift" -o "$ER_APP/Contents/MacOS/Even Reel"

  # Generate a sleek native macOS app icon (.icns) using Swift AppKit + iconutil
  ICON_TMP="$(mktemp -d /tmp/er_icon.XXXXXX)"
  ICONSET="$ICON_TMP/AppIcon.iconset"
  mkdir -p "$ICONSET"
  swift - "$ICON_TMP/icon_1024.png" <<'SWIFTICON' 2>/dev/null || true
import AppKit
let outPath = CommandLine.arguments[1]
let size = NSSize(width: 1024, height: 1024)
let img = NSImage(size: size)
img.lockFocus()
let rect = NSRect(origin: .zero, size: size)
let bgPath = NSBezierPath(roundedRect: rect.insetBy(dx: 48, dy: 48), xRadius: 210, yRadius: 210)
let grad = NSGradient(colors: [
    NSColor(calibratedRed: 0.08, green: 0.12, blue: 0.22, alpha: 1.0),
    NSColor(calibratedRed: 0.05, green: 0.32, blue: 0.58, alpha: 1.0),
    NSColor(calibratedRed: 0.08, green: 0.56, blue: 0.78, alpha: 1.0)
])!
grad.draw(in: bgPath, angle: -45)

// Smooth cadence wave + film frame ticks
NSColor(calibratedWhite: 1.0, alpha: 0.16).setFill()
for i in 0..<5 {
    let x = CGFloat(190 + i * 155)
    NSBezierPath(roundedRect: NSRect(x: x, y: 760, width: 88, height: 52), xRadius: 14, yRadius: 14).fill()
    NSBezierPath(roundedRect: NSRect(x: x, y: 212, width: 88, height: 52), xRadius: 14, yRadius: 14).fill()
}
let wave = NSBezierPath()
wave.lineWidth = 54
wave.lineCapStyle = .round
wave.lineJoinStyle = .round
let pts: [(CGFloat, CGFloat)] = [
    (180, 512), (300, 620), (430, 410), (570, 610), (710, 430), (844, 512)
]
wave.move(to: NSPoint(x: pts[0].0, y: pts[0].1))
for i in 1..<pts.count {
    let prev = pts[i - 1], cur = pts[i]
    let midX = (prev.0 + cur.0) * 0.5
    wave.curve(to: NSPoint(x: cur.0, y: cur.1),
               controlPoint1: NSPoint(x: midX, y: prev.1),
               controlPoint2: NSPoint(x: midX, y: cur.1))
}
NSColor.white.setStroke()
wave.stroke()
img.unlockFocus()
if let tiff = img.tiffRepresentation,
   let rep = NSBitmapImageRep(data: tiff),
   let png = rep.representation(using: .png, properties: [:]) {
    try? png.write(to: URL(fileURLWithPath: outPath))
}
SWIFTICON
  if [ -f "$ICON_TMP/icon_1024.png" ]; then
    for sz in 16 32 128 256 512; do
      sips -z $sz $sz "$ICON_TMP/icon_1024.png" --out "$ICONSET/icon_${sz}x${sz}.png" >/dev/null 2>&1
      sz2=$((sz * 2))
      sips -z $sz2 $sz2 "$ICON_TMP/icon_1024.png" --out "$ICONSET/icon_${sz}x${sz}@2x.png" >/dev/null 2>&1
    done
    iconutil -c icns "$ICONSET" -o "$ER_APP/Contents/Resources/AppIcon.icns" 2>/dev/null || true
  fi
  rm -rf "$ICON_TMP"

  cat <<'PLIST' > "$ER_APP/Contents/Info.plist"
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key><string>en</string>
  <key>CFBundleDisplayName</key><string>Even Reel</string>
  <key>CFBundleExecutable</key><string>Even Reel</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundleIdentifier</key><string>com.evenreel.app</string>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleName</key><string>Even Reel</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>2.0.0</string>
  <key>CFBundleVersion</key><string>2.0.0</string>
  <key>LSApplicationCategoryType</key><string>public.app-category.video</string>
  <key>LSMinimumSystemVersion</key><string>14.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>CFBundleDocumentTypes</key>
  <array>
    <dict>
      <key>CFBundleTypeName</key><string>Video or Folder</string>
      <key>CFBundleTypeRole</key><string>Viewer</string>
      <key>LSItemContentTypes</key>
      <array>
        <string>public.movie</string>
        <string>public.mpeg-4</string>
        <string>com.apple.quicktime-movie</string>
        <string>public.folder</string>
      </array>
    </dict>
  </array>
</dict>
</plist>
PLIST
  codesign --force --deep --sign - "$ER_APP" >/dev/null 2>&1 || true
fi

# Build the native double-clickable / drag-and-drop macOS Video ABX droplet
TMP_SCPT="$(mktemp /tmp/video_abx.XXXXXX.applescript)"
cat <<'APPLESCRIPT' > "$TMP_SCPT"
on run
    try
        set clipA to choose file with prompt "Video ABX — Choose Clip A (e.g. Original / Unprocessed):"
        set clipB to choose file with prompt "Video ABX — Choose Clip B (e.g. Even Reel / Compare):"
    on error
        return
    end try
    launchABX(POSIX path of clipA, POSIX path of clipB)
end run

on open droppedItems
    if (count of droppedItems) is 2 then
        set pA to POSIX path of (item 1 of droppedItems)
        set pB to POSIX path of (item 2 of droppedItems)
        launchABX(pA, pB)
    else if (count of droppedItems) is 1 then
        set pA to POSIX path of (item 1 of droppedItems)
        try
            set clipB to choose file with prompt "Video ABX — Choose Clip B to compare against " & (name of (info for (item 1 of droppedItems))) & ":"
            launchABX(pA, POSIX path of clipB)
        on error
            return
        end try
    else
        display dialog "Drop 1 or 2 video files onto Video ABX (or double-click to pick them)." buttons {"OK"} default button 1
    end if
end open

on launchABX(pA, pB)
    if (pA ends with "_ER.mov" or pA ends with "_ER2.mov") and not (pB ends with "_ER.mov" or pB ends with "_ER2.mov") then
        set tmp to pA
        set pA to pB
        set pB to tmp
    end if
    set homeDir to POSIX path of (path to home folder)
    set py to homeDir & "EvenReel/venv/bin/python"
    set scriptPath to homeDir & "EvenReel/abx.py"
    set logPath to homeDir & "EvenReel/abx_error.log"
    display notification "Preparing color-matched clips for blind ABX..." with title "Video ABX"
    set cmd to quoted form of py & " " & quoted form of scriptPath & " " & quoted form of pA & " " & quoted form of pB & " --trials 8 --open >/dev/null 2>" & quoted form of logPath & " &"
    do shell script cmd
end launchABX
APPLESCRIPT

TARGET_APP="$APP_DIR/Video ABX.app"
rm -rf "$TARGET_APP"
osacompile -o "$TARGET_APP" "$TMP_SCPT"
rm -f "$TMP_SCPT"

echo ""
echo "Done!"
echo "  1. Standalone Mac app: drag & drop clips/folders onto $ER_APP (or double-click it)"
echo "  2. DaVinci Resolve: restart Resolve -> Workspace > Scripts > Utility > Even Reel"
echo "  3. Blind-test any 2 clips via Workspace > Scripts > Utility > Video ABX or $TARGET_APP"

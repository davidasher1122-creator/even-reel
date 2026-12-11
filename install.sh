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
  cp "$HERE/analyze.py" "$HERE/engine.py" "$HERE/Even Reel.py" "$HERE/abx.py" "$HERE/Video ABX.py" "$HERE/vt_render.swift" "$DEST/"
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

# Build the native double-clickable / drag-and-drop macOS Even Reel droplet
TMP_ER="$(mktemp /tmp/even_reel.XXXXXX.applescript)"
cat <<'APPLESCRIPT' > "$TMP_ER"
on run
    try
        set picked to choose file with prompt "Even Reel — Choose one or more video clips to smooth:" with multiple selections allowed
    on error
        return
    end try
    launchEvenReel(picked)
end run

on open droppedItems
    if (count of droppedItems) is 0 then return
    launchEvenReel(droppedItems)
end open

on launchEvenReel(itemList)
    set homeDir to POSIX path of (path to home folder)
    set py to homeDir & "EvenReel/venv/bin/python"
    set enginePath to homeDir & "EvenReel/engine.py"
    set logPath to homeDir & "EvenReel/last_run.txt"
    set errPath to homeDir & "EvenReel/last_error.txt"
    set argStr to ""
    repeat with f in itemList
        set argStr to argStr & " " & quoted form of (POSIX path of f)
    end repeat
    set n to count of itemList
    if n is 1 then
        set msg to "Processing 1 item in the background..."
    else
        set msg to "Processing " & n & " items in the background..."
    end if
    display notification msg with title "Even Reel — Started"
    set cmd to quoted form of py & " " & quoted form of enginePath & argStr & " --log " & quoted form of logPath & " >/dev/null 2>>" & quoted form of errPath & " &"
    do shell script cmd
end launchEvenReel
APPLESCRIPT

ER_APP="$APP_DIR/Even Reel.app"
rm -rf "$ER_APP"
osacompile -o "$ER_APP" "$TMP_ER"
rm -f "$TMP_ER"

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

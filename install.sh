#!/bin/bash
# Even Reel installer for macOS.
# Run from this folder:  bash install.sh
set -e

HERE="$(cd "$(dirname "$0")" && pwd)"
DEST="$HOME/EvenReel"
SCRIPTS="$HOME/Library/Application Support/Blackmagic Design/DaVinci Resolve/Fusion/Scripts/Utility"

echo "Installing Even Reel..."

if ! /usr/bin/python3 --version >/dev/null 2>&1; then
  echo "Python 3 is missing. macOS will offer to install the command line developer tools; accept, then run this again."
  xcode-select --install || true
  exit 1
fi

mkdir -p "$DEST"
cp "$HERE/analyze.py" "$DEST/analyze.py"

if [ ! -x "$DEST/venv/bin/python" ]; then
  echo "Creating the Python environment in $DEST/venv ..."
  /usr/bin/python3 -m venv "$DEST/venv"
fi
"$DEST/venv/bin/pip" install --quiet --upgrade pip
"$DEST/venv/bin/pip" install --quiet -r "$HERE/requirements.txt"
"$DEST/venv/bin/python" -c "import cv2, numpy; print('Python packages OK (OpenCV ' + cv2.__version__ + ')')"

mkdir -p "$SCRIPTS"
cp "$HERE/Even Reel.py" "$SCRIPTS/Even Reel.py"

echo ""
echo "Done. Restart DaVinci Resolve, then use Workspace > Scripts > Even Reel."

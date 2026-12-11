# Even Reel + Video ABX installer for Windows 10/11 (64-bit).
# Easiest: double-click "Install Even Reel (Windows).bat" in this folder.
# Or from PowerShell in this folder:  powershell -ExecutionPolicy Bypass -File install.ps1
#
# What it does (mirrors install.sh on the Mac):
#   1. Copies Even Reel into %USERPROFILE%\EvenReel
#   2. Makes a private Python environment there and installs numpy, OpenCV and
#      imageio-ffmpeg (which ships its own FFmpeg, so no separate FFmpeg install)
#   3. Downloads the official RIFE Windows build (about 430 MB) - on Windows RIFE
#      replaces the Mac-only Apple VideoToolbox renderer
#   4. Puts the Even Reel and Video ABX menu scripts into DaVinci Resolve
# It never touches files outside %USERPROFILE%\EvenReel and Resolve's Scripts\Utility folder.

$ErrorActionPreference = "Stop"   # native tools are checked via $LASTEXITCODE instead
$ProgressPreference = "SilentlyContinue"   # PowerShell's progress bar makes downloads very slow

$Here    = Split-Path -Parent $MyInvocation.MyCommand.Path
$Dest    = Join-Path $env:USERPROFILE "EvenReel"
$Scripts = Join-Path $env:APPDATA "Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\Utility"
$RifeUrl = "https://github.com/nihui/rife-ncnn-vulkan/releases/download/20221029/rife-ncnn-vulkan-20221029-windows.zip"
$VenvPy  = Join-Path $Dest "venv\Scripts\python.exe"

function Step($msg) { Write-Host ""; Write-Host "==> $msg" -ForegroundColor Cyan }
function Fail($msg) {
    Write-Host ""
    Write-Host "ERROR: $msg" -ForegroundColor Red
    exit 1
}

# Returns the command (as an array) that runs a real Python 3.9+, or $null.
# The Microsoft Store "python.exe" placeholder fails the version check, so it is skipped.
function Find-Python {
    $candidates = @(@("py", "-3"), @("python"), @("python3"))
    foreach ($c in $candidates) {
        $exe = $c[0]
        $cmd = Get-Command $exe -ErrorAction SilentlyContinue
        if (-not $cmd) { continue }
        try {
            $extra = @()
            if ($c.Count -gt 1) { $extra = $c[1..($c.Count - 1)] }
            $out = & $exe @extra -c "import sys; print('%d.%d' % sys.version_info[:2])" 2>$null
            if ($LASTEXITCODE -eq 0 -and $out -match '^3\.(\d+)$' -and [int]$Matches[1] -ge 9) { return ,$c }
        } catch { }
    }
    return $null
}

function Invoke-Python($pyCmd, [string[]]$pyArgs) {
    $exe = $pyCmd[0]
    $pre = @()
    if ($pyCmd.Count -gt 1) { $pre = $pyCmd[1..($pyCmd.Count - 1)] }
    & $exe @pre @pyArgs
    if ($LASTEXITCODE -ne 0) { Fail "Python command failed: $exe $($pre + $pyArgs -join ' ')" }
}

Write-Host "Installing Even Reel + Video ABX for Windows..." -ForegroundColor Green

if (-not [Environment]::Is64BitOperatingSystem) { Fail "Even Reel needs 64-bit Windows." }

# ---- 1. Python ---------------------------------------------------------------
Step "Checking for Python 3"
$Py = Find-Python
if (-not $Py) {
    Write-Host "Python 3 was not found. DaVinci Resolve also needs it to run menu scripts."
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        $ans = Read-Host "Install Python 3.12 now with winget (Microsoft's installer)? [Y/n]"
        if ($ans -eq "" -or $ans -match '^[Yy]') {
            winget install --id Python.Python.3.12 -e --scope user --accept-package-agreements --accept-source-agreements
            # Make the new install visible to this window
            $env:Path = [Environment]::GetEnvironmentVariable("Path", "User") + ";" + [Environment]::GetEnvironmentVariable("Path", "Machine")
            $Py = Find-Python
        }
    }
    if (-not $Py) {
        Fail "Install Python 3.12 (64-bit) from https://www.python.org/downloads/windows/ - tick 'Add python.exe to PATH' - then run this installer again."
    }
}
Write-Host "Using: $($Py -join ' ')"

# ---- 2. Copy Even Reel files -------------------------------------------------
Step "Copying Even Reel to $Dest"
New-Item -ItemType Directory -Force -Path $Dest, (Join-Path $Dest "rife") | Out-Null
$files = @("analyze.py", "engine.py", "Even Reel.py", "abx.py", "Video ABX.py", "requirements.txt")
if ((Resolve-Path $Here).Path -ne (Resolve-Path $Dest).Path) {
    foreach ($f in $files) {
        $src = Join-Path $Here $f
        if (-not (Test-Path -LiteralPath $src)) { Fail "Missing $f next to this installer. Run it from the Even Reel folder." }
        Copy-Item -LiteralPath $src -Destination $Dest -Force
    }
    # Shared Mac/Windows helpers; the engine and Resolve menu scripts import it from $Dest
    $plat = Join-Path $Here "er_platform.py"
    if (Test-Path -LiteralPath $plat) { Copy-Item -LiteralPath $plat -Destination $Dest -Force }
    # Desktop app window (optional files, copied when present)
    foreach ($f in @("even_reel_gui.py", "requirements-gui.txt")) {
        $src = Join-Path $Here $f
        if (Test-Path -LiteralPath $src) { Copy-Item -LiteralPath $src -Destination $Dest -Force }
    }
}

# ---- 3. Python environment ---------------------------------------------------
if (-not (Test-Path -LiteralPath $VenvPy)) {
    Step "Creating the Python environment in $Dest\venv"
    Invoke-Python $Py @("-m", "venv", (Join-Path $Dest "venv"))
}
Step "Installing Python packages (numpy, OpenCV, imageio-ffmpeg with built-in FFmpeg)"
& $VenvPy -m pip install --quiet --upgrade pip
if ($LASTEXITCODE -ne 0) { Fail "pip upgrade failed." }
& $VenvPy -m pip install --quiet -r (Join-Path $Dest "requirements.txt")
if ($LASTEXITCODE -ne 0) { Fail "Installing Python packages failed. Check your internet connection and run again." }

# ---- 4. RIFE (the Windows renderer) ------------------------------------------
$RifeDir = Join-Path $Dest "rife"
$RifeExe = Get-ChildItem -LiteralPath $RifeDir -Recurse -Filter "rife-ncnn-vulkan.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
if (-not $RifeExe) {
    Step "Downloading RIFE (about 430 MB) from github.com/nihui/rife-ncnn-vulkan"
    $zip = Join-Path $RifeDir "rife.zip"
    $curl = Get-Command curl.exe -ErrorAction SilentlyContinue
    if ($curl) {
        & curl.exe -L --fail --progress-bar -o $zip $RifeUrl
        if ($LASTEXITCODE -ne 0) { Fail "RIFE download failed. Check your internet connection and run again." }
    } else {
        Invoke-WebRequest -Uri $RifeUrl -OutFile $zip -UseBasicParsing
    }
    Step "Unpacking RIFE"
    $tar = Get-Command tar.exe -ErrorAction SilentlyContinue
    $ok = $false
    if ($tar) {
        & tar.exe -xf $zip -C $RifeDir
        $ok = ($LASTEXITCODE -eq 0)
    }
    if (-not $ok) { Expand-Archive -LiteralPath $zip -DestinationPath $RifeDir -Force }
    Remove-Item -LiteralPath $zip -Force
    $RifeExe = Get-ChildItem -LiteralPath $RifeDir -Recurse -Filter "rife-ncnn-vulkan.exe" | Select-Object -First 1
    if (-not $RifeExe) { Fail "RIFE unpacked, but rife-ncnn-vulkan.exe was not found under $RifeDir." }
} else {
    Step "RIFE already installed: $($RifeExe.FullName)"
}

# ---- 5. Verify Python packages -----------------------------------------------
Step "Checking Python packages"
& $VenvPy -c "import cv2, numpy, imageio_ffmpeg; print('Python packages OK'); print('FFmpeg: ' + imageio_ffmpeg.get_ffmpeg_exe())"
if ($LASTEXITCODE -ne 0) { Fail "Python packages did not import correctly." }

# ---- 5b. Desktop app window (Even Reel app) ----------------------------------
$Gui = Join-Path $Dest "even_reel_gui.py"
$GuiReq = Join-Path $Dest "requirements-gui.txt"
$AppShortcut = $null
if ((Test-Path -LiteralPath $Gui) -and (Test-Path -LiteralPath $GuiReq)) {
    Step "Installing the Even Reel app window (PySide6)"
    & $VenvPy -m pip install --quiet -r $GuiReq
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Could not install the app window; the Resolve menu scripts still work." -ForegroundColor Yellow
    } else {
        $Pyw = Join-Path $Dest "venv\Scripts\pythonw.exe"
        $shell = New-Object -ComObject WScript.Shell
        $places = @([Environment]::GetFolderPath("Desktop"), (Join-Path $env:APPDATA "Microsoft\Windows\Start Menu\Programs"))
        foreach ($dir in $places) {
            if (-not $dir -or -not (Test-Path -LiteralPath $dir)) { continue }
            $lnk = $shell.CreateShortcut((Join-Path $dir "Even Reel.lnk"))
            $lnk.TargetPath = $Pyw
            $lnk.Arguments = '"' + $Gui + '"'
            $lnk.WorkingDirectory = $Dest
            $lnk.Description = "Even Reel"
            $lnk.Save()
        }
        $AppShortcut = "Even Reel shortcut on your Desktop and Start menu"
    }
}

# ---- 6. DaVinci Resolve menu scripts -----------------------------------------
Step "Adding menu scripts to DaVinci Resolve"
New-Item -ItemType Directory -Force -Path $Scripts | Out-Null
Copy-Item -LiteralPath (Join-Path $Here "Even Reel.py") -Destination (Join-Path $Scripts "Even Reel.py") -Force
Copy-Item -LiteralPath (Join-Path $Here "Video ABX.py") -Destination (Join-Path $Scripts "Video ABX.py") -Force
$old = Join-Path $Scripts "Even Reel 2.py"
if (Test-Path -LiteralPath $old) { Remove-Item -LiteralPath $old -Force }
Write-Host "Installed to: $Scripts"

Write-Host ""
Write-Host "Done!" -ForegroundColor Green
Write-Host "  1. DaVinci Resolve: restart Resolve -> Workspace > Scripts > Utility > Even Reel"
Write-Host "  2. Blind-test 2 clips: Workspace > Scripts > Utility > Video ABX"
if ($AppShortcut) { Write-Host "  3. Standalone app (smoothing + ABX): $AppShortcut" }
Write-Host "  Renderer on Windows: RIFE ($($RifeExe.FullName))"

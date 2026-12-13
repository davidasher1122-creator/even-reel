"""Even Reel - small helpers that hide the differences between macOS, Windows and Linux.

On macOS every helper does exactly what Even Reel always did (osascript banners,
fcntl lock, venv/bin/python, /Library Resolve paths). Windows and Linux get
their own equivalents. Standard library only, so the Resolve menu scripts can
import it too.
"""
import os
import subprocess
import sys
import time

IS_MAC = sys.platform == "darwin"
IS_WIN = os.name == "nt"
EXE = ".exe" if IS_WIN else ""
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if IS_WIN else 0

HOME = os.path.expanduser("~/EvenReel")


def run_kw():
    """Extra kwargs for subprocess.run/Popen so Windows never flashes console windows."""
    return {"creationflags": NO_WINDOW} if IS_WIN else {}


# ---------------------------------------------------------------- paths

def venv_python(home=HOME, windowless=False):
    """The Python inside Even Reel's virtual environment."""
    if IS_WIN:
        exe = "pythonw.exe" if windowless else "python.exe"
        return os.path.join(home, "venv", "Scripts", exe)
    return os.path.join(home, "venv", "bin", "python")


def resolve_script_paths():
    """(RESOLVE_SCRIPT_API folder, fusionscript library) for this OS."""
    if IS_WIN:
        pd = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
        pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
        return (os.path.join(pd, "Blackmagic Design", "DaVinci Resolve", "Support", "Developer", "Scripting"),
                os.path.join(pf, "Blackmagic Design", "DaVinci Resolve", "fusionscript.dll"))
    if IS_MAC:
        return ("/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting",
                "/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fusionscript.so")
    return ("/opt/resolve/Developer/Scripting", "/opt/resolve/libs/Fusion/fusionscript.so")


# ---------------------------------------------------------------- notifications

_WIN_TOAST = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$x = $t.GetElementsByTagName('text')
$x.Item(0).AppendChild($t.CreateTextNode($env:ER_TITLE)) > $null
$x.Item(1).AppendChild($t.CreateTextNode($env:ER_MSG)) > $null
$app = '{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe'
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($app).Show([Windows.UI.Notifications.ToastNotification]::new($t))
"""


def notify(title, message):
    """Show a non-blocking notification banner (best-effort, never raises)."""
    try:
        if IS_MAC:
            esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
            subprocess.run(
                ["osascript", "-e", f'display notification "{esc(message)}" with title "{esc(title)}"'],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
            )
        elif IS_WIN:
            # Text goes in through environment variables, so quotes in clip names can't break the script.
            env = dict(os.environ, ER_TITLE=str(title), ER_MSG=str(message))
            subprocess.Popen(
                ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-WindowStyle", "Hidden", "-Command", _WIN_TOAST],
                env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            subprocess.run(["notify-send", str(title), str(message)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3)
    except Exception:
        pass


# ---------------------------------------------------------------- background launch

def launch_detached(cmd, cwd, stderr_path, stderr_mode="a"):
    """Start cmd so it keeps running after the caller (or Resolve) exits."""
    err = open(stderr_path, stderr_mode)
    kw = dict(stdout=subprocess.DEVNULL, stderr=err, cwd=cwd)
    if not IS_WIN:
        return subprocess.Popen(cmd, start_new_session=True, **kw)
    kw["stdin"] = subprocess.DEVNULL
    flags = (getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
             | getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    breakaway = getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0x01000000)
    try:
        # Break out of Resolve's job object (if any) so closing Resolve doesn't kill the render.
        return subprocess.Popen(cmd, creationflags=flags | breakaway, close_fds=True, **kw)
    except OSError:
        return subprocess.Popen(cmd, creationflags=flags, close_fds=True, **kw)


# ---------------------------------------------------------------- render lock

class FileLock:
    """Exclusive, blocking, cross-process lock on a file (released on exit or crash)."""

    def __init__(self, path):
        self.path = path
        self.f = None

    def __enter__(self):
        if IS_WIN:
            import msvcrt
            self.f = open(self.path, "a+")
            if os.path.getsize(self.path) == 0:
                self.f.write(" ")
                self.f.flush()
            while True:
                try:
                    self.f.seek(0)
                    msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.5)
        else:
            import fcntl
            self.f = open(self.path, "w")
            fcntl.flock(self.f, fcntl.LOCK_EX)
        return self.f

    def __exit__(self, *exc):
        try:
            if IS_WIN:
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        finally:
            self.f.close()
        return False


def utf8_console():
    """On Windows, make print() emit UTF-8 so clip names with accents/emoji can't crash a run."""
    if IS_WIN:
        for s in (sys.stdout, sys.stderr):
            try:
                s.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass

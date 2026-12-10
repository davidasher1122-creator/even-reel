# Even Reel - render cadence-fixed ProRes 422 HQ copies of clips in the background.
# Workspace > Scripts > Utility > Even Reel
#
# Select clips in the Media Pool (or park the playhead over a clip) and run it.
# Each clip is rendered to an "Even Reel" folder next to the original and
# imported into the "Even Reel" bin as soon as it is done. Resolve stays
# usable while it renders; overlapping launches queue cleanly behind each other.
import os
import subprocess
import time

HOME = os.path.expanduser("~/EvenReel")
PY = os.path.join(HOME, "venv", "bin", "python")
ENGINE = os.path.join(HOME, "engine.py")
LOG = os.path.join(HOME, "last_run.txt")
BIN = "Even Reel"


def notify(title, message):
    try:
        esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
        subprocess.run(
            ["osascript", "-e", f'display notification "{esc(message)}" with title "{esc(title)}"'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
        )
    except Exception:
        pass


def get_resolve():
    g = globals()
    if g.get("resolve"):
        return g["resolve"]
    try:
        return app.GetResolve()  # noqa: F821 (provided when run from the Scripts menu)
    except Exception:
        pass
    import DaVinciResolveScript as dvr
    return dvr.scriptapp("Resolve")


def note(msg):
    print("[Even Reel] " + msg)
    with open(LOG, "a") as f:
        f.write(time.strftime("%H:%M:%S ") + msg + "\n")


def chosen_clips(proj):
    paths = []
    mp = proj.GetMediaPool()
    try:
        sel = mp.GetSelectedClips() or []
    except Exception:
        sel = []
    sel = sel.values() if isinstance(sel, dict) else sel
    for c in sel:
        p = c.GetClipProperty("File Path")
        if p and os.path.isfile(p):
            paths.append(p)
    if not paths:
        tl = proj.GetCurrentTimeline()
        it = tl.GetCurrentVideoItem() if tl else None
        if it and it.GetMediaPoolItem():
            p = it.GetMediaPoolItem().GetClipProperty("File Path")
            if p and os.path.isfile(p):
                paths.append(p)
    seen, out = set(), []
    for p in paths:  # no duplicates, and never re-fix our own output
        if p not in seen and not p.endswith(("_ER.mov", "_ER2.mov")):
            seen.add(p)
            out.append(p)
    return out


def main():
    res = get_resolve()
    proj = res.GetProjectManager().GetCurrentProject()
    clips = chosen_clips(proj)
    if not clips:
        note("Select clips in the Media Pool, or park the playhead over a clip, then run Even Reel.")
        notify("Even Reel", "Select a clip in the Media Pool (or park playhead over one) first.")
        return None
    names = ", ".join(os.path.basename(c) for c in clips)
    note("rendering %d clip(s) in the background: %s" % (len(clips), names))
    notify("Even Reel — Started", f"Processing {len(clips)} clip(s) in the background...")
    cmd = [PY, ENGINE] + clips + ["--resolve-bin", BIN, "--project", proj.GetName(), "--log", LOG]
    # detached: keeps running even if this script ends or Resolve is closed;
    # engine.py serializes overlapping launches via a lock file so GPU/Resolve never collide
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=open(os.path.join(HOME, "last_error.txt"), "a"),
                     start_new_session=True, cwd=HOME)
    note("started; finished clips will appear in the '%s' bin. Progress: %s" % (BIN, LOG))
    return {"clips": clips}


summary = main()

# Video ABX - launch a blind A/B & ABX comparison test in your browser.
# Workspace > Scripts > Utility > Video ABX
#
# Select 2 clips in the Media Pool and run it.
# Shortcut: if you select just 1 original clip (or park the playhead over one),
# it automatically pairs it with its matching Even Reel (_ER.mov / _ER2.mov) copy.
import os
import sys

HOME = os.path.expanduser("~/EvenReel")
sys.path.insert(0, HOME)
import er_platform as P  # noqa: E402  (Mac/Windows differences live here)
from er_platform import notify  # noqa: E402

PY = P.venv_python(HOME)
ABX = os.path.join(HOME, "abx.py")


def get_resolve():
    g = globals()
    if g.get("resolve"):
        return g["resolve"]
    try:
        return app.GetResolve()  # noqa: F821
    except Exception:
        pass
    import DaVinciResolveScript as dvr
    return dvr.scriptapp("Resolve")


def find_er_sibling(path):
    """If only one clip is selected, look for its matching Even Reel copy."""
    folder = os.path.dirname(os.path.abspath(path))
    stem = os.path.splitext(os.path.basename(path))[0]
    for sub, suf in (("Even Reel", "_ER.mov"), ("Even Reel 2", "_ER2.mov")):
        cand = os.path.join(folder, sub, stem + suf)
        if os.path.isfile(cand):
            return cand
    return None


def main():
    res = get_resolve()
    proj = res.GetProjectManager().GetCurrentProject()
    mp = proj.GetMediaPool()
    try:
        sel = mp.GetSelectedClips() or []
    except Exception:
        sel = []
    sel = sel.values() if isinstance(sel, dict) else sel
    paths = []
    for c in sel:
        p = c.GetClipProperty("File Path")
        if p and os.path.isfile(p) and p not in paths:
            paths.append(p)

    if not paths:
        tl = proj.GetCurrentTimeline()
        it = tl.GetCurrentVideoItem() if tl else None
        if it and it.GetMediaPoolItem():
            p = it.GetMediaPoolItem().GetClipProperty("File Path")
            if p and os.path.isfile(p):
                paths.append(p)

    if len(paths) == 1:
        sib = find_er_sibling(paths[0])
        if sib:
            paths.append(sib)
        else:
            notify("Video ABX", "Select 2 clips in the Media Pool to compare (no Even Reel copy found for single clip).")
            return None
    elif len(paths) < 2:
        notify("Video ABX", "Select 2 clips in the Media Pool first.")
        return None

    clip_a, clip_b = paths[0], paths[1]
    # Put any Even Reel output in slot B so labels read "Unprocessed" vs "Even Reel"
    if clip_a.endswith(("_ER.mov", "_ER2.mov")) and not clip_b.endswith(("_ER.mov", "_ER2.mov")):
        clip_a, clip_b = clip_b, clip_a

    notify("Video ABX", f"Preparing blind test: {os.path.basename(clip_a)} vs {os.path.basename(clip_b)}")
    cmd = [PY, ABX, clip_a, clip_b, "--trials", "8", "--open"]
    P.launch_detached(cmd, cwd=HOME, stderr_path=os.path.join(HOME, "abx_error.log"), stderr_mode="w")
    return {"clip_a": clip_a, "clip_b": clip_b}


summary = main()

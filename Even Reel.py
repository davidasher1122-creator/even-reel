# Even Reel - evens out the frame cadence of AI video on the clip under the playhead.
# Workspace > Scripts > Even Reel
import json
import os
import subprocess
import time

HOME = os.path.expanduser("~/EvenReel")
PY = os.path.join(HOME, "venv", "bin", "python")
ANALYZER = os.path.join(HOME, "analyze.py")
MODES = [("Auto", "auto"), ("Ripple only", "ripple"), ("Bad frames only (dupes, blends, jumps)", "events"), ("Remove fix", "off")]


def log(msg):
    print("[Even Reel] " + msg)
    try:
        with open(os.path.join(HOME, "last_run.txt"), "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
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


def first_tool(comp, regid):
    for t in comp.GetToolList(False, regid).values():
        return t
    return None


def current_clip(res):
    proj = res.GetProjectManager().GetCurrentProject()
    tl = proj.GetCurrentTimeline()
    it = tl.GetCurrentVideoItem() if tl else None
    if not it or not it.GetMediaPoolItem():
        return None, None
    return it, it.GetMediaPoolItem().GetClipProperty("File Path")


def run_analyzer(path, mode="auto", period=0):
    cache = os.path.join(HOME, "cache")
    os.makedirs(cache, exist_ok=True)
    base = os.path.splitext(os.path.basename(path))[0]
    out = os.path.join(cache, "%s__%s_%d.json" % (base, mode, period))
    if not (os.path.exists(out) and os.path.getmtime(out) > max(os.path.getmtime(path), os.path.getmtime(ANALYZER))):
        log("Analyzing %s (%s) ..." % (os.path.basename(path), mode))
        p = subprocess.run([PY, ANALYZER, path, "--out", out, "--mode", mode, "--period", str(period)],
                           capture_output=True, text=True)
        if p.returncode != 0:
            log("Analyzer failed: " + p.stderr[-600:])
            return None
    return json.load(open(out))


def add_strength_controls(comp, rt):
    """Adds an 'Even Reel' tab to ER_Retime: Strength 0-100% (live) and the
    analyzer's per-frame Fix Time curve."""
    comp.Execute('''
local t = comp:FindTool("ER_Retime")
local uc = t.UserControls or {}
uc.Strength = { LINKS_Name = "Strength", LINKID_DataType = "Number", INPID_InputControl = "SliderControl",
  INP_MinScale = 0, INP_MaxScale = 100, INP_MinAllowed = 0, INP_MaxAllowed = 100, INP_Default = 100,
  ICS_ControlPage = "Even Reel" }
uc.FixTime = { LINKS_Name = "Fix Time (analyzer)", LINKID_DataType = "Number", INPID_InputControl = "SliderControl",
  INP_MinScale = 0, INP_MaxScale = 1000, INP_Default = 0, ICS_ControlPage = "Even Reel" }
uc.MotionBlur = { LINKS_Name = "Motion Blur (shutter angle)", LINKID_DataType = "Number", INPID_InputControl = "SliderControl",
  INP_MinScale = 0, INP_MaxScale = 360, INP_MinAllowed = 0, INP_MaxAllowed = 360, INP_Default = 0,
  ICS_ControlPage = "Even Reel" }
uc.BaseTime = { LINKS_Name = "Base Time (bad frames replaced only)", LINKID_DataType = "Number", INPID_InputControl = "SliderControl",
  INP_MinScale = 0, INP_MaxScale = 1000, INP_Default = 0, ICS_ControlPage = "Even Reel" }
t.UserControls = uc
t:Refresh()
''')
    for _ in range(50):  # Execute runs asynchronously
        t = comp.FindTool("ER_Retime")
        if t and t.GetInput("Strength") is not None:
            return t
        time.sleep(0.1)
    raise RuntimeError("Could not add Strength control")


def clear_fix(comp):
    for t in list(comp.GetToolList().values()):
        if t.GetAttrs()["TOOLS_Name"].startswith(("HappyWanFix", "HW_", "ER_")):
            t.Delete()
    for name in ("ER_Pick", "ER_Flow", "ER_Retime", "ER_BlurFlow", "ER_Blur"):
        t = comp.FindTool(name)
        if t:
            t.Delete()


def apply_to_item(it, data, mode, strength=100, blur=0):
    left = int(it.GetLeftOffset())
    dur = int(it.GetDuration())
    if it.GetFusionCompCount() == 0:
        if mode == "off":
            return "No fix on this clip."
        it.AddFusionComp()
    comp = it.GetFusionCompByIndex(1)
    # no comp.Lock(): Resolve's renderer ignores connections made while a comp is locked
    comp.StartUndo("Even Reel")
    try:
        clear_fix(comp)
        mi = first_tool(comp, "MediaIn")
        mo = first_tool(comp, "MediaOut")
        nothing = data.get("detected_issue") == "clean" and data.get("replaced_frames", 0) == 0
        if mode == "off" or nothing:
            mo.Input = mi.Output
            return "Fix removed." if mode == "off" else "Nothing to fix: " + data["summary"]
        keep = data["keep"]
        fix, base = data["packed_fix"], data["packed_base"]
        n = len(fix)
        # stage 1: clean frames only, packed back to back (no interpolation)
        pick = comp.AddTool("TimeStretcher", -32768, -32768)
        pick.SetAttrs({"TOOLS_Name": "ER_Pick"})
        pick.SetInput("InterpolateBetweenFrames", 0)
        pick.Input = mi.Output
        pick.SourceTime = comp.BezierSpline()
        for q, k in enumerate(keep):
            pick.SourceTime[q] = float(k - left)
        # stage 2: optical flow between clean frames, retimed to even motion
        flow = comp.AddTool("Dimension.OpticalFlow", -32768, -32768)
        flow.SetAttrs({"TOOLS_Name": "ER_Flow"})
        flow.SetInput("Method", "Method2")  # slower, but far less edge warping than "Advanced"
        rt = comp.AddTool("Dimension.FlowStretcher", -32768, -32768)
        rt.SetAttrs({"TOOLS_Name": "ER_Retime"})
        flow.Input = pick.Output
        rt.Input = flow.Output
        rt = add_strength_controls(comp, rt)
        rt.FixTime = comp.BezierSpline()
        rt.BaseTime = comp.BezierSpline()
        for t in range(dur):
            f = min(max(left + t, 0), n - 1)
            rt.FixTime[t] = max(0.0, fix[f])
            rt.BaseTime[t] = max(0.0, base[f])
        rt.Strength = strength
        rt.MotionBlur = blur
        rt.SourceTime.SetExpression("self.BaseTime + (self.FixTime - self.BaseTime) * self.Strength / 100")
        if blur > 0:
            # blur follows the motion of the FIXED frames (re-measured), so it stays even
            bflow = comp.AddTool("Dimension.OpticalFlow", -32768, -32768)
            bflow.SetAttrs({"TOOLS_Name": "ER_BlurFlow"})
            bflow.SetInput("Method", "Advanced")
            bflow.Input = rt.Output
            vb = comp.AddTool("VectorMotionBlur", -32768, -32768)
            vb.SetAttrs({"TOOLS_Name": "ER_Blur"})
            vb.Input = rt.Output
            vb.Vectors = bflow.Output
            vb.XScale.SetExpression("ER_Retime.MotionBlur / 360")
    finally:
        comp.EndUndo(True)
        # (re)wire the output last so the edit page and renderer pick it up
        mi = first_tool(comp, "MediaIn")
        mo = first_tool(comp, "MediaOut")
        rt = comp.FindTool("ER_Retime")
        last = comp.FindTool("ER_Blur") or rt
        if mo and mi:
            mo.Input = mi.Output
            if last:
                mo.Input = last.Output
    return "Applied: %s. %d frames rebuilt from clean neighbours." % (data["summary"], data.get("replaced_frames", 0))


def ask_settings(detected):
    """Small settings window. Returns (mode, period) or None if cancelled.
    Falls back to Auto when the UI toolkit isn't available."""
    try:
        fu_ = globals().get("fu") or globals().get("fusion") or get_resolve().Fusion()
        ui = fu_.UIManager
        disp = bmd.UIDispatcher(ui)  # noqa: F821
    except Exception:
        return ("auto", 0, 100, 0)
    win = disp.AddWindow(
        {"ID": "HWFix", "WindowTitle": "Even Reel", "Geometry": [300, 300, 460, 270]},
        ui.VGroup([
            ui.Label({"Text": "Detected: " + detected, "WordWrap": True}),
            ui.HGroup([ui.Label({"Text": "Fix", "Weight": 0.3}), ui.ComboBox({"ID": "Mode"})]),
            ui.HGroup([ui.Label({"Text": "Cycle length (0 = auto)", "Weight": 0.6}),
                       ui.SpinBox({"ID": "Period", "Minimum": 0, "Maximum": 60, "Value": 0})]),
            ui.HGroup([ui.Label({"Text": "Strength % (lower = fewer rebuilt frames)", "Weight": 0.6}),
                       ui.SpinBox({"ID": "Strength", "Minimum": 0, "Maximum": 100, "Value": 100})]),
            ui.HGroup([ui.Label({"Text": "Motion blur, shutter angle (0 = off, 180 = film)", "Weight": 0.6}),
                       ui.SpinBox({"ID": "Blur", "Minimum": 0, "Maximum": 360, "Value": 0})]),
            ui.HGroup([ui.Button({"ID": "Cancel", "Text": "Cancel"}),
                       ui.Button({"ID": "Apply", "Text": "Apply", "Default": True})]),
        ]))
    items = win.GetItems()
    for label, _ in MODES:
        items["Mode"].AddItem(label)
    choice = {}

    def on_apply(ev):
        choice["mode"] = MODES[items["Mode"].CurrentIndex][1]
        choice["period"] = int(items["Period"].Value)
        choice["strength"] = int(items["Strength"].Value)
        choice["blur"] = int(items["Blur"].Value)
        disp.ExitLoop()

    def on_close(ev):
        disp.ExitLoop()

    win.On.Apply.Clicked = on_apply
    win.On.Cancel.Clicked = on_close
    win.On.HWFix.Close = on_close
    win.Show()
    disp.RunLoop()
    win.Hide()
    return (choice["mode"], choice["period"], choice["strength"], choice["blur"]) if choice else None


def main():
    res = get_resolve()
    it, path = current_clip(res)
    if not it:
        log("Put the playhead over a video clip first.")
        return None
    first = run_analyzer(path, "auto", 0)
    if not first:
        return None
    choice = ask_settings(first["summary"])
    if choice is None:
        log("Cancelled.")
        return None
    mode, period, strength, blur = choice
    data = first if (mode, period) == ("auto", 0) else run_analyzer(path, mode if mode != "off" else "auto", period)
    if not data:
        return None
    msg = apply_to_item(it, data, mode, strength, blur)
    log("%s - detected %s. %s" % (os.path.basename(path), first["summary"], msg))
    return {"clip": os.path.basename(path), "detected": first["summary"], "result": msg}


summary = main()

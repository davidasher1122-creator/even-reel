#!/usr/bin/env python3
"""Even Reel - renders cadence-fixed ProRes 422 HQ copies of AI video clips.

Uses the Even Reel analyzer to work out where every output frame should sit
in time, keeps original frames wherever a frame lands on one, unwraps clean
25->24 fps pulldown losslessly (0 interpolation), and builds in-between frames
with RIFE (neural frame interpolation on the GPU).

Output: <clip>_ER.mov (ProRes 422 HQ) in an "Even Reel" folder next to the
clip (or --out). With --resolve-bin, each finished file is imported into that
bin of the running Resolve project.

  engine.py CLIP [CLIP ...] [--out DIR] [--strength 100] [--model rife-v4.6]
"""
import argparse
import concurrent.futures as cf
import fcntl
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import analyze as A  # noqa: E402

RIFE_DIR = os.path.join(HERE, "rife")

NTSC_RATES = {
    "23.98": "24000/1001",
    "29.97": "30000/1001",
    "59.94": "60000/1001",
    "119.88": "120000/1001",
}

RESOLVE_API = "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting"
RESOLVE_LIB = "/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fusionscript.so"


def notify(title, message):
    """Show a non-blocking macOS notification banner (best-effort)."""
    try:
        esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
        subprocess.run(
            ["osascript", "-e", f'display notification "{esc(message)}" with title "{esc(title)}"'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3,
        )
    except Exception:
        pass


def ffmpeg_exe():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def rife_exe():
    for root, _, files in os.walk(RIFE_DIR):
        if "rife-ncnn-vulkan" in files:
            return os.path.join(root, "rife-ncnn-vulkan")
    sys.exit("RIFE binary not found under " + RIFE_DIR)


def model_dir(name):
    exe = rife_exe()
    d = os.path.join(os.path.dirname(exe), name)
    if not os.path.isdir(d):
        sys.exit(f"RIFE model '{name}' not found next to {exe}")
    return d


def resolve_import(path, bin_name, project_name, logf=None):
    """Import a finished render into a bin of the open Resolve project."""
    try:
        os.environ.setdefault("RESOLVE_SCRIPT_API", RESOLVE_API)
        os.environ.setdefault("RESOLVE_SCRIPT_LIB", RESOLVE_LIB)
        sys.path.append(os.path.join(RESOLVE_API, "Modules"))
        import DaVinciResolveScript as dvr
        res = dvr.scriptapp("Resolve")
        proj = res.GetProjectManager().GetCurrentProject() if res else None
        if not proj:
            raise RuntimeError("Resolve is not open")
        if project_name and proj.GetName() != project_name:
            raise RuntimeError("project changed to '%s'" % proj.GetName())
        mp = proj.GetMediaPool()
        root = mp.GetRootFolder()
        target = next((f for f in root.GetSubFolderList() if f.GetName() == bin_name), None)
        if target is None:
            target = mp.AddSubFolder(root, bin_name)
        cur = mp.GetCurrentFolder()
        mp.SetCurrentFolder(target)
        items = mp.ImportMedia([path])
        if cur:
            mp.SetCurrentFolder(cur)
        if not items:
            raise RuntimeError("import returned nothing")
        log("imported into bin '%s'" % bin_name, logf)
        return True
    except Exception as e:
        log("could not import into Resolve (%s); the file is on disk" % e, logf)
        return False


def log(msg, logf=None):
    line = time.strftime("%H:%M:%S ") + msg
    print(line, flush=True)
    if logf:
        with open(logf, "a") as f:
            f.write(line + "\n")


def probe(path):
    """fps, frame count, size and whether there is audio, via ffmpeg's banner."""
    import cv2
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS)
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    w, h = int(cap.get(3)), int(cap.get(4))
    cap.release()
    r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True, text=True)
    has_audio = "Audio:" in r.stderr
    deep = any(k in r.stderr for k in ("p10", "p12", "p16", "rgb48", "422p10", "444p10"))
    rate = None
    for tok in r.stderr.split(","):
        tok = tok.strip()
        if tok.endswith(" fps"):
            rate = tok[:-4].strip()
            break
    if rate in NTSC_RATES:
        rate = NTSC_RATES[rate]
    elif not rate:
        rate = "24000/1001" if abs(fps - 23.976) < 0.01 else ("30000/1001" if abs(fps - 29.97) < 0.01 else str(fps))
    color_trc = "iec61966-2-1" if "iec61966-2-1" in r.stderr else "bt709"
    return {"fps": fps, "rate": rate, "frames": n, "w": w, "h": h, "audio": has_audio, "deep": deep, "color_trc": color_trc}


def plan(path, strength):
    d, cs, n, fps, bl = A.read_motion(path)
    cuts = A.find_cuts(d, cs)
    info = A.detect(d, bl, cuts=cuts)
    keep, fix, base, cuts = A.build(d, cs, n, info, "auto", 0, cuts=cuts)
    p = np.asarray(base) + (np.asarray(fix) - np.asarray(base)) * (strength / 100.0)
    return {"summary": A.describe(info), "issue": A.issue_code(info),
            "can_unwrap_24fps": A.can_unwrap_24fps(info, n, fps),
            "keep": keep, "packed": p.tolist(), "frames": n,
            "replaced": n - len(keep), "cuts": cuts, "jitter_before": A.jitter(d)}


def render_clip(path, out_dir, strength, model, workers, logf, resolve_bin=None, project=None, keep_fps=False):
    t0 = time.time()
    name = os.path.splitext(os.path.basename(path))[0]
    out_dir = out_dir or os.path.join(os.path.dirname(os.path.abspath(path)), "Even Reel")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, name + "_ER.mov")
    meta = probe(path)
    log(f"{name}: {meta['w']}x{meta['h']} {meta['rate']} fps, {meta['frames']} frames", logf)

    pl = plan(path, strength)
    log(f"{name}: detected {pl['summary']}", logf)
    if pl["issue"] == "clean" and pl["replaced"] == 0:
        log(f"{name}: nothing to fix, no file written", logf)
        return {"clip": path, "result": "clean", "summary": pl["summary"]}

    tmp = tempfile.mkdtemp(prefix="er_" + name[:20] + "_")
    src_dir, out_frames = os.path.join(tmp, "src"), os.path.join(tmp, "out")
    os.makedirs(src_dir)
    os.makedirs(out_frames)
    ff = ffmpeg_exe()
    pix = "rgb48be" if meta["deep"] else "rgb24"
    subprocess.run([ff, "-v", "error", "-i", path, "-vsync", "0", "-pix_fmt", pix,
                    os.path.join(src_dir, "%06d.png")], check=True)
    srcs = sorted(os.listdir(src_dir))
    if len(srcs) != pl["frames"]:
        log(f"{name}: note - decoder frame count differed (cv2={pl['frames']}, ffmpeg={len(srcs)})", logf)
    keep = pl["keep"]

    out_rate = meta["rate"]
    if pl["can_unwrap_24fps"] and not keep_fps:
        # Lossless 25->24 fps pulldown unwrap: keep 100% original non-duplicate frames, 0 RIFE
        jobs, copies = [], 0
        for idx_out, src_idx in enumerate(keep):
            fa = os.path.join(src_dir, srcs[min(src_idx, len(srcs) - 1)])
            dst = os.path.join(out_frames, "%06d.png" % (idx_out + 1))
            shutil.copyfile(fa, dst)
            copies += 1
        out_rate = "24"
        log(f"{name}: lossless 25->24 fps unwrap ({copies} original frames kept, {pl['replaced']} dupes dropped, 0 RIFE)", logf)
    else:
        jobs, copies = [], 0
        for f, p in enumerate(pl["packed"]):
            a = int(np.floor(p))
            a = min(max(a, 0), len(keep) - 1)
            b = min(a + 1, len(keep) - 1)
            t = float(p - a)
            dst = os.path.join(out_frames, "%06d.png" % (f + 1))
            fa = os.path.join(src_dir, srcs[min(keep[a], len(srcs) - 1)])
            fb = os.path.join(src_dir, srcs[min(keep[b], len(srcs) - 1)])
            if t < 0.02 or a == b:
                shutil.copyfile(fa, dst); copies += 1
            elif t > 0.98:
                shutil.copyfile(fb, dst); copies += 1
            else:
                jobs.append((fa, fb, t, dst))
        log(f"{name}: {copies} original frames kept, {len(jobs)} frames to build with RIFE", logf)

    if jobs:
        exe, mdir = rife_exe(), model_dir(model)
        import cv2

        # RIFE v4.6 does not move linearly with its time step (asked for 0.25 it lands
        # near 0.15), so every built frame is measured and, if needed, rebuilt once at
        # a corrected time step so it sits where the analyzer wants it.
        GEN_T = [0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0]       # requested
        GEN_X = [0.0, 0.055, 0.15, 0.44, 0.75, 0.90, 1.0]   # typical actual position
        small_cache, pair_cache = {}, {}
        cache_lock = threading.Lock()

        def small(p_, use_cache=True):
            if use_cache:
                with cache_lock:
                    hit = small_cache.get(p_)
                if hit is not None:
                    return hit
            # Decode as BGR first (matching analyze.py) so libpng gAMA/sRGB chunks on
            # ffmpeg source PNGs vs untagged RIFE PNGs never shift luminance in dark scenes.
            im = cv2.imread(p_, cv2.IMREAD_COLOR)
            h, w = im.shape[:2]
            g = cv2.resize(im, (480, int(round(h * 480 / w))), interpolation=cv2.INTER_AREA)
            g = cv2.cvtColor(g, cv2.COLOR_BGR2GRAY)
            if use_cache:
                with cache_lock:
                    small_cache[p_] = g
            return g

        def motion(a, b):
            f = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM).calc(a, b, None)
            return float(np.sqrt(f[..., 0] ** 2 + f[..., 1] ** 2).mean())

        def pair_motion(fa, fb, A_, B_):
            key = (fa, fb)
            with cache_lock:
                hit = pair_cache.get(key)
            if hit is not None:
                return hit
            val = motion(A_, B_)
            with cache_lock:
                pair_cache[key] = val
            return val

        uhd = meta["w"] >= 2560 or meta["h"] >= 1440

        def run_rife(fa, fb, t, dst):
            cmd_r = [exe, "-0", fa, "-1", fb, "-o", dst, "-s", "%.4f" % t, "-m", mdir]
            if uhd:
                cmd_r.append("-u")
            r = subprocess.run(cmd_r, capture_output=True, text=True)
            if r.returncode != 0 or not os.path.exists(dst):
                raise RuntimeError(r.stderr[-400:])

        def interp(job):
            fa, fb, t, dst = job
            ts = float(np.interp(t, GEN_X, GEN_T))
            run_rife(fa, fb, ts, dst)
            A_, B_ = small(fa), small(fb)
            full = pair_motion(fa, fb, A_, B_)
            if full < 0.3:          # nearly static: timing can't be measured, keep it
                return
            D_ = small(dst, use_cache=False)
            da, db = motion(A_, D_), motion(D_, B_)
            got = da / (da + db) if (da + db) > 1e-6 else t
            if abs(got - t) <= 0.03:
                return
            # one correction step using the local slope of the typical curve
            slope = np.interp(ts + 0.01, GEN_T, GEN_X) - np.interp(ts - 0.01, GEN_T, GEN_X)
            slope = max(slope / 0.02, 0.3)
            ts2 = float(np.clip(ts + (t - got) / slope, 0.01, 0.99))
            tmp2 = dst + ".2.png"
            run_rife(fa, fb, ts2, tmp2)
            D2_ = small(tmp2, use_cache=False)
            da2, db2 = motion(A_, D2_), motion(D2_, B_)
            got2 = da2 / (da2 + db2) if (da2 + db2) > 1e-6 else t
            if abs(got2 - t) < abs(got - t):
                os.replace(tmp2, dst)
            else:
                os.remove(tmp2)

        done = 0
        with cf.ThreadPoolExecutor(max_workers=workers) as ex:
            for _ in ex.map(interp, jobs):
                done += 1
                if done % 25 == 0 or done == len(jobs):
                    log(f"{name}: built {done}/{len(jobs)}", logf)

    cmd = [ff, "-v", "error", "-y", "-framerate", out_rate, "-i", os.path.join(out_frames, "%06d.png")]
    if meta["audio"]:
        cmd += ["-i", path, "-map", "0:v", "-map", "1:a", "-c:a", "copy"]
    cmd += ["-vf", "zscale=matrix=709:range=limited,format=yuv422p10le",
            "-c:v", "prores_ks", "-profile:v", "3", "-vendor", "apl0",
            "-color_range", "tv", "-color_primaries", "bt709", "-color_trc", meta["color_trc"], "-colorspace", "bt709",
            out_path]
    subprocess.run(cmd, check=True)
    shutil.rmtree(tmp, ignore_errors=True)
    secs = round(time.time() - t0)
    log(f"{name}: wrote {out_path} in {secs}s", logf)
    if resolve_bin:
        resolve_import(out_path, resolve_bin, project, logf)
    return {"clip": path, "result": "fixed", "output": out_path, "summary": pl["summary"],
            "unwrapped_24fps": bool(pl["can_unwrap_24fps"] and not keep_fps),
            "kept_frames": copies, "rife_frames": len(jobs), "seconds": secs}


def main():
    ap = argparse.ArgumentParser(description="Even Reel: render cadence-fixed copies of clips")
    ap.add_argument("clips", nargs="+")
    ap.add_argument("--out", help="output folder (default: next to each clip)")
    ap.add_argument("--strength", type=float, default=100)
    ap.add_argument("--model", default="rife-v4.6")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--keep-fps", action="store_true", help="keep 25fps via RIFE instead of lossless 24fps pulldown unwrap")
    ap.add_argument("--log", default=os.path.join(HERE, "last_run.txt"))
    ap.add_argument("--json", help="write a JSON summary here")
    ap.add_argument("--resolve-bin", help="import finished files into this bin of the open Resolve project")
    ap.add_argument("--project", help="only import while this Resolve project is open")
    ap.add_argument("--no-notify", action="store_true", help="suppress macOS notification banners")
    a = ap.parse_args()
    if a.out:
        os.makedirs(a.out, exist_ok=True)
    # Serialize overlapping background launches so Vulkan GPU & Resolve bin imports never collide
    lock_path = os.path.join(HERE, ".render.lock")
    with open(lock_path, "w") as lf:
        fcntl.flock(lf, fcntl.LOCK_EX)
        results = []
        for c in a.clips:
            try:
                results.append(render_clip(c, a.out, a.strength, a.model, a.workers, a.log,
                                           a.resolve_bin, a.project, keep_fps=a.keep_fps))
            except Exception as e:  # keep going with the other clips
                log(f"{os.path.basename(c)}: FAILED {e}", a.log)
                results.append({"clip": c, "result": "failed", "error": str(e)})
        if a.json:
            json.dump(results, open(a.json, "w"), indent=1)
        fixed = sum(r.get("result") == "fixed" for r in results)
        clean = sum(r.get("result") == "clean" for r in results)
        failed = sum(r.get("result") == "failed" for r in results)
        summary = f"{fixed} fixed, {clean} already clean" + (f", {failed} failed" if failed else "")
        log(f"all done: {summary}", a.log)
        if not a.no_notify:
            if fixed and a.resolve_bin:
                notify("Even Reel — Done", f"{summary} (imported to '{a.resolve_bin}' bin)")
            else:
                notify("Even Reel — Done", summary)


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Even Reel - renders cadence-fixed ProRes 422 HQ copies of AI video clips.

Uses the Even Reel analyzer to work out where every output frame should sit
in time, keeps original frames wherever a frame lands on one, unwraps clean
25->24 fps pulldown losslessly (0 interpolation), and synthesizes fractional
frames using Apple's native VideoToolbox VTFrameProcessor (macOS 15.4+ Apple
Silicon, ~10x faster, native YUV/color/HDR/rotation preservation) with
automatic fallback to RIFE neural frame interpolation on the GPU.

Output: <clip>_ER.mov (ProRes 422 HQ) in an "Even Reel" folder next to the
clip (or --out). With --resolve-bin, each finished file is imported into that
bin of the running Resolve project.

  engine.py CLIP [CLIP ...] [--out DIR] [--strength 100] [--engine auto|vt|rife]
"""
import argparse
import concurrent.futures as cf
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
import er_platform as P  # noqa: E402
from er_platform import notify  # noqa: E402  (macOS banner / Windows toast)

RIFE_DIR = os.path.join(HERE, "rife")
VT_BIN = os.path.join(HERE, "vt", "evenreel-vt")

NTSC_RATES = {
    "23.98": "24000/1001",
    "29.97": "30000/1001",
    "59.94": "60000/1001",
    "119.88": "120000/1001",
}

RESOLVE_API, RESOLVE_LIB = P.resolve_script_paths()

_vt_supported_cache = None


def ffmpeg_exe():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


_passthrough_cache = {}


def passthrough_flag(ff):
    """'-fps_mode passthrough' on FFmpeg 5.1+ (FFmpeg 8+ dropped '-vsync'), '-vsync 0' on older builds."""
    if ff not in _passthrough_cache:
        try:
            r = subprocess.run([ff, "-hide_banner", "-h", "long"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=10, **P.run_kw())
            new = "-fps_mode" in (r.stdout + r.stderr)
        except Exception:
            new = True
        _passthrough_cache[ff] = ["-fps_mode", "passthrough"] if new else ["-vsync", "0"]
    return _passthrough_cache[ff]


def vt_exe():
    if not P.IS_MAC:  # VideoToolbox is Apple-only
        return None
    return VT_BIN if os.path.isfile(VT_BIN) and os.access(VT_BIN, os.X_OK) else None


def vt_supported():
    global _vt_supported_cache
    if _vt_supported_cache is not None:
        return _vt_supported_cache
    exe = vt_exe()
    if not exe:
        _vt_supported_cache = False
        return False
    try:
        r = subprocess.run([exe, "--check"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
        data = json.loads(r.stdout.strip()) if r.returncode == 0 else {}
        _vt_supported_cache = bool(data.get("supported"))
    except Exception:
        _vt_supported_cache = False
    return _vt_supported_cache


def rife_exe():
    for root, _, files in os.walk(RIFE_DIR):
        if "rife-ncnn-vulkan" + P.EXE in files:
            return os.path.join(root, "rife-ncnn-vulkan" + P.EXE)
    return None


def model_dir(name):
    exe = rife_exe()
    if not exe:
        sys.exit("RIFE binary not found under " + RIFE_DIR)
    d = os.path.join(os.path.dirname(exe), name)
    if not os.path.isdir(d):
        sys.exit(f"RIFE model '{name}' not found next to {exe}")
    return d


def parse_rate_fraction(rate_str):
    """Convert a rate string like '24', '24000/1001', '29.97' into (num, den)."""
    s = str(rate_str).strip()
    if s in NTSC_RATES:
        s = NTSC_RATES[s]
    if "/" in s:
        a, b = s.split("/", 1)
        return max(1, int(round(float(a)))), max(1, int(round(float(b))))
    v = float(s)
    if abs(v - 23.976) < 0.01:
        return 24000, 1001
    if abs(v - 29.97) < 0.01:
        return 30000, 1001
    if abs(v - 59.94) < 0.01:
        return 60000, 1001
    if abs(v - round(v)) < 1e-3:
        return max(1, int(round(v))), 1
    return max(1, int(round(v * 1000))), 1000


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
        with open(logf, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def probe(path):
    """fps, frame count, size, color metadata, and whether there is audio."""
    import cv2
    cap = cv2.VideoCapture(path)
    fps = cap.get(cv2.CAP_PROP_FPS)
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    w, h = int(cap.get(3)), int(cap.get(4))
    cap.release()
    r = subprocess.run([ffmpeg_exe(), "-hide_banner", "-i", path], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", **P.run_kw())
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
    color_trc = "iec61966-2-1" if "iec61966-2-1" in r.stderr else (
        "smpte2084" if "smpte2084" in r.stderr else (
            "arib-std-b67" if "arib-std-b67" in r.stderr else "bt709"
        )
    )
    color_primaries = "bt2020" if "bt2020" in r.stderr else "bt709"
    colorspace = "bt2020nc" if "bt2020nc" in r.stderr else "bt709"
    return {
        "fps": fps, "rate": rate, "frames": n, "w": w, "h": h,
        "audio": has_audio, "deep": deep,
        "color_trc": color_trc, "color_primaries": color_primaries, "colorspace": colorspace,
    }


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


def build_frame_plan(pl, keep_fps):
    """Build explicit per-output-frame copy/mix schedule from analyzer output."""
    keep = pl["keep"]
    items = []
    copies, mixes = 0, 0
    if pl["can_unwrap_24fps"] and not keep_fps:
        for out_idx, src_idx in enumerate(keep):
            items.append({"outIndex": out_idx, "kind": "copy", "srcIndex": int(src_idx)})
            copies += 1
        return items, copies, mixes, True

    for f, p in enumerate(pl["packed"]):
        a = min(max(int(np.floor(p)), 0), len(keep) - 1)
        b = min(a + 1, len(keep) - 1)
        t = float(p - a)
        if t < 0.02 or a == b:
            items.append({"outIndex": f, "kind": "copy", "srcIndex": int(keep[a])})
            copies += 1
        elif t > 0.98:
            items.append({"outIndex": f, "kind": "copy", "srcIndex": int(keep[b])})
            copies += 1
        else:
            items.append({"outIndex": f, "kind": "mix", "a": int(keep[a]), "b": int(keep[b]), "phase": round(t, 4)})
            mixes += 1
    return items, copies, mixes, False


def emit_event(enabled, payload):
    if enabled:
        print("EVENREEL_EVENT:" + json.dumps(payload), flush=True)


def render_with_vt(path, out_path, plan_items, out_rate, meta, name, logf, codec="prores", events=False):
    """Render ProRes 422 HQ (.mov) or HEVC (.mp4) via Apple VideoToolbox + bit-exact FFmpeg audio mux."""
    exe = vt_exe()
    if not exe:
        raise RuntimeError("evenreel-vt binary not found")
    fps_num, fps_den = parse_rate_fraction(out_rate)
    tmp_dir = tempfile.mkdtemp(prefix="er_vt_" + name[:20] + "_")
    is_mp4 = (codec == "mp4")
    try:
        ext = ".mp4" if is_mp4 else ".mov"
        vt_out = os.path.join(tmp_dir, "video" + ext) if meta["audio"] else out_path
        job_path = os.path.join(tmp_dir, "job.json")
        job = {
            "inputPath": os.path.abspath(path),
            "outputPath": os.path.abspath(vt_out),
            "fpsNum": fps_num,
            "fpsDen": fps_den,
            "codec": "mp4" if is_mp4 else "prores",
            "prefer10Bit": bool(meta["deep"]),
            "plan": plan_items,
        }
        with open(job_path, "w") as jf:
            json.dump(job, jf)

        proc = subprocess.Popen(
            [exe, "--job", job_path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
        )
        done_msg = None
        last_err = None
        for raw_line in proc.stdout:
            line = raw_line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                continue
            mtype = msg.get("type")
            if mtype == "progress":
                done, total = msg.get("done", 0), msg.get("total", 0)
                emit_event(events, {"event": "progress", "clip": path, "done": done, "total": total, "stage": "vt"})
                if total > 0 and (done == total or done % 60 < 5):
                    log(f"{name}: VT {done}/{total}", logf)
            elif mtype == "done":
                done_msg = msg
            elif mtype == "error":
                last_err = msg.get("message")
        stderr_out = proc.stderr.read() if proc.stderr else ""
        rc = proc.wait()
        if rc != 0 or not done_msg or not os.path.isfile(vt_out):
            raise RuntimeError(last_err or stderr_out.strip() or f"evenreel-vt exited with code {rc}")

        if meta["audio"]:
            emit_event(events, {"event": "progress", "clip": path, "done": len(plan_items), "total": len(plan_items), "stage": "mux"})
            ff = ffmpeg_exe()
            movflags = "+faststart+write_colr" if is_mp4 else "+write_colr"
            mux_cmd = [
                ff, "-v", "error", "-y",
                "-i", vt_out, "-i", path,
                "-map", "0:v:0", "-map", "1:a",
                "-c:v", "copy", "-c:a", "copy",
                "-movflags", movflags,
                out_path,
            ]
            r = subprocess.run(mux_cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
            if r.returncode != 0 and is_mp4:
                # Fallback to AAC if source audio codec (e.g. PCM in MOV) isn't MP4-compatible
                mux_cmd = [
                    ff, "-v", "error", "-y",
                    "-i", vt_out, "-i", path,
                    "-map", "0:v:0", "-map", "1:a",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", "256k",
                    "-movflags", movflags,
                    out_path,
                ]
                subprocess.run(mux_cmd, check=True)
            elif r.returncode != 0:
                raise RuntimeError(r.stderr[-400:] or f"FFmpeg audio mux failed ({r.returncode})")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def render_with_rife(path, out_path, plan_items, out_rate, meta, model, workers, name, logf, codec="prores", events=False):
    """Fallback GPU renderer via rife-ncnn-vulkan + exact BT.709 color-matched ProRes 422 HQ or MP4."""
    tmp = tempfile.mkdtemp(prefix="er_" + name[:20] + "_")
    try:
        src_dir, out_frames = os.path.join(tmp, "src"), os.path.join(tmp, "out")
        os.makedirs(src_dir)
        os.makedirs(out_frames)
        ff = ffmpeg_exe()
        pix = "rgb48be" if meta["deep"] else "rgb24"
        in_matrix = "bt2020" if meta["colorspace"] == "bt2020nc" else "bt709"
        # Explicit BT.709 limited->full RGB conversion prevents FFmpeg's default BT.601 luma shift
        subprocess.run([
            ff, "-v", "error", "-i", path, *passthrough_flag(ff),
            "-vf", f"scale=in_color_matrix={in_matrix}:in_range=limited:out_range=full:flags=accurate_rnd+full_chroma_int,format={pix}",
            os.path.join(src_dir, "%06d.png"),
        ], check=True, **P.run_kw())
        srcs = sorted(os.listdir(src_dir))

        jobs = []
        for item in plan_items:
            dst = os.path.join(out_frames, "%06d.png" % (item["outIndex"] + 1))
            if item["kind"] == "copy":
                fa = os.path.join(src_dir, srcs[min(item["srcIndex"], len(srcs) - 1)])
                shutil.copyfile(fa, dst)
            else:
                fa = os.path.join(src_dir, srcs[min(item["a"], len(srcs) - 1)])
                fb = os.path.join(src_dir, srcs[min(item["b"], len(srcs) - 1)])
                jobs.append((fa, fb, float(item["phase"]), dst))

        if jobs:
            exe = rife_exe()
            if not exe:
                raise RuntimeError("RIFE binary not found under " + RIFE_DIR)
            mdir = model_dir(model)
            import cv2

            # RIFE v4.6 does not move linearly with its time step (asked for 0.25 it lands
            # near 0.15), so every built frame is measured and, if needed, rebuilt once at
            # a corrected time step so it sits where the analyzer wants it.
            GEN_T = [0.0, 0.1, 0.25, 0.5, 0.75, 0.9, 1.0]
            GEN_X = [0.0, 0.055, 0.15, 0.44, 0.75, 0.90, 1.0]
            small_cache, pair_cache = {}, {}
            cache_lock = threading.Lock()

            def small(p_, use_cache=True):
                if use_cache:
                    with cache_lock:
                        hit = small_cache.get(p_)
                    if hit is not None:
                        return hit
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
                r = subprocess.run(cmd_r, capture_output=True, text=True,
                                   encoding="utf-8", errors="replace", **P.run_kw())
                if r.returncode != 0 or not os.path.exists(dst):
                    raise RuntimeError(r.stderr[-400:])

            def interp(job):
                fa, fb, t, dst = job
                ts = float(np.interp(t, GEN_X, GEN_T))
                run_rife(fa, fb, ts, dst)
                A_, B_ = small(fa), small(fb)
                full = pair_motion(fa, fb, A_, B_)
                if full < 0.3:
                    return
                D_ = small(dst, use_cache=False)
                da, db = motion(A_, D_), motion(D_, B_)
                got = da / (da + db) if (da + db) > 1e-6 else t
                if abs(got - t) <= 0.03:
                    return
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
                    if done % 5 == 0 or done == len(jobs):
                        emit_event(events, {"event": "progress", "clip": path, "done": done, "total": len(jobs), "stage": "rife"})
                    if done % 25 == 0 or done == len(jobs):
                        log(f"{name}: built {done}/{len(jobs)}", logf)

        cp, ct, cs = meta["color_primaries"], meta["color_trc"], meta["colorspace"]
        is_mp4 = (codec == "mp4")
        out_pix = "yuv420p" if is_mp4 else "yuv422p10le"
        vf = (
            f"scale=in_range=full:out_color_matrix={in_matrix}:out_range=limited:flags=accurate_rnd+full_chroma_int,"
            f"setparams=color_primaries={cp}:color_trc={ct}:colorspace={cs}:range=tv,"
            f"format={out_pix}"
        )

        def build_encode_cmd(aac_audio=False):
            c = [ff, "-v", "error", "-y", "-framerate", out_rate, "-i", os.path.join(out_frames, "%06d.png")]
            if meta["audio"]:
                c += ["-i", path, "-map", "0:v", "-map", "1:a"]
                c += ["-c:a", "aac", "-b:a", "256k"] if aac_audio else ["-c:a", "copy"]
            if is_mp4:
                c += [
                    "-vf", vf,
                    "-c:v", "libx264", "-crf", "14", "-preset", "fast",
                    "-color_range", "tv", "-color_primaries", cp, "-color_trc", ct, "-colorspace", cs,
                    "-movflags", "+faststart+write_colr",
                    out_path,
                ]
            else:
                c += [
                    "-vf", vf,
                    "-c:v", "prores_ks", "-profile:v", "3", "-vendor", "apl0",
                    "-color_range", "tv", "-color_primaries", cp, "-color_trc", ct, "-colorspace", cs,
                    "-movflags", "+write_colr",
                    out_path,
                ]
            return c

        r = subprocess.run(build_encode_cmd(aac_audio=False), capture_output=True, text=True,
                           encoding="utf-8", errors="replace", **P.run_kw())
        if r.returncode != 0 and is_mp4 and meta["audio"]:
            # Fallback to AAC if source audio codec (e.g. PCM in MOV) isn't MP4-compatible
            subprocess.run(build_encode_cmd(aac_audio=True), check=True, **P.run_kw())
        elif r.returncode != 0:
            raise RuntimeError(r.stderr[-400:] or f"FFmpeg encode failed ({r.returncode})")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def render_clip(path, out_dir, strength, model, workers, logf, resolve_bin=None, project=None,
                keep_fps=False, engine_choice="auto", codec="prores", events=False):
    t0 = time.time()
    name = os.path.splitext(os.path.basename(path))[0]
    out_dir = out_dir or os.path.join(os.path.dirname(os.path.abspath(path)), "Even Reel")
    os.makedirs(out_dir, exist_ok=True)
    out_ext = ".mp4" if codec == "mp4" else ".mov"
    out_path = os.path.join(out_dir, name + "_ER" + out_ext)
    meta = probe(path)
    log(f"{name}: {meta['w']}x{meta['h']} {meta['rate']} fps, {meta['frames']} frames", logf)
    emit_event(events, {
        "event": "clip_start", "clip": path, "name": os.path.basename(path),
        "w": meta["w"], "h": meta["h"], "rate": meta["rate"], "frames": meta["frames"],
    })

    pl = plan(path, strength)
    log(f"{name}: detected {pl['summary']}", logf)
    if pl["issue"] == "clean" and pl["replaced"] == 0:
        log(f"{name}: nothing to fix, no file written", logf)
        res = {"clip": path, "result": "clean", "summary": pl["summary"]}
        emit_event(events, {"event": "clip_done", **res})
        return res

    plan_items, copies, mixes, unwrapped = build_frame_plan(pl, keep_fps)
    out_rate = "24" if unwrapped else meta["rate"]
    emit_event(events, {
        "event": "analyzed", "clip": path, "summary": pl["summary"], "issue": pl["issue"],
        "unwrapped_24fps": unwrapped, "kept": copies, "interp": mixes, "total": len(plan_items),
    })
    if unwrapped:
        log(f"{name}: lossless 25->24 fps unwrap ({copies} original frames kept, {pl['replaced']} dupes dropped, 0 interpolation)", logf)
    else:
        log(f"{name}: {copies} original frames kept, {mixes} frames to interpolate", logf)

    use_vt = False
    if engine_choice == "vt":
        if not vt_supported():
            raise RuntimeError("Apple VideoToolbox (evenreel-vt) is not available on this system")
        use_vt = True
    elif engine_choice == "auto":
        use_vt = vt_supported()

    engine_used = "rife"
    if use_vt:
        try:
            render_with_vt(path, out_path, plan_items, out_rate, meta, name, logf, codec=codec, events=events)
            engine_used = "videotoolbox"
        except Exception as e:
            if engine_choice == "vt":
                raise
            log(f"{name}: VideoToolbox fallback ({e}); retrying with RIFE", logf)
            render_with_rife(path, out_path, plan_items, out_rate, meta, model, workers, name, logf, codec=codec, events=events)
            engine_used = "rife"
    else:
        render_with_rife(path, out_path, plan_items, out_rate, meta, model, workers, name, logf, codec=codec, events=events)
        engine_used = "rife"

    secs = round(time.time() - t0, 1)
    log(f"{name}: wrote {out_path} in {secs}s ({engine_used})", logf)
    if resolve_bin:
        resolve_import(out_path, resolve_bin, project, logf)
    res = {
        "clip": path, "result": "fixed", "output": out_path, "summary": pl["summary"],
        "engine": engine_used, "unwrapped_24fps": unwrapped, "codec": codec,
        "kept_frames": copies, "interp_frames": mixes, "seconds": secs,
    }
    emit_event(events, {"event": "clip_done", **res})
    return res


VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}


def expand_inputs(paths):
    """Expand files and folders into unique video paths, skipping our own _ER outputs."""
    seen, out = set(), []

    def add_file(p):
        ap = os.path.abspath(p)
        if ap in seen or not os.path.isfile(ap):
            return
        ext = os.path.splitext(ap)[1].lower()
        if ext not in VIDEO_EXTS or ap.endswith(("_ER.mov", "_ER2.mov", "_ER.mp4")):
            return
        seen.add(ap)
        out.append(ap)

    for raw in paths:
        if os.path.isdir(raw):
            for root, dirs, files in os.walk(raw):
                dirs[:] = sorted(d for d in dirs if d != "Even Reel" and not d.startswith("."))
                for fn in sorted(files):
                    if not fn.startswith("."):
                        add_file(os.path.join(root, fn))
        else:
            add_file(raw)
    return out


def main():
    ap = argparse.ArgumentParser(description="Even Reel: render cadence-fixed copies of clips")
    ap.add_argument("clips", nargs="+")
    ap.add_argument("--out", help="output folder (default: next to each clip)")
    ap.add_argument("--strength", type=float, default=100)
    ap.add_argument("--engine", default="auto", choices=["auto", "vt", "rife"],
                    help="interpolation backend: auto (Apple VideoToolbox if supported, else RIFE), vt, or rife")
    ap.add_argument("--codec", default="prores", choices=["prores", "mp4"],
                    help="output format: prores (ProRes 422 HQ .mov) or mp4 (high-bitrate HEVC .mp4)")
    ap.add_argument("--model", default="rife-v4.6")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--keep-fps", action="store_true", help="keep 25fps via interpolation instead of lossless 24fps pulldown unwrap")
    ap.add_argument("--log", default=os.path.join(HERE, "last_run.txt"))
    ap.add_argument("--json", help="write a JSON summary here")
    ap.add_argument("--events", action="store_true", help="emit EVENREEL_EVENT JSON lines for GUI progress")
    ap.add_argument("--resolve-bin", help="import finished files into this bin of the open Resolve project")
    ap.add_argument("--project", help="only import while this Resolve project is open")
    ap.add_argument("--no-notify", action="store_true", help="suppress notification banners")
    a = ap.parse_args()
    P.utf8_console()
    clips = expand_inputs(a.clips)
    if not clips:
        msg = "No video clips found to process."
        log(msg, a.log)
        emit_event(a.events, {"event": "batch_done", "fixed": 0, "clean": 0, "failed": 0})
        if not a.no_notify:
            notify("Even Reel", msg)
        return
    if a.out:
        os.makedirs(a.out, exist_ok=True)
    # Serialize overlapping background launches so GPU & Resolve bin imports never collide
    lock_path = os.path.join(HERE, ".render.lock")
    with P.FileLock(lock_path):
        results = []
        for c in clips:
            try:
                results.append(render_clip(c, a.out, a.strength, a.model, a.workers, a.log,
                                           a.resolve_bin, a.project, keep_fps=a.keep_fps,
                                           engine_choice=a.engine, codec=a.codec, events=a.events))
            except Exception as e:  # keep going with the other clips
                log(f"{os.path.basename(c)}: FAILED {e}", a.log)
                err_res = {"clip": c, "result": "failed", "error": str(e)}
                emit_event(a.events, {"event": "clip_done", **err_res})
                results.append(err_res)
        if a.json:
            with open(a.json, "w", encoding="utf-8") as jf:
                json.dump(results, jf, indent=1)
        fixed = sum(r.get("result") == "fixed" for r in results)
        clean = sum(r.get("result") == "clean" for r in results)
        failed = sum(r.get("result") == "failed" for r in results)
        summary = f"{fixed} fixed, {clean} already clean" + (f", {failed} failed" if failed else "")
        log(f"all done: {summary}", a.log)
        emit_event(a.events, {"event": "batch_done", "fixed": fixed, "clean": clean, "failed": failed})
        if not a.no_notify:
            if fixed and a.resolve_bin:
                notify("Even Reel — Done", f"{summary} (imported to '{a.resolve_bin}' bin)")
            else:
                notify("Even Reel — Done", summary)


if __name__ == "__main__":
    main()

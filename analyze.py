#!/usr/bin/env python3
"""Even Reel analyzer v3 - evens out the frame cadence of AI video.

1. Measures camera motion between frames (optical flow) and how much each
   frame looks like a 50/50 mix of its neighbours (blend score).
2. Labels every frame:
     clean      good frame
     dup        repeats the previous frame and time was lost
     hold_skip  repeats the previous frame, next frame jumps ahead (no time lost)
     blend      double-exposure mix of its neighbours (frame-rate conversion)
     jump       good frame that arrives early (time skipped before it)
   plus a periodic ripple test (Wan-style N-frame stutter on every frame).
3. Builds a content clock for the clip, smooths it, and maps every output
   frame to a position between CLEAN frames only. Bad frames are rebuilt by
   optical flow from their clean neighbours; clean frames are never mixed
   with bad ones.

  analyze.py VIDEO --out result.json
  analyze.py VIDEO --measure
"""
import argparse
import json
import sys

import numpy as np

try:
    import cv2
except ImportError:
    cv2 = None


# ------------------------------------------------------------------ measure
def read_motion(path, width=480):
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        sys.exit(f"Cannot open {path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 24.0
    dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    frames, motion, cut, blend = [], [], [], []
    prev_h = None
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        h, w = frame.shape[:2]
        g = cv2.resize(frame, (width, int(round(h * width / w))), interpolation=cv2.INTER_AREA)
        g = cv2.cvtColor(g, cv2.COLOR_BGR2GRAY)
        hist = cv2.calcHist([g], [0], None, [64], [0, 256])
        cv2.normalize(hist, hist)
        if frames:
            flow = dis.calc(frames[-1], g, None)
            motion.append(float(np.sqrt(flow[..., 0] ** 2 + flow[..., 1] ** 2).mean()))
            cut.append(float(cv2.compareHist(prev_h, hist, cv2.HISTCMP_BHATTACHARYYA)))
        if len(frames) >= 2:
            blend.append(blend_score(frames[-2], frames[-1], g))
        frames.append(g)
        if len(frames) > 2:
            frames.pop(0)
        prev_h = hist
    n = len(motion) + 1
    cap.release()
    # blend[k] belongs to frame k (needs both neighbours); ends get 1.0 (not a blend)
    bl = np.concatenate([[1.0], blend, [1.0]]) if n >= 3 else np.ones(n)
    return np.array(motion), np.array(cut), n, fps, bl


def blend_score(a, b, c):
    """~0 when b is a 50/50 mix of a and c; ~0.5+ for a real frame."""
    a, b, c = (x.astype(np.float32) for x in (a, b, c))
    mix = np.abs(b - 0.5 * (a + c)).mean()
    ref = max(np.abs(c - a).mean(), 1e-3)
    return float(mix / ref)


def local_median(x, half=6, exclude_self=True):
    out = np.empty_like(x, dtype=float)
    for i in range(len(x)):
        lo, hi = max(0, i - half), min(len(x), i + half + 1)
        w = x[lo:hi]
        if exclude_self and hi - lo > 1:
            w = np.delete(w, i - lo)
        out[i] = np.median(w)
    return out


def find_cuts(motion, cutscore):
    loc = local_median(motion, 12)
    cuts = []
    for i in range(len(motion)):
        ratio = motion[i] / max(loc[i], 1e-6)
        if cutscore[i] > 0.45 and ratio > 4.0:
            cuts.append(i)
            continue
        # Same-palette hard cuts (cohesive multi-shot scenes): moderate histogram
        # shift paired with a sharp isolated optical-flow peak (whip-pans have high
        # neighbouring motion and stay well below 3.8x).
        if cutscore[i] > 0.16 and ratio > 3.8 and motion[i] > 12.0:
            lo, hi = max(0, i - 2), min(len(motion), i + 3)
            if all(motion[i] >= motion[j] for j in range(lo, hi) if j != i):
                cuts.append(i)
    return cuts


# ------------------------------------------------------------------ label
def label_frames(d, bl, cuts=None):
    """d[i] = motion from frame i to i+1. Returns labels per frame, jump extras."""
    n = len(d) + 1
    labels = ["clean"] * n
    extra = np.zeros(n)
    if n < 8:
        return labels, extra
    cut_set = set(cuts or ())
    # mask cut spikes when estimating local speed so cuts don't distort neighbours
    d_med = d.copy()
    if cut_set:
        med_all = float(np.median(d))
        for ci in cut_set:
            if 0 <= ci < len(d_med):
                d_med[ci] = med_all
    # local speed from the larger half of nearby steps, so blends/holds don't drag it down
    loc = np.array([np.percentile(d_med[max(0, i - 6):i + 7], 70) for i in range(len(d))])
    moving = loc > 0.05 * max(np.median(d_med), 1e-6)
    rel = d / np.maximum(loc, 1e-6)

    k = 1
    while k < n - 1:
        if (k - 1) in cut_set or k in cut_set:
            k += 1
            continue
        a, b = rel[k - 1], rel[k]          # step into k, step out of k
        if moving[k - 1] and a < 0.25:
            # stuck frame(s); allow a run of up to 2
            run = 1
            while (k + run < n - 1 and rel[k - 1 + run] < 0.25 and run < 3
                   and (k - 1 + run) not in cut_set and (k + run) not in cut_set):
                run += 1
            nxt = rel[k - 1 + run] if k - 1 + run < len(rel) else 1.0
            before = rel[k - 2] if k >= 2 else 1.0
            if run <= 2 and before > 0.4 and nxt > 0.4 and 2 <= k and k + run <= n - 2:
                thresh = 1 + 0.45 * run
                kind = "hold_skip" if (nxt > thresh or before > thresh) else "dup"
                for j in range(k, k + run):
                    labels[j] = kind
                k += run
                continue
        # blend: two half-size steps around it, normal steps either side, and it looks
        # more like a mix of its neighbours than the frames around it do
        nb = np.median(bl[max(1, k - 6):min(n - 1, k + 7)])
        outer = min(rel[k - 2] if k >= 2 else 1.0, rel[k + 1] if k + 1 < len(rel) else 1.0)
        if (moving[k - 1] and 2 <= k <= n - 3 and 0.25 < a < 0.75 and 0.25 < b < 0.75
                and 0.75 < a + b < 1.25 and outer > 0.7 and bl[k] < 0.85 * nb):
            labels[k] = "blend"
        k += 1
    return labels, extra


def event_period(frames):
    if len(frames) < 3:
        return None
    gaps = np.diff(frames)
    med = float(np.median(gaps))
    if med >= 2 and np.mean(np.abs(gaps - med) <= 1) >= 0.7:
        return int(round(med))
    return None


def ripple_test(d, labels, max_period=48, cuts=None):
    loc = local_median(d, 6)
    r = d / np.maximum(loc, 1e-6) - 1.0
    cut_set = set(cuts or ())
    badf = {k for k, l in enumerate(labels) if l in ("dup", "hold_skip", "blend")}
    bad = np.array([(i in badf) or (i + 1 in badf) or (i in cut_set) for i in range(len(d))])
    r[bad] = 0.0
    r = np.clip(r, -1.5, 1.5)
    r -= r.mean()
    scores = {}
    for P in range(2, min(max_period, len(r) // 3) + 1):
        a, b = r[:-P], r[P:]
        den = np.sqrt((a * a).sum() * (b * b).sum())
        scores[P] = float((a * b).sum() / den) if den > 0 else 0.0
    if not scores:
        return None
    top = max(scores.values())
    if top < 0.5:
        return None
    P = min(p for p, s in scores.items() if s >= 0.85 * top)
    prof = [np.mean([r[i] + 1 for i in range(len(r)) if (i + 1) % P == k]) for k in range(P)]
    ratio = max(prof) / max(min(prof), 1e-6)
    if ratio < 1.25:
        return None
    return {"period": P, "score": round(scores[P], 3), "peak_ratio": round(float(ratio), 2)}


def periodic_jumps(d, labels, min_p=6, max_p=48, cuts=None):
    """Sparse spikes on a fixed cycle (e.g. chunk boundaries every 24 frames)."""
    loc = local_median(d, 6)
    rel = d / np.maximum(loc, 1e-6)
    cut_set = set(cuts or ())
    ok = np.array([i not in cut_set and labels[i] == "clean" and labels[i + 1] in ("clean", "jump")
                   for i in range(len(d))])
    base_sd = np.std(rel[ok]) if ok.any() else 1.0
    best = None
    for P in range(min_p, min(max_p, len(d) // 3) + 1):
        for ph in range(P):
            idx = [i for i in range(len(d)) if (i + 1) % P == ph and ok[i]]
            if len(idx) < 4:
                continue
            m = float(np.mean(rel[idx]))
            z = (m - 1.0) / (base_sd / np.sqrt(len(idx)))
            hits = np.mean(rel[idx] > 1.15)
            if m > 1.25 and z > 4 and hits >= 0.6 and (best is None or z > best[0] * 1.15):
                best = (z, P, ph, m, idx)
    if not best:
        return None
    z, P, ph, m, idx = best
    return {"period": P, "phase": ph, "ratio": round(m, 2), "z": round(z, 1), "frames": [i + 1 for i in idx]}


def detect(d, bl, cuts=None):
    labels, extra = label_frames(d, bl, cuts=cuts)
    # frame-rate-conversion blends are systematic; one or two lone matches are noise
    bf = [k for k, l in enumerate(labels) if l == "blend"]
    if bf and (len(bf) < 3 or not event_period(bf)):
        labels = [l if l != "blend" else "clean" for l in labels]
    ripple = ripple_test(d, labels, cuts=cuts)
    if ripple:
        # every frame is off by a cycle; individual "jumps" are part of it
        labels = [l if l != "jump" else "clean" for l in labels]
        extra[:] = 0
    else:
        pj = periodic_jumps(d, labels, cuts=cuts)
        if pj:
            loc = local_median(d, 6)
            for k in pj["frames"]:
                if labels[k] == "clean" or labels[k] == "jump":
                    labels[k] = "jump"
                    extra[k] = float(np.clip(d[k - 1] / max(loc[k - 1], 1e-6) - 1.0, 0, 2.0))
    groups = {}
    for k, l in enumerate(labels):
        if l != "clean":
            groups.setdefault(l, []).append(k)
    events = sorted(k for k, l in enumerate(labels) if l != "clean")
    return {"labels": labels, "extra": extra.tolist(), "ripple": ripple,
            "groups": groups, "event_period": event_period(events)}


def can_unwrap_24fps(info, n, fps):
    """True when a 25fps clip is a clean 24->25 pulldown (1 dupe every 24-25 frames)
    that can be unwrapped losslessly to 24fps with zero frame interpolation."""
    if not (24.8 <= float(fps) <= 25.2):
        return False
    if info.get("ripple"):
        return False
    g = info.get("groups", {})
    if set(g.keys()) != {"dup"}:
        return False
    dupes = g["dup"]
    p = event_period(dupes)
    if p not in (24, 25):
        return False
    kept = n - len(dupes)
    return abs(kept / 24.0 - n / float(fps)) <= 0.12


def describe(info):
    parts = []
    if info["ripple"]:
        parts.append("%d-frame ripple (%.1fx)" % (info["ripple"]["period"], info["ripple"]["peak_ratio"]))
    names = {"dup": "duplicate", "hold_skip": "stuck frame", "blend": "blended frame", "jump": "jump"}
    g = info["groups"]
    for key in ("blend", "dup", "hold_skip", "jump"):
        if key in g:
            c = len(g[key])
            p = event_period(g[key])
            parts.append("%s every %d frames (%d)" % (names[key], p, c) if p else
                         "%d %s%s" % (c, names[key], "s" if c > 1 else ""))
    return ", ".join(parts) if parts else "no timing problem found"


def issue_code(info):
    g = info["groups"]
    if info["ripple"]:
        return "periodic"
    if "blend" in g:
        return "blended_conversion"
    if "dup" in g:
        return "periodic_dupes" if event_period(g["dup"]) else "sparse_dupes"
    if "hold_skip" in g:
        return "stuck_frames"
    if "jump" in g:
        return "periodic_jumps" if event_period(g["jump"]) else "sparse_jumps"
    return "clean"


# ------------------------------------------------------------------ fix
def box_kernel(P):
    k = np.ones(P) / P
    if P % 2 == 0:
        k = np.convolve(k, [0.5, 0.5])
    return k


def smooth_clock(c, P):
    kern = box_kernel(P)
    pad = len(kern) // 2
    e = max(1, min(P, len(c) - 1))
    s0, s1 = (c[e] - c[0]) / e, (c[-1] - c[-1 - e]) / e
    cp = np.concatenate([c[0] - s0 * np.arange(pad, 0, -1), c, c[-1] + s1 * np.arange(1, pad + 1)])
    cs = np.convolve(cp, kern, mode="valid")
    return np.clip(np.maximum.accumulate(cs), c[0], c[-1])


def plan_segment(d, info, mode="auto", period=0):
    """Returns (keep, packed_fix, packed_base) for one shot.
    keep: indices of frames used as interpolation sources.
    packed_*: per output frame, fractional position in the 'keep' list."""
    n = len(d) + 1
    labels, extra = info["labels"], np.array(info["extra"])
    use_ripple = info["ripple"] and mode in ("auto", "ripple") or mode == "ripple"
    fix_events = mode in ("auto", "events")

    bad = set()
    if fix_events or use_ripple:
        bad = {k for k, l in enumerate(labels) if l in ("dup", "hold_skip", "blend")}
    keep = np.array([k for k in range(n) if k not in bad])

    blends = [k for k, l in enumerate(labels) if l == "blend"]
    if use_ripple:
        eps = 1e-3 * max(d.mean(), 1e-6)
        c = np.concatenate([[0.0], np.cumsum(d + eps)])
        P = period or (info["ripple"]["period"] if info["ripple"] else 4)
    elif blends and fix_events:
        # frame-rate conversion: blend weights and the cycle drift over the clip, so
        # time frames by their measured motion (not by assumed 50/50 blends) and smooth
        # over the full conversion cycle (blend cycle, or the longer jump cycle with it)
        eps = 1e-3 * max(d.mean(), 1e-6)
        c = np.concatenate([[0.0], np.cumsum(d + eps)])
        jumps = [k for k, l in enumerate(labels) if l == "jump"]
        cands = [p for p in (event_period(blends), event_period(jumps)) if p]
        P = period or min(max(cands), 12) if cands else (period or 5)
    else:
        inc = np.ones(n)
        inc[0] = 0
        for k, l in enumerate(labels):
            if not fix_events:
                break
            if l == "dup":
                inc[k] = 0
            elif l == "blend":
                inc[k] = 0.5
                if k + 1 < n:
                    inc[k + 1] = 0.5
            elif l == "jump":
                inc[k] = 1 + extra[k]
        c = np.cumsum(inc) + 1e-6 * np.arange(n)
        events = sorted(k for k, l in enumerate(labels) if l != "clean")
        P = period or info["event_period"] or 13
        if not events or not fix_events:
            P = 1
    cs = smooth_clock(c, P) if P > 1 else c.copy()
    ck = c[keep]
    fix = np.interp(cs, ck, np.arange(len(keep)))
    base = np.interp(c, ck, np.arange(len(keep)))
    return keep, fix, base


def build(d, cs_, n, info, mode, period, cuts=None):
    if cuts is None:
        cuts = find_cuts(d, cs_) if mode != "off" else []
    elif mode == "off":
        cuts = []
    bounds = [0] + [c + 1 for c in cuts] + [n]
    keep_all, fix_all, base_all = [], np.zeros(n), np.zeros(n)
    for s, e in zip(bounds[:-1], bounds[1:]):
        seg = {"labels": info["labels"][s:e], "extra": info["extra"][s:e],
               "ripple": info["ripple"], "event_period": info["event_period"]}
        if mode == "off" or e - s < 6:
            keep, fix, base = np.arange(e - s), np.arange(e - s, dtype=float), np.arange(e - s, dtype=float)
        else:
            keep, fix, base = plan_segment(d[s:e - 1], seg, mode, period)
        off = len(keep_all)
        keep_all += [int(s + k) for k in keep]
        fix_all[s:e] = fix + off
        base_all[s:e] = base + off
    return keep_all, fix_all, base_all, cuts


# ------------------------------------------------------------------ report
def jitter(d):
    if len(d) < 9:
        return 0.0
    sm = np.convolve(np.pad(d, 4, mode="edge"), np.ones(9) / 9, mode="valid")
    return round(float(np.mean(np.abs(d - sm)) / max(d.mean(), 1e-6) * 100), 2)


def report(d, bl, info):
    return {"frames": len(d) + 1, "detected": describe(info), "jitter_pct": jitter(d),
            "blend_like_frames": int(np.sum(bl < 0.3)),
            "near_frozen_steps": int(np.sum(d < 0.2 * max(np.median(d), 1e-6)))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video")
    ap.add_argument("--out")
    ap.add_argument("--measure", action="store_true")
    ap.add_argument("--mode", default="auto", choices=["auto", "ripple", "events", "off"])
    ap.add_argument("--period", type=int, default=0)
    a = ap.parse_args()

    d, cs_, n, fps, bl = read_motion(a.video)
    cuts = find_cuts(d, cs_)
    info = detect(d, bl, cuts=cuts)
    res = {"video": a.video, "fps": fps, "frames": n, "summary": describe(info),
           "detected_issue": issue_code(info), "can_unwrap_24fps": can_unwrap_24fps(info, n, fps),
           "before": report(d, bl, info),
           "ripple": info["ripple"], "events": {k: v for k, v in info["groups"].items()},
           "event_period": info["event_period"]}
    if not a.measure:
        keep, fix, base, cuts = build(d, cs_, n, info, a.mode, a.period, cuts=cuts)
        res.update({"mode": a.mode, "cuts_after_frame": cuts, "keep": keep,
                    "packed_fix": [round(float(x), 4) for x in fix],
                    "packed_base": [round(float(x), 4) for x in base],
                    "replaced_frames": n - len(keep)})
    if a.out:
        open(a.out, "w").write(json.dumps(res))
    s = {k: v for k, v in res.items() if k not in ("keep", "packed_fix", "packed_base")}
    s["events"] = {k: (v[:10] + ["..."] if len(v) > 10 else v) for k, v in s["events"].items()}
    print(json.dumps(s, indent=1))


if __name__ == "__main__":
    main()

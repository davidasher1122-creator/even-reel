"""QA: analyze each clip, simulate the fix with optical-flow interpolation
between kept frames, and measure before/after.  Usage: qa_sim.py OUTJSON clip1 clip2 ..."""
import json
import os
import sys

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import analyze as A  # noqa: E402


def load(path, width=480):
    cap = cv2.VideoCapture(path)
    fr = []
    while True:
        ok, f = cap.read()
        if not ok:
            break
        h, w = f.shape[:2]
        g = cv2.resize(f, (width, int(round(h * width / w))), interpolation=cv2.INTER_AREA)
        fr.append(cv2.cvtColor(g, cv2.COLOR_BGR2GRAY))
    return fr, cap.get(cv2.CAP_PROP_FPS)


DIS = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)


def measure(fr):
    d = []
    for a, b in zip(fr[:-1], fr[1:]):
        f = DIS.calc(a, b, None)
        d.append(float(np.sqrt(f[..., 0] ** 2 + f[..., 1] ** 2).mean()))
    bl = [1.0] + [A.blend_score(fr[i - 1], fr[i], fr[i + 1]) for i in range(1, len(fr) - 1)] + [1.0]
    return np.array(d), np.array(bl)


def interp(a, b, t):
    if t < 1e-3:
        return a
    if t > 1 - 1e-3:
        return b
    fab = DIS.calc(a, b, None)
    fba = DIS.calc(b, a, None)
    h, w = a.shape
    gx, gy = np.meshgrid(np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32))
    wa = cv2.remap(a, gx + t * fba[..., 0], gy + t * fba[..., 1], cv2.INTER_LINEAR)
    wb = cv2.remap(b, gx + (1 - t) * fab[..., 0], gy + (1 - t) * fab[..., 1], cv2.INTER_LINEAR)
    return cv2.addWeighted(wa, 1 - t, wb, t, 0)


def run(path):
    fr, fps = load(path)
    d, bl = measure(fr)
    cs = np.zeros(len(d))
    info = A.detect(d, bl)
    keep, fix, base, cuts = A.build(d, cs, len(fr), info, "auto", 0)
    if len(keep) == len(fr) and np.allclose(fix, np.arange(len(fr))):
        d2, bl2 = d, bl
    else:
        out = []
        for p in fix:
            a = int(np.floor(p))
            a = min(max(a, 0), len(keep) - 1)
            b = min(a + 1, len(keep) - 1)
            out.append(interp(fr[keep[a]], fr[keep[b]], float(p - a)))
        d2, bl2 = measure(out)
    loc, loc2 = A.local_median(d, 6), A.local_median(d2, 6)
    rel, rel2 = d / np.maximum(loc, 1e-6), d2 / np.maximum(loc2, 1e-6)
    return {"clip": os.path.basename(path), "fps": round(fps, 2), "frames": len(fr),
            "detected": A.describe(info), "issue": A.issue_code(info),
            "replaced": len(fr) - len(keep),
            "jitter": [A.jitter(d), A.jitter(d2)],
            "spikes_gt_1.35": [int(np.sum(rel > 1.35)), int(np.sum(rel2 > 1.35))],
            "frozen_lt_0.25": [int(np.sum(rel < 0.25)), int(np.sum(rel2 < 0.25))],
            "events": {k: v[:8] for k, v in info["groups"].items()}}


if __name__ == "__main__":
    res = []
    for p in sys.argv[2:]:
        r = run(p)
        res.append(r)
        print(json.dumps(r), flush=True)
    json.dump(res, open(sys.argv[1], "w"), indent=1)

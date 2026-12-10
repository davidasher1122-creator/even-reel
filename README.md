# Even Reel

**Even Reel** fixes uneven frame cadence in AI-generated video — stutter cycles, duplicate frames, stuck frames, blended frame-rate conversions, and periodic chunk-boundary jumps — and renders color-matched ProRes 422 HQ masters straight into a DaVinci Resolve bin.

It also bundles **Video ABX**, a local zero-tell blind A/B & ABX video comparator (both inside Resolve and as a standalone macOS droplet app) so you can verify cadence fixes or compare AI models with your own eyes.

---

## The Problem It Solves

AI video models frequently ship with uneven temporal spacing:
- **4-frame VAE stutter + frozen slow sections** (e.g. Happy Wan)
- **24→25 fps pulldown duplicates** (e.g. MAGI-2 — 1 repeated frame every 25 frames)
- **30 fps blended frame-rate conversions with drifting phase** (e.g. Wan 2.6)
- **Periodic 1 Hz chunk-boundary jumps** (e.g. MiniMax H3 Max every 24 frames)
- **Isolated stuck / duplicate frames** (e.g. occasional Seedance 2.5 glitches)

Even Reel analyzes each clip's actual frame-to-frame motion curve, diagnoses the exact defect class, skips already-clean clips automatically, unwraps clean `25→24 fps` pulldown **losslessly with zero interpolation**, and rebuilds only the frames that need retiming using **RIFE** neural frame interpolation on the Apple Silicon GPU.

---

## Measured Results (Dec 2026 Multi-Model Benchmark)

| Model & Defect | Render Time (M5 Max) | Severe Spikes (`>1.35×`) | Held / Dupes | Local Jitter (5f) |
| --- | ---: | :---: | :---: | :---: |
| **Happy Wan** *(15s 720p · 4f VAE stutter + frozen tail)* | `88s` | `74` → **`1`** | `10` → **`0`** | `19.91%` → **`3.35%`** |
| **Wan 2.6** *(5s 1080p · 30 fps blended `3+2` drift)* | `46s` | `9` → **`0`** | `0` → **`0`** | `21.83%` → **`3.92%`** |
| **MiniMax H3 Max** *(6.5s 768p · 24f chunk spikes)* | `36s` | `7` → **`0`** | `0` → **`0`** | `6.10%` → **`4.33%`** |
| **MAGI-2** *(6s 1080p · 25 fps pulldown dupes)* | **`4s`** | `1` → **`0`** | `6` → **`0`** *(0 RIFE)* | `8.23%` → **`1.69%`** |
| **Kling 4.0 / Grok 1.5 / Omni Flash 1.2** *(clean 24 fps)* | `~1s` | — | — | Skipped *(no file written)* |

### 14-Clip Happy Wan Stress Test & Audio Verification (Dec 2026)

Validated on a 14-clip real-world batch spanning locked-off shots, slow drifts, fast whip-pans/tracking, backlit hair, dense bonfire embers/smoke, dark night footage, `720p` + `1080p`, durations from `5s` to `45s`, and 3 clean control clips:

| Test Subset | Clips | Severe Spikes (`>1.35×`) | Held / Dupes | Local Jitter (5f) | Result |
|---|---:|---:|---:|---:|---|
| **Short Happy Wan (`5–15s`, `720p` & `1080p`)** | `10` | `486` → **`5`** (`-99.0%`) | `181` → **`0`** | `11.3–60.0%` → **`3.0–8.3%`** | All 10 fixed (`25–97s` each) |
| **45s Multi-Shot Happy Wan (`1,081f`, 9 hard cuts)** | `1` | `246` → **`10`** (`-95.9%`) | `3` → **`0`** | `35.0%` → **`12.0%`** | **`9/9` cuts preserved** (`0` cross-cut morphs, `237s`) |
| **Clean Controls (`Kling 4.0` + `Grok 1.5`)** | `3` | `0` | `0` | — | **`3/3` skipped** (`0` false positives) |
| **Audio Integrity & A/V Sync (all 11 renders)** | `11` | — | — | — | **11/11 bit-exact (`-c:a copy`), identical PCM MD5, `0.0 ms` duration drift** |

---

## Requirements

| Item | Detail |
| --- | --- |
| Computer | Apple Silicon Mac (tested on M5 Max). Windows is not supported yet |
| Editor | DaVinci Resolve Studio (tested on 20/21), with Local external scripting enabled (default) |
| Python | Python 3 built into macOS (`/usr/bin/python3`) |
| Disk space | About 700 MB for RIFE + Python venv, plus space for ProRes renders |
| Internet | Once during installation (Python packages + RIFE download); 100% offline afterward |

---

## Installation

1. Clone or download this repository (**Code → Download ZIP**).
2. In Terminal, from the repository folder, run:

   ```bash
   bash install.sh
   ```

   This creates `~/EvenReel` with its own Python venv, downloads [rife-ncnn-vulkan](https://github.com/nihui/rife-ncnn-vulkan) (~440 MB), installs **Even Reel** and **Video ABX** into Resolve's `Scripts/Utility` menu, and compiles **`Video ABX.app`** into `/Applications` (or `~/Applications`).
3. Restart DaVinci Resolve.

---

## Using Even Reel

1. Select one or more clips in the **Media Pool** *(or park your playhead over a clip on the timeline)*.
2. Choose **Workspace → Scripts → Utility → Even Reel**.
3. Keep editing — a macOS banner confirms start, renders run in the background (overlapping clicks queue cleanly via a lock file), and each finished ProRes 422 HQ file (`<clip>_ER.mov`) is saved in an `Even Reel/` folder next to the source and auto-imported into the **Even Reel** bin.

Clips with no timing problem are skipped automatically. Clean `25→24 fps` pulldown clips (like MAGI-2) are unwrapped losslessly to `24 fps` in ~4 seconds with zero RIFE interpolation.

### Command Line

```bash
~/EvenReel/venv/bin/python ~/EvenReel/engine.py CLIP.mp4 [CLIP2.mp4 ...] [--out FOLDER] [--strength 100] [--keep-fps]
```

- `--strength` (`0–100`): blends between replacing bad frames only (`0`) and full cadence smoothing (`100`).
- `--keep-fps`: forces RIFE smoothing at the original frame rate instead of lossless `25→24 fps` unwrap.

---

## Using Video ABX (Blind Comparison Tester)

Verify whether a cadence fix (or a new AI model) actually looks smoother without placebo:

- **Inside DaVinci Resolve:** Select any **2 clips** in the Media Pool *(or select **1 original clip** to auto-pair with its `_ER.mov` copy)* → **Workspace → Scripts → Utility → Video ABX**.
- **Standalone Mac App:** Double-click **`Video ABX.app`** (or drag & drop 2 video files onto its icon).
- **Command Line:**
  ```bash
  ~/EvenReel/venv/bin/python ~/EvenReel/abx.py "original.mp4" "fixed.mov" --trials 8 --open
  ```

### Features
- **Zero tells:** Encodes both clips to identical visually-lossless H.264 (`CRF 14`) with unified `BT.709` color/gamma tags under randomized URLs, preloaded in lockstep for instant zero-flash CSS switching.
- **Two modes:** **Blind A/B** (*pick which randomized clip looks smoother*) and **Classic ABX** (*match mystery X to Ref A or Ref B*).
- **DAW controls:** `Space` Play/Pause · `1`/`2`/`3` Switch clips · `R` Restart · `I`/`O` Loop In/Out · `C` Clear loop · `F` Fullscreen.
- **Statistics:** Exact binomial `p`-value and per-trial breakdown revealed at the end, plus a **Quit** button in the header to stop the local server cleanly.

---

## How Even Reel Works

1. **Cut-aware analysis (`analyze.py`):** Measures frame-to-frame motion with OpenCV DIS optical flow and neighbor blend scores, detects both high-contrast and same-palette hard cuts first so cuts are never interpolated across or allowed to skew statistics, labels every frame (`clean`, `dup`, `hold_skip`, `blend`, `jump`), tests for periodic VAE ripples and periodic chunk jumps, and builds a smoothed content clock anchored to each segment's exact start and end frames using clean frames only.
2. **Lossless unwrap or GPU RIFE (`engine.py`):** Clean `25→24 fps` pulldown clips drop exact duplicates and write untouched frames at `24 fps`. All other fixes copy frames that land on originals and synthesize fractional frames with RIFE (`rife-v4.6`, auto `-u` UHD mode on 4K), using symmetric closed-loop timing verification (`d(A,D) / (d(A,D) + d(D,B))`) to correct RIFE's non-linear time steps cleanly even in dark/night footage.
3. **Color-matched ProRes 422 HQ & bit-exact audio sync:** Uses `zscale=matrix=709:range=limited` and preserves the source clip's transfer tag (`iec61966-2-1` vs `bt709`) plus exact NTSC fractional rates (`24000/1001`, `30000/1001`). Unlike standalone RIFE workflows that re-encode or drift audio, Even Reel anchors each shot's endpoints so local cadence smoothing never accumulates macro drift and stream-copies the original audio bit-for-bit (`-c:a copy`) — zero audio degradation and `0.0 ms` duration delta verified up to 45 seconds.

---

## Troubleshooting

| Problem | Fix |
| --- | --- |
| Not in the Scripts menu | Restart Resolve; verify `Even Reel.py` and `Video ABX.py` are in `Fusion/Scripts/Utility` |
| Nothing happens | Check `~/EvenReel/last_run.txt` and `~/EvenReel/last_error.txt` |
| File written but not in the bin | Resolve was closed or the project changed; import from the `Even Reel` folder next to the source. Check `Preferences → System → General → External scripting using: Local` |
| "RIFE binary not found" | Run `bash install.sh` again |

---

## Contact & Feedback

Questions, sample clips, or feedback? Reach me at **davidasher1122@gmail.com**, via my [GitHub profile](https://github.com/davidasher1122-creator), or open an issue on [GitHub Issues](https://github.com/davidasher1122-creator/even-reel/issues).

---

## Credits

Frame interpolation by [RIFE](https://github.com/hzwer/Practical-RIFE) (Huang et al.), via [rife-ncnn-vulkan](https://github.com/nihui/rife-ncnn-vulkan) by nihui, downloaded at install time and subject to its own license. Video encoding by FFmpeg via [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg).

## License

MIT License. See [LICENSE](LICENSE).

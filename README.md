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

Even Reel analyzes each clip's actual frame-to-frame motion curve, diagnoses the exact defect class, skips already-clean clips automatically, unwraps clean `25→24 fps` pulldown **losslessly with zero interpolation**, and rebuilds only the frames that need retiming using **Apple VideoToolbox** (`VTFrameProcessor`, native on macOS 15.4+ Apple Silicon) with automatic **RIFE** GPU fallback on older macOS or non-AVFoundation codecs.

---

## Measured Results (Dec 2026 Multi-Model Benchmark — Apple VideoToolbox Backend)

| Model & Defect | Render Time (M5 Max) | Severe Spikes (`>1.35×`) | Held / Dupes | Jitter (9f) | Audio & Color |
| --- | ---: | :---: | :---: | :---: | --- |
| **Happy Wan `HW_04`** *(10s 1080p · fast tracking)* | **`5.6s`** *(was 82s)* | `60` → **`0`** | `0` → **`0`** | `25.01%` → **`3.11%`** | Bit-exact PCM · exact `colr` |
| **Happy Wan `HW_05`** *(12s 720p · slow drift + smoke)* | **`7.7s`** *(was 70s)* | `72` → **`0`** | `0` → **`0`** | `37.17%` → **`1.83%`** | Bit-exact PCM · exact `colr` |
| **Happy Wan `HW_09`** *(15s 720p · sparks + 82 stuck)* | **`8.6s`** *(was 97s)* | `89` → **`0`** | `90` → **`0`** | `46.40%` → **`5.26%`** | Bit-exact PCM · exact `colr` |
| **Happy Wan `HW_10`** *(7s 720p · dark night chase)* | **`4.4s`** *(was 43s)* | `42` → **`0`** | `42` → **`0`** | `50.03%` → **`3.39%`** | Bit-exact PCM · exact `colr` |
| **Happy Wan `45s`** *(1,081f · 9 hard cuts)* | **`25.5s`** *(was 236s)* | `284` → **`27`** | `3` → **`1`** | `33.33%` → **`18.14%`** | **`9/9` cuts** · bit-exact PCM |
| **Wan 2.6** *(5s 1080p · 30 fps blended `3+2` drift)* | **`3.4s`** *(was 50s)* | `8` → **`0`** | `0` → **`0`** | `32.18%` → **`2.44%`** | Bit-exact PCM · exact `colr` |
| **MiniMax H3 Max** *(6.5s 768p · 24f chunk spikes)* | **`6.3s`** *(was 40s)* | `11` → **`8`** | `0` → **`0`** | `18.72%` → **`17.16%`** | Bit-exact PCM · exact `colr` |
| **MAGI-2** *(6s 1080p · 25 fps pulldown dupes)* | **`1.5s`** *(was 4s)* | `0` → **`0`** | `6` → **`0`** *(0 interp)* | `9.60%` → **`3.37%`** | Lossless 25→24 · exact `colr` |
| **Kling 4.0 / Grok 1.5** *(clean 24 fps)* | **`~0.8s`** | — | — | Skipped *(no file written)* | `0` false positives |

---

## Requirements

| Item | Detail |
| --- | --- |
| Computer | Apple Silicon Mac (tested on M5 Max). Windows is not supported yet |
| Editor | Optional — works standalone via **`Even Reel.app`** or CLI, and integrates directly into DaVinci Resolve Studio (tested on 20/21) |
| Python | Python 3 built into macOS (`/usr/bin/python3`) |
| Disk space | About 80 MB with native Apple VideoToolbox (macOS 15.4+), or ~700 MB with optional RIFE fallback (`--with-rife`) |
| Internet | Once during installation (Python packages); 100% offline afterward |

---

## Installation

1. Clone or download this repository (**Code → Download ZIP**).
2. In Terminal, from the repository folder, run:

   ```bash
   bash install.sh
   ```

   This creates `~/EvenReel` with its own Python venv, compiles the native Apple VideoToolbox engine (`vt_render.swift` → `evenreel-vt` on macOS 15.4+, or downloads [rife-ncnn-vulkan](https://github.com/nihui/rife-ncnn-vulkan) as fallback; pass `--with-rife` to install both), installs **Even Reel** and **Video ABX** into Resolve's `Scripts/Utility` menu, and builds standalone **`Even Reel.app`** and **`Video ABX.app`** droplets into `/Applications` (or `~/Applications`).
3. Restart DaVinci Resolve *(if using the Resolve menu integration)*.

---

## Using Even Reel

- **Standalone Mac App (no Resolve needed):** Open **`Even Reel.app`** from `/Applications` — drag & drop clips or entire folders into the window (or click **Choose Clips…**), pick **ProRes 422 HQ (`.mov`)** or **HEVC (`.mp4`)**, choose an output folder (defaults to an `Even Reel/` folder next to each clip), watch live per-clip cadence diagnosis & progress, and click **Reveal in Finder** or **ABX** right on each finished clip.
- **Inside DaVinci Resolve:**
  1. Select one or more clips in the **Media Pool** *(or park your playhead over a clip on the timeline)*.
  2. Choose **Workspace → Scripts → Utility → Even Reel**.
  3. Keep editing — a macOS banner confirms start, renders run in the background (overlapping clicks queue cleanly via a lock file), and each finished ProRes 422 HQ file (`<clip>_ER.mov`) is saved in an `Even Reel/` folder next to the source and auto-imported into the **Even Reel** bin.

Clips with no timing problem are skipped automatically. Clean `25→24 fps` pulldown clips (like MAGI-2) are unwrapped losslessly to `24 fps` in ~1.5 seconds with zero interpolation.

### Command Line

```bash
~/EvenReel/venv/bin/python ~/EvenReel/engine.py CLIP.mp4 [CLIP2.mp4 ...] [--out FOLDER] [--strength 100] [--engine auto|vt|rife] [--keep-fps]
```

- `--strength` (`0–100`): blends between replacing bad frames only (`0`) and full cadence smoothing (`100`).
- `--engine` (`auto|vt|rife`): defaults to `auto` (uses native Apple VideoToolbox on macOS 15.4+ Apple Silicon with automatic fallback to RIFE).
- `--keep-fps`: forces smoothing at the original frame rate instead of lossless `25→24 fps` unwrap.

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

## Cross-Platform Desktop App (macOS + Windows)

`even_reel_gui.py` is one window that runs on both macOS and Windows. It does what the Mac-only Even Reel.app and Video ABX droplet do:

- **Smooth Clips tab:** drop clips or folders (or use Add Clips / Add Folder), pick ProRes or MP4, choose an output folder, watch live progress, cancel, retry, reveal the result, or ABX it against the original.
- **Video ABX tab:** drop two clips (or one, and it finds the matching Even Reel copy), set trials, and click **Open ABX Tester in Browser**.

Run it with the Even Reel Python:

```
pip install -r requirements-gui.txt
python even_reel_gui.py
```

The native Mac app and droplet are unchanged and still installed by `install.sh`.

## How Even Reel Works

1. **Cut-aware analysis (`analyze.py`):** Measures frame-to-frame motion with OpenCV DIS optical flow and neighbor blend scores, detects both high-contrast and same-palette hard cuts first so cuts are never interpolated across or allowed to skew statistics, labels every frame (`clean`, `dup`, `hold_skip`, `blend`, `jump`), tests for periodic VAE ripples and periodic chunk jumps, and builds a smoothed content clock anchored to each segment's exact start and end frames using clean frames only.
2. **Native Apple VideoToolbox or GPU RIFE (`vt_render.swift` + `engine.py`):** On macOS 15.4+ Apple Silicon, Even Reel stays in native IOSurface YUV pixel buffers end-to-end via Apple's `VTFrameProcessor` (`VTFrameRateConversionConfiguration`) and writes hardware-accelerated ProRes 422 HQ directly—preserving exact source color primaries, transfer curve (`iec61966-2-1` / `bt709` / HDR PQ & HLG), QuickTime `colr` tags, and rotation metadata without temporary PNG round-trips. Clean `25→24 fps` pulldown clips drop exact duplicates and copy untouched YUV frames at `24 fps` in ~1.5s. On older macOS or non-AVFoundation codecs, Even Reel automatically falls back to RIFE (`rife-v4.6`, auto `-u` UHD mode on 4K) with explicit BT.709 color-matrix conversion, `+write_colr`, and symmetric closed-loop timing verification (`d(A,D) / (d(A,D) + d(D,B))`).
3. **Color-matched ProRes 422 HQ & bit-exact audio sync:** Preserves exact NTSC fractional rates (`24000/1001`, `30000/1001`), anchors each shot's endpoints so local cadence smoothing never accumulates macro drift, and muxes the original audio bit-for-bit via FFmpeg (`-c:v copy -c:a copy`) — zero audio degradation and `0.0 ms` duration delta verified up to 45 seconds.

---

## Sample Test Clips

Want to see Even Reel in action right away? Download [**EvenReel-Sample-Clips.zip**](https://github.com/davidasher1122-creator/even-reel/releases/tag/samples-v1) (~39 MB, hosted on GitHub Releases so the code repo stays tiny):

- **`01_HappyWan_night-chase_4f-stutter-and-stuck_7s.mp4`** — 4-frame VAE ripple + 42 stuck frames *(fixes cleanly to 0 stuck frames)*
- **`02_HappyWan_slow-drift-smoke_4f-stutter_12s.mp4`** — slow camera drift with 3.7× 4-frame stutter *(dramatic before/after in Video ABX)*
- **`03_MAGI2_25fps-pulldown-dupes_6s.mp4`** — 25 fps pulldown duplicates *(tests instant lossless `25→24 fps` unwrap with zero interpolation)*
- **`04_Grok15_clean-control-should-skip_5s.mp4`** — clean 24 fps footage *(verifies Even Reel auto-skips clean clips with zero false positives)*

---

## Troubleshooting

| Problem | Fix |
| --- | --- |
| Not in the Scripts menu | Restart Resolve; verify `Even Reel.py` and `Video ABX.py` are in `Fusion/Scripts/Utility` |
| Nothing happens | Check `~/EvenReel/last_run.txt` and `~/EvenReel/last_error.txt` |
| File written but not in the bin | Resolve was closed or the project changed; import from the `Even Reel` folder next to the source. Check `Preferences → System → General → External scripting using: Local` |
| "RIFE binary not found" | Run `bash install.sh` (macOS) or `Install Even Reel (Windows).bat` (Windows) again |
| Windows RIFE error on render | Update GPU drivers — `rife-ncnn-vulkan` requires a Vulkan-capable GPU (NVIDIA, AMD, or modern Intel) |

---

## Contact & Feedback

Questions, sample clips, or feedback? Reach me at **davidasher1122@gmail.com**, via my [GitHub profile](https://github.com/davidasher1122-creator), or open an issue on [GitHub Issues](https://github.com/davidasher1122-creator/even-reel/issues).

---

## Credits

Frame interpolation by [RIFE](https://github.com/hzwer/Practical-RIFE) (Huang et al.), via [rife-ncnn-vulkan](https://github.com/nihui/rife-ncnn-vulkan) by nihui, downloaded at install time and subject to its own license. Video encoding by FFmpeg via [imageio-ffmpeg](https://github.com/imageio/imageio-ffmpeg).

## License

MIT License. See [LICENSE](LICENSE).

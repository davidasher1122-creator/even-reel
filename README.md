# Even Reel

Even Reel repairs uneven frame timing in AI-generated video, inside DaVinci Resolve.

> For the highest quality, see **[Even Reel 2](https://github.com/davidasher1122-creator/even-reel-2)**: same analysis, neural (RIFE) in-between frames, rendered to a new file. Even Reel stays the quick, adjustable, live-on-the-timeline option. It measures each clip's motion, works out what kind of timing problem the clip has, and builds a Fusion retime that evens the motion out. Clean clips are left untouched.

## The problem it solves

AI video often has uneven frame cadence: the gaps in time between frames aren't equal. Some frames arrive early, some repeat, and some are blends of two moments, so motion that should be smooth judders.

Every problem Even Reel handles is that same thing: the frames don't land evenly in time. Even Reel measures where each frame really sits in time and re-spaces them evenly. Bad frames are thrown out and rebuilt by optical flow from the clean frames on either side; clean frames are never mixed with bad ones.

## What it detects and fixes

| Problem | What you see | How it is fixed | Seen in (Dec 2026 tests) |
| --- | --- | --- | --- |
| Repeating stutter cycle | Motion lurches every Nth frame, steady in between | Timing smoothed over exactly one cycle | Happy Wan (4-frame cycle) |
| Duplicate frames | A frame repeats and the moment is lost | Duplicate rebuilt; lost time spread evenly | MAGI-2 (every 25 frames at 25 fps) |
| Stuck frame | A frame repeats, then the next one jumps ahead | Replaced with an in-between frame | Seedance 2.5 |
| Blended frames | Double-exposure frames from a frame-rate conversion | Thrown out and rebuilt from clean frames | Wan 2.6 (30 fps, about 1 in 5) |
| Periodic jumps | A small jump at a fixed interval | Timing evened around each jump | MiniMax H3 (every 24 frames) |
| None | Smooth motion | Left untouched | Kling 4.0, Grok, Omni Flash 1.2 |

The "Seen in" column comes from one or two test clips per model. Models change, so treat it as a guide.

In renders through Resolve, jitter fell from 39.9% to 5.6% on the Happy Wan test clip, from 9.6% to 2.8% on MAGI-2 and from 32% to 2.8% on Wan 2.6; the MiniMax jumps dropped from 1.3–2.0× the normal step to about 1.0×.

## Requirements

| Item | Detail |
| --- | --- |
| Computer | Mac (Apple Silicon tested). Windows is not supported yet |
| Editor | DaVinci Resolve Studio (tested on 21.2; the Fusion optical flow tools it uses may not exist in the free version) |
| Python | Python 3 built into macOS (`/usr/bin/python3`, from Xcode Command Line Tools) |
| Disk space | About 200 MB for the Python packages |
| Internet | Once, during installation |

## Installation

1. Download this repository (green **Code** button → **Download ZIP**, or `git clone`).
2. In Terminal, from the repository folder, run:

   ```
   bash install.sh
   ```

   It creates `~/EvenReel` with a private Python environment, installs NumPy and OpenCV there, and copies `Even Reel.py` into Resolve's scripts folder.
3. Restart Resolve. **Even Reel** appears under **Workspace → Scripts**.

If macOS asks to install the command line developer tools, accept, then run `install.sh` again.

<details><summary>Manual installation</summary>

```
mkdir -p ~/EvenReel
cp analyze.py ~/EvenReel/
cd ~/EvenReel
/usr/bin/python3 -m venv venv
./venv/bin/pip install numpy opencv-python-headless
cp "<repo>/Even Reel.py" ~/Library/Application\ Support/Blackmagic\ Design/DaVinci\ Resolve/Fusion/Scripts/Utility/
```

The script expects its folder to be exactly `~/EvenReel`.

</details>

## Using it

The first run on a clip takes 10–30 seconds; after that the analysis is cached.

1. Put the clip on a timeline whose frame rate matches the clip.
2. Park the playhead over the clip.
3. Choose **Workspace → Scripts → Even Reel**.
4. A window shows what was detected. Leave **Fix** on **Auto** and **Cycle length** on **0**, then click **Apply**.
5. Play the clip. The fix is a Fusion comp on the clip with three nodes: **ER_Pick** (keeps the clean frames), **ER_Flow** (optical flow) and **ER_Retime** (even timing).

| Setting | Where | What it does |
| --- | --- | --- |
| Fix: Auto | Settings window | Picks the fix that matches what was detected |
| Fix: Ripple only | Settings window | Only smooths a repeating stutter cycle |
| Fix: Bad frames only | Settings window | Only replaces duplicate, stuck, blended and jump frames |
| Fix: Remove fix | Settings window | Takes the fix off the clip |
| Cycle length | Settings window | Forces a stutter cycle length in frames; 0 = auto |
| Strength (0–100%) | Settings window, and live on the ER_Retime node ("Even Reel" tab in the Fusion page) | Blends between bad frames replaced only (0%) and full timing smoothing (100%). Lower it when fine detail like hair shimmers |
| Motion blur (0–360° shutter) | Settings window, and live on ER_Retime | Adds motion blur that follows the fixed motion; hides in-between artifacts in fast areas. 180° looks like film; 0 = off (no extra render cost) |

To undo, run it again and choose **Remove fix**, or delete the clip's Fusion comp. Your source file is never changed. Every run is logged in `~/EvenReel/last_run.txt`.

## Tips and limits

- **Use raw generator output.** Upscaling or re-encoding first can hide or add patterns.
- **Match the timeline to the clip.** 25 and 30 fps clips on a 24 fps timeline get converted by Resolve before the fix sees them.
- **Small corrections only.** It moves frames by about one frame at most; it cannot repair large skipped chunks.
- **Whole-frame timing.** It can't fix a hand that jumps while the background is smooth.
- **Not for deliberate choppiness.** Stop-motion looks or hits timed to music will be smoothed too.
- **Check fast motion.** Optical flow can warp hair, fast action and objects passing in front of each other. Lower Strength if you see it.
- **Fine detail.** Fusion's optical flow can't track thin strands like hair, so they may shimmer. Lower Strength, add motion blur, or both.
- **Render speed.** Optical flow is heavy, and motion blur adds a second pass. Turning on **Half Res** in the ER_Flow node is about four times faster.

## Troubleshooting

| Problem | Fix |
| --- | --- |
| Not in the Scripts menu | Restart Resolve; check `Even Reel.py` is in `Fusion/Scripts/Utility` |
| "Put the playhead over a video clip first" | Move the playhead onto the clip and run it again |
| "Analyzer failed" | Run `bash install.sh` again; read `~/EvenReel/last_run.txt` |
| No settings window appears | It ran on Auto; the result is in the log and in Workspace → Console |
| Fix shows in the viewer but not in the render | Run Even Reel on the clip again |
| Stutter returns after trimming the clip's start | Run Even Reel again so the fix lines up with the new trim |
| Warping or smearing | Lower Strength on ER_Retime, or choose "Bad frames only" |

## How it works

`analyze.py` reads the clip with OpenCV and measures, for every frame, the optical-flow motion from the previous frame and how closely the frame matches a 50/50 mix of its neighbours. From that it labels each frame (clean, duplicate, stuck, blended, jump) and tests for a repeating stutter cycle. It then builds a content clock for the clip, smooths it with a filter matched to the detected cycle, and maps every output frame to a position between clean frames only.

`Even Reel.py` runs inside Resolve. It calls the analyzer, then builds the Fusion chain: `ER_Pick` (a nearest-frame TimeStretcher that keeps only clean frames), `ER_Flow` (Optical Flow) and `ER_Retime` (a FlowStretcher keyed per frame from the analyzer).

`tools/qa_sim.py` is a test helper: it analyzes clips, simulates the fix with OpenCV optical flow, and prints before/after numbers.

```
~/EvenReel/venv/bin/python analyze.py CLIP.mp4 --measure      # report only
~/EvenReel/venv/bin/python tools/qa_sim.py out.json CLIP.mp4  # simulate the fix
```

## Contributing

Bug reports and fixes are welcome through Issues and pull requests. A Windows port mainly needs the Python path in `Even Reel.py` (`venv/bin/python` → `venv\Scripts\python.exe`), the Resolve scripts folder path, and an install script.

## License

MIT. See [LICENSE](LICENSE).

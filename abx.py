#!/usr/bin/env python3
"""Even Reel Video ABX — true blind ABX & blind A/B comparison tester for video.

Encodes both input videos with IDENTICAL visually-lossless H.264 & BT.709 color tags
(zero codec, gamma, tone, loading, or filename tells), supports single or multiple
clip pairs, instant frame-synced switching, DAW-style I/O loop points, exact binomial
p-value scoring, clean browser Quit button, and automatic single-instance handoff.

Usage:
  Single pair:
    abx.py CLIP_A CLIP_B [--trials 8] [--port 8765] [--open]
  Multiple pairs:
    abx.py --pair "Label|clip_a|clip_b" ... [--trials 8] [--port 8765] [--open]
"""
import argparse
import hashlib
import http.server
import json
import math
import os
import secrets
import socketserver
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, ".abx_cache")


def ffmpeg_exe():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def normalize_clip(src_path):
    """Encode to identical visually-lossless H.264 (CRF 14, faststart, silent)
    with unified BT.709 limited-range tags so macOS ColorSync renders A and B
    with the EXACT same gamma/tone (zero color or loading giveaway)."""
    os.makedirs(CACHE_DIR, exist_ok=True)
    abs_p = os.path.abspath(src_path)
    st = os.stat(abs_p)
    key = hashlib.md5(f"{abs_p}|{st.st_mtime_ns}|{st.st_size}|crf14_bt709_v4".encode()).hexdigest()[:12]
    out_p = os.path.join(CACHE_DIR, f"{key}.mp4")
    if os.path.isfile(out_p) and os.path.getsize(out_p) > 0:
        return out_p
    ff = ffmpeg_exe()
    tmp_p = out_p + ".tmp.mp4"
    print(f"[ABX] Preparing color-matched copy of {os.path.basename(abs_p)}...", flush=True)
    cmd = [
        ff, "-v", "error", "-y", "-i", abs_p,
        "-an",
        "-vf", "setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv,format=yuv420p",
        "-c:v", "libx264", "-crf", "14", "-preset", "fast",
        "-x264-params", "colorprim=bt709:transfer=bt709:colormatrix=bt709:fullrange=off",
        "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-movflags", "+faststart",
        tmp_p,
    ]
    subprocess.run(cmd, check=True)
    os.replace(tmp_p, out_p)
    return out_p


def binom_p_value(k, n):
    """One-tailed exact binomial p-value P(X >= k) for fair coin (p = 0.5)."""
    if n <= 0:
        return 1.0
    total = sum(math.comb(n, i) for i in range(k, n + 1))
    return total / (2 ** n)


def stop_existing_server(port):
    """If an older ABX server is running on this port, ask it to shut down cleanly."""
    try:
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/shutdown", data=b"{}", method="POST")
        with urllib.request.urlopen(req, timeout=1.5):
            pass
        time.sleep(0.25)
    except Exception:
        pass


HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Video ABX — Blind Comparison</title>
<style>
  :root {
    --bg: #0d0f12; --panel: #161920; --border: #272c36;
    --text: #e6ebf2; --muted: #8b95a5;
    --accent: #3b82f6; --accent2: #10b981; --warn: #f59e0b; --danger: #ef4444;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", Inter, sans-serif;
    background: var(--bg); color: var(--text);
    display: flex; flex-direction: column; min-height: 100vh;
  }
  header {
    display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between;
    padding: 12px 20px; border-bottom: 1px solid var(--border); background: var(--panel);
  }
  .brand { display: flex; align-items: center; gap: 12px; flex-wrap: wrap; }
  header h1 { margin: 0; font-size: 16px; font-weight: 600; letter-spacing: 0.2px; }
  select {
    background: #232834; color: var(--text); border: 1px solid var(--border);
    padding: 6px 10px; border-radius: 6px; font-size: 13px; font-weight: 500; cursor: pointer;
  }
  .mode-tabs { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
  .tab {
    background: transparent; color: var(--muted); border: 1px solid var(--border);
    padding: 6px 12px; border-radius: 6px; cursor: pointer; font-size: 13px; font-weight: 500;
  }
  .tab.active { background: var(--accent); color: #fff; border-color: var(--accent); }
  main {
    flex: 1; display: flex; flex-direction: column; align-items: center;
    padding: 16px 20px 24px; gap: 14px; max-width: 1280px; width: 100%; margin: 0 auto;
  }
  .stage {
    position: relative; width: 100%; max-width: 1120px; aspect-ratio: 16 / 9;
    background: #000; border-radius: 10px; overflow: hidden; border: 1px solid var(--border);
  }
  .stage video {
    position: absolute; inset: 0; width: 100%; height: 100%; object-fit: contain;
    opacity: 0; pointer-events: none;
  }
  .stage video.visible { opacity: 1; }
  .hud-badge {
    position: absolute; top: 14px; left: 14px; z-index: 5;
    background: rgba(13, 15, 18, 0.78); backdrop-filter: blur(8px);
    padding: 6px 12px; border-radius: 6px; border: 1px solid rgba(255,255,255,0.12);
    font-size: 14px; font-weight: 600; letter-spacing: 0.4px;
  }
  .hud-time {
    position: absolute; top: 14px; right: 14px; z-index: 5;
    background: rgba(13, 15, 18, 0.78); backdrop-filter: blur(8px);
    padding: 6px 10px; border-radius: 6px; border: 1px solid rgba(255,255,255,0.12);
    font-size: 12px; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; color: var(--muted);
  }
  .controls {
    width: 100%; max-width: 1120px; background: var(--panel);
    border: 1px solid var(--border); border-radius: 10px; padding: 14px 18px;
    display: flex; flex-direction: column; gap: 12px;
  }
  .row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; justify-content: space-between; }
  .group { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  button {
    background: #232834; color: var(--text); border: 1px solid var(--border);
    padding: 8px 14px; border-radius: 7px; cursor: pointer; font-size: 13px; font-weight: 500;
    transition: background 0.1s, border-color 0.1s;
  }
  button:hover { background: #2d3444; }
  button.active { background: var(--accent); border-color: var(--accent); color: #fff; }
  button.choice { background: #1d2c27; border-color: #265947; color: #a7f3d0; padding: 10px 18px; font-size: 14px; }
  button.choice:hover { background: var(--accent2); border-color: var(--accent2); color: #052e16; }
  button.danger { background: #361d22; border-color: #6b2630; color: #fecaca; }
  kbd {
    display: inline-block; padding: 1px 5px; font-size: 11px; margin-left: 5px;
    background: rgba(255,255,255,0.1); border-radius: 4px; font-family: ui-monospace, monospace;
  }
  .scrubber-wrap { display: flex; align-items: center; gap: 10px; width: 100%; }
  input[type=range] { flex: 1; accent-color: var(--accent); cursor: pointer; }
  .trial-status { font-size: 13px; color: var(--muted); }
  .trial-status strong { color: var(--text); }
  .results {
    width: 100%; max-width: 1120px; background: var(--panel);
    border: 1px solid var(--border); border-radius: 10px; padding: 18px 22px; display: none;
  }
  .results.show { display: block; }
  .score-big { font-size: 28px; font-weight: 700; margin: 4px 0 8px; }
  .verdict-good { color: #34d399; }
  .verdict-mid { color: #fbbf24; }
  table { width: 100%; border-collapse: collapse; margin-top: 12px; font-size: 13px; }
  th, td { text-align: left; padding: 7px 10px; border-bottom: 1px solid var(--border); }
  th { color: var(--muted); font-weight: 500; }
  .ok { color: #34d399; font-weight: 600; }
  .miss { color: #f87171; font-weight: 600; }
  .hint { font-size: 12px; color: var(--muted); }
  .stopped-banner {
    display: none; margin: 40px auto; padding: 24px 32px; background: var(--panel);
    border: 1px solid var(--border); border-radius: 10px; text-align: center; max-width: 480px;
  }
</style>
</head>
<body>
<header>
  <div class="brand">
    <h1>Video ABX</h1>
    <select id="pairSelect" onchange="onPairChange()"></select>
  </div>
  <div class="mode-tabs">
    <button id="modeBlindAB" class="tab active" onclick="setMode('blind_ab')">Blind A/B (Pick Better)</button>
    <button id="modeABX" class="tab" onclick="setMode('abx')">Classic ABX (Match X)</button>
    <span class="hint" style="margin-left:6px;">Trials: __TRIALS__</span>
    <button class="danger" style="padding:6px 10px; font-size:12px;" onclick="quitServer()">Quit</button>
  </div>
</header>

<div class="stopped-banner" id="stoppedBanner">
  <h2 style="margin:0 0 8px;">Video ABX Server Stopped</h2>
  <p class="hint" style="margin:0;">You can close this browser tab now.</p>
</div>

<main id="mainArea">
  <div class="stage" id="stage">
    <video id="vid0" preload="auto" muted playsinline></video>
    <video id="vid1" preload="auto" muted playsinline></video>
    <div class="hud-badge" id="hudBadge">Loading...</div>
    <div class="hud-time" id="hudTime">0.00s / 0.00s</div>
  </div>

  <div class="controls">
    <div class="scrubber-wrap">
      <button id="btnPlay" onclick="togglePlay()">Play <kbd>Space</kbd></button>
      <button onclick="restart()">Restart <kbd>R</kbd></button>
      <input id="scrub" type="range" min="0" max="1000" value="0" step="1" oninput="onScrub(this.value)" />
      <button id="btnIn" onclick="setLoopIn()">Loop In <kbd>I</kbd></button>
      <button id="btnOut" onclick="setLoopOut()">Loop Out <kbd>O</kbd></button>
      <button onclick="clearLoop()">Clear <kbd>C</kbd></button>
      <button onclick="toggleFS()">Fullscreen <kbd>F</kbd></button>
    </div>

    <div class="row">
      <div class="group" id="switchGroup"></div>
      <div class="trial-status" id="trialStatus">Trial <strong>1</strong> of __TRIALS__</div>
    </div>

    <div class="row" style="border-top: 1px solid var(--border); padding-top: 12px;">
      <div class="group" id="voteGroup"></div>
      <div class="group">
        <button class="danger" onclick="resetTest()">New Randomized Test</button>
      </div>
    </div>

    <div class="hint" id="modeHint"></div>
  </div>

  <div class="results" id="resultsBox"></div>
</main>

<script>
const TOTAL_TRIALS = __TRIALS__;
const PAIRS = __PAIRS_JSON__;
const v0 = document.getElementById("vid0");
const v1 = document.getElementById("vid1");
const pairSelect = document.getElementById("pairSelect");
const hudBadge = document.getElementById("hudBadge");
const hudTime = document.getElementById("hudTime");
const scrub = document.getElementById("scrub");
const btnPlay = document.getElementById("btnPlay");
const switchGroup = document.getElementById("switchGroup");
const voteGroup = document.getElementById("voteGroup");
const trialStatus = document.getElementById("trialStatus");
const modeHint = document.getElementById("modeHint");
const resultsBox = document.getElementById("resultsBox");

PAIRS.forEach((p, idx) => {
  const opt = document.createElement("option");
  opt.value = idx;
  opt.textContent = p.label;
  pairSelect.appendChild(opt);
});
if (PAIRS.length <= 1) pairSelect.style.display = "none";

let pairIdx = 0;
let session = null;
let mode = "blind_ab";
let trialIdx = 0;
let activeSlot = "1";
let votes = [];
let loopIn = null;
let loopOut = null;
let duration = 0;

function curPair() { return PAIRS[pairIdx] || { label: "", tag_a: "Clip A", tag_b: "Clip B" }; }

function onPairChange() {
  pairIdx = parseInt(pairSelect.value, 10) || 0;
  clearLoop();
  resetTest();
}

function activeVideo() {
  if (!session) return v0;
  const trial = session.trials[trialIdx];
  const which = (mode === "blind_ab")
    ? (activeSlot === "1" ? trial.slot1 : trial.slot2)
    : (activeSlot === "A" ? session.abx_a : (activeSlot === "B" ? session.abx_b : trial.x));
  return which === 0 ? v0 : v1;
}

function inactiveVideo() { return activeVideo() === v0 ? v1 : v0; }

function syncShow() {
  const av = activeVideo();
  const iv = inactiveVideo();
  if (Math.abs(iv.currentTime - av.currentTime) > 0.025) av.currentTime = iv.currentTime;
  v0.classList.toggle("visible", av === v0);
  v1.classList.toggle("visible", av === v1);
  hudBadge.textContent = (mode === "blind_ab") ? ("NOW PLAYING: CLIP " + activeSlot) : ("NOW PLAYING: " + activeSlot);
  updateSwitchButtons();
}

function switchTo(slot) {
  const prev = activeVideo();
  const t = prev.currentTime;
  const playing = !prev.paused;
  activeSlot = slot;
  const next = activeVideo();
  if (Math.abs(next.currentTime - t) > 0.02) next.currentTime = t;
  v0.classList.toggle("visible", next === v0);
  v1.classList.toggle("visible", next === v1);
  if (playing) { v0.play().catch(()=>{}); v1.play().catch(()=>{}); }
  hudBadge.textContent = (mode === "blind_ab") ? ("NOW PLAYING: CLIP " + slot) : ("NOW PLAYING: " + slot);
  updateSwitchButtons();
}

function togglePlay() {
  if (v0.paused) {
    v1.currentTime = v0.currentTime;
    v0.play().catch(()=>{});
    v1.play().catch(()=>{});
    btnPlay.innerHTML = 'Pause <kbd>Space</kbd>';
  } else {
    v0.pause(); v1.pause();
    btnPlay.innerHTML = 'Play <kbd>Space</kbd>';
  }
}

function restart() {
  const start = loopIn !== null ? loopIn : 0;
  v0.currentTime = start;
  v1.currentTime = start;
  if (v0.paused) togglePlay();
}

function onScrub(val) {
  if (!duration) return;
  const t = (val / 1000) * duration;
  v0.currentTime = t;
  v1.currentTime = t;
}

function setLoopIn() {
  loopIn = v0.currentTime;
  if (loopOut !== null && loopOut <= loopIn + 0.2) loopOut = null;
  updateLoopButtons();
}
function setLoopOut() {
  loopOut = v0.currentTime;
  if (loopIn !== null && loopOut <= loopIn + 0.2) loopIn = 0;
  updateLoopButtons();
}
function clearLoop() { loopIn = null; loopOut = null; updateLoopButtons(); }

function updateLoopButtons() {
  document.getElementById("btnIn").innerHTML = loopIn !== null
    ? `In: ${loopIn.toFixed(1)}s <kbd>I</kbd>` : 'Loop In <kbd>I</kbd>';
  document.getElementById("btnOut").innerHTML = loopOut !== null
    ? `Out: ${loopOut.toFixed(1)}s <kbd>O</kbd>` : 'Loop Out <kbd>O</kbd>';
}

function toggleFS() {
  const st = document.getElementById("stage");
  if (!document.fullscreenElement) st.requestFullscreen().catch(()=>{});
  else document.exitFullscreen().catch(()=>{});
}

function updateSwitchButtons() {
  document.querySelectorAll("#switchGroup button").forEach(b => {
    b.classList.toggle("active", b.dataset.slot === activeSlot);
  });
}

function renderModeUI() {
  const pr = curPair();
  document.getElementById("modeBlindAB").classList.toggle("active", mode === "blind_ab");
  document.getElementById("modeABX").classList.toggle("active", mode === "abx");
  if (mode === "blind_ab") {
    switchGroup.innerHTML = `
      <button data-slot="1" onclick="switchTo('1')">Watch Clip 1 <kbd>1</kbd></button>
      <button data-slot="2" onclick="switchTo('2')">Watch Clip 2 <kbd>2</kbd></button>
    `;
    voteGroup.innerHTML = `
      <button class="choice" onclick="submitVote('1')">Clip 1 is smoother / better</button>
      <button class="choice" onclick="submitVote('2')">Clip 2 is smoother / better</button>
    `;
    modeHint.textContent = "Blind A/B (color & gamma matched): Every trial randomly assigns the two clips to Clip 1 and Clip 2. Flip freely with 1 & 2, then pick which looks better.";
  } else {
    switchGroup.innerHTML = `
      <button data-slot="A" onclick="switchTo('A')">Ref A (${pr.tag_a}) <kbd>1</kbd></button>
      <button data-slot="B" onclick="switchTo('B')">Ref B (${pr.tag_b}) <kbd>2</kbd></button>
      <button data-slot="X" onclick="switchTo('X')">Mystery X <kbd>3</kbd></button>
    `;
    voteGroup.innerHTML = `
      <button class="choice" onclick="submitVote('A')">X is A (${pr.tag_a})</button>
      <button class="choice" onclick="submitVote('B')">X is B (${pr.tag_b})</button>
    `;
    modeHint.textContent = "Classic ABX (color & gamma matched): Flip instantly with 1 / 2 / 3 and match Mystery X to Ref A or Ref B.";
  }
  updateSwitchButtons();
}

function setMode(m) {
  if (mode === m) return;
  mode = m;
  resetTest();
}

async function submitVote(choice) {
  votes.push({ trial: trialIdx + 1, choice });
  if (trialIdx + 1 < TOTAL_TRIALS) {
    trialIdx++;
    activeSlot = (mode === "blind_ab") ? "1" : "X";
    trialStatus.innerHTML = `Trial <strong>${trialIdx + 1}</strong> of ${TOTAL_TRIALS}`;
    restart();
    syncShow();
  } else {
    v0.pause(); v1.pause();
    btnPlay.innerHTML = 'Play <kbd>Space</kbd>';
    trialStatus.innerHTML = `<strong>Complete!</strong> (${TOTAL_TRIALS} / ${TOTAL_TRIALS})`;
    const resp = await fetch("/api/score", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ session_id: session.session_id, mode, votes }),
    });
    const data = await resp.json();
    showResults(data);
  }
}

function showResults(data) {
  const verdictClass = data.p_value < 0.05 ? "verdict-good" : "verdict-mid";
  const rows = data.details.map(d => `
    <tr>
      <td>#${d.trial}</td>
      <td>${d.picked_label}</td>
      <td>${d.target_label}</td>
      <td class="${d.correct ? 'ok' : 'miss'}">${d.correct ? '✓ ' + d.badge_ok : '· ' + d.badge_alt}</td>
    </tr>
  `).join("");
  resultsBox.innerHTML = `
    <div style="display:flex; justify-content:space-between; align-items:baseline; flex-wrap:wrap; gap:12px;">
      <div>
        <div class="hint">${data.pair_label} · ${data.mode_label}</div>
        <div class="score-big ${verdictClass}">${data.headline} &nbsp;·&nbsp; p = ${data.p_value_str}</div>
        <div><strong>${data.verdict}</strong></div>
      </div>
      <div class="hint" style="text-align:right;">
        <div><strong>A (${data.tag_a}):</strong> ${data.name_a}</div>
        <div><strong>B (${data.tag_b}):</strong> ${data.name_b}</div>
      </div>
    </div>
    <table>
      <thead><tr><th>Trial</th><th>Your Pick</th><th>Reference</th><th>Result</th></tr></thead>
      <tbody>${rows}</tbody>
    </table>
  `;
  resultsBox.classList.add("show");
  resultsBox.scrollIntoView({ behavior: "smooth" });
}

async function resetTest() {
  resultsBox.classList.remove("show");
  v0.pause(); v1.pause();
  btnPlay.innerHTML = 'Play <kbd>Space</kbd>';
  votes = [];
  trialIdx = 0;
  activeSlot = (mode === "blind_ab") ? "1" : "X";
  renderModeUI();
  trialStatus.innerHTML = `Trial <strong>1</strong> of ${TOTAL_TRIALS}`;
  hudBadge.textContent = "Loading...";
  const resp = await fetch(`/api/new_session?pair=${pairIdx}&trials=${TOTAL_TRIALS}`);
  session = await resp.json();
  v0.src = "/video/" + session.tok0;
  v1.src = "/video/" + session.tok1;
  v0.load(); v1.load();
  await Promise.all([
    new Promise(r => v0.onloadedmetadata = r),
    new Promise(r => v1.onloadedmetadata = r),
  ]);
  duration = Math.min(v0.duration || 0, v1.duration || 0);
  v0.currentTime = loopIn !== null ? loopIn : 0;
  v1.currentTime = v0.currentTime;
  syncShow();
}

async function quitServer() {
  v0.pause(); v1.pause();
  try { await fetch("/api/shutdown", { method: "POST", body: "{}" }); } catch (e) {}
  document.getElementById("mainArea").style.display = "none";
  document.getElementById("stoppedBanner").style.display = "block";
}

function tick() {
  if (duration > 0) {
    const t = v0.currentTime;
    const end = loopOut !== null ? loopOut : duration - 0.04;
    const start = loopIn !== null ? loopIn : 0;
    if (!v0.paused && t >= end) {
      v0.currentTime = start;
      v1.currentTime = start;
    } else if (!v0.paused && Math.abs(v1.currentTime - t) > 0.04) {
      v1.currentTime = t;
    }
    scrub.value = Math.round((t / duration) * 1000);
    hudTime.textContent = `${t.toFixed(2)}s / ${duration.toFixed(2)}s`;
  }
  requestAnimationFrame(tick);
}

window.addEventListener("keydown", e => {
  if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT") return;
  const k = e.key.toLowerCase();
  if (e.code === "Space") { e.preventDefault(); togglePlay(); }
  else if (k === "1") switchTo(mode === "blind_ab" ? "1" : "A");
  else if (k === "2") switchTo(mode === "blind_ab" ? "2" : "B");
  else if (k === "3" && mode === "abx") switchTo("X");
  else if (k === "r") restart();
  else if (k === "i") setLoopIn();
  else if (k === "o") setLoopOut();
  else if (k === "c") clearLoop();
  else if (k === "f") toggleFS();
});

resetTest();
requestAnimationFrame(tick);
</script>
</body>
</html>
"""


def run_server(pairs, trials, port, auto_open=False):
    stop_existing_server(port)
    prepared = []
    for label, clip_a, clip_b in pairs:
        na, nb = os.path.basename(clip_a), os.path.basename(clip_b)
        is_er_pair = nb.endswith(("_ER.mov", "_ER2.mov")) and not na.endswith(("_ER.mov", "_ER2.mov"))
        prepared.append({
            "label": label,
            "norm_a": normalize_clip(clip_a),
            "norm_b": normalize_clip(clip_b),
            "name_a": na,
            "name_b": nb,
            "tag_a": "Unprocessed" if is_er_pair else "Clip A",
            "tag_b": "Even Reel" if is_er_pair else "Clip B",
            "is_er_pair": is_er_pair,
        })

    pairs_meta = [{"label": p["label"], "tag_a": p["tag_a"], "tag_b": p["tag_b"]} for p in prepared]
    sessions = {}
    token_map = {}

    class ReusableTCPServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
        allow_reuse_address = True
        daemon_threads = True

    httpd_ref = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def send_json(self, obj, code=200):
            body = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/" or self.path.startswith("/?"):
                html = (HTML_TEMPLATE
                        .replace("__TRIALS__", str(trials))
                        .replace("__PAIRS_JSON__", json.dumps(pairs_meta))
                        .encode("utf-8"))
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if self.path.startswith("/api/new_session"):
                pidx = 0
                if "pair=" in self.path:
                    try:
                        pidx = int(self.path.split("pair=", 1)[1].split("&", 1)[0])
                    except ValueError:
                        pidx = 0
                pidx = max(0, min(pidx, len(prepared) - 1))
                pr = prepared[pidx]

                sid = secrets.token_hex(8)
                swap = secrets.randbelow(2) == 1
                files = [pr["norm_b"], pr["norm_a"]] if swap else [pr["norm_a"], pr["norm_b"]]
                idx_a = 1 if swap else 0
                idx_b = 0 if swap else 1
                tok0, tok1 = secrets.token_hex(8), secrets.token_hex(8)
                token_map[tok0] = files[0]
                token_map[tok1] = files[1]

                tlist = []
                for _ in range(trials):
                    s1 = secrets.randbelow(2)
                    s2 = 1 - s1
                    x = secrets.randbelow(2)
                    tlist.append({"slot1": s1, "slot2": s2, "x": x})

                sessions[sid] = {"pair": pr, "idx_a": idx_a, "idx_b": idx_b, "trials": tlist}
                self.send_json({
                    "session_id": sid,
                    "tok0": tok0,
                    "tok1": tok1,
                    "abx_a": idx_a,
                    "abx_b": idx_b,
                    "trials": tlist,
                })
                return

            if self.path.startswith("/video/"):
                tok = self.path.split("/video/", 1)[1].split("?", 1)[0]
                fpath = token_map.get(tok)
                if not fpath or not os.path.isfile(fpath):
                    self.send_error(404)
                    return
                size = os.path.getsize(fpath)
                rng = self.headers.get("Range")
                start, end = 0, size - 1
                status = 200
                if rng and rng.startswith("bytes="):
                    parts = rng[6:].split("-")
                    if parts[0]:
                        start = int(parts[0])
                    if len(parts) > 1 and parts[1]:
                        end = min(int(parts[1]), size - 1)
                    status = 206
                length = end - start + 1
                self.send_response(status)
                self.send_header("Content-Type", "video/mp4")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(length))
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.end_headers()
                with open(fpath, "rb") as f:
                    f.seek(start)
                    rem = length
                    while rem > 0:
                        chunk = f.read(min(262144, rem))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        rem -= len(chunk)
                return

            self.send_error(404)

        def do_POST(self):
            if self.path == "/api/shutdown":
                self.send_json({"ok": True})
                if httpd_ref:
                    threading.Thread(target=httpd_ref[0].shutdown, daemon=True).start()
                return

            if self.path == "/api/score":
                nbytes = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(nbytes).decode("utf-8"))
                sess = sessions.get(payload.get("session_id"))
                if not sess:
                    self.send_json({"error": "unknown session"}, 400)
                    return
                pr = sess["pair"]
                mode = payload.get("mode", "blind_ab")
                votes = payload.get("votes", [])
                idx_a, idx_b = sess["idx_a"], sess["idx_b"]
                tag_a, tag_b = pr["tag_a"], pr["tag_b"]
                details = []
                correct = 0
                for v in votes:
                    ti = int(v["trial"]) - 1
                    tr = sess["trials"][ti]
                    ch = v["choice"]
                    if mode == "blind_ab":
                        picked_idx = tr["slot1"] if ch == "1" else tr["slot2"]
                        ok = (picked_idx == idx_b)
                        picked_lbl = f"Clip {ch} (" + (tag_b if picked_idx == idx_b else tag_a) + ")"
                        target_slot = "1" if tr["slot1"] == idx_b else "2"
                        target_lbl = f"Clip {target_slot} ({tag_b})"
                        badge_ok = "Picked " + tag_b
                        badge_alt = "Picked " + tag_a
                    else:
                        actual = "A" if tr["x"] == idx_a else "B"
                        ok = (ch == actual)
                        picked_lbl = f"X = {ch}"
                        target_lbl = f"X = {actual} (" + (tag_a if actual == "A" else tag_b) + ")"
                        badge_ok = "Correct"
                        badge_alt = "Miss"
                    if ok:
                        correct += 1
                    details.append({"trial": ti + 1, "picked_label": picked_lbl, "target_label": target_lbl,
                                    "correct": ok, "badge_ok": badge_ok, "badge_alt": badge_alt})
                n = len(details)
                if mode == "blind_ab" and not pr["is_er_pair"]:
                    # Preference test between two arbitrary clips: report winner & two-sided p
                    maj = max(correct, n - correct)
                    winner = tag_b if correct >= n - correct else tag_a
                    pv = min(1.0, 2.0 * binom_p_value(maj, n))
                    headline = f"{winner}: {maj} / {n} ({round(100.0 * maj / max(n, 1), 1)}%)"
                    verdict = (f"Statistically consistent preference for {winner}!"
                               if pv < 0.05 else "No statistically significant preference on this run.")
                else:
                    pv = binom_p_value(correct, n)
                    headline = f"{correct} / {n} ({round(100.0 * correct / max(n, 1), 1)}%)"
                    if pv < 0.01:
                        verdict = "Statistically rock-solid — unmistakable visual difference (not placebo!)."
                    elif pv < 0.05:
                        verdict = "Statistically significant (p < 0.05) — you genuinely see the difference!"
                    elif pv < 0.15:
                        verdict = "Strong trend — try looping a tricky spot or more trials."
                    else:
                        verdict = "Indistinguishable from chance on this run."
                self.send_json({
                    "pair_label": pr["label"],
                    "mode_label": "Blind A/B" if mode == "blind_ab" else "Classic ABX",
                    "headline": headline,
                    "correct": correct,
                    "total": n,
                    "p_value": pv,
                    "p_value_str": f"{pv:.4f}",
                    "verdict": verdict,
                    "tag_a": tag_a,
                    "tag_b": tag_b,
                    "name_a": pr["name_a"],
                    "name_b": pr["name_b"],
                    "details": details,
                })
                return
            self.send_error(404)

    url = f"http://127.0.0.1:{port}"
    print(f"[ABX] Ready on {url}  ({len(prepared)} pairs, {trials} trials)", flush=True)
    with ReusableTCPServer(("127.0.0.1", port), Handler) as httpd:
        httpd_ref.append(httpd)
        if auto_open:
            threading.Timer(0.25, lambda: webbrowser.open(url)).start()
        httpd.serve_forever()


def main():
    ap = argparse.ArgumentParser(description="Local zero-tell Video ABX blind tester")
    ap.add_argument("clips", nargs="*", help="Optional single pair: CLIP_A CLIP_B")
    ap.add_argument("--pair", action="append", default=[], help="Pair spec: 'Label|clip_a|clip_b'")
    ap.add_argument("--trials", type=int, default=8)
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--open", action="store_true", help="Open in default browser once ready")
    a = ap.parse_args()

    pairs = []
    for spec in a.pair:
        parts = spec.split("|")
        if len(parts) != 3:
            sys.exit(f"Invalid --pair format (expected Label|clip_a|clip_b): {spec}")
        pairs.append((parts[0], parts[1], parts[2]))
    if len(a.clips) == 2:
        pairs.append((f"{os.path.basename(a.clips[0])} vs {os.path.basename(a.clips[1])}", a.clips[0], a.clips[1]))
    elif len(a.clips) not in (0, 2):
        sys.exit("Pass either two positional clips (CLIP_A CLIP_B) or one or more --pair specs.")
    if not pairs:
        sys.exit("Provide at least one clip pair.")
    run_server(pairs, a.trials, a.port, auto_open=a.open)


if __name__ == "__main__":
    main()

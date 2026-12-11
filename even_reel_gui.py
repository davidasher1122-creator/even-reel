#!/usr/bin/env python3
"""Even Reel — cross-platform desktop app (macOS + Windows).

One window that does what the SwiftUI Even Reel.app and the Video ABX droplet do:
  * Smooth tab: drag & drop clips or folders, queue them through engine.py,
    live progress, cancel / retry, reveal output, ABX a fixed clip.
  * Video ABX tab: pick or drop Clip A and Clip B, then open the existing
    browser ABX tester (abx.py).

Run:  python even_reel_gui.py [clips or folders...]
Needs: PySide6 (pip install PySide6) plus the engine requirements.
"""

import json
import os
import signal
import socket
import subprocess
import sys
import threading

from PySide6.QtCore import QObject, Qt, QUrl, Signal
from PySide6.QtGui import QAction, QColor, QDesktopServices, QKeySequence, QPalette
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QMainWindow, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSpinBox,
    QStackedWidget, QTabWidget, QVBoxLayout, QWidget,
)

APP_NAME = "Even Reel"
IS_WIN = sys.platform.startswith("win")
IS_MAC = sys.platform == "darwin"
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi"}
ER_SUFFIXES = ("_ER.mov", "_ER2.mov", "_ER.mp4")
EVENT_PREFIX = "EVENREEL_EVENT:"


# ----------------------------------------------------------------------------- paths

def _find_home():
    """Folder holding engine.py / abx.py: next to this file, else ~/EvenReel."""
    here = os.path.dirname(os.path.abspath(__file__))
    if os.path.isfile(os.path.join(here, "engine.py")):
        return here
    return os.path.join(os.path.expanduser("~"), "EvenReel")


HOME = _find_home()
ENGINE = os.path.join(HOME, "engine.py")
ABX = os.path.join(HOME, "abx.py")
LOG = os.path.join(HOME, "last_run.txt")
VT_BIN = os.path.join(HOME, "vt", "evenreel-vt")


def _python():
    """Prefer the Even Reel venv's Python, else the one running this app."""
    cands = [os.path.join(HOME, "venv", "Scripts", "python.exe"),
             os.path.join(HOME, "venv", "bin", "python")]
    for c in cands:
        if os.path.isfile(c):
            return c
    return sys.executable


PYTHON = _python()
# Hide console windows for child processes on Windows.
NO_WINDOW = 0x08000000 if IS_WIN else 0


def short_path(p):
    home = os.path.expanduser("~")
    return "~" + p[len(home):] if p.startswith(home) else p


def is_er_output(p):
    return p.endswith(ER_SUFFIXES)


def expand_video_paths(paths):
    """Files and folders -> unique video files, skipping our own _ER outputs."""
    out, seen = [], set()

    def add(p):
        p = os.path.normpath(os.path.abspath(p))
        if p in seen or os.path.splitext(p)[1].lower() not in VIDEO_EXTS or is_er_output(p):
            return
        seen.add(p)
        out.append(p)

    for p in paths:
        if os.path.isdir(p):
            for root, dirs, files in os.walk(p):
                dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d != "Even Reel")
                for f in sorted(files):
                    if not f.startswith("."):
                        add(os.path.join(root, f))
        elif os.path.isfile(p):
            add(p)
    return out


def reveal_in_file_manager(path):
    if os.path.exists(path):
        if IS_MAC:
            subprocess.Popen(["open", "-R", path])
            return
        if IS_WIN:
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
            return
    folder = path if os.path.isdir(path) else os.path.dirname(path)
    QDesktopServices.openUrl(QUrl.fromLocalFile(folder))


FILE_MANAGER = "Finder" if IS_MAC else ("Explorer" if IS_WIN else "File Manager")


def free_port(preferred=8765):
    for port in [preferred] + list(range(preferred + 1, preferred + 50)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return preferred


def spawn(cmd, capture=False):
    """Start a child in its own process group so Cancel can stop the whole tree."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    kw = dict(cwd=HOME if os.path.isdir(HOME) else None, stdin=subprocess.DEVNULL, env=env)
    if capture:
        kw.update(stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                  encoding="utf-8", errors="replace", bufsize=1)
    else:
        kw.update(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if IS_WIN:
        kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | NO_WINDOW
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(cmd, **kw)


def kill_tree(proc):
    if proc is None or proc.poll() is not None:
        return
    try:
        if IS_WIN:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           creationflags=NO_WINDOW)
        else:
            os.killpg(proc.pid, signal.SIGTERM)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


# ----------------------------------------------------------------------------- model

class Clip:
    _next = 0

    def __init__(self, path):
        Clip._next += 1
        self.id = Clip._next
        self.path = path
        self.name = os.path.basename(path)
        self.meta = ""
        self.summary = ""
        self.status = "queued"  # queued analyzing smoothing fixed clean failed cancelled
        self.done = 0
        self.total = 0
        self.stage = ""
        self.output = ""
        self.seconds = 0.0
        self.unwrapped = False
        self.error = ""

    @property
    def active(self):
        return self.status in ("analyzing", "smoothing")

    @property
    def finished(self):
        return self.status in ("fixed", "clean", "failed", "cancelled")


class EngineRunner(QObject):
    """Runs engine.py for one clip on a background thread and reports events."""
    event = Signal(int, dict)
    finished = Signal(int, int, str)  # clip id, exit code, stderr tail

    def __init__(self):
        super().__init__()
        self.proc = None

    def start(self, clip, codec, out_dir):
        cmd = [PYTHON, "-u", ENGINE, clip.path, "--codec", codec, "--log", LOG,
               "--events", "--no-notify"]
        if out_dir:
            cmd += ["--out", out_dir]
        threading.Thread(target=self._run, args=(clip.id, cmd), daemon=True).start()

    def _run(self, cid, cmd):
        err_lines = []
        try:
            self.proc = spawn(cmd, capture=True)
        except Exception as e:
            self.finished.emit(cid, -1, str(e))
            return
        t = threading.Thread(target=lambda: err_lines.extend(self.proc.stderr), daemon=True)
        t.start()
        for line in self.proc.stdout:
            line = line.strip()
            if line.startswith(EVENT_PREFIX):
                try:
                    self.event.emit(cid, json.loads(line[len(EVENT_PREFIX):]))
                except ValueError:
                    pass
        code = self.proc.wait()
        t.join(timeout=2)
        self.finished.emit(cid, code, "".join(err_lines).strip()[-220:])

    def cancel(self):
        kill_tree(self.proc)


# ----------------------------------------------------------------------------- widgets

def small_btn(text, primary=False):
    b = QPushButton(text)
    b.setCursor(Qt.PointingHandCursor)
    b.setProperty("primary", primary)
    return b


class ClipRow(QFrame):
    def __init__(self, clip, win):
        super().__init__()
        self.clip, self.win = clip, win
        self.setObjectName("row")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 10, 14, 10)
        top = QHBoxLayout()
        self.icon = QLabel()
        self.icon.setFixedWidth(22)
        top.addWidget(self.icon)
        text = QVBoxLayout()
        text.setSpacing(2)
        name_line = QHBoxLayout()
        self.name = QLabel(clip.name)
        self.name.setObjectName("clipname")
        self.meta = QLabel()
        self.meta.setObjectName("mono")
        name_line.addWidget(self.name)
        name_line.addWidget(self.meta)
        name_line.addStretch()
        text.addLayout(name_line)
        self.sub = QLabel()
        self.sub.setObjectName("sub")
        self.sub.setWordWrap(True)
        self.sub2 = QLabel()
        self.sub2.setObjectName("mono")
        text.addWidget(self.sub)
        text.addWidget(self.sub2)
        top.addLayout(text, 1)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(6)
        top.addLayout(self.actions)
        lay.addLayout(top)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.bar.setFixedHeight(5)
        lay.addWidget(self.bar)
        self.refresh()

    def _set_actions(self, buttons):
        while self.actions.count():
            w = self.actions.takeAt(0).widget()
            if w:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        for b in buttons:
            self.actions.addWidget(b)

    def refresh(self):
        c, w = self.clip, self.win
        self.meta.setText(c.meta)
        icons = {"queued": ("◷", "#8a8f98"), "analyzing": ("◌", "#4ea1ff"), "smoothing": ("◌", "#4ea1ff"),
                 "fixed": ("✔", "#3fcf6e"), "clean": ("✦", "#38c7c0"), "failed": ("⚠", "#ff5c5c"),
                 "cancelled": ("✕", "#8a8f98")}
        sym, col = icons[c.status]
        self.icon.setText(f"<span style='color:{col};font-size:15px'>{sym}</span>")
        border = {"fixed": "rgba(63,207,110,0.35)", "clean": "rgba(56,199,192,0.3)",
                  "failed": "rgba(255,92,92,0.45)", "analyzing": "rgba(78,161,255,0.5)",
                  "smoothing": "rgba(78,161,255,0.5)"}.get(c.status, "rgba(255,255,255,0.08)")
        self.setStyleSheet(f"#row {{ border: 1px solid {border}; }}")
        self.sub2.hide()
        self.bar.setVisible(c.active)
        self.sub.setStyleSheet("")

        if c.status == "queued":
            self.sub.setText("Queued…")
            rm = small_btn("✕")
            rm.clicked.connect(lambda: w.remove_clip(c.id))
            self._set_actions([rm])
        elif c.status == "analyzing":
            self.sub.setText("Analyzing motion & frame cadence…")
            self.bar.setRange(0, 0)
            self._cancel_btn()
        elif c.status == "smoothing":
            if c.stage == "mux":
                label = "Muxing bit-exact audio…"
            elif c.stage == "unwrap":
                label = f"Lossless 25→24 unwrap ({c.done}/{c.total})…"
            else:
                label = f"Smoothing ({c.done} / {c.total})…"
            self.sub.setText(f"{label} · {c.summary}" if c.summary else label)
            self.bar.setRange(0, max(1, c.total))
            self.bar.setValue(c.done)
            self._cancel_btn()
        elif c.status == "fixed":
            tag = "Lossless 24 fps unwrap" if c.unwrapped else (c.summary or "Smoothed")
            self.sub.setText(f"Fixed in {c.seconds:.1f}s · {tag}")
            self.sub.setStyleSheet("color:#3fcf6e;")
            self.sub2.setText("Saved to: " + short_path(c.output))
            self.sub2.show()
            rev = small_btn(f"Reveal in {FILE_MANAGER}", primary=True)
            rev.clicked.connect(lambda: reveal_in_file_manager(c.output))
            abx = small_btn("ABX")
            abx.setToolTip("Open Original vs. Fixed in the browser ABX tester")
            abx.clicked.connect(lambda: w.launch_abx(c.path, c.output, 6))
            self._set_actions([rev, abx])
        elif c.status == "clean":
            self.sub.setText("Already clean — skipped (no file written)")
            self.sub.setStyleSheet("color:#38c7c0;")
            rm = small_btn("✕")
            rm.clicked.connect(lambda: w.remove_clip(c.id))
            self._set_actions([rm])
        elif c.status in ("failed", "cancelled"):
            if c.status == "failed":
                self.sub.setText("Failed: " + c.error)
                self.sub.setStyleSheet("color:#ff7a7a;")
            else:
                self.sub.setText("Cancelled")
            retry = small_btn("Retry")
            retry.clicked.connect(lambda: w.retry_clip(c.id))
            rm = small_btn("✕")
            rm.clicked.connect(lambda: w.remove_clip(c.id))
            self._set_actions([retry, rm])

    def _cancel_btn(self):
        if self.actions.count() == 1 and self.actions.itemAt(0).widget().text() == "Cancel":
            return
        b = small_btn("Cancel")
        b.clicked.connect(self.win.cancel_active)
        self._set_actions([b])


class DropFrame(QFrame):
    """A frame that accepts dropped files and shows a dashed highlight while hovering."""
    dropped = Signal(list)

    def __init__(self):
        super().__init__()
        self.setAcceptDrops(True)
        self.setProperty("hover", False)

    def _paths(self, e):
        return [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]

    def _hover(self, on):
        self.setProperty("hover", on)
        self.style().unpolish(self)
        self.style().polish(self)

    def dragEnterEvent(self, e):
        if self._paths(e):
            e.acceptProposedAction()
            self._hover(True)

    def dragLeaveEvent(self, e):
        self._hover(False)

    def dropEvent(self, e):
        self._hover(False)
        paths = self._paths(e)
        if paths:
            e.acceptProposedAction()
            self.dropped.emit(paths)


# ----------------------------------------------------------------------------- smooth tab

class SmoothTab(DropFrame):
    def __init__(self, win):
        super().__init__()
        self.win = win
        self.setObjectName("smooth")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # Output bar
        ob = QHBoxLayout()
        ob.setContentsMargins(18, 10, 18, 10)
        lbl = QLabel("Output:")
        lbl.setObjectName("bold")
        ob.addWidget(lbl)
        self.out_label = QLabel()
        self.out_label.setOpenExternalLinks(False)
        self.out_label.linkActivated.connect(lambda _: reveal_in_file_manager(win.out_dir))
        ob.addWidget(self.out_label, 1)
        self.reset_btn = small_btn("Reset")
        self.reset_btn.clicked.connect(lambda: win.set_out_dir(None))
        ob.addWidget(self.reset_btn)
        choose = small_btn("Choose Folder…")
        choose.clicked.connect(win.choose_out_dir)
        ob.addWidget(choose)
        lay.addLayout(ob)
        lay.addWidget(self._divider())

        # Empty drop zone vs. queue
        self.stack = QStackedWidget()
        empty = QWidget()
        el = QVBoxLayout(empty)
        el.addStretch()
        big = QLabel("Drop AI video clips or folders here")
        big.setObjectName("big")
        big.setAlignment(Qt.AlignCenter)
        el.addWidget(big)
        hint = QLabel("Even Reel finds stutters, duplicate frames and 25 fps pulldown, then writes a "
                      "smoothed copy into an \"Even Reel\" folder next to each clip.")
        hint.setObjectName("sub")
        hint.setWordWrap(True)
        hint.setAlignment(Qt.AlignCenter)
        el.addWidget(hint)
        btns = QHBoxLayout()
        btns.addStretch()
        a = small_btn("Choose Clips…", primary=True)
        a.clicked.connect(win.choose_clips)
        f = small_btn("Choose Folder…")
        f.clicked.connect(win.choose_folder)
        btns.addWidget(a)
        btns.addWidget(f)
        btns.addStretch()
        el.addSpacing(10)
        el.addLayout(btns)
        el.addStretch()
        el.setContentsMargins(60, 20, 60, 20)
        self.stack.addWidget(empty)

        queue = QWidget()
        ql = QVBoxLayout(queue)
        ql.setContentsMargins(0, 0, 0, 0)
        qh = QHBoxLayout()
        qh.setContentsMargins(18, 12, 18, 8)
        self.queue_title = QLabel("Queue")
        self.queue_title.setObjectName("bold")
        qh.addWidget(self.queue_title)
        qh.addStretch()
        a2 = small_btn("Add Clips")
        a2.clicked.connect(win.choose_clips)
        f2 = small_btn("Add Folder")
        f2.clicked.connect(win.choose_folder)
        qh.addWidget(a2)
        qh.addWidget(f2)
        ql.addLayout(qh)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        holder = QWidget()
        self.rows_lay = QVBoxLayout(holder)
        self.rows_lay.setContentsMargins(18, 0, 18, 16)
        self.rows_lay.setSpacing(8)
        self.rows_lay.addStretch()
        scroll.setWidget(holder)
        ql.addWidget(scroll, 1)
        self.stack.addWidget(queue)
        lay.addWidget(self.stack, 1)

        # Footer
        self.footer_div = self._divider()
        lay.addWidget(self.footer_div)
        self.footer = QWidget()
        fl = QHBoxLayout(self.footer)
        fl.setContentsMargins(18, 8, 18, 8)
        self.footer_text = QLabel()
        self.footer_text.setObjectName("sub")
        fl.addWidget(self.footer_text)
        fl.addStretch()
        self.open_out = small_btn("Open Output Folder")
        self.open_out.clicked.connect(win.open_output_folder)
        self.clear_btn = small_btn("Clear Finished")
        self.clear_btn.clicked.connect(win.clear_finished)
        fl.addWidget(self.open_out)
        fl.addWidget(self.clear_btn)
        lay.addWidget(self.footer)

        self.rows = {}
        self.dropped.connect(win.enqueue)

    @staticmethod
    def _divider():
        d = QFrame()
        d.setObjectName("divider")
        d.setFixedHeight(1)
        return d

    def sync(self):
        w = self.win
        if w.out_dir:
            self.out_label.setText(f"<a href='#' style='color:#4ea1ff;text-decoration:none'>"
                                   f"{short_path(w.out_dir)}</a>")
            self.out_label.setToolTip(f"Open output folder in {FILE_MANAGER}")
        else:
            self.out_label.setText("\"Even Reel\" folder next to each source clip")
            self.out_label.setToolTip("")
        self.reset_btn.setVisible(bool(w.out_dir))

        ids = {c.id for c in w.clips}
        for cid in list(self.rows):
            if cid not in ids:
                row = self.rows.pop(cid)
                row.hide()
                row.setParent(None)
                row.deleteLater()
        for c in w.clips:
            if c.id not in self.rows:
                row = ClipRow(c, w)
                self.rows[c.id] = row
                self.rows_lay.insertWidget(self.rows_lay.count() - 1, row)

        has = bool(w.clips)
        self.stack.setCurrentIndex(1 if has else 0)
        self.footer.setVisible(has)
        self.footer_div.setVisible(has)
        fixed = sum(c.status == "fixed" for c in w.clips)
        clean = sum(c.status == "clean" for c in w.clips)
        self.queue_title.setText(f"Queue · {len(w.clips)} clip{'s' if len(w.clips) != 1 else ''}")
        if w.active_id is not None:
            self.footer_text.setText("Smoothing in progress… drop more clips anytime to queue.")
        else:
            self.footer_text.setText(f"{fixed} fixed · {clean} already clean")
        self.open_out.setVisible(fixed > 0)
        self.clear_btn.setVisible(any(c.finished for c in w.clips))

    def refresh_row(self, cid):
        if cid in self.rows:
            self.rows[cid].refresh()


# ----------------------------------------------------------------------------- ABX tab

class ClipSlot(DropFrame):
    changed = Signal()

    def __init__(self, title, hint):
        super().__init__()
        self.setObjectName("slot")
        self.path = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(16, 14, 16, 14)
        t = QLabel(title)
        t.setObjectName("bold")
        lay.addWidget(t)
        h = QLabel(hint)
        h.setObjectName("sub")
        lay.addWidget(h)
        row = QHBoxLayout()
        self.field = QLineEdit()
        self.field.setPlaceholderText("Drop a video here or click Choose…")
        self.field.setReadOnly(True)
        row.addWidget(self.field, 1)
        b = small_btn("Choose…")
        b.clicked.connect(self.choose)
        row.addWidget(b)
        lay.addLayout(row)
        self.dropped.connect(lambda ps: self.set_path(ps[0]))

    def choose(self):
        exts = " ".join("*" + e for e in sorted(VIDEO_EXTS))
        p, _ = QFileDialog.getOpenFileName(self, "Choose clip", os.path.dirname(self.path),
                                           f"Video ({exts});;All files (*)")
        if p:
            self.set_path(p)

    def set_path(self, p):
        self.path = os.path.normpath(p) if p else ""
        self.field.setText(self.path)
        self.field.setToolTip(self.path)
        self.changed.emit()


class AbxTab(DropFrame):
    """Replaces the Video ABX droplet: drop 1 or 2 clips, then open the browser tester."""

    def __init__(self, win):
        super().__init__()
        self.win = win
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(12)
        title = QLabel("Blind A/B & ABX test")
        title.setObjectName("big")
        lay.addWidget(title)
        intro = QLabel("Drop two clips anywhere on this tab (or one, and it finds the matching "
                       "Even Reel copy). The test opens in your web browser with labels hidden.")
        intro.setObjectName("sub")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        self.a = ClipSlot("Clip A", "e.g. Original / Unprocessed")
        self.b = ClipSlot("Clip B", "e.g. Even Reel / Compare")
        lay.addWidget(self.a)
        lay.addWidget(self.b)
        opts = QHBoxLayout()
        opts.addWidget(QLabel("Trials:"))
        self.trials = QSpinBox()
        self.trials.setRange(2, 40)
        self.trials.setValue(8)
        opts.addWidget(self.trials)
        swap = small_btn("Swap A ⇄ B")
        swap.clicked.connect(self.swap)
        opts.addWidget(swap)
        opts.addStretch()
        self.go = small_btn("Open ABX Tester in Browser", primary=True)
        self.go.clicked.connect(self.launch)
        opts.addWidget(self.go)
        lay.addLayout(opts)
        self.status = QLabel()
        self.status.setObjectName("sub")
        self.status.setWordWrap(True)
        lay.addWidget(self.status)
        lay.addStretch()
        self.a.changed.connect(self._update)
        self.b.changed.connect(self._update)
        self.dropped.connect(self.take_drop)
        self._update()

    def take_drop(self, paths):
        vids = [p for p in paths if os.path.isfile(p)]
        if len(vids) >= 2:
            self.a.set_path(vids[0])
            self.b.set_path(vids[1])
        elif len(vids) == 1:
            sib = find_er_sibling(vids[0])
            if sib:
                self.a.set_path(vids[0])
                self.b.set_path(sib)
            elif not self.a.path:
                self.a.set_path(vids[0])
            else:
                self.b.set_path(vids[0])

    def swap(self):
        a, b = self.a.path, self.b.path
        self.a.set_path(b)
        self.b.set_path(a)

    def _update(self):
        self.go.setEnabled(bool(self.a.path and self.b.path))

    def launch(self):
        self.status.setText(self.win.launch_abx(self.a.path, self.b.path, self.trials.value()))


def find_er_sibling(path):
    """Match the Resolve script: original -> 'Even Reel/<stem>_ER.*'."""
    folder = os.path.dirname(os.path.abspath(path))
    stem = os.path.splitext(os.path.basename(path))[0]
    if is_er_output(path):
        return None
    for sub, suf in (("Even Reel", "_ER.mov"), ("Even Reel", "_ER.mp4"), ("Even Reel 2", "_ER2.mov")):
        cand = os.path.join(folder, sub, stem + suf)
        if os.path.isfile(cand):
            return cand
    return None


# ----------------------------------------------------------------------------- window

class MainWindow(QMainWindow):
    badge_ready = Signal(str)

    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(780, 580)
        self.setMinimumSize(680, 500)
        self.clips = []
        self.out_dir = None
        self.active_id = None
        self.abx_proc = None
        self.runner = EngineRunner()
        self.runner.event.connect(self.on_event)
        self.runner.finished.connect(self.on_finished)

        central = QWidget()
        cl = QVBoxLayout(central)
        cl.setContentsMargins(0, 0, 0, 0)
        cl.setSpacing(0)
        cl.addWidget(self._header())
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.smooth = SmoothTab(self)
        self.abx = AbxTab(self)
        self.tabs.addTab(self.smooth, "Smooth Clips")
        self.tabs.addTab(self.abx, "Video ABX")
        cl.addWidget(self.tabs, 1)
        self.setCentralWidget(central)
        self._menu()
        self.smooth.sync()

    def _header(self):
        w = QWidget()
        lay = QHBoxLayout(w)
        lay.setContentsMargins(18, 12, 18, 12)
        logo = QLabel("▦")
        logo.setObjectName("logo")
        logo.setAlignment(Qt.AlignCenter)
        logo.setFixedSize(34, 34)
        lay.addWidget(logo)
        t = QVBoxLayout()
        t.setSpacing(0)
        n = QLabel("Even Reel")
        n.setObjectName("title")
        s = QLabel("AI Video Cadence Smoother")
        s.setObjectName("sub")
        t.addWidget(n)
        t.addWidget(s)
        lay.addLayout(t)
        lay.addStretch()
        self.badge = QLabel("Checking engine…")
        self.badge.setObjectName("badge")
        self.badge_ready.connect(self.badge.setText)
        lay.addWidget(self.badge)
        self.codec = QComboBox()
        self.codec.addItem("ProRes 422 HQ (.mov)", "prores")
        self.codec.addItem("HEVC High Quality (.mp4)", "mp4")
        self.codec.setFixedWidth(200)
        lay.addWidget(self.codec)
        threading.Thread(target=self._check_backend, daemon=True).start()
        return w

    def _check_backend(self):
        ok = False
        if IS_MAC and os.access(VT_BIN, os.X_OK):
            try:
                out = subprocess.run([VT_BIN, "--check"], capture_output=True, text=True, timeout=10).stdout
                ok = '"supported":true' in out.replace(" ", "")
            except Exception:
                pass
        text = "Apple VideoToolbox · Local" if ok else "RIFE GPU · Local"
        dot = "#3fcf6e" if ok else "#4ea1ff"
        self.badge_ready.emit(f"<span style='color:{dot}'>●</span> {text}")

    def _menu(self):
        m = self.menuBar().addMenu("&File")
        for label, keys, fn in (("Choose Clips…", QKeySequence.Open, self.choose_clips),
                                ("Choose Folder…", QKeySequence("Ctrl+Shift+O"), self.choose_folder),
                                ("Video ABX…", QKeySequence("Ctrl+B"), lambda: self.tabs.setCurrentWidget(self.abx))):
            act = QAction(label, self)
            act.setShortcut(keys)
            act.triggered.connect(fn)
            m.addAction(act)
        m.addSeparator()
        q = QAction("Quit", self)
        q.setShortcut(QKeySequence.Quit)
        q.triggered.connect(self.close)
        m.addAction(q)

    # ---- queue actions
    def enqueue(self, paths):
        for p in expand_video_paths(paths):
            if not any(c.path == p and (c.status == "queued" or c.active) for c in self.clips):
                self.clips.append(Clip(p))
        self.tabs.setCurrentWidget(self.smooth)
        self.smooth.sync()
        self.process_next()

    def choose_clips(self):
        exts = " ".join("*" + e for e in sorted(VIDEO_EXTS))
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose AI Video Clips", "",
                                                f"Video ({exts});;All files (*)")
        if paths:
            self.enqueue(paths)

    def choose_folder(self):
        d = QFileDialog.getExistingDirectory(self, "Choose Folder of Video Clips")
        if d:
            self.enqueue([d])

    def choose_out_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Choose Output Folder", self.out_dir or "")
        if d:
            self.set_out_dir(d)

    def set_out_dir(self, d):
        self.out_dir = os.path.normpath(d) if d else None
        self.smooth.sync()

    def open_output_folder(self):
        if self.out_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(self.out_dir))
            return
        for c in reversed(self.clips):
            if c.status == "fixed":
                reveal_in_file_manager(c.output)
                return

    def clip(self, cid):
        return next((c for c in self.clips if c.id == cid), None)

    def retry_clip(self, cid):
        c = self.clip(cid)
        if c:
            c.status, c.summary, c.error = "queued", "", ""
            self.smooth.refresh_row(cid)
            self.process_next()

    def remove_clip(self, cid):
        if cid == self.active_id:
            self.cancel_active()
        self.clips = [c for c in self.clips if c.id != cid]
        self.smooth.sync()

    def clear_finished(self):
        self.clips = [c for c in self.clips if not c.finished]
        self.smooth.sync()

    def cancel_active(self):
        c = self.clip(self.active_id) if self.active_id is not None else None
        if c:
            c.status = "cancelled"
            self.smooth.refresh_row(c.id)
        self.runner.cancel()

    def process_next(self):
        if self.active_id is not None:
            return
        nxt = next((c for c in self.clips if c.status == "queued"), None)
        if not nxt:
            self.codec.setEnabled(True)
            self.smooth.sync()
            return
        if not os.path.isfile(ENGINE):
            nxt.status, nxt.error = "failed", f"engine.py not found in {HOME}"
            self.smooth.refresh_row(nxt.id)
            return
        self.active_id = nxt.id
        nxt.status = "analyzing"
        self.codec.setEnabled(False)
        self.smooth.refresh_row(nxt.id)
        self.smooth.sync()
        self.runner.start(nxt, self.codec.currentData(), self.out_dir)

    def on_event(self, cid, ev):
        c = self.clip(cid)
        if not c or c.status == "cancelled":
            return
        kind = ev.get("event")
        if kind == "clip_start":
            if ev.get("w") and ev.get("h"):
                c.meta = f"{ev['w']}×{ev['h']} · {ev.get('rate', '')} fps · {ev.get('frames', 0)}f"
        elif kind == "analyzed":
            c.unwrapped = bool(ev.get("unwrapped_24fps"))
            s = ev.get("summary", "")
            c.summary = f"{s} → lossless 24 fps unwrap" if c.unwrapped else s
            c.status, c.done, c.total = "smoothing", 0, int(ev.get("total") or 1)
            c.stage = "unwrap" if c.unwrapped else "vt"
        elif kind == "progress":
            c.status = "smoothing"
            c.done, c.total = int(ev.get("done") or 0), max(1, int(ev.get("total") or 1))
            c.stage = ev.get("stage", "vt")
        elif kind == "clip_done":
            if ev.get("summary") and not c.summary:
                c.summary = ev["summary"]
            res = ev.get("result")
            if res == "fixed" and ev.get("output"):
                c.status, c.output = "fixed", ev["output"]
                c.seconds = float(ev.get("seconds") or 0)
                c.unwrapped = bool(ev.get("unwrapped_24fps"))
            elif res == "clean":
                c.status = "clean"
            else:
                c.status, c.error = "failed", ev.get("error") or "Unknown error"
        self.smooth.refresh_row(cid)

    def on_finished(self, cid, code, err):
        c = self.clip(cid)
        if c and c.active:
            c.status = "failed"
            c.error = err or f"Process exited with code {code}"
            self.smooth.refresh_row(cid)
        self.active_id = None
        self.smooth.sync()
        self.process_next()

    # ---- ABX
    def launch_abx(self, a, b, trials):
        """Start abx.py (browser tester). Returns a status line."""
        if not (os.path.isfile(a) and os.path.isfile(b)):
            return "Both clips must exist."
        if not os.path.isfile(ABX):
            return f"abx.py not found in {HOME}"
        # Put the Even Reel output in slot B so labels read "Unprocessed" vs "Even Reel".
        if is_er_output(a) and not is_er_output(b):
            a, b = b, a
        kill_tree(self.abx_proc)  # one tester at a time
        port = free_port()
        cmd = [PYTHON, ABX, a, b, "--trials", str(trials), "--port", str(port), "--open"]
        try:
            self.abx_proc = spawn(cmd)
        except Exception as e:
            QMessageBox.warning(self, "Video ABX", f"Could not start the ABX tester:\n{e}")
            return f"Could not start: {e}"
        return (f"Preparing color-matched clips… the test opens in your browser shortly "
                f"(http://127.0.0.1:{port}).")

    def closeEvent(self, e):
        if self.active_id is not None:
            r = QMessageBox.question(self, APP_NAME, "A clip is still rendering. Cancel it and quit?")
            if r != QMessageBox.Yes:
                e.ignore()
                return
            self.cancel_active()
        kill_tree(self.abx_proc)
        e.accept()


# ----------------------------------------------------------------------------- style

STYLE = """
QWidget { font-size: 13px; }
QLabel#title { font-size: 16px; font-weight: 700; }
QLabel#big { font-size: 17px; font-weight: 600; }
QLabel#bold, QLabel#clipname { font-weight: 600; }
QLabel#sub { color: #9aa0a8; font-size: 12px; }
QLabel#mono { color: #9aa0a8; font-family: Menlo, Consolas, monospace; font-size: 11px; }
QLabel#logo { color: white; font-size: 18px; border-radius: 9px;
  background: qlineargradient(x1:0,y1:0,x2:1,y2:1, stop:0 #2f7cf6, stop:1 #35c6e0); }
QLabel#badge { color: #b8bdc4; font-size: 11px; padding: 4px 10px; border-radius: 10px;
  background: rgba(255,255,255,0.06); }
QFrame#divider { background: rgba(255,255,255,0.08); }
QFrame#row { border-radius: 10px; background: rgba(255,255,255,0.05); }
QFrame#slot { border-radius: 10px; background: rgba(255,255,255,0.04);
  border: 1px solid rgba(255,255,255,0.08); }
DropFrame[hover="true"], QFrame#slot[hover="true"] { border: 2px dashed #4ea1ff;
  background: rgba(78,161,255,0.10); }
QPushButton { padding: 5px 12px; border-radius: 6px; background: rgba(255,255,255,0.08);
  border: 1px solid rgba(255,255,255,0.12); }
QPushButton:hover { background: rgba(255,255,255,0.14); }
QPushButton:disabled { color: #666; }
QPushButton[primary="true"] { background: #2f7cf6; border-color: #2f7cf6; color: white; }
QPushButton[primary="true"]:hover { background: #4a8ff8; }
QPushButton[primary="true"]:disabled { background: #2a3b55; color: #8a95a8; }
QProgressBar { border: none; border-radius: 2px; background: rgba(255,255,255,0.08); }
QProgressBar::chunk { border-radius: 2px; background: #2f7cf6; }
QTabBar::tab { padding: 8px 18px; }
QLineEdit { padding: 5px; border-radius: 5px; background: rgba(0,0,0,0.25);
  border: 1px solid rgba(255,255,255,0.1); }
"""


def dark_palette(app):
    app.setStyle("Fusion")
    p = QPalette()
    for role, col in ((QPalette.Window, "#1e1f22"), (QPalette.WindowText, "#e6e6e6"),
                      (QPalette.Base, "#16171a"), (QPalette.AlternateBase, "#24262a"),
                      (QPalette.Text, "#e6e6e6"), (QPalette.Button, "#2a2c30"),
                      (QPalette.ButtonText, "#e6e6e6"), (QPalette.Highlight, "#2f7cf6"),
                      (QPalette.HighlightedText, "#ffffff"), (QPalette.ToolTipBase, "#2a2c30"),
                      (QPalette.ToolTipText, "#e6e6e6"), (QPalette.Link, "#4ea1ff")):
        p.setColor(role, QColor(col))
    app.setPalette(p)
    app.setStyleSheet(STYLE)


class _FileOpenApp(QApplication):
    """Handles macOS 'open with' / drag onto the Dock icon."""
    files_opened = Signal(list)

    def event(self, e):
        if e.type() == e.Type.FileOpen:
            self.files_opened.emit([e.file()])
            return True
        return super().event(e)


def main():
    if IS_WIN:
        try:  # own taskbar icon/group instead of python.exe's
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("EvenReel.App")
        except Exception:
            pass
    app = _FileOpenApp(sys.argv)
    app.setApplicationName(APP_NAME)
    dark_palette(app)
    win = MainWindow()
    app.files_opened.connect(win.enqueue)
    win.show()
    args = [a for a in sys.argv[1:] if os.path.exists(a)]
    if args:  # files dropped onto the app icon / passed on the command line
        win.enqueue(args)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

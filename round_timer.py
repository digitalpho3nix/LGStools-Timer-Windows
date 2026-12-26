#!/usr/bin/env python3
"""Round Timer - flip-clock timer and stopwatch for event screens."""
import json, math, os, re, shutil, subprocess, sys, time, wave
from array import array
from pathlib import Path

from PySide6.QtCore import Qt, QPointF, QRectF, QTimer
from PySide6.QtGui import (QColor, QFont, QFontMetricsF, QGuiApplication, QIcon, QKeySequence, QPainter,
                           QPainterPath, QShortcut)
from PySide6.QtWidgets import (QApplication, QCheckBox, QColorDialog, QComboBox, QDialog, QDialogButtonBox,
    QFontComboBox, QFormLayout, QHBoxLayout, QLabel, QLineEdit, QPushButton, QSlider, QSpinBox, QVBoxLayout,
    QWidget)

if getattr(sys, "frozen", False):  # packaged app: keep the bundle itself unchanged
    if sys.platform == "win32":
        HERE = Path(os.environ["APPDATA"]) / "Round Timer"
    else:
        HERE = Path.home() / ("Library/Application Support/Round Timer" if sys.platform == "darwin"
                              else ".config/round-timer")
    HERE.mkdir(parents=True, exist_ok=True)
else:
    HERE = Path(__file__).resolve().parent
CFG = HERE / "round-timer-settings.json"
ICON = Path(__file__).resolve().parent / "icon.png"

# ---- footer details: edit these ----
CREDITS = "Created by Chris Lane @ LGStools.com"
WEBSITE = "https://lgstools.com"
DONATE = "https://buymeacoffee.com/chrislane"

HEX = re.compile(r"#[0-9a-fA-F]{6}")
COLOURS = {"bg": "Background", "card": "Card", "digits": "Digits", "head": "Heading", "over": "Overtime digits"}
CHIMES = {"Descending": (783.99, 659.25, 523.25), "Ascending": (523.25, 659.25, 783.99)}  # G5 E5 C5
INTS = {"minutes": (0, 999), "seconds": (0, 59), "head_pct": (5, 30), "foot_pct": (3, 20), "full_gap": (0, 25), "volume": (0, 100), "screen": (0, 16)}


def defaults():
    f = QApplication.font().family()
    return dict(mode="Timer", minutes=50, seconds=0, heading="Round Timer", head_font=f, digit_font=f,
                head_pct=14, foot_pct=8, bg="#111111", card="#2b2b2b", digits="#f2f2f2", head="#ffffff", over="#ff3b30",
                volume=80, mute=False, full_gap=0, true_full=False, screen=0, chime="Descending", subtext="")


def load(cfg):
    """Settings are read defensively: anything odd is ignored."""
    try:
        data = json.loads(CFG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if not isinstance(data, dict):
        return
    for k, (lo, hi) in INTS.items():
        v = data.get(k)
        if isinstance(v, int) and not isinstance(v, bool):
            cfg[k] = max(lo, min(hi, v))
    for k in COLOURS:
        v = data.get(k)
        if isinstance(v, str) and HEX.fullmatch(v):
            cfg[k] = v
    for k in ("head_font", "digit_font"):
        v = data.get(k)
        if isinstance(v, str) and 0 < len(v) < 100:
            cfg[k] = v
    for k, limit in (("heading", 100), ("subtext", 150)):
        if isinstance(data.get(k), str):
            cfg[k] = data[k][:limit]
    if data.get("chime") in CHIMES:
        cfg["chime"] = data["chime"]
    if data.get("mode") in ("Timer", "Stopwatch"):
        cfg["mode"] = data["mode"]
    for k in ("mute", "true_full"):
        if isinstance(data.get(k), bool):
            cfg[k] = data[k]


# ---------- airport-style chime (synthesised, nothing to download) ----------
def synth_chime(style):
    rate, notes = 44100, tuple(zip(CHIMES[style], (0.0, 0.55, 1.10)))
    partials = ((1.0, 1.0, 2.2), (2.0, 0.4, 3.5), (3.01, 0.18, 5.3), (4.2, 0.08, 7.0))
    buf = [0.0] * int(rate * 2.6)
    for freq, start in notes:
        s0 = int(start * rate)
        for k in range(min(len(buf) - s0, int(rate * 1.5))):
            t, v = k / rate, 0.0
            for ratio, amp, decay in partials:
                v += amp * math.exp(-t * decay) * math.sin(6.283185307 * freq * ratio * t)
            buf[s0 + k] += v * min(1.0, t / 0.004, (1.5 - t) / 0.1)
    peak = max(abs(x) for x in buf) or 1.0
    return [x / peak for x in buf]


class Chime:
    def __init__(self):
        self.samples, self.written, self.proc = {}, None, None

    def path(self, style):
        return HERE / f"chime-{style.lower()}.wav"

    def prepare(self, volume, style):
        gain, path = (volume / 100) ** 2, self.path(style)
        if style not in self.samples:
            self.samples[style] = synth_chime(style)
        if (style, gain) != self.written or not path.exists():
            data = array("h", (int(max(-1.0, min(1.0, x * gain)) * 32767) for x in self.samples[style]))
            if sys.byteorder == "big":
                data.byteswap()
            with wave.open(str(path), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(44100)
                w.writeframes(data.tobytes())
            self.written = (style, gain)

    def play(self, cfg):
        if cfg["mute"] or cfg["volume"] == 0:
            return
        try:
            self.prepare(cfg["volume"], cfg["chime"])
            path = self.path(cfg["chime"])
            if sys.platform == "win32":
                import winsound
                winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)
                return
            if sys.platform == "darwin":
                cmd = ["/usr/bin/afplay", str(path)]
            else:
                exe = next((p for p in map(shutil.which, ("paplay", "pw-play", "aplay")) if p), None)
                cmd = [exe, str(path)] if exe else None
            if cmd:
                if self.proc:
                    self.proc.poll()
                self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except (OSError, ValueError):
            pass


# ---------- the flip clock ----------
class FlipDisplay(QWidget):
    FLIP = 0.45  # seconds per flip

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg, self.moved = cfg, None
        self.chars, self.prev, self.started = [], [], []
        self.n_min, self.negative, self.red, self.heading, self.subtext = 2, False, False, "", ""
        self.setMouseTracking(True)

    def mouseMoveEvent(self, e):
        if self.moved:
            self.moved()

    def show_value(self, minutes, seconds, negative, red):
        if (negative, red) != (self.negative, self.red):
            self.negative, self.red = negative, red
            self.update()
        text = f"{minutes:02d}"
        chars = list(text) + list(f"{seconds:02d}")
        if len(chars) != len(self.chars):
            self.chars, self.prev, self.started, self.n_min = chars, chars[:], [None] * len(chars), len(text)
            self.update()
            return
        now = time.perf_counter()
        for i, ch in enumerate(chars):
            if ch != self.chars[i]:
                self.prev[i], self.chars[i], self.started[i] = self.chars[i], ch, now

    def tick(self):
        now, busy = time.perf_counter(), False
        for i, st in enumerate(self.started):
            if st is not None:
                busy = True
                if now - st >= self.FLIP:
                    self.prev[i], self.started[i] = self.chars[i], None
        if busy:
            self.update()

    def draw_text(self, p, text, rect, size):
        W, h = rect.width(), rect.height()
        font = QFont(self.cfg["head_font"])
        font.setBold(True)
        font.setPixelSize(size)
        while QFontMetricsF(font).horizontalAdvance(text) > W * 0.94 and size > 8:
            size = int(size * 0.92)
            font.setPixelSize(size)
        p.setFont(font)
        p.setPen(QColor(self.cfg["head"]))
        p.drawText(rect, Qt.AlignCenter, text)

    def half(self, p, r, ch, top, col, scale=1.0, shade=0):
        c, mid = self.cfg, r.center().y()
        p.save()
        if scale != 1.0:  # squash about the centre line to fake the flap turning
            p.translate(0, mid)
            p.scale(1.0, max(scale, 0.001))
            p.translate(0, -mid)
        card, region = QPainterPath(), QPainterPath()
        card.addRoundedRect(r, r.width() * 0.09, r.width() * 0.09)
        region.addRect(QRectF(r.left(), r.top() if top else mid, r.width(), r.height() / 2))
        p.setClipPath(card.intersected(region))
        face = QColor(c["card"])
        p.fillRect(r, face.lighter(112) if top else face.darker(108))
        font = QFont(c["digit_font"])
        font.setBold(True)
        font.setPixelSize(max(8, int(r.height() * 0.78)))
        fm = QFontMetricsF(font)
        glyph, zero = fm.tightBoundingRect(ch), fm.tightBoundingRect("0")
        p.setFont(font)
        p.setPen(col)
        p.drawText(QPointF(r.center().x() - glyph.width() / 2 - glyph.x(),
                           r.center().y() - zero.y() - zero.height() / 2), ch)
        if shade:
            p.fillRect(r, QColor(0, 0, 0, shade))
        p.restore()

    def draw_card(self, p, r, i, col):
        new, old, st = self.chars[i], self.prev[i], self.started[i]
        t = None if st is None else min(1.0, (time.perf_counter() - st) / self.FLIP)
        if t is None:
            self.half(p, r, new, True, col)
            self.half(p, r, new, False, col)
        else:
            self.half(p, r, new, True, col)
            self.half(p, r, old, False, col)
            s = math.cos(math.pi * t)
            if t < 0.5:
                self.half(p, r, old, True, col, scale=s, shade=int(120 * t * 2))
            else:
                self.half(p, r, new, False, col, scale=-s, shade=int(120 * (1 - t) * 2))
        th = max(2.0, r.height() * 0.012)
        p.fillRect(QRectF(r.left(), r.center().y() - th / 2, r.width(), th), QColor(0, 0, 0, 190))

    def paintEvent(self, _):
        c = self.cfg
        p = QPainter(self)
        p.setRenderHints(QPainter.Antialiasing | QPainter.TextAntialiasing)
        p.fillRect(self.rect(), QColor(c["bg"]))
        W, H, n = self.width(), self.height(), len(self.chars)
        head_h = H * c["head_pct"] / 100 if self.heading.strip() else 0
        foot_h = H * c["foot_pct"] / 100 if self.subtext.strip() else 0
        if head_h:
            self.draw_text(p, self.heading.strip(), QRectF(0, 0, W, head_h), max(8, int(head_h * 0.8)))
        if foot_h:
            self.draw_text(p, self.subtext.strip(), QRectF(0, H - foot_h, W, foot_h), max(8, int(foot_h * 0.7)))
        if not n:
            return
        inner, group, side = 0.08, 0.6, 0.5  # gap sizes in card widths; side = room for the minus sign
        units = n + inner * (n - 2) + group + 2 * side
        area_h = H - head_h - foot_h
        cw = min(W * 0.96 / units, area_h * 0.9 / 1.38)
        ch = cw * 1.38
        x0 = (W - units * cw) / 2
        x, y = x0 + side * cw, head_h + (area_h - ch) / 2
        col = QColor(c["over"] if self.red else c["digits"])
        p.setPen(Qt.NoPen)
        p.setBrush(col)
        if self.negative:
            p.drawRoundedRect(QRectF(x0 + side * cw * 0.15, y + ch / 2 - cw * 0.05, side * cw * 0.7, cw * 0.1),
                              cw * 0.04, cw * 0.04)
        for i in range(n):
            self.draw_card(p, QRectF(x, y, cw, ch), i, col)
            x += cw
            if i == self.n_min - 1:
                p.setPen(Qt.NoPen)
                p.setBrush(col)
                for f in (0.34, 0.66):
                    p.drawEllipse(QPointF(x + group * cw / 2, y + ch * f), ch * 0.04, ch * 0.04)
                x += group * cw
            elif i < n - 1:
                x += inner * cw


# ---------- settings ----------
class ColourButton(QPushButton):
    def __init__(self, value):
        super().__init__()
        self.value = value
        self.set(value)
        self.clicked.connect(self.pick)

    def set(self, value):
        self.value = value
        self.setText(value)
        light = QColor(value).lightness() > 128
        self.setStyleSheet(f"background:{value}; color:{'black' if light else 'white'}")

    def pick(self):
        c = QColorDialog.getColor(QColor(self.value), self)
        if c.isValid():
            self.set(c.name())


class SettingsDialog(QDialog):
    def __init__(self, cfg, parent, chime):
        super().__init__(parent)
        self.setWindowTitle("Appearance and sound")
        form = QFormLayout(self)
        self.head_font, self.digit_font = QFontComboBox(), QFontComboBox()
        self.head_font.setCurrentFont(QFont(cfg["head_font"]))
        self.digit_font.setCurrentFont(QFont(cfg["digit_font"]))
        self.pct = QSpinBox()
        self.pct.setRange(*INTS["head_pct"])
        self.pct.setValue(cfg["head_pct"])
        self.foot_pct = QSpinBox()
        self.foot_pct.setRange(*INTS["foot_pct"])
        self.foot_pct.setValue(cfg["foot_pct"])
        self.buttons = {k: ColourButton(cfg[k]) for k in COLOURS}
        self.full_gap = QSpinBox()
        self.full_gap.setRange(*INTS["full_gap"])
        self.full_gap.setValue(cfg["full_gap"])
        self.true_full = QCheckBox("True full screen (covers the ticker and taskbar)")
        self.true_full.setChecked(cfg["true_full"])
        self.chime_box = QComboBox()
        self.chime_box.addItems(list(CHIMES))
        self.chime_box.setCurrentText(cfg["chime"])
        self.volume = QSlider(Qt.Horizontal)
        self.volume.setRange(0, 100)
        self.volume.setValue(cfg["volume"])
        self.mute = QCheckBox("Mute chime")
        self.mute.setChecked(cfg["mute"])
        test = QPushButton("Test chime")
        test.clicked.connect(lambda: chime.play({"mute": False, "volume": self.volume.value(),
                                                 "chime": self.chime_box.currentText()}))
        form.addRow("Heading font", self.head_font)
        form.addRow("Digit font", self.digit_font)
        form.addRow("Heading size (% of height)", self.pct)
        form.addRow("Lower text size (% of height)", self.foot_pct)
        for k, label in COLOURS.items():
            form.addRow(f"{label} colour", self.buttons[k])
        form.addRow("Full screen: spare space at bottom (%)", self.full_gap)
        form.addRow(self.true_full)
        form.addRow("Chime sound", self.chime_box)
        form.addRow("Chime volume", self.volume)
        form.addRow(self.mute, test)
        box = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        box.accepted.connect(self.accept)
        box.rejected.connect(self.reject)
        form.addRow(box)

    def values(self):
        out = {"head_font": self.head_font.currentFont().family(), "digit_font": self.digit_font.currentFont().family(),
               "head_pct": self.pct.value(), "foot_pct": self.foot_pct.value(),
               "chime": self.chime_box.currentText(), "full_gap": self.full_gap.value(),
               "true_full": self.true_full.isChecked(), "volume": self.volume.value(), "mute": self.mute.isChecked()}
        out.update({k: b.value for k, b in self.buttons.items()})
        return out


# ---------- main window ----------
class RoundTimer(QWidget):
    def __init__(self):
        super().__init__()
        self.full, self.normal_geom = False, None
        self.setWindowTitle("Round Timer")
        self.resize(1100, 720)
        self.setMinimumSize(620, 460)
        self.cfg = defaults()
        load(self.cfg)
        self.chime = Chime()
        self.base, self.t0, self.expired = 0.0, None, False

        self.display = FlipDisplay(self.cfg, self)
        self.display.moved = self.poke
        self.controls = QWidget(self)
        self.controls.setAutoFillBackground(True)

        self.mode = QComboBox()
        self.mode.addItems(["Timer", "Stopwatch"])
        self.mode.setCurrentText(self.cfg["mode"])
        self.minutes, self.seconds = QSpinBox(), QSpinBox()
        self.minutes.setRange(*INTS["minutes"])
        self.seconds.setRange(*INTS["seconds"])
        self.minutes.setValue(self.cfg["minutes"])
        self.seconds.setValue(self.cfg["seconds"])
        self.heading = QLineEdit(self.cfg["heading"])
        self.heading.setPlaceholderText("Heading, e.g. One Piece Fridays")
        self.heading.setMaxLength(100)
        self.display.heading = self.cfg["heading"]
        self.subtext = QLineEdit(self.cfg["subtext"])
        self.subtext.setPlaceholderText("Please report your results through the app")
        self.subtext.setMaxLength(150)
        self.display.subtext = self.cfg["subtext"]
        self.start_btn, reset = QPushButton("Start"), QPushButton("Reset")
        self.screen_box = QComboBox()
        for i, s in enumerate(QGuiApplication.screens()):
            self.screen_box.addItem(f"{i + 1}: {s.name()} {s.geometry().width()}x{s.geometry().height()}")
        if self.cfg["screen"] < self.screen_box.count():
            self.screen_box.setCurrentIndex(self.cfg["screen"])
        full, settings = QPushButton("Full screen"), QPushButton("Appearance and sound...")

        top, middle, bottom = QHBoxLayout(), QHBoxLayout(), QHBoxLayout()
        middle.addWidget(QLabel("Text below clock"))
        middle.addWidget(self.subtext, 1)
        for w in (self.mode, self.minutes, QLabel("min"), self.seconds, QLabel("sec")):
            top.addWidget(w)
        top.addWidget(self.heading, 1)
        for w in (self.start_btn, reset, QLabel("Screen:"), self.screen_box, full, settings):
            bottom.addWidget(w)
        links = [("Website", WEBSITE), ("Buy me a coffee", DONATE),
                 ("Freeware licence", Path(ICON.parent / "LICENSE.txt").as_uri()),
                 ("LGPL v3 licence", "https://www.gnu.org/licenses/lgpl-3.0.html"),
                 ("Qt for Python licences", "https://doc.qt.io/qtforpython-6/licenses.html")]
        html = " | ".join(f'<a href="{u}">{n}</a>' for n, u in links)
        footer = QLabel(f"{CREDITS}. Built with PySide6 (Qt), used under the LGPL v3.<br>{html}")
        footer.setAlignment(Qt.AlignCenter)
        footer.setOpenExternalLinks(True)
        lay = QVBoxLayout(self.controls)
        lay.addLayout(top)
        lay.addLayout(middle)
        lay.addLayout(bottom)
        lay.addWidget(footer)
        for kind in (QPushButton, QComboBox):
            for w in self.controls.findChildren(kind):
                w.setFocusPolicy(Qt.NoFocus)

        self.start_btn.clicked.connect(self.toggle)
        reset.clicked.connect(self.reset)
        full.clicked.connect(self.toggle_fullscreen)
        settings.clicked.connect(self.open_settings)
        self.mode.currentTextChanged.connect(self.mode_changed)
        self.heading.textChanged.connect(self.heading_changed)
        self.subtext.textChanged.connect(self.subtext_changed)
        self.heading.returnPressed.connect(self.setFocus)
        self.subtext.returnPressed.connect(self.setFocus)
        for key, action in ((Qt.Key_Space, self.toggle), (Qt.Key_R, self.reset), (Qt.Key_F, self.toggle_fullscreen),
                            (Qt.Key_F11, self.toggle_fullscreen), (Qt.Key_Escape, self.exit_fullscreen)):
            QShortcut(QKeySequence(key), self).activated.connect(action)

        self.hide_timer = QTimer(self, singleShot=True, interval=3000)
        self.hide_timer.timeout.connect(self.hide_controls)
        self.timer = QTimer(self, interval=16, timerType=Qt.PreciseTimer)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self.mode_changed(self.mode.currentText())
        QTimer.singleShot(400, lambda: self.chime.prepare(self.cfg["volume"], self.cfg["chime"]))

    # --- layout: controls sit under the clock, or float over it in full screen ---
    def relayout(self):
        if not hasattr(self, "controls"):  # events can arrive before the window is fully built
            return
        W, H, ch = self.width(), self.height(), self.controls.sizeHint().height()
        if self.full:
            self.display.setGeometry(0, 0, W, H)
            self.controls.setGeometry(0, H - ch, W, ch)
            self.controls.raise_()
        else:
            self.display.setGeometry(0, 0, W, H - ch)
            self.controls.setGeometry(0, H - ch, W, ch)

    def resizeEvent(self, e):
        self.relayout()

    def changeEvent(self, e):
        self.relayout()

    def toggle_fullscreen(self):
        """Fills the space the ticker and taskbar leave free, unless true full screen is chosen."""
        if self.full:
            self.exit_fullscreen()
            return
        screens = QGuiApplication.screens()
        scr = screens[min(self.screen_box.currentIndex(), len(screens) - 1)]
        self.normal_geom = self.geometry()
        if self.windowHandle():
            self.windowHandle().setScreen(scr)
        g = scr.geometry()
        self.setGeometry(g.x() + 60, g.y() + 60, 1000, 640)
        self.full = True
        if self.cfg["true_full"]:
            self.showFullScreen()
        else:
            gap = int(g.height() * self.cfg["full_gap"] / 100)
            self.setWindowFlag(Qt.FramelessWindowHint, True)
            self.show()
            self.setGeometry(scr.availableGeometry().adjusted(0, 0, 0, -gap))
        self.relayout()
        self.poke()

    def exit_fullscreen(self):
        if not self.full:
            return
        self.full = False
        self.hide_timer.stop()
        if self.isFullScreen():
            self.showNormal()
        else:
            self.setWindowFlag(Qt.FramelessWindowHint, False)
            self.show()
            if self.normal_geom:
                self.setGeometry(self.normal_geom)
        self.controls.show()
        self.display.unsetCursor()
        self.relayout()

    def poke(self):  # mouse moved: show controls for a few seconds
        if self.full:
            self.controls.show()
            self.controls.raise_()
            self.display.unsetCursor()
            self.hide_timer.start()

    def hide_controls(self):
        if self.full:
            self.controls.hide()
            self.display.setCursor(Qt.BlankCursor)

    # --- timing ---
    def elapsed(self):
        return self.base + (time.perf_counter() - self.t0 if self.t0 is not None else 0.0)

    def toggle(self):
        if self.t0 is None:
            self.t0 = time.perf_counter()
        else:
            self.base, self.t0 = self.elapsed(), None
        self.update_button()

    def reset(self):
        self.base, self.t0, self.expired = 0.0, None, False
        self.update_button()

    def update_button(self):
        self.start_btn.setText("Pause" if self.t0 is not None else ("Resume" if self.base > 0 else "Start"))

    def mode_changed(self, text):
        self.minutes.setEnabled(text == "Timer")
        self.seconds.setEnabled(text == "Timer")
        self.reset()

    def heading_changed(self, text):
        self.display.heading = text
        self.display.update()

    def subtext_changed(self, text):
        self.display.subtext = text
        self.display.update()

    def tick(self):
        e, running = self.elapsed(), self.t0 is not None
        if self.mode.currentText() == "Timer":
            rem = self.minutes.value() * 60 + self.seconds.value() - e
            if rem > 0:
                total, neg, red = math.ceil(rem), False, False
                self.expired = False
            else:
                total = int(-rem)  # overtime counts up
                neg, red = total >= 1, running or e > 0
                if running and not self.expired:
                    self.expired = True
                    self.chime.play(self.cfg)
        else:
            total, neg, red = int(e), False, False
        m, s = divmod(total, 60)
        self.display.show_value(min(m, 999), s, neg, red)
        self.display.tick()

    # --- settings ---
    def open_settings(self):
        dlg = SettingsDialog(self.cfg, self, self.chime)
        if dlg.exec():
            self.cfg.update(dlg.values())
            self.chime.prepare(self.cfg["volume"], self.cfg["chime"])
            self.display.update()
            self.save()

    def save(self):
        self.cfg.update(mode=self.mode.currentText(), minutes=self.minutes.value(), seconds=self.seconds.value(),
                        heading=self.heading.text(), subtext=self.subtext.text(), screen=self.screen_box.currentIndex())
        try:
            CFG.write_text(json.dumps(self.cfg, indent=2), encoding="utf-8")
        except OSError:
            pass

    def closeEvent(self, e):
        self.save()
        e.accept()
        QApplication.quit()


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(str(ICON)))
    win = RoundTimer()
    win.show()
    sys.exit(app.exec())
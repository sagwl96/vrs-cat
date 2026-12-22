# /// script
# requires-python = ">=3.10"
# dependencies = ["PySide6-Essentials", "tzdata"]
# ///
"""VRS Cat: a little cat sleeps at the edge of your desktop and wakes up when your bus is coming.

Data: the public EFA (Mentz) server efa.vrr.de, which covers all NRW incl. the VRS area,
with real-time delays. No API key. It polls once a minute only.
Run: uv run vrs_cat.py        Self-check (no Qt needed): python3 vrs_cat.py --selftest
Right-click the cat (or the tray icon) for settings. Drag the cat to move it.
"""
import json, math, os, sys, threading, time, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

EFA = "https://efa.vrr.de/standard/"
CONF = os.path.expanduser("~/.config/vrs-cat.json")
BERLIN = ZoneInfo("Europe/Berlin")
FETCH_EVERY_MS = 60_000


# ---------- bus data (no Qt) ----------

def efa(endpoint, **params):
    url = EFA + endpoint + "?" + urllib.parse.urlencode({"outputFormat": "rapidJSON", **params})
    req = urllib.request.Request(url, headers={"User-Agent": "vrs-cat/1.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read(5_000_000))  # cap: a broken/hostile server can't eat RAM


def find_stops(text):
    locs = efa("XML_STOPFINDER_REQUEST", type_sf="any", name_sf=text).get("locations", [])
    return [(l["id"], l["name"]) for l in locs if l.get("type") == "stop"][:12]


def iso(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def parse_trips(data):
    """Journeys that start with a vehicle at the origin stop -> [(dep_utc, planned_utc, line, direction)]."""
    out = []
    for j in data.get("journeys", []):
        leg = j["legs"][0]
        t = leg.get("transportation", {})
        if t.get("product", {}).get("class") in (99, 100, None):
            continue  # 99/100 = walking; walking first means it is not a bus from *your* stop
        o = leg["origin"]
        planned = iso(o["departureTimePlanned"])
        dep = iso(o.get("departureTimeEstimated") or o["departureTimePlanned"])
        line = t.get("disassembledName") or t.get("number") or t.get("name", "?")
        out.append((dep, planned, line, t.get("destination", {}).get("name", "")))
    return sorted(set(out))


def next_trips(orig, dest, want=4, max_pages=3):
    """EFA mixes in walking routes; page forward in time until `want` buses are collected."""
    trips, at = set(), datetime.now(BERLIN)
    for _ in range(max_pages):
        data = efa("XML_TRIP_REQUEST2", type_origin="any", name_origin=orig,
                   type_destination="any", name_destination=dest, useRealtime=1,
                   useProxFootSearch=0, calcNumberOfTrips=8, calcOneDirection=1,
                   itdDate=at.strftime("%Y%m%d"), itdTime=at.strftime("%H%M"))
        trips |= set(parse_trips(data))
        deps = [iso(j["legs"][0]["origin"]["departureTimePlanned"]) for j in data.get("journeys", [])]
        if len(trips) >= want or not deps:
            break
        at = (max(deps) + timedelta(minutes=1)).astimezone(BERLIN)
    return sorted(trips)


def due(dep, now, lead_min):
    """True while the bus leaves within lead_min minutes (and has not left yet)."""
    return 0 < (dep - now).total_seconds() <= lead_min * 60


def selftest():
    fx = {"journeys": [
        {"legs": [{"transportation": {"product": {"class": 100, "name": "footpath"}}, "origin": {"departureTimePlanned": "2026-12-22T11:05:00Z"}}]},
        {"legs": [{"transportation": {"disassembledName": "601", "product": {"class": 5, "name": "Bus"}, "destination": {"name": "Hbf"}},
                   "origin": {"departureTimePlanned": "2026-12-22T11:16:00Z", "departureTimeEstimated": "2026-12-22T11:18:00Z"}}]}]}
    trips = parse_trips(fx)
    assert len(trips) == 1 and trips[0][2] == "601" and trips[0][0].minute == 18, trips
    now = datetime(2026, 12, 22, 11, 12, tzinfo=timezone.utc)
    assert due(trips[0][0], now, 6) and not due(trips[0][0], now, 5) and not due(trips[0][0], trips[0][0], 5)
    global CONF
    import tempfile
    CONF = os.path.join(tempfile.mkdtemp(), "c.json")
    open(CONF, "w").write('{"lead": "999", "pos": "x", "origin": {"id": 1}}')
    assert load_conf() == {"origin": None, "dest": None, "lead": 5, "pos": None}
    save_conf({"origin": {"id": "a", "name": "A"}, "dest": None, "lead": 7, "pos": [1, 2]})
    assert load_conf()["lead"] == 7 and load_conf()["origin"]["id"] == "a"
    print("selftest ok")


def load_conf():
    conf = {"origin": None, "dest": None, "lead": 5, "pos": None}
    try:
        with open(CONF, encoding="utf-8") as f:
            c = json.load(f)
    except (OSError, ValueError):
        return conf
    stop = lambda v: isinstance(v, dict) and all(isinstance(v.get(k), str) for k in ("id", "name"))
    if stop(c.get("origin")): conf["origin"] = c["origin"]
    if stop(c.get("dest")): conf["dest"] = c["dest"]
    if isinstance(c.get("lead"), int) and 1 <= c["lead"] <= 60: conf["lead"] = c["lead"]
    if isinstance(c.get("pos"), list) and len(c["pos"]) == 2 and all(isinstance(x, int) for x in c["pos"]): conf["pos"] = c["pos"]
    return conf


def save_conf(conf):
    os.makedirs(os.path.dirname(CONF), exist_ok=True)
    with open(CONF + ".tmp", "w", encoding="utf-8") as f:
        json.dump(conf, f)
    os.replace(CONF + ".tmp", CONF)  # atomic: a crash mid-write can't wipe your stops


# ---------- the cat (Qt) ----------

def run_app():
    if os.environ.get("XDG_SESSION_TYPE") == "wayland":
        os.environ.setdefault("QT_QPA_PLATFORM", "xcb")  # Wayland forbids placing / always-on-top; XWayland allows it
    from PySide6.QtCore import Qt, QTimer, QRectF, QPointF, QPoint, QRect, QObject, Signal
    from PySide6.QtGui import (QPainter, QColor, QPen, QPainterPath, QPolygonF, QFont, QIcon,
                               QPixmap, QRegion, QAction, QGuiApplication)
    from PySide6.QtWidgets import (QApplication, QWidget, QMenu, QSystemTrayIcon, QDialog, QFormLayout,
                                   QComboBox, QSpinBox, QDialogButtonBox)

    INK, FUR, FUR2, PINK = QColor("#5b3a29"), QColor("#ffbe76"), QColor("#fff1dc"), QColor("#ff8fab")
    CW, CH = 140, 105  # cat box

    def draw_cat(p, t, awake, alert):
        p.setRenderHint(QPainter.Antialiasing)
        breath = 1 + 0.03 * math.sin(t * 2.2) if not awake else 1
        bounce = abs(math.sin(t * 7)) * 7 if alert else 0
        # tail (behind body): curls around when asleep, wags when awake
        wag = math.sin(t * 6) * 10 if awake else math.sin(t * 0.8) * 2
        tail = QPainterPath(QPointF(100, 88))
        tail.cubicTo(QPointF(130, 92), QPointF(128, 62 + wag), QPointF(114, 50 + wag))
        for pen in (QPen(INK, 14, c=Qt.RoundCap), QPen(FUR, 9, c=Qt.RoundCap)):
            p.setPen(pen); p.setBrush(Qt.NoBrush); p.drawPath(tail)
        p.setPen(QPen(INK, 2.5))
        # loaf body, breathing
        bh = 50 * breath
        p.setBrush(FUR); p.drawRoundedRect(QRectF(18, 100 - bh, 92, bh - 1), 26, 26)
        p.setBrush(FUR2)
        for x in (34, 58):
            p.drawEllipse(QRectF(x, 90, 20, 11))  # paws
        hx, hy = 48, 50 - bounce + (bh - 50) * -0.5
        # ears, then head over their base
        for sx in (-1, 1):
            p.setBrush(FUR); p.drawPolygon(QPolygonF([QPointF(hx + sx * 29, hy - 10), QPointF(hx + sx * 23, hy - 40), QPointF(hx + sx * 5, hy - 22)]))
            p.setBrush(PINK); p.setPen(Qt.NoPen)
            p.drawPolygon(QPolygonF([QPointF(hx + sx * 24, hy - 16), QPointF(hx + sx * 22, hy - 32), QPointF(hx + sx * 11, hy - 22)]))
            p.setPen(QPen(INK, 2.5))
        p.setBrush(FUR); p.drawEllipse(QRectF(hx - 33, hy - 27, 66, 54))
        p.setPen(QPen(QColor("#e8954a"), 3, c=Qt.RoundCap))  # forehead stripes
        for dx in (-7, 0, 7):
            p.drawLine(QPointF(hx + dx, hy - 25), QPointF(hx + dx * 0.8, hy - 17))
        # face
        p.setPen(Qt.NoPen); p.setBrush(QColor(255, 143, 171, 110))
        p.drawEllipse(QRectF(hx - 27, hy + 6, 11, 7)); p.drawEllipse(QRectF(hx + 16, hy + 6, 11, 7))
        p.setPen(QPen(INK, 2.5, c=Qt.RoundCap)); p.setBrush(Qt.NoBrush)
        blink = (t % 3.7) < 0.13
        for ex in (hx - 13, hx + 13):
            if not awake:
                p.drawArc(QRectF(ex - 6, hy - 3, 12, 8), 180 * 16, 180 * 16)  # sleepy u
            elif blink:
                p.drawLine(QPointF(ex - 5, hy + 1), QPointF(ex + 5, hy + 1))
            else:
                p.setPen(Qt.NoPen); p.setBrush(INK); p.drawEllipse(QRectF(ex - 5, hy - 5, 10, 12))
                p.setBrush(Qt.white); p.drawEllipse(QRectF(ex - 2, hy - 3, 4, 4))
                p.setPen(QPen(INK, 2.5, c=Qt.RoundCap)); p.setBrush(Qt.NoBrush)
        p.setBrush(PINK); p.drawPolygon(QPolygonF([QPointF(hx - 3.5, hy + 7), QPointF(hx + 3.5, hy + 7), QPointF(hx, hy + 11)]))
        p.setBrush(Qt.NoBrush)
        if alert:
            p.setBrush(QColor("#ff6f91")); p.drawEllipse(QRectF(hx - 5, hy + 12, 10, 9))  # meow!
        else:
            p.drawArc(QRectF(hx - 6, hy + 8, 6, 6), 180 * 16, 180 * 16); p.drawArc(QRectF(hx, hy + 8, 6, 6), 180 * 16, 180 * 16)
        p.setPen(QPen(INK, 1.4))
        for sx in (-1, 1):
            for dy in (-2, 3):
                p.drawLine(QPointF(hx + sx * 20, hy + 9 + dy / 2), QPointF(hx + sx * 38, hy + 6 + dy * 1.5))
        p.setFont(QFont("Sans", 13, QFont.Black))
        if alert:
            p.setPen(QPen(QColor("#ff4d6d"))); p.drawText(QPointF(hx + 36, hy - 22 - bounce), "!")
        elif not awake:
            for i in range(3):  # floating z z Z
                ph = (t * 0.35 + i / 3) % 1
                c = QColor(INK); c.setAlphaF(1 - ph); p.setPen(c)
                p.setFont(QFont("Sans", 8 + i * 2, QFont.Bold))
                p.drawText(QPointF(hx + 30 + ph * 14, hy - 22 - ph * 30), "z")

    class Fetcher(QObject):
        done = Signal(object, object)

    class Settings(QDialog):
        def __init__(self, conf):
            super().__init__()
            self.setWindowTitle("VRS Cat settings 🐾")
            self.setStyleSheet("QDialog{background:#fff4f8} QLabel{color:#7a5866;font-weight:bold}"
                               "QComboBox,QSpinBox{padding:5px;border:2px solid #ffd0de;border-radius:9px;background:white;min-width:260px}"
                               "QPushButton{background:#ff8fab;color:white;border:none;border-radius:9px;padding:6px 16px;font-weight:bold}")
            form = QFormLayout(self)
            self.boxes = {}
            for key, label in (("origin", "From my stop"), ("dest", "To")):
                cb = QComboBox(editable=True)
                cb.lineEdit().setPlaceholderText("type a stop, press Enter 🔍")
                if conf[key]:
                    cb.addItem(conf[key]["name"], conf[key]["id"])
                cb.lineEdit().returnPressed.connect(lambda cb=cb: self.search(cb))
                form.addRow(label, cb); self.boxes[key] = cb
            self.lead = QSpinBox(minimum=1, maximum=60, value=conf["lead"], suffix=" min before")
            form.addRow("Wake me", self.lead)
            bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
            bb.accepted.connect(self.accept); bb.rejected.connect(self.reject)
            form.addRow(bb)

        def search(self, cb):
            text = cb.currentText().strip()
            if not text: return
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try: res = find_stops(text)
            except Exception: res = []
            finally: QApplication.restoreOverrideCursor()
            cb.clear()
            for sid, name in res: cb.addItem(name, sid)
            if res: cb.showPopup()
            else: cb.setEditText(text + "  😿 not found")

        def result_conf(self, conf):
            for key, cb in self.boxes.items():
                # typed-but-not-searched text has no id: keep the old stop
                if cb.currentData() and cb.currentText() == cb.itemText(cb.currentIndex()):
                    conf[key] = {"id": cb.currentData(), "name": cb.currentText()}
            conf["lead"] = self.lead.value()

    class Cat(QWidget):
        W, H = 280, 205

        def __init__(self):
            super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
            self.setAttribute(Qt.WA_TranslucentBackground)
            self.resize(self.W, self.H)
            self.conf = load_conf()
            self.trips, self.err, self.notified = [], None, set()
            self.alert_key, self.bubble, self.bubble_until = None, "", 0
            self.t0, self.press = time.monotonic(), None
            ag = QGuiApplication.primaryScreen().availableGeometry()
            pos = QPoint(*self.conf["pos"]) if self.conf["pos"] else None
            if not pos or not QGuiApplication.screenAt(pos + QPoint(self.W - 60, self.H - 40)):
                pos = QPoint(ag.right() - self.W - 8, ag.bottom() - self.H + 2)
            self.move(pos)

            self.menu = QMenu()
            for text, fn in (("🚌  Next buses", self.show_next), ("⚙️  Settings…", self.open_settings),
                             (None, None), ("👋  Quit", QApplication.quit)):
                if text: self.menu.addAction(QAction(text, self.menu, triggered=fn))
                else: self.menu.addSeparator()
            pm = QPixmap(64, 64); pm.fill(Qt.transparent)
            p = QPainter(pm); p.translate(-4, 8); p.scale(0.55, 0.55); draw_cat(p, 0, True, False); p.end()
            QApplication.setWindowIcon(QIcon(pm))
            self.tray = QSystemTrayIcon(QIcon(pm)); self.tray.setContextMenu(self.menu)
            self.tray.setToolTip("VRS Cat"); self.tray.activated.connect(
                lambda r: self.show_next() if r == QSystemTrayIcon.Trigger else None)
            self.tray.show()

            self.fetcher = Fetcher(); self.fetcher.done.connect(self.got_trips)
            self.anim = QTimer(self, timeout=lambda: self.update(self.mask().boundingRect())); self.anim.start(125)
            QTimer(self, timeout=self.refresh).start(FETCH_EVERY_MS)
            QTimer(self, timeout=self.check).start(2000)
            self.refresh()
            if not self.ready():
                self.say("Hi! I'm your bus cat 🐱\nRight-click me to set your stops.", 3600)

        # --- data
        def ready(self):
            return bool(self.conf["origin"] and self.conf["dest"])

        def route(self):
            return self.conf["origin"]["id"], self.conf["dest"]["id"]

        def refresh(self):
            if not self.ready(): return
            route = self.route()
            def work():
                try: self.fetcher.done.emit(route, (next_trips(*route), None))
                except Exception as e: self.fetcher.done.emit(route, (None, e))
            threading.Thread(target=work, daemon=True).start()

        def got_trips(self, route, result):
            if not self.ready() or route != self.route(): return  # stale answer for the old stops
            trips, self.err = result
            if trips is not None: self.trips = trips
            self.check()

        def check(self):
            now = datetime.now(timezone.utc)
            for dep, planned, line, _ in self.trips:
                if due(dep, now, self.conf["lead"]) and (line, planned) not in self.notified:
                    # buses already inside the window count as told, so the alert stays on the soonest
                    self.notified |= {(t[2], t[1]) for t in self.trips if due(t[0], now, self.conf["lead"])}
                    self.alert_key = (line, planned)
                    self.tray.showMessage(f"🚌 {line} is coming!", f"{self.mins(dep)} min · {dep.astimezone():%H:%M} from {self.conf['origin']['name']}\nPack up & go 🎒", QSystemTrayIcon.Information, 15000)
                    QApplication.beep()
                    break  # trips are sorted: wake for the soonest new one only
            trip = next((t for t in self.trips if (t[2], t[1]) == self.alert_key), None)
            if trip and trip[0] > now:
                self.say(f"Meow! 🚌 {trip[2]} leaves in {self.mins(trip[0])} min\n({trip[0].astimezone():%H:%M}). Pack up & go! 🎒", 3)
            elif self.alert_key:
                self.alert_key = None; self.bubble_until = 0

        def mins(self, dep):
            return max(0, round((dep - datetime.now(timezone.utc)).total_seconds() / 60))

        # --- talking
        def say(self, text, seconds):
            self.bubble, self.bubble_until = text, time.monotonic() + seconds
            self.update()

        def show_next(self):
            now = datetime.now(timezone.utc)
            up = [t for t in self.trips if t[0] > now][:3]
            if not self.ready(): text = "Right-click me to set your stops 🐾"
            elif self.err and not up: text = "😿 I can't reach the bus server"
            elif not up: text = "No buses soon… 💤"
            else: text = "\n".join(f"🚌 {l}  {d.astimezone():%H:%M}{f' (+{int((d - p).total_seconds() // 60)})' if d > p + timedelta(seconds=59) else ''}  · in {self.mins(d)} min" for d, p, l, _ in up)
            self.say(text, 8)

        def open_settings(self):
            dlg = Settings(self.conf)
            if dlg.exec():
                dlg.result_conf(self.conf); save_conf(self.conf)
                self.trips, self.notified, self.alert_key = [], set(), None
                self.say("Got it! I'll wake you up 😺", 4); self.refresh()

        # --- drawing
        def awake(self):
            return self.alert_key is not None or time.monotonic() < self.bubble_until

        def paintEvent(self, _):
            t = time.monotonic() - self.t0
            alert = self.alert_key is not None
            p = QPainter(self); p.setRenderHint(QPainter.Antialiasing)
            p.setFont(QFont("Sans", 10, QFont.Bold))
            region = QRegion(QRect(self.W - CW, self.H - CH - 8, CW, CH + 8))
            if time.monotonic() < self.bubble_until:
                br = p.fontMetrics().boundingRect(QRect(0, 0, self.W - 40, 200), Qt.TextWordWrap, self.bubble)
                r = QRectF(self.W - br.width() - 34, self.H - CH - br.height() - 22, br.width() + 26, br.height() + 18)
                region |= QRegion(r.toAlignedRect().adjusted(-2, -2, 2, 14))
                p.setPen(QPen(INK, 2.5)); p.setBrush(QColor("#fff7fa") if not alert else QColor("#ffe3ec"))
                tip = QPolygonF([QPointF(self.W - 95, r.bottom() - 1), QPointF(self.W - 72, r.bottom() - 1), QPointF(self.W - 82, r.bottom() + 11)])
                path = QPainterPath(); path.addRoundedRect(r, 14, 14); path.addPolygon(tip)
                p.drawPath(path.simplified())
                p.setPen(INK); p.drawText(r.adjusted(13, 9, -13, -9), Qt.TextWordWrap, self.bubble)
            p.translate(self.W - CW, self.H - CH)
            draw_cat(p, t, self.awake(), alert)
            p.end()
            if region != self.mask():
                self.setMask(region)  # clicks outside the cat/bubble go to the desktop
            self.anim.setInterval(40 if self.awake() else 125)

        # --- mouse: drag to move, click to ask, right-click for menu
        def mousePressEvent(self, e):
            if e.button() == Qt.LeftButton:
                self.press = (e.globalPosition().toPoint(), self.pos(), False)

        def mouseMoveEvent(self, e):
            if self.press:
                g, start, moved = self.press
                d = e.globalPosition().toPoint() - g
                if moved or d.manhattanLength() > 4:
                    self.press = (g, start, True); self.move(start + d)

        def mouseReleaseEvent(self, e):
            if e.button() != Qt.LeftButton or not self.press: return
            moved, self.press = self.press[2], None
            if moved:
                self.conf["pos"] = [self.x(), self.y()]; save_conf(self.conf)
            elif self.alert_key:
                self.alert_key, self.bubble_until = None, 0  # "ok, I'm going!"
                self.say("Have a good trip! 💕", 3)
            else:
                self.show_next()

        def contextMenuEvent(self, e):
            self.menu.exec(e.globalPos())

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)  # settings dialog closing must not quit the cat
    cat = Cat(); cat.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    selftest() if "--selftest" in sys.argv else run_app()

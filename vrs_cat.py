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
import difflib, functools, json, math, os, re, sys, threading, time, unicodedata, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

EFA = "https://efa.vrr.de/standard/"
CONF = os.path.expanduser("~/.config/vrs-cat.json")
ASSETS = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), "assets")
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


def fold(s):
    """'Köln, Hauptstraße' -> ['koln', 'hauptstr']: spelling variants people type must compare equal."""
    s = "".join(c for c in unicodedata.normalize("NFKD", s.casefold()) if not unicodedata.combining(c))
    for a, b in (("oe", "o"), ("ue", "u"), ("ae", "a"), ("strasse", "str")):
        s = s.replace(a, b)
    return re.findall(r"[a-z0-9]+", s)


@functools.lru_cache(maxsize=1)
def load_stops():
    """All VRS stops [(id, name, folded words)], biggest first. Built by tools/build_stops.py."""
    long = {"hbf": ["hauptbahnhof"], "bf": ["bahnhof"]}  # people type either form
    with open(os.path.join(ASSETS, "stops.tsv"), encoding="utf-8") as f:
        return [(sid, name, [x for w in fold(name) for x in [w, *long.get(w, [])]]) for sid, name in (line.rstrip("\n").split("\t") for line in f)]


def suggest(text, limit=12):
    """Stop names for partly typed or misspelled text: word starts, then word parts, then similar words."""
    typed = fold(text)
    if not typed: return []
    words = {w for _, _, ws in load_stops() for w in ws}
    similar = lambda t, w: w.startswith(t) or len(t) > 2 and difflib.SequenceMatcher(None, t, w[:len(t) + 1]).ratio() >= 0.75
    found = []
    for match in (lambda t, w: w.startswith(t), lambda t, w: t in w, similar):
        hits = [{w for w in words if match(t, w)} for t in typed]
        found += [name for _, name, ws in load_stops() if name not in found and all(h.intersection(ws) for h in hits)]
        if len(found) >= limit: break
    return found[:limit]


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


def in_window(hm, start, end):
    """Is local time "HH:MM" inside the active window? start == end means all day; start > end crosses midnight."""
    if start == end: return True
    return start <= hm < end if start < end else hm >= start or hm < end


def selftest():
    fx = {"journeys": [
        {"legs": [{"transportation": {"product": {"class": 100, "name": "footpath"}}, "origin": {"departureTimePlanned": "2026-12-22T11:05:00Z"}}]},
        {"legs": [{"transportation": {"disassembledName": "601", "product": {"class": 5, "name": "Bus"}, "destination": {"name": "Hbf"}},
                   "origin": {"departureTimePlanned": "2026-12-22T11:16:00Z", "departureTimeEstimated": "2026-12-22T11:18:00Z"}}]}]}
    trips = parse_trips(fx)
    assert len(trips) == 1 and trips[0][2] == "601" and trips[0][0].minute == 18, trips
    now = datetime(2026, 12, 22, 11, 12, tzinfo=timezone.utc)
    assert due(trips[0][0], now, 6) and not due(trips[0][0], now, 5) and not due(trips[0][0], trips[0][0], 5)
    assert in_window("16:30", "16:00", "19:00") and not in_window("09:00", "16:00", "19:00") and not in_window("19:00", "16:00", "19:00")
    assert in_window("23:30", "22:00", "02:00") and in_window("01:00", "22:00", "02:00") and not in_window("12:00", "22:00", "02:00")
    assert in_window("09:00", "00:00", "00:00")
    for text, want in (("koln neum", "Köln Neumarkt"), ("Koeln, Neumarkt", "Köln Neumarkt"), ("numarkt köln", "Köln Neumarkt"),
                       ("bonn haupt", "Bonn Hbf"), ("sigburg bf", "Siegburg Bf")):
        assert want in suggest(text), (text, suggest(text))
    assert suggest("") == suggest("qqqqqq") == []
    global CONF
    import tempfile
    CONF = os.path.join(tempfile.mkdtemp(), "c.json")
    open(CONF, "w").write('{"lead": "999", "pos": "x", "origin": {"id": 1}}')
    assert load_conf() == {"origin": None, "dest": None, "lead": 5, "pos": None, "start": "00:00", "end": "00:00"}
    save_conf({"origin": {"id": "a", "name": "A"}, "dest": None, "lead": 7, "pos": [1, 2]})
    assert load_conf()["lead"] == 7 and load_conf()["origin"]["id"] == "a"
    print("selftest ok")


def load_conf():
    conf = {"origin": None, "dest": None, "lead": 5, "pos": None, "start": "00:00", "end": "00:00"}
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
    for k in ("start", "end"):
        v = c.get(k)
        if isinstance(v, str) and len(v) == 5 and v[2] == ":" and v[:2].isdigit() and v[3:].isdigit() and v < "24:00" and v[3:] < "60":
            conf[k] = v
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
    from PySide6.QtCore import Qt, QTimer, QRectF, QPointF, QPoint, QRect, QObject, Signal, QTime, QStringListModel
    from PySide6.QtGui import (QPainter, QColor, QPen, QPainterPath, QPolygonF, QFont, QIcon,
                               QPixmap, QRegion, QAction, QGuiApplication)
    from PySide6.QtWidgets import (QApplication, QWidget, QMenu, QSystemTrayIcon, QDialog, QFormLayout,
                                   QLineEdit, QCompleter, QSpinBox, QDialogButtonBox, QTimeEdit, QHBoxLayout, QLabel, QWidget as QW)

    INK = QColor("#5b3a29")
    CW, CH = 200, 130  # cat box; sprites are 462x300 (2x for sharp HiDPI)
    SPR = {}  # filled once QApplication exists

    def draw_cat(p, t, awake, alert):
        p.setRenderHint(QPainter.SmoothPixmapTransform)
        frame = "meow" if alert and (t * 1.6) % 1 < 0.55 else "awake" if awake else "sleep"
        breath = 0 if awake else 0.012 * math.sin(t * 2.2)  # chest rises, paws stay on the ground
        bounce = abs(math.sin(t * 7)) * 5 if alert else 0
        p.drawPixmap(QRectF(0, -CH * breath - bounce, CW, CH * (1 + breath)), SPR[frame], QRectF(SPR[frame].rect()))
        p.setFont(QFont("Sans", 15, QFont.Black))
        if alert:
            p.setPen(QColor("#ff4d6d")); p.drawText(QPointF(92, 14 - bounce), "!")
        elif not awake:
            for i in range(3):  # floating z z Z
                ph = (t * 0.35 + i / 3) % 1
                c = QColor("white"); c.setAlphaF(1 - ph); p.setPen(c)
                p.setFont(QFont("Sans", 9 + i * 2, QFont.Bold))
                p.drawText(QPointF(88 + ph * 14, 22 - ph * 22), "z")

    class Fetcher(QObject):
        done = Signal(object, object)

    class Settings(QDialog):
        def __init__(self, conf):
            super().__init__()
            self.setWindowTitle("VRS Cat settings 🐾")
            self.setStyleSheet("QDialog{background:#fff4f8} QLabel{color:#7a5866;font-weight:bold}"
                               "QLineEdit,QSpinBox,QTimeEdit{padding:5px;border:2px solid #ffd0de;border-radius:9px;background:white;min-width:260px}"
                               "QPushButton{background:#ff8fab;color:white;border:none;border-radius:9px;padding:6px 16px;font-weight:bold}")
            form = QFormLayout(self)
            self.boxes, self.ids = {}, {name: sid for sid, name, _ in load_stops()}
            for key, label in (("origin", "From my stop"), ("dest", "To")):
                box = QLineEdit(placeholderText="start typing, e.g. koln neum… 🔍")
                if conf[key]:
                    self.ids[conf[key]["name"]] = conf[key]["id"]; box.setText(conf[key]["name"])
                comp = QCompleter(QStringListModel(box), box)
                comp.setCompletionMode(QCompleter.UnfilteredPopupCompletion)  # suggest() already filters
                box.setCompleter(comp)
                box.textEdited.connect(lambda text, comp=comp: comp.model().setStringList(suggest(text)))
                box.returnPressed.connect(lambda box=box: self.search_online(box))
                form.addRow(label, box); self.boxes[key] = box
            self.hint = QLabel("Pick your stop from the list. Not there? Press Enter to search online.")
            form.addRow("", self.hint)
            self.lead = QSpinBox(minimum=1, maximum=60, value=conf["lead"], suffix=" min before")
            form.addRow("Wake me", self.lead)
            row = QW(); h = QHBoxLayout(row); h.setContentsMargins(0, 0, 0, 0)
            self.start, self.end = (QTimeEdit(QTime.fromString(conf[k], "HH:mm"), displayFormat="HH:mm") for k in ("start", "end"))
            for w in (self.start, self.end): w.setStyleSheet("min-width:70px")
            h.addWidget(self.start); h.addWidget(QLabel("to")); h.addWidget(self.end)
            form.addRow("Only between", row)
            form.addRow("", QLabel("Same time twice = all day. The cat sleeps outside these hours."))
            bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
            bb.accepted.connect(self.accept); bb.rejected.connect(self.reject)
            form.addRow(bb)

        def keyPressEvent(self, e):
            if e.key() not in (Qt.Key_Return, Qt.Key_Enter): super().keyPressEvent(e)  # Enter searches, it must not press OK

        def search_online(self, box):
            text = box.text().strip()
            if not text or text in self.ids: return
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try: res = find_stops(text)
            except Exception: return self.hint.setText("😿 I can't reach the bus server.")
            finally: QApplication.restoreOverrideCursor()
            if not res: return self.hint.setText(f"😿 No stop found for “{text}”.")
            self.ids.update((name, sid) for sid, name in res)
            box.completer().model().setStringList([name for _, name in res]); box.completer().complete()

        def accept(self):
            for box in self.boxes.values():
                if box.text().strip() and box.text().strip() not in self.ids:  # never guess, never silently keep the old stop
                    self.hint.setText(f"☝️ Pick “{box.text().strip()}” from the list first."); box.setFocus()
                    box.completer().model().setStringList(suggest(box.text())); return box.completer().complete()
            super().accept()

        def result_conf(self, conf):
            for key, box in self.boxes.items():
                name = box.text().strip()
                conf[key] = {"id": self.ids[name], "name": name} if name else None
            conf["lead"] = self.lead.value()
            conf["start"], conf["end"] = self.start.time().toString("HH:mm"), self.end.time().toString("HH:mm")

    class Cat(QWidget):
        W, H = 300, 235

        def __init__(self):
            super().__init__(None, Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool)
            self.setAttribute(Qt.WA_TranslucentBackground)
            self.resize(self.W, self.H)
            self.conf = load_conf()
            self.trips, self.err, self.notified = [], None, set()
            self.alert_key, self.bubble, self.bubble_until, self.show_after = None, "", 0, False
            self.t0, self.press = time.monotonic(), None
            ag = QGuiApplication.primaryScreen().availableGeometry()
            pos = QPoint(*self.conf["pos"]) if self.conf["pos"] else None
            if not pos or not QGuiApplication.screenAt(pos + QPoint(self.W - 60, self.H - 40)):
                pos = QPoint(ag.right() - self.W - 8, ag.bottom() - self.H + 2)
            self.move(pos)

            self.menu = QMenu()
            for text, fn in (("🚌  Next buses", self.show_next), ("⚙️  Settings…", self.open_settings),
                             (None, None), ("👋  Quit", QApplication.quit)):
                if text: self.menu.addAction(QAction(text, self.menu, triggered=lambda _=False, fn=fn: fn()))  # Qt passes 'checked'; don't let it become fetched=True
                else: self.menu.addSeparator()
            for f in ("sleep", "awake", "meow"):
                SPR[f] = QPixmap(os.path.join(ASSETS, f + ".png"))
                assert not SPR[f].isNull(), f"missing {ASSETS}/{f}.png"
            pm = SPR["awake"].copy(0, 0, 225, 225).scaled(64, 64, Qt.KeepAspectRatio, Qt.SmoothTransformation)  # the face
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

        def on_duty(self):
            return in_window(datetime.now().strftime("%H:%M"), self.conf["start"], self.conf["end"])

        def refresh(self, force=False):
            if not self.ready() or not (force or self.on_duty()): return  # off duty: no server requests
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
            if self.show_after: self.show_after = False; self.show_next(fetched=True)

        def check(self):
            now = datetime.now(timezone.utc)
            for dep, planned, line, _ in self.trips if self.on_duty() else []:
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

        def show_next(self, fetched=False):
            now = datetime.now(timezone.utc)
            up = [t for t in self.trips if t[0] > now][:3]
            if self.ready() and not self.on_duty() and not fetched:
                self.show_after = True; self.refresh(force=True)  # off duty: no polling, so fetch now, then answer
                return self.say("Let me check… 🐾", 15)
            if not self.ready(): text = "Right-click me to set your stops 🐾"
            elif self.err and not up: text = "😿 I can't reach the bus server"
            elif not up: text = "No buses soon… 💤"
            else: text = "\n".join(f"🚌 {l}  {d.astimezone():%H:%M}{f' (+{int((d - p).total_seconds() // 60)})' if d > p + timedelta(seconds=59) else ''}  · in {self.mins(d)} min" for d, p, l, _ in up)
            if self.ready() and not self.on_duty(): text = f"😴 Off duty until {self.conf['start']}\n" + text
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
                bw = br.width() + 26
                r = QRectF(min(self.W - CW, self.W - 4 - bw), self.H - CH - br.height() - 22, bw, br.height() + 18)
                hx = self.W - CW + 48  # tip points at the cat's head
                region |= QRegion(r.toAlignedRect().adjusted(-2, -2, 2, 14))
                p.setPen(QPen(INK, 2.5)); p.setBrush(QColor("#fff7fa") if not alert else QColor("#ffe3ec"))
                tip = QPolygonF([QPointF(hx - 10, r.bottom() - 1), QPointF(hx + 10, r.bottom() - 1), QPointF(hx, r.bottom() + 11)])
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

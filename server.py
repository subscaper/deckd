#!/usr/bin/env python3
"""deckd: drive Mirabox and Elgato stream decks and configure them from a web page.

    python3 server.py [--host 127.0.0.1] [--port 9320]

Only stdlib + Pillow. Config lives in data/config.json, icons in data/icons/,
Python scripts in scripts/, custom action types in plugins/. Every connected
deck runs at once, each with its own pages.
"""

from __future__ import annotations

import argparse
import base64
import hmac
import hashlib
import io
import json
import mimetypes
import os
import queue
import re
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from actions import Context, Registry, list_scripts
from deck import MODELS_BY_ID, Found, HidDeck, KeyEvent, Model, find_decks
from render import is_animated, render_key

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
DATA = Path(os.environ.get("DECKD_DATA", ROOT / "data"))
ICONS = DATA / "icons"
CONFIG = DATA / "config.json"

DEFAULT_SETTINGS = {
    "transition": "wipe",
    "screensaver": {"enabled": False, "minutes": 10, "mode": "dim", "level": 5},
    "sleep": {"enabled": True, "minutes": 60},
}

DEFAULT_PAGES = [
    {
        "id": "main",
        "name": "Main",
        "keys": {
            "0": {"label": "Hello", "glyph": "★", "bg": "#2563eb", "bg2": "#7c3aed",
                  "gradient": "diagonal", "pressEffect": "shrink", "resultEffect": "all",
                  "action": {"type": "command", "cmd": "echo 'Hello from the deck'"}},
            "1": {"label": "Vol −", "glyph": "−", "bg": "#334155",
                  "action": {"type": "volume", "op": "down", "step": 5}},
            "2": {"label": "Vol +", "glyph": "+", "bg": "#334155",
                  "action": {"type": "volume", "op": "up", "step": 5}},
            "3": {"label": "Mute", "glyph": "♪", "bg": "#b91c1c",
                  "action": {"type": "volume", "op": "mute"}},
            "4": {"label": "Page 2", "glyph": "→", "bg": "#15803d", "bg2": "#052e16",
                  "gradient": "vertical", "action": {"type": "page", "page": "page2"}},
            "5": {"label": "Bright", "glyph": "☀", "bg": "#a16207",
                  "action": {"type": "brightness", "op": "cycle"}},
            "6": {"label": "Clock", "glyph": "", "bg": "#0f172a", "border": "#38bdf8", "borderWidth": 3,
                  "action": {"type": "none"},
                  "feedback": {"enabled": True, "interval": 1, "type": "python", "script": "clock.py"}},
            "7": {"label": "CPU", "bg": "#111827", "effect": "none",
                  "action": {"type": "python", "script": "cpu.py"},
                  "feedback": {"enabled": True, "interval": 3, "type": "python", "script": "cpu.py"}},
            "8": {"label": "Party", "glyph": "✦", "bg": "#18181b", "effect": "rainbow",
                  "action": {"type": "none"}},
        },
    },
    {
        "id": "page2",
        "name": "Page 2",
        "keys": {
            "0": {"label": "Back", "glyph": "←", "bg": "#15803d",
                  "action": {"type": "page", "page": "__back"}},
            "7": {"label": "Uptime", "glyph": "↑", "bg": "#7c3aed", "resultEffect": "all",
                  "action": {"type": "command", "cmd": "uptime -p"}},
        },
    },
]

FLASH_SECONDS = 0.6


def _copy(x):
    return json.loads(json.dumps(x))


# ------------------------------------------------------------- one deck
class Session:
    """Everything about one deck: its saved pages plus live state.

    Exists for every deck in the config, plugged in or not; ``deck`` is the
    driver while it is connected.
    """

    def __init__(self, app: "App", did: str, model: Model) -> None:
        self.app, self.id, self.model = app, did, model
        self.deck: HidDeck | None = None
        self.status = "not connected"
        self.page = self.pages[0]["id"]
        self.history: list[str] = []
        self.overrides: dict[tuple[str, int], dict] = {}   # live faces set by scripts/API
        self.pressed: set[int] = set()
        self.flashes: dict[int, tuple[str, float]] = {}
        self.sent: dict[int, bytes] = {}                     # hash of last image per key
        self.last_activity = time.monotonic()
        self.asleep = False       # screensaver or sleep active
        self.sleeping = False     # deep sleep: screen off, no animation or polling
        self.swallow: set[int] = set()
        self.transitioning = threading.Event()
        self.fb_due: dict[tuple[str, int], float] = {}
        self.fb_running: set[tuple[str, int]] = set()

    # ------------------------------------------------------------ config
    @property
    def cfg(self) -> dict:
        return self.app.config["decks"][self.id]

    @property
    def pages(self) -> list[dict]:
        return self.cfg["pages"]

    @property
    def name(self) -> str:
        return self.cfg.get("name") or self.model.name

    @property
    def brightness(self) -> int:
        return int(self.cfg.get("brightness", 70))

    @property
    def connected(self) -> bool:
        return bool(self.deck and self.deck.connected)

    def page_obj(self, pid: str) -> dict | None:
        return next((p for p in self.pages if p["id"] == pid), None)

    def key_cfg(self, idx: int, pid: str | None = None) -> dict | None:
        page = self.page_obj(pid or self.page)
        return page["keys"].get(str(idx)) if page else None

    def effective(self, idx: int, pid: str | None = None) -> dict | None:
        pid = pid or self.page
        base = self.key_cfg(idx, pid)
        ov = self.overrides.get((pid, idx))
        if ov:
            return {**(base or {}), **ov}
        return base

    def info(self) -> dict:
        d = self.deck
        return {"deck": self.id, "id": self.id, "name": self.name, "model": self.model.id,
                "modelName": self.model.name, "tested": self.model.tested,
                "status": self.status, "connected": self.connected,
                "path": d.path if d else "", "serial": d.serial if d else "",
                "asleep": self.asleep, "sleeping": self.sleeping, "layout": self.model.layout()}

    # ------------------------------------------------------------ events
    def broadcast(self, event: dict) -> None:
        self.app.broadcast({**event, "deck": self.id})

    def set_status(self, status: str) -> None:
        if status != self.status:
            self.status = status
            self.app.log(f"{self.name}: {status}", "info" if status == "connected" else "warn")
            self.broadcast({"type": "status", **self.info()})

    def attach(self, drv: HidDeck) -> None:
        self.deck = drv
        self.sent.clear()
        self.asleep = self.sleeping = False
        self.last_activity = time.monotonic()
        self.set_status("connected")
        self.repaint()

    def detach(self, drv: HidDeck) -> None:
        if self.deck is drv:
            self.deck = None
            self.pressed.clear()
            self.set_status("disconnected")

    # ----------------------------------------------------------- drawing
    def face(self, idx: int, t: float | None = None):
        t = time.monotonic() if t is None else t
        fl = self.flashes.get(idx)
        flash = fl[0] if fl and fl[1] > t else None
        return render_key(self.effective(idx), self.model.image_size(idx), ICONS, t=t,
                          pressed=idx in self.pressed, flash=flash)

    def send(self, keys, force: bool = False) -> None:
        deck = self.deck
        if not deck or not deck.connected:
            return
        t = time.monotonic()
        out = {}
        with self.app.lock:
            for k in keys:
                img = self.face(k, t)
                h = hashlib.blake2b(img.tobytes(), digest_size=12).digest()
                if force or self.sent.get(k) != h:
                    self.sent[k] = h
                    out[k] = img
        if out:
            deck.set_images(out)

    def repaint(self, keys=None) -> None:
        self.send(range(self.model.key_count) if keys is None else keys, force=True)

    def _transition_groups(self, style: str) -> list[list[int]]:
        m = self.model
        n = m.key_count
        cells = [(i // m.cols, i % m.cols, i) for i in range(n)]
        cr = (m.rows - 1) / 2
        cc = (m.cols - (1 if m.side_keys else 0) - 1) / 2
        if style == "wipe":
            key = lambda c: c[1]
        elif style == "cascade":
            key = lambda c: c[0] + c[1]
        elif style == "center":
            key = lambda c: round(abs(c[0] - cr) + abs(c[1] - cc) * 0.9)
        elif style == "rows":
            key = lambda c: c[0]
        else:
            return [list(range(n))]
        groups: dict[float, list[int]] = {}
        for c in cells:
            groups.setdefault(key(c), []).append(c[2])
        return [groups[k] for k in sorted(groups)]

    def goto(self, pid: str, push: bool = True) -> None:
        with self.app.lock:
            if pid == "__back":
                pid = self.history.pop() if self.history else self.pages[0]["id"]
                push = False
            elif pid == "__home":
                pid = self.pages[0]["id"]
            if not self.page_obj(pid) or pid == self.page:
                return
            if push:
                self.history = (self.history + [self.page])[-20:]
            self.page = pid
            self.pressed.clear()
            self.flashes.clear()
        self.broadcast({"type": "page", "page": pid})
        self.transitioning.set()
        try:
            style = self.app.config.get("transition") or "none"
            for group in self._transition_groups(style):
                self.send(group, force=True)
                if style != "none" and self.connected:
                    time.sleep(0.035)
        finally:
            self.transitioning.clear()
        self.fb_due = {k: 0 for k in self.fb_due if k[0] == pid}

    # ------------------------------------------------------------- input
    def wake(self) -> bool:
        """Mark activity; return True if the deck was asleep."""
        self.last_activity = time.monotonic()
        if not self.asleep:
            return False
        self.asleep = self.sleeping = False
        self.sent.clear()
        if self.deck:
            self.deck.set_brightness(self.brightness)
        self.repaint()
        self.broadcast({"type": "status", **self.info()})
        return True

    def on_key(self, ev: KeyEvent) -> None:
        if ev.pressed and self.wake():
            self.swallow.add(ev.key)   # first press only wakes the deck
            return
        if not ev.pressed and ev.key in self.swallow:
            self.swallow.discard(ev.key)
            return
        self.broadcast({"type": "key", "key": ev.key, "pressed": ev.pressed})
        with self.app.lock:
            (self.pressed.add if ev.pressed else self.pressed.discard)(ev.key)
        if self.key_cfg(ev.key):
            self.send([ev.key])
        if ev.pressed:
            self.trigger(ev.key)

    def make_ctx(self, idx: int, pid: str, on_level=None) -> Context:
        key = self.effective(idx, pid) or {}
        label = key.get("label") or key.get("glyph") or f"key {idx + 1}"

        def log(text, level="info"):
            if on_level:
                on_level(level)
            self.app.log(text, level)

        return Context(
            key=idx, page=pid, label=label, log=log, goto=self.goto,
            set_face=lambda face, i=idx, p=pid: self.set_face(p, i, face),
            set_brightness=self.set_brightness, brightness=self.brightness,
            base_url=self.app.base_url, deck=self.id,
        )

    def trigger(self, idx: int) -> None:
        pid = self.page
        key = self.key_cfg(idx, pid)
        if not key:
            return
        action = key.get("action") or {"type": "none"}

        def go():
            levels = []
            ctx = self.make_ctx(idx, pid, levels.append)
            self.app.registry.run(action, ctx)
            mode = key.get("resultEffect") or "errors"
            failed = "error" in levels
            if action.get("type") not in (None, "none", "page") and (
                    (mode == "all") or (mode == "errors" and failed)):
                self.flash(pid, idx, "error" if failed else "ok")

        threading.Thread(target=go, daemon=True).start()

    def flash(self, pid: str, idx: int, kind: str) -> None:
        if pid != self.page:
            return
        self.flashes[idx] = (kind, time.monotonic() + FLASH_SECONDS)
        self.broadcast({"type": "flash", "key": idx, "kind": kind})
        self.send([idx])

    def set_face(self, pid: str, idx: int, face: dict | None) -> None:
        with self.app.lock:
            if face:
                self.overrides[(pid, idx)] = {**self.overrides.get((pid, idx), {}), **face}
            else:
                self.overrides.pop((pid, idx), None)
        if pid == self.page:
            self.send([idx])
        self.broadcast({"type": "face", "page": pid, "key": idx, "face": self.overrides.get((pid, idx))})

    def set_brightness(self, value: int) -> None:
        value = max(0, min(100, int(value)))
        if self.deck:
            self.deck.set_brightness(value)
        with self.app.lock:
            self.cfg["brightness"] = value
            self.app.save()
        self.broadcast({"type": "brightness", "value": value})

    # -------------------------------------------------------- background
    def tick(self) -> None:
        """One animator step: screensaver/sleep, GIFs, effects, result flashes."""
        deck = self.deck
        if not deck or not deck.connected:
            return
        ss = self.app.config.get("screensaver") or {}
        sl = self.app.config.get("sleep") or {}
        idle = time.monotonic() - self.last_activity
        if (sl.get("enabled") and not self.sleeping
                and idle > float(sl.get("minutes") or 60) * 60):
            self.asleep = self.sleeping = True
            deck.clear()
            self.sent.clear()
            deck.set_brightness(0, remember=False)
            self.app.log(f"{self.name} asleep (no touches for {float(sl.get('minutes') or 60):g} min)")
            self.broadcast({"type": "status", **self.info()})
        elif (ss.get("enabled") and not self.asleep
                and idle > float(ss.get("minutes") or 10) * 60):
            self.asleep = True
            if ss.get("mode") == "off":
                deck.clear()
                self.sent.clear()
                deck.set_brightness(0, remember=False)
            else:
                deck.set_brightness(int(ss.get("level") or 5), remember=False)
            self.broadcast({"type": "status", **self.info()})
        if self.transitioning.is_set():
            return
        if self.sleeping or (self.asleep and ss.get("mode") == "off"):
            return
        now = time.monotonic()
        keys = []
        with self.app.lock:
            for i in range(self.model.key_count):
                if i in self.flashes:
                    keys.append(i)
                    if self.flashes[i][1] <= now:
                        del self.flashes[i]
                elif is_animated(self.effective(i), ICONS):
                    keys.append(i)
        if keys:
            self.send(keys)

    def poll(self) -> None:
        """Start any 'feedback' source on the visible page that is due."""
        if self.sleeping or not self.connected:
            return
        pid = self.page
        page = self.page_obj(pid)
        if not page:
            return
        now = time.monotonic()
        for k, key in list(page["keys"].items()):
            fb = key.get("feedback") or {}
            if not fb.get("enabled") or fb.get("type", "none") == "none":
                continue
            slot = (pid, int(k))
            if slot in self.fb_running or self.fb_due.get(slot, 0) > now:
                continue
            self.fb_due[slot] = now + max(0.5, float(fb.get("interval") or 5))
            self.fb_running.add(slot)
            threading.Thread(target=self._run_feedback, args=(slot, fb), daemon=True).start()

    def _run_feedback(self, slot, fb: dict) -> None:
        pid, idx = slot
        try:
            ctx = self.make_ctx(idx, pid)
            quiet = ctx.log
            # Feedback runs are frequent: only surface errors in the activity log.
            ctx.log = lambda text, level="info": quiet(text, level) if level != "info" else None
            self.app.registry.run({**fb, "faceFromResponse": "1"}, ctx)
        finally:
            self.fb_running.discard(slot)


# -------------------------------------------------------------- all decks
class App:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.lock = threading.RLock()
        self.clients: list[queue.Queue] = []
        self.config = self._load()
        self.registry = Registry(self.log)
        self.sessions: dict[str, Session] = {}
        for did, dc in self.config["decks"].items():
            model = MODELS_BY_ID.get(dc.get("model", ""))
            if model:
                self.sessions[did] = Session(self, did, model)
        self.drivers: dict[str, HidDeck] = {}          # hidraw path -> running driver
        self.retry_at: dict[str, float] = {}
        self.stopping = threading.Event()

    # --------------------------------------------------------- persistence
    def _load(self) -> dict:
        DATA.mkdir(parents=True, exist_ok=True)
        ICONS.mkdir(exist_ok=True)
        cfg = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
        for k, v in DEFAULT_SETTINGS.items():
            cfg.setdefault(k, _copy(v))
        cfg.setdefault("decks", {})
        if cfg.get("pages"):
            # Single-deck config from before multi-deck support: it was made on the
            # Mirabox, so the first Mirabox that connects inherits it.
            cfg["unclaimed"] = {"model": "mirabox-293s", "pages": cfg.pop("pages"),
                                "brightness": cfg.pop("brightness", 70)}
        cfg.pop("pages", None)
        cfg.pop("brightness", None)
        tmp = CONFIG.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
        tmp.replace(CONFIG)
        return cfg

    def save(self) -> None:
        tmp = CONFIG.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.config, indent=2, ensure_ascii=False))
        tmp.replace(CONFIG)

    def session_for(self, found: Found) -> Session:
        """The session for a plugged-in deck, creating its config the first time."""
        with self.lock:
            s = self.sessions.get(found.id)
            if s:
                return s
            legacy = self.config.get("unclaimed")
            if legacy and legacy.get("model") == found.model.id:
                pages, bright = legacy["pages"], int(legacy.get("brightness", 70))
                del self.config["unclaimed"]
            else:
                pages, bright = _copy(DEFAULT_PAGES), 70
            names = {d.get("name") for d in self.config["decks"].values()}
            name, n = found.model.name, 2
            while name in names:
                name, n = f"{found.model.name} {n}", n + 1
            self.config["decks"][found.id] = {"model": found.model.id, "name": name,
                                              "serial": found.serial, "brightness": bright,
                                              "pages": pages}
            self.save()
            s = self.sessions[found.id] = Session(self, found.id, found.model)
        self.log(f"New deck: {name} ({found.serial or found.path})")
        self.broadcast({"type": "config"})
        return s

    def default(self) -> Session | None:
        """The deck API calls use when they don't name one: the first connected deck."""
        ss = list(self.sessions.values())
        return next((s for s in ss if s.connected), ss[0] if ss else None)

    # -------------------------------------------------------------- events
    def broadcast(self, event: dict) -> None:
        for q in list(self.clients):
            q.put(event)

    def log(self, text: str, level: str = "info") -> None:
        print(f"[{level}] {text}", flush=True)
        self.broadcast({"type": "log", "level": level, "text": text, "ts": time.time()})

    # --------------------------------------------------------- background
    def scanner(self) -> None:
        """Picks up every supported deck as it is plugged in."""
        while not self.stopping.is_set():
            try:
                now = time.monotonic()
                for found in find_decks():
                    if found.path in self.drivers or self.retry_at.get(found.path, 0) > now:
                        continue
                    sess = self.session_for(found)
                    drv = found.model.driver(found.path, found.serial, found.model,
                                             on_key=sess.on_key, brightness=sess.brightness)
                    try:
                        drv.open()
                    except PermissionError:
                        sess.set_status(f"no permission for {found.path} (install the udev rule)")
                        self.retry_at[found.path] = now + 5
                        continue
                    except OSError as e:
                        sess.set_status(f"cannot open {found.path}: {e}")
                        self.retry_at[found.path] = now + 5
                        continue
                    self.drivers[found.path] = drv
                    threading.Thread(target=self._drive, args=(sess, drv),
                                     name=f"deck {found.path}", daemon=True).start()
            except Exception as e:  # noqa: BLE001 - never kill the scanner
                print("scanner:", e)
            self.stopping.wait(2)

    def _drive(self, sess: Session, drv: HidDeck) -> None:
        try:
            sess.attach(drv)
            drv.run()
        except Exception as e:  # noqa: BLE001
            print(f"deck {drv.path} failed:", e)
        finally:
            self.drivers.pop(drv.path, None)
            sess.detach(drv)

    def animator(self) -> None:
        """Drives GIFs, blink/pulse/rainbow, result flashes and the screensaver on every deck."""
        while True:
            time.sleep(0.08)
            for s in list(self.sessions.values()):
                try:
                    s.tick()
                except Exception as e:  # noqa: BLE001
                    print(f"animator ({s.id}):", e)

    def poller(self) -> None:
        """Runs each visible key's 'feedback' source on its interval, on every deck."""
        while True:
            time.sleep(0.25)
            for s in list(self.sessions.values()):
                try:
                    s.poll()
                except Exception as e:  # noqa: BLE001
                    print(f"poller ({s.id}):", e)

    def stop(self) -> None:
        self.stopping.set()
        for drv in list(self.drivers.values()):
            drv.stop()


app: App


class NoDeck(LookupError):
    pass


# ------------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    server_version = "deckd/1.1"
    password = os.environ.get("DECKD_PASSWORD", "")

    def authorized(self) -> bool:
        """Optional HTTP Basic auth (any username) when DECKD_PASSWORD is set."""
        if not self.password:
            return True
        hdr = self.headers.get("Authorization", "")
        if hdr.startswith("Basic "):
            try:
                _, _, pw = base64.b64decode(hdr[6:]).decode().partition(":")
                if hmac.compare_digest(pw.encode(), self.password.encode()):
                    return True
            except ValueError:
                pass
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="deckd"')
        self.send_header("Content-Length", "0")
        self.end_headers()
        return False

    def log_message(self, fmt, *args):
        pass

    def send_json(self, obj, status=200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def send_bytes(self, data: bytes, ctype: str, cache: bool = False) -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=3600" if cache else "no-store")
        self.end_headers()
        self.wfile.write(data)

    def err(self, status: int, msg: str) -> None:
        self.send_json({"error": msg}, status)

    def body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def jbody(self) -> dict:
        raw = self.body()
        return json.loads(raw) if raw else {}

    def png(self, img) -> None:
        buf = io.BytesIO()
        img.save(buf, "PNG")
        self.send_bytes(buf.getvalue(), "image/png")

    def query(self) -> dict:
        return {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}

    def sess(self, d: dict | None = None) -> Session:
        """The deck a request is for: "deck" in the body or query, else the default."""
        did = (d or {}).get("deck") or self.query().get("deck")
        s = app.sessions.get(did) if did else app.default()
        if not s:
            raise NoDeck(f"no such deck: {did}" if did else "no deck connected yet")
        return s

    def state(self, s: Session | None) -> dict:
        with app.lock:
            settings = {k: app.config.get(k) for k in DEFAULT_SETTINGS}
            out = {
                "decks": [x.info() for x in app.sessions.values()],
                "icons": sorted(f.name for f in ICONS.iterdir() if f.is_file()),
                "actions": app.registry.list(), "scripts": list_scripts(),
            }
            if not s:
                return {**out, "deck": None, "config": {**settings, "pages": []}, "page": None,
                        "status": "not found", "brightness": 70, "faces": {},
                        "layout": {"rows": 0, "cols": 0, "side": []}}
            faces: dict = {}
            for (pid, idx), f in s.overrides.items():
                faces.setdefault(pid, {})[str(idx)] = f
            return {**out, **s.info(), "config": {**settings, "pages": s.pages}, "page": s.page,
                    "brightness": s.brightness, "faces": faces}

    # ----------------------------------------------------------------- GET
    def do_GET(self):
        if not self.authorized():
            return
        p = urlparse(self.path).path
        q = self.query()
        try:
            if p == "/api/state":
                try:
                    s = self.sess()
                except NoDeck:
                    s = app.default()
                return self.send_json(self.state(s))
            if p == "/api/decks":
                return self.send_json({"decks": [x.info() for x in app.sessions.values()]})
            if p == "/api/actions":
                return self.send_json({"actions": app.registry.list(), "scripts": list_scripts()})
            if p == "/api/preview":
                s = self.sess()
                idx = int(q.get("key", 0))
                with app.lock:
                    k = s.effective(idx, q.get("page"))
                return self.png(render_key(k, s.model.image_size(idx) * 2, ICONS))
        except NoDeck as e:
            return self.err(404, str(e))
        except ValueError as e:
            return self.err(400, f"bad request: {e}")
        if p == "/api/events":
            return self.events()
        if p.startswith("/icons/"):
            f = ICONS / Path(p).name
            if f.is_file():
                return self.send_bytes(f.read_bytes(), mimetypes.guess_type(f.name)[0] or "image/png", True)
            return self.err(404, "no such icon")
        name = "index.html" if p in ("", "/") else p.lstrip("/")
        f = (STATIC / name).resolve()
        if f.is_file() and STATIC in f.parents:
            return self.send_bytes(f.read_bytes(), mimetypes.guess_type(f.name)[0] or "text/plain")
        return self.err(404, "not found")

    # ---------------------------------------------------------------- POST
    def do_POST(self):
        if not self.authorized():
            return
        p = urlparse(self.path).path
        try:
            if p == "/api/icons":
                return self.upload_icon()
            if p == "/api/plugins/reload":
                app.registry.reload()
                app.broadcast({"type": "config"})
                return self.send_json({"ok": True, "actions": app.registry.list(), "scripts": list_scripts()})
            d = self.jbody()
            s = self.sess(d)
            if p == "/api/preview":
                idx = int(d.get("key", 0))
                return self.png(render_key(d.get("data"), s.model.image_size(idx) * 2, ICONS,
                                           t=float(d.get("t") or 0)))
            if p == "/api/press":
                if d.get("page") and d["page"] != s.page:
                    s.goto(d["page"])
                s.wake()
                s.trigger(int(d["key"]))
                return self.send_json({"ok": True})
            if p == "/api/face":
                s.set_face(d.get("page") or s.page, int(d["key"]), d.get("face"))
                return self.send_json({"ok": True})
            if p == "/api/page":
                s.wake()
                s.goto(d["page"])
                return self.send_json({"ok": True, "page": s.page})
            if p == "/api/pages":
                pid = uuid.uuid4().hex[:8]
                with app.lock:
                    keys = {}
                    if d.get("copyFrom") and s.page_obj(d["copyFrom"]):
                        keys = _copy(s.page_obj(d["copyFrom"])["keys"])
                    s.pages.append({"id": pid, "name": d.get("name") or "New page", "keys": keys})
                    app.save()
                app.broadcast({"type": "config"})
                return self.send_json({"ok": True, "id": pid})
            if p == "/api/swap":
                a, b = int(d["a"]), int(d["b"])
                copy = bool(d.get("copy"))
                with app.lock:
                    page = s.page_obj(d["page"])
                    if not page:
                        return self.err(404, "no such page")
                    ka, kb = page["keys"].get(str(a)), page["keys"].get(str(b))
                    if copy:
                        if ka:
                            page["keys"][str(b)] = _copy(ka)
                    else:
                        for i, v in ((b, ka), (a, kb)):
                            if v:
                                page["keys"][str(i)] = v
                            else:
                                page["keys"].pop(str(i), None)
                        oa, ob = s.overrides.pop((d["page"], a), None), s.overrides.pop((d["page"], b), None)
                        if oa: s.overrides[(d["page"], b)] = oa
                        if ob: s.overrides[(d["page"], a)] = ob
                    app.save()
                if d["page"] == s.page:
                    s.repaint([a, b])
                app.broadcast({"type": "config"})
                return self.send_json({"ok": True})
        except NoDeck as e:
            return self.err(404, str(e))
        except (KeyError, ValueError, TypeError, json.JSONDecodeError) as e:
            return self.err(400, f"bad request: {e}")
        return self.err(404, "not found")

    def upload_icon(self):
        raw = self.body()
        if len(raw) > 8_000_000:
            return self.err(413, "icon too large (8 MB max)")
        orig = self.headers.get("X-Filename", "icon.png")
        stem = re.sub(r"[^A-Za-z0-9_-]+", "-", Path(orig).stem)[:40] or "icon"
        ext = Path(orig).suffix.lower()
        if ext not in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"):
            return self.err(400, "unsupported image type")
        name = f"{stem}-{uuid.uuid4().hex[:6]}{ext}"
        (ICONS / name).write_bytes(raw)
        try:
            from PIL import Image
            Image.open(ICONS / name).verify()
        except Exception:
            (ICONS / name).unlink(missing_ok=True)
            return self.err(400, "not a valid image")
        app.broadcast({"type": "config"})
        return self.send_json({"ok": True, "icon": name})

    # ----------------------------------------------------------------- PUT
    def do_PUT(self):
        if not self.authorized():
            return
        p = urlparse(self.path).path
        try:
            d = self.jbody()
            if p == "/api/settings":
                with app.lock:
                    if "transition" in d:
                        app.config["transition"] = str(d["transition"])
                    for k in ("screensaver", "sleep"):
                        if isinstance(d.get(k), dict):
                            app.config[k] = {**app.config.get(k, {}), **d[k]}
                    app.save()
                for s in app.sessions.values():
                    s.wake()
                app.broadcast({"type": "config"})
                return self.send_json({"ok": True})
            s = self.sess(d)
            if p == "/api/key":
                idx = int(d["key"])
                if not 0 <= idx < s.model.key_count:
                    return self.err(400, "bad key")
                with app.lock:
                    page = s.page_obj(d["page"])
                    if not page:
                        return self.err(404, "no such page")
                    if d.get("data"):
                        page["keys"][str(idx)] = d["data"]
                    else:
                        page["keys"].pop(str(idx), None)
                    # editing a key resets any live face so the edit is visible
                    s.overrides.pop((d["page"], idx), None)
                    s.fb_due.pop((d["page"], idx), None)
                    app.save()
                if d["page"] == s.page:
                    s.repaint([idx])
                app.broadcast({"type": "config", "except": d.get("client")})
                return self.send_json({"ok": True})
            if p == "/api/brightness":
                s.wake()
                s.set_brightness(int(d["value"]))
                return self.send_json({"ok": True, "value": s.brightness})
            if p == "/api/deck":
                with app.lock:
                    if str(d.get("name") or "").strip():
                        s.cfg["name"] = str(d["name"]).strip()[:60]
                    app.save()
                app.broadcast({"type": "config"})
                return self.send_json({"ok": True})
            m = re.fullmatch(r"/api/pages/([\w-]+)", p)
            if m:
                with app.lock:
                    page = s.page_obj(m[1])
                    if not page:
                        return self.err(404, "no such page")
                    page["name"] = d.get("name") or page["name"]
                    if "index" in d:  # reorder
                        s.pages.remove(page)
                        s.pages.insert(max(0, min(len(s.pages), int(d["index"]))), page)
                    app.save()
                app.broadcast({"type": "config"})
                return self.send_json({"ok": True})
        except NoDeck as e:
            return self.err(404, str(e))
        except (KeyError, ValueError, TypeError, json.JSONDecodeError) as e:
            return self.err(400, f"bad request: {e}")
        return self.err(404, "not found")

    # -------------------------------------------------------------- DELETE
    def do_DELETE(self):
        if not self.authorized():
            return
        p = urlparse(self.path).path
        m = re.fullmatch(r"/api/icons/([^/]+)", p)
        if m:
            (ICONS / Path(m[1]).name).unlink(missing_ok=True)
            app.broadcast({"type": "config"})
            return self.send_json({"ok": True})
        try:
            s = self.sess()
        except NoDeck as e:
            return self.err(404, str(e))
        if p == "/api/deck":
            # Forget a deck that is not plugged in (its pages are deleted).
            if s.connected:
                return self.err(400, "unplug the deck before forgetting it")
            with app.lock:
                del app.sessions[s.id]
                del app.config["decks"][s.id]
                app.save()
            app.broadcast({"type": "config"})
            return self.send_json({"ok": True})
        m = re.fullmatch(r"/api/pages/([\w-]+)", p)
        if m:
            with app.lock:
                if len(s.pages) <= 1:
                    return self.err(400, "cannot delete the last page")
                s.cfg["pages"] = [pg for pg in s.pages if pg["id"] != m[1]]
                s.history = [h for h in s.history if h != m[1]]
                app.save()
                moved = s.page == m[1]
            if moved:
                s.page = ""
                s.goto("__home", push=False)
            app.broadcast({"type": "config"})
            return self.send_json({"ok": True})
        return self.err(404, "not found")

    # -------------------------------------------------------------- events
    def events(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        q: queue.Queue = queue.Queue()
        app.clients.append(q)
        try:
            while True:
                try:
                    ev = q.get(timeout=15)
                    self.wfile.write(f"data: {json.dumps(ev, ensure_ascii=False)}\n\n".encode())
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            app.clients.remove(q)


def main() -> None:
    global app
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default=os.environ.get("DECKD_HOST", "127.0.0.1"))
    ap.add_argument("--port", type=int, default=int(os.environ.get("DECKD_PORT", 9320)))
    args = ap.parse_args()

    base = f"http://{'127.0.0.1' if args.host in ('0.0.0.0', '::') else args.host}:{args.port}"
    app = App(base)
    threading.Thread(target=app.scanner, name="scanner", daemon=True).start()
    threading.Thread(target=app.animator, name="animator", daemon=True).start()
    threading.Thread(target=app.poller, name="poller", daemon=True).start()
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    srv.daemon_threads = True
    print(f"deckd: {base}  (UI at http://{args.host}:{args.port}/)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop()


if __name__ == "__main__":
    main()

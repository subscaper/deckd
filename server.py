#!/usr/bin/env python3
"""deckd: drive a Mirabox stream deck and configure it from a web page.

    python3 server.py [--host 127.0.0.1] [--port 9320]

Only stdlib + Pillow. Config lives in data/config.json, icons in data/icons/,
Python scripts in scripts/, custom action types in plugins/.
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
from deck import COLS, KEY_COUNT, ROWS, SIDE_KEYS, Deck, KeyEvent, image_size
from render import is_animated, render_key

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
DATA = Path(os.environ.get("DECKD_DATA", ROOT / "data"))
ICONS = DATA / "icons"
CONFIG = DATA / "config.json"

DEFAULT_SETTINGS = {
    "brightness": 70,
    "transition": "wipe",
    "screensaver": {"enabled": False, "minutes": 10, "mode": "dim", "level": 5},
    "sleep": {"enabled": True, "minutes": 60},
}

DEFAULT_CONFIG = {
    **DEFAULT_SETTINGS,
    "pages": [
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
    ],
}

FLASH_SECONDS = 0.6


# ------------------------------------------------------------------ state
class App:
    def __init__(self, base_url: str) -> None:
        self.base_url = base_url
        self.lock = threading.RLock()
        self.clients: list[queue.Queue] = []
        self.config = self._load()
        self.page = self.config["pages"][0]["id"]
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
        self.registry = Registry(self.log)
        self.deck = Deck(on_key=self.on_key, on_connect=self.on_connect, on_status=self.on_status)
        self.deck.brightness = int(self.config.get("brightness", 70))

    # --------------------------------------------------------- persistence
    def _load(self) -> dict:
        DATA.mkdir(parents=True, exist_ok=True)
        ICONS.mkdir(exist_ok=True)
        if CONFIG.exists():
            cfg = json.loads(CONFIG.read_text())
            if cfg.get("pages"):
                for k, v in DEFAULT_SETTINGS.items():
                    cfg.setdefault(k, json.loads(json.dumps(v)))
                return cfg
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        CONFIG.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
        return cfg

    def save(self) -> None:
        tmp = CONFIG.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.config, indent=2, ensure_ascii=False))
        tmp.replace(CONFIG)

    def page_obj(self, pid: str) -> dict | None:
        return next((p for p in self.config["pages"] if p["id"] == pid), None)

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

    # -------------------------------------------------------------- events
    def broadcast(self, event: dict) -> None:
        for q in list(self.clients):
            q.put(event)

    def log(self, text: str, level: str = "info") -> None:
        print(f"[{level}] {text}", flush=True)
        self.broadcast({"type": "log", "level": level, "text": text, "ts": time.time()})

    def on_status(self, status: str) -> None:
        self.log(f"Deck: {status}", "info" if status == "connected" else "warn")
        self.broadcast({"type": "status", **self.status()})

    def status(self) -> dict:
        return {"status": self.deck.status, "path": self.deck.path, "serial": self.deck.serial,
                "asleep": self.asleep, "sleeping": self.sleeping}

    def on_connect(self) -> None:
        self.sent.clear()
        self.repaint()

    # ------------------------------------------------------------- drawing
    def face(self, idx: int, t: float | None = None):
        t = time.monotonic() if t is None else t
        fl = self.flashes.get(idx)
        flash = fl[0] if fl and fl[1] > t else None
        return render_key(self.effective(idx), image_size(idx), ICONS, t=t,
                          pressed=idx in self.pressed, flash=flash)

    def send(self, keys, force: bool = False) -> None:
        if not self.deck.connected:
            return
        t = time.monotonic()
        out = {}
        with self.lock:
            for k in keys:
                img = self.face(k, t)
                h = hashlib.blake2b(img.tobytes(), digest_size=12).digest()
                if force or self.sent.get(k) != h:
                    self.sent[k] = h
                    out[k] = img
        if out:
            self.deck.set_images(out)

    def repaint(self, keys=None) -> None:
        self.send(range(KEY_COUNT) if keys is None else keys, force=True)

    def _transition_groups(self, style: str) -> list[list[int]]:
        cells = [(i // COLS, i % COLS, i) for i in range(KEY_COUNT)]
        if style == "wipe":
            key = lambda c: c[1]
        elif style == "cascade":
            key = lambda c: c[0] + c[1]
        elif style == "center":
            key = lambda c: round(abs(c[0] - 1) + abs(c[1] - 2) * 0.9)
        elif style == "rows":
            key = lambda c: c[0]
        else:
            return [list(range(KEY_COUNT))]
        groups: dict[float, list[int]] = {}
        for c in cells:
            groups.setdefault(key(c), []).append(c[2])
        return [groups[k] for k in sorted(groups)]

    def goto(self, pid: str, push: bool = True) -> None:
        with self.lock:
            if pid == "__back":
                pid = self.history.pop() if self.history else self.config["pages"][0]["id"]
                push = False
            elif pid == "__home":
                pid = self.config["pages"][0]["id"]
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
            style = self.config.get("transition") or "none"
            for group in self._transition_groups(style):
                self.send(group, force=True)
                if style != "none":
                    time.sleep(0.035)
        finally:
            self.transitioning.clear()
        self.fb_due = {k: 0 for k in self.fb_due if k[0] == pid}

    # --------------------------------------------------------------- input
    def wake(self) -> bool:
        """Mark activity; return True if the deck was asleep."""
        self.last_activity = time.monotonic()
        if not self.asleep:
            return False
        self.asleep = self.sleeping = False
        self.sent.clear()
        self.deck.set_brightness(int(self.config.get("brightness", 70)))
        self.repaint()
        self.broadcast({"type": "status", **self.status()})
        return True

    def on_key(self, ev: KeyEvent) -> None:
        if ev.pressed and self.wake():
            self.swallow.add(ev.key)   # first press only wakes the deck
            return
        if not ev.pressed and ev.key in self.swallow:
            self.swallow.discard(ev.key)
            return
        self.broadcast({"type": "key", "key": ev.key, "pressed": ev.pressed})
        with self.lock:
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
            self.log(text, level)

        return Context(
            key=idx, page=pid, label=label, log=log, goto=self.goto,
            set_face=lambda face, i=idx, p=pid: self.set_face(p, i, face),
            set_brightness=self.set_brightness, brightness=self.deck.brightness,
            base_url=self.base_url,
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
            self.registry.run(action, ctx)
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
        with self.lock:
            if face:
                self.overrides[(pid, idx)] = {**self.overrides.get((pid, idx), {}), **face}
            else:
                self.overrides.pop((pid, idx), None)
        if pid == self.page:
            self.send([idx])
        self.broadcast({"type": "face", "page": pid, "key": idx, "face": self.overrides.get((pid, idx))})

    def set_brightness(self, value: int) -> None:
        self.deck.set_brightness(value)
        with self.lock:
            self.config["brightness"] = self.deck.brightness
            self.save()
        self.broadcast({"type": "brightness", "value": self.deck.brightness})

    # --------------------------------------------------------- background
    def animator(self) -> None:
        """Drives GIFs, blink/pulse/rainbow, result flashes and the screensaver."""
        while True:
            time.sleep(0.08)
            try:
                ss = self.config.get("screensaver") or {}
                sl = self.config.get("sleep") or {}
                idle = time.monotonic() - self.last_activity
                if (sl.get("enabled") and not self.sleeping and self.deck.connected
                        and idle > float(sl.get("minutes") or 60) * 60):
                    self.asleep = self.sleeping = True
                    self.deck.clear()
                    self.sent.clear()
                    self.deck.set_brightness(0, remember=False)
                    self.log("Deck asleep (no touches for %g min)" % float(sl.get("minutes") or 60))
                    self.broadcast({"type": "status", **self.status()})
                elif (ss.get("enabled") and not self.asleep and self.deck.connected
                        and idle > float(ss.get("minutes") or 10) * 60):
                    self.asleep = True
                    if ss.get("mode") == "off":
                        self.deck.clear()
                        self.sent.clear()
                        self.deck.set_brightness(0, remember=False)
                    else:
                        self.deck.set_brightness(int(ss.get("level") or 5), remember=False)
                    self.broadcast({"type": "status", **self.status()})
                if self.transitioning.is_set() or not self.deck.connected:
                    continue
                if self.sleeping or (self.asleep and ss.get("mode") == "off"):
                    continue
                now = time.monotonic()
                keys = []
                with self.lock:
                    for i in range(KEY_COUNT):
                        if i in self.flashes:
                            keys.append(i)
                            if self.flashes[i][1] <= now:
                                del self.flashes[i]
                        elif is_animated(self.effective(i), ICONS):
                            keys.append(i)
                if keys:
                    self.send(keys)
            except Exception as e:  # noqa: BLE001
                print("animator:", e)

    def poller(self) -> None:
        """Runs each visible key's 'feedback' source on its interval."""
        while True:
            time.sleep(0.25)
            if self.sleeping:
                continue
            pid = self.page
            page = self.page_obj(pid)
            if not page:
                continue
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
            self.registry.run({**fb, "faceFromResponse": "1"}, ctx)
        finally:
            self.fb_running.discard(slot)


app: App


# ------------------------------------------------------------------- http
class Handler(BaseHTTPRequestHandler):
    server_version = "deckd/1.0"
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

    def state(self) -> dict:
        with app.lock:
            faces: dict = {}
            for (pid, idx), f in app.overrides.items():
                faces.setdefault(pid, {})[str(idx)] = f
            return {
                "config": app.config, "page": app.page, **app.status(),
                "brightness": app.deck.brightness,
                "layout": {"rows": ROWS, "cols": COLS, "side": sorted(SIDE_KEYS)},
                "icons": sorted(f.name for f in ICONS.iterdir() if f.is_file()),
                "actions": app.registry.list(), "scripts": list_scripts(), "faces": faces,
            }

    # ----------------------------------------------------------------- GET
    def do_GET(self):
        if not self.authorized():
            return
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        p = u.path
        if p == "/api/state":
            return self.send_json(self.state())
        if p == "/api/actions":
            return self.send_json({"actions": app.registry.list(), "scripts": list_scripts()})
        if p == "/api/preview":
            idx = int(q.get("key", 0))
            with app.lock:
                k = app.effective(idx, q.get("page"))
            return self.png(render_key(k, image_size(idx) * 2, ICONS))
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
            if p == "/api/preview":
                d = self.jbody()
                idx = int(d.get("key", 0))
                return self.png(render_key(d.get("data"), image_size(idx) * 2, ICONS,
                                           t=float(d.get("t") or 0)))
            if p == "/api/press":
                d = self.jbody()
                if d.get("page") and d["page"] != app.page:
                    app.goto(d["page"])
                app.wake()
                app.trigger(int(d["key"]))
                return self.send_json({"ok": True})
            if p == "/api/face":
                d = self.jbody()
                app.set_face(d.get("page") or app.page, int(d["key"]), d.get("face"))
                return self.send_json({"ok": True})
            if p == "/api/page":
                app.wake()
                app.goto(self.jbody()["page"])
                return self.send_json({"ok": True, "page": app.page})
            if p == "/api/pages":
                d = self.jbody()
                pid = uuid.uuid4().hex[:8]
                with app.lock:
                    keys = {}
                    if d.get("copyFrom") and app.page_obj(d["copyFrom"]):
                        keys = json.loads(json.dumps(app.page_obj(d["copyFrom"])["keys"]))
                    app.config["pages"].append({"id": pid, "name": d.get("name") or "New page", "keys": keys})
                    app.save()
                app.broadcast({"type": "config"})
                return self.send_json({"ok": True, "id": pid})
            if p == "/api/swap":
                d = self.jbody()
                a, b = int(d["a"]), int(d["b"])
                copy = bool(d.get("copy"))
                with app.lock:
                    page = app.page_obj(d["page"])
                    if not page:
                        return self.err(404, "no such page")
                    ka, kb = page["keys"].get(str(a)), page["keys"].get(str(b))
                    if copy:
                        if ka:
                            page["keys"][str(b)] = json.loads(json.dumps(ka))
                    else:
                        for i, v in ((b, ka), (a, kb)):
                            if v:
                                page["keys"][str(i)] = v
                            else:
                                page["keys"].pop(str(i), None)
                        oa, ob = app.overrides.pop((d["page"], a), None), app.overrides.pop((d["page"], b), None)
                        if oa: app.overrides[(d["page"], b)] = oa
                        if ob: app.overrides[(d["page"], a)] = ob
                    app.save()
                if d["page"] == app.page:
                    app.repaint([a, b])
                app.broadcast({"type": "config"})
                return self.send_json({"ok": True})
            if p == "/api/plugins/reload":
                app.registry.reload()
                app.broadcast({"type": "config"})
                return self.send_json({"ok": True, "actions": app.registry.list(), "scripts": list_scripts()})
            if p == "/api/icons":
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
        except (KeyError, ValueError, TypeError, json.JSONDecodeError) as e:
            return self.err(400, f"bad request: {e}")
        return self.err(404, "not found")

    # ----------------------------------------------------------------- PUT
    def do_PUT(self):
        if not self.authorized():
            return
        p = urlparse(self.path).path
        try:
            if p == "/api/key":
                d = self.jbody()
                idx = int(d["key"])
                if not 0 <= idx < KEY_COUNT:
                    return self.err(400, "bad key")
                with app.lock:
                    page = app.page_obj(d["page"])
                    if not page:
                        return self.err(404, "no such page")
                    if d.get("data"):
                        page["keys"][str(idx)] = d["data"]
                    else:
                        page["keys"].pop(str(idx), None)
                    # editing a key resets any live face so the edit is visible
                    app.overrides.pop((d["page"], idx), None)
                    app.fb_due.pop((d["page"], idx), None)
                    app.save()
                if d["page"] == app.page:
                    app.repaint([idx])
                app.broadcast({"type": "config", "except": d.get("client")})
                return self.send_json({"ok": True})
            if p == "/api/brightness":
                app.wake()
                app.set_brightness(int(self.jbody()["value"]))
                return self.send_json({"ok": True, "value": app.deck.brightness})
            if p == "/api/settings":
                d = self.jbody()
                with app.lock:
                    if "transition" in d:
                        app.config["transition"] = str(d["transition"])
                    if isinstance(d.get("screensaver"), dict):
                        app.config["screensaver"] = {**app.config.get("screensaver", {}), **d["screensaver"]}
                    if isinstance(d.get("sleep"), dict):
                        app.config["sleep"] = {**app.config.get("sleep", {}), **d["sleep"]}
                    app.save()
                app.wake()
                app.broadcast({"type": "config"})
                return self.send_json({"ok": True})
            m = re.fullmatch(r"/api/pages/([\w-]+)", p)
            if m:
                d = self.jbody()
                with app.lock:
                    page = app.page_obj(m[1])
                    if not page:
                        return self.err(404, "no such page")
                    page["name"] = d.get("name") or page["name"]
                    if "index" in d:  # reorder
                        pages = app.config["pages"]
                        pages.remove(page)
                        pages.insert(max(0, min(len(pages), int(d["index"]))), page)
                    app.save()
                app.broadcast({"type": "config"})
                return self.send_json({"ok": True})
        except (KeyError, ValueError, TypeError, json.JSONDecodeError) as e:
            return self.err(400, f"bad request: {e}")
        return self.err(404, "not found")

    # -------------------------------------------------------------- DELETE
    def do_DELETE(self):
        if not self.authorized():
            return
        p = urlparse(self.path).path
        m = re.fullmatch(r"/api/pages/([\w-]+)", p)
        if m:
            with app.lock:
                if len(app.config["pages"]) <= 1:
                    return self.err(400, "cannot delete the last page")
                app.config["pages"] = [pg for pg in app.config["pages"] if pg["id"] != m[1]]
                app.history = [h for h in app.history if h != m[1]]
                app.save()
                moved = app.page == m[1]
            if moved:
                app.page = ""
                app.goto("__home", push=False)
            app.broadcast({"type": "config"})
            return self.send_json({"ok": True})
        m = re.fullmatch(r"/api/icons/([^/]+)", p)
        if m:
            (ICONS / Path(m[1]).name).unlink(missing_ok=True)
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
    app.deck.start()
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
        app.deck.stop()


if __name__ == "__main__":
    main()

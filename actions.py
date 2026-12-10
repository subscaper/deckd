"""Action registry.

Every action type is described by a schema the web UI renders as a form, and a
``run(params, ctx)`` function. Built-ins live here; anything in ``plugins/*.py``
that defines ``ACTION`` and ``run`` is added on load (see plugins/README.md).

Field types understood by the UI:
  text, textarea, number, select (with "options"), page, script, color
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent
PLUGINS = ROOT / "plugins"
SCRIPTS = ROOT / "scripts"


@dataclass
class Context:
    """What an action can do to the app. Passed to every run()."""

    key: int
    page: str
    label: str
    log: Callable[..., None]           # log(text, level="info")
    goto: Callable[[str], None]        # goto(page_id | "__back" | "__home")
    set_face: Callable[[dict], None]   # set_face({"label":..,"glyph":..,"bg":..,"fg":..}) for this key
    set_brightness: Callable[[int], None]
    brightness: int
    base_url: str
    deck: str = ""                    # id of the deck the key is on


def _face_from_output(out: str, ctx: Context) -> None:
    """If the last line of output is a JSON object, use it to update the key face."""
    lines = [ln for ln in out.strip().splitlines() if ln.strip()]
    if not lines:
        return
    try:
        obj = json.loads(lines[-1])
    except ValueError:
        return
    if isinstance(obj, dict) and obj.keys() & {"label", "glyph", "bg", "fg", "icon"}:
        ctx.set_face(obj)


def _env(ctx: Context) -> dict:
    return {
        **os.environ,
        "DECKD_KEY": str(ctx.key),
        "DECKD_PAGE": ctx.page,
        "DECKD_LABEL": ctx.label,
        "DECKD_URL": ctx.base_url,
        "DECKD_DECK": ctx.deck,
        "PYTHONUNBUFFERED": "1",
    }


def _report(ctx: Context, proc: subprocess.CompletedProcess) -> None:
    out = (proc.stdout or "") + (proc.stderr or "")
    tail = "\n".join(out.strip().splitlines()[-6:])
    ctx.log(f"{ctx.label}: exit {proc.returncode}" + (f"\n{tail}" if tail else ""),
            "info" if proc.returncode == 0 else "error")
    if proc.returncode == 0:
        _face_from_output(proc.stdout or "", ctx)


# --------------------------------------------------------------- built-ins
def run_command(p: dict, ctx: Context) -> None:
    cmd = (p.get("cmd") or "").strip()
    if not cmd:
        return
    proc = subprocess.run(["bash", "-lc", cmd], capture_output=True, text=True,
                          timeout=float(p.get("timeout") or 120), env=_env(ctx), cwd=str(ROOT))
    _report(ctx, proc)


def run_python(p: dict, ctx: Context) -> None:
    script = Path(p.get("script") or "").name
    if not script:
        raise ValueError("no script chosen")
    path = SCRIPTS / script
    if not path.is_file():
        raise FileNotFoundError(f"scripts/{script} not found")
    python = (p.get("python") or "").strip() or sys.executable
    args = (p.get("args") or "").split()
    proc = subprocess.run([python, str(path), *args], capture_output=True, text=True,
                          timeout=float(p.get("timeout") or 120), env=_env(ctx), cwd=str(SCRIPTS))
    _report(ctx, proc)


def run_http(p: dict, ctx: Context) -> None:
    url = (p.get("url") or "").strip()
    if not url:
        raise ValueError("no URL set")
    body = p.get("body") or None
    req = urllib.request.Request(url, method=p.get("method") or "POST",
                                 data=body.encode() if body else None)
    if body:
        req.add_header("Content-Type", p.get("contentType") or "application/json")
    for line in (p.get("headers") or "").splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            req.add_header(k.strip(), v.strip())
    with urllib.request.urlopen(req, timeout=float(p.get("timeout") or 15)) as resp:
        text = resp.read(4096).decode(errors="replace")
        ctx.log(f"{ctx.label}: HTTP {resp.status}" + (f"\n{text[:300]}" if text.strip() else ""))
        if p.get("faceFromResponse"):
            _face_from_output(text, ctx)


def run_page(p: dict, ctx: Context) -> None:
    ctx.goto(p.get("page") or "__back")


def run_volume(p: dict, ctx: Context) -> None:
    op, step = p.get("op") or "up", int(p.get("step") or 5)
    if shutil.which("wpctl"):  # PipeWire on the host
        args = {
            "up": ["set-volume", "-l", "1.5", "@DEFAULT_AUDIO_SINK@", f"{step}%+"],
            "down": ["set-volume", "@DEFAULT_AUDIO_SINK@", f"{step}%-"],
            "mute": ["set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"],
            "mic": ["set-mute", "@DEFAULT_AUDIO_SOURCE@", "toggle"],
        }[op]
        cmd, get = ["wpctl", *args], ["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"]
    else:  # pactl talks to PulseAudio or pipewire-pulse (e.g. from the container)
        args = {
            "up": ["set-sink-volume", "@DEFAULT_SINK@", f"+{step}%"],
            "down": ["set-sink-volume", "@DEFAULT_SINK@", f"-{step}%"],
            "mute": ["set-sink-mute", "@DEFAULT_SINK@", "toggle"],
            "mic": ["set-source-mute", "@DEFAULT_SOURCE@", "toggle"],
        }[op]
        cmd, get = ["pactl", *args], ["pactl", "get-sink-volume", "@DEFAULT_SINK@"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or f"{cmd[0]} failed")
    v = subprocess.run(get, capture_output=True, text=True, timeout=10).stdout.strip()
    ctx.log(f"{ctx.label}: {v.splitlines()[0] if v else 'ok'}")


def run_brightness(p: dict, ctx: Context) -> None:
    cur, op = ctx.brightness, p.get("op") or "cycle"
    if op == "up":
        new = min(100, cur + 10)
    elif op == "down":
        new = max(0, cur - 10)
    else:
        levels = [10, 40, 70, 100]
        new = next((l for l in levels if l > cur), levels[0])
    ctx.set_brightness(new)
    ctx.log(f"Brightness {new}%")


BUILTINS: list[tuple[dict, Callable]] = [
    ({"id": "none", "name": "Nothing", "fields": []}, lambda p, c: None),
    ({"id": "command", "name": "Run shell command", "fields": [
        {"name": "cmd", "label": "Command", "type": "textarea", "placeholder": "systemctl --user restart foo"},
        {"name": "timeout", "label": "Timeout (s)", "type": "number", "default": 120},
    ], "help": "Runs with bash -lc. Env: DECKD_KEY, DECKD_PAGE, DECKD_DECK, DECKD_URL. "
               "Print a JSON object as the last line to change the key face."},
     run_command),
    ({"id": "python", "name": "Run Python script", "fields": [
        {"name": "script", "label": "Script (from scripts/)", "type": "script"},
        {"name": "args", "label": "Arguments", "type": "text", "placeholder": "--flag value"},
        {"name": "python", "label": "Interpreter (blank = same as deckd)", "type": "text",
         "placeholder": "/path/to/venv/bin/python"},
        {"name": "timeout", "label": "Timeout (s)", "type": "number", "default": 120},
    ], "help": "Drop .py files in scripts/. Print a JSON object like "
               "{\"label\": \"21°C\", \"bg\": \"#b91c1c\"} as the last line to update the key."},
     run_python),
    ({"id": "http", "name": "HTTP request / webhook", "fields": [
        {"name": "method", "label": "Method", "type": "select", "options": ["POST", "GET", "PUT", "PATCH", "DELETE"],
         "default": "POST", "width": "narrow"},
        {"name": "url", "label": "URL", "type": "text", "placeholder": "https://example.com/hook", "width": "grow"},
        {"name": "headers", "label": "Headers (one per line)", "type": "textarea", "placeholder": "Authorization: Bearer …"},
        {"name": "body", "label": "Body", "type": "textarea", "placeholder": "{\"on\": true}"},
        {"name": "contentType", "label": "Content-Type", "type": "text", "default": "application/json"},
        {"name": "faceFromResponse", "label": "Update key from JSON response", "type": "select",
         "options": [{"value": "", "label": "No"}, {"value": "1", "label": "Yes"}]},
    ]}, run_http),
    ({"id": "page", "name": "Go to page", "fields": [
        {"name": "page", "label": "Page", "type": "page"},
    ]}, run_page),
    ({"id": "volume", "name": "Volume", "fields": [
        {"name": "op", "label": "Operation", "type": "select", "options": [
            {"value": "up", "label": "Up"}, {"value": "down", "label": "Down"},
            {"value": "mute", "label": "Toggle mute"}, {"value": "mic", "label": "Toggle mic mute"}]},
        {"name": "step", "label": "Step %", "type": "number", "default": 5},
    ]}, run_volume),
    ({"id": "brightness", "name": "Deck brightness", "fields": [
        {"name": "op", "label": "Operation", "type": "select", "options": [
            {"value": "cycle", "label": "Cycle 10/40/70/100"},
            {"value": "up", "label": "Up 10%"}, {"value": "down", "label": "Down 10%"}]},
    ]}, run_brightness),
]


class Registry:
    def __init__(self, log: Callable[..., None]):
        self.log = log
        self.schemas: dict[str, dict] = {}
        self.runners: dict[str, Callable] = {}
        self.reload()

    def reload(self) -> None:
        self.schemas, self.runners = {}, {}
        for schema, fn in BUILTINS:
            self.schemas[schema["id"]] = {**schema, "source": "built-in"}
            self.runners[schema["id"]] = fn
        PLUGINS.mkdir(exist_ok=True)
        for f in sorted(PLUGINS.glob("*.py")):
            if f.name.startswith("_"):
                continue
            try:
                spec = importlib.util.spec_from_file_location(f"deckd_plugin_{f.stem}", f)
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)  # type: ignore[union-attr]
                actions = getattr(mod, "ACTIONS", None) or [(mod.ACTION, mod.run)]
                for schema, fn in actions:
                    aid = schema["id"]
                    self.schemas[aid] = {"fields": [], **schema, "source": f"plugins/{f.name}"}
                    self.runners[aid] = fn
            except Exception as e:  # noqa: BLE001
                self.log(f"Plugin {f.name} failed to load: {type(e).__name__}: {e}", "error")
        n = sum(1 for s in self.schemas.values() if s["source"] != "built-in")
        self.log(f"Loaded {len(self.schemas)} action types ({n} from plugins)")

    def list(self) -> list[dict]:
        return list(self.schemas.values())

    def run(self, action: dict, ctx: Context) -> None:
        aid = action.get("type") or "none"
        fn = self.runners.get(aid)
        if not fn:
            ctx.log(f"{ctx.label}: unknown action type '{aid}'", "error")
            return
        try:
            fn(action, ctx)
        except Exception as e:  # noqa: BLE001
            ctx.log(f"{ctx.label}: {type(e).__name__}: {e}", "error")


def list_scripts() -> list[str]:
    SCRIPTS.mkdir(exist_ok=True)
    return sorted(f.name for f in SCRIPTS.glob("*.py") if not f.name.startswith("_"))


def _jsonable(x: Any) -> Any:
    return json.loads(json.dumps(x, default=str))

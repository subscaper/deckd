"""Example plugin: a key that counts its presses and shows the total.

A plugin is any plugins/*.py file defining ACTION (a schema the web UI turns
into a form) and run(params, ctx). Use ACTIONS = [(schema, fn), ...] to
register several. Click "Reload plugins" in the UI after editing.
"""
import json
from pathlib import Path

STATE = Path(__file__).with_name(".counter_state.json")

ACTION = {
    "id": "counter",
    "name": "Counter (example plugin)",
    "help": "Counts presses and shows the count on the key.",
    "fields": [
        {"name": "step", "label": "Step", "type": "number", "default": 1},
        {"name": "color", "label": "Background", "type": "color", "default": "#0e7490"},
        {"name": "reset", "label": "Mode", "type": "select",
         "options": [{"value": "", "label": "Add step"}, {"value": "1", "label": "Reset to zero"}]},
    ],
}


def run(params, ctx):
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    slot = f"{ctx.deck}:{ctx.page}:{ctx.key}"
    n = 0 if params.get("reset") else state.get(slot, 0) + int(params.get("step") or 1)
    state[slot] = n
    STATE.write_text(json.dumps(state))
    ctx.set_face({"glyph": str(n), "bg": params.get("color") or "#0e7490"})
    ctx.log(f"{ctx.label}: count = {n}")

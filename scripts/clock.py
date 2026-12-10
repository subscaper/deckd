"""Live clock key. Used as a 'feedback' (polled every second).

Any script can update its key by printing a JSON object as its last line:
    {"label": "...", "glyph": "...", "bg": "#rrggbb", "fg": "#rrggbb", "icon": "file.png", "effect": "pulse"}
Env vars available: DECKD_KEY, DECKD_PAGE, DECKD_LABEL, DECKD_URL (the deckd API),
DECKD_DECK (the deck id; pass it as "deck" in API calls).
"""
import json
import time

print(json.dumps({"glyph": time.strftime("%H:%M"), "label": time.strftime("%a %d %b")}))

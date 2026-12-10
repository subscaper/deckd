"""Example plugin: Home Assistant service call.

Shows how a plugin can wrap a webhook with a friendlier form.
"""
import json
import urllib.request

ACTION = {
    "id": "homeassistant",
    "name": "Home Assistant service",
    "help": "Calls /api/services/<domain>/<service> with a long-lived access token.",
    "fields": [
        {"name": "base", "label": "Home Assistant URL", "type": "text", "placeholder": "http://homeassistant.local:8123"},
        {"name": "token", "label": "Long-lived token", "type": "text"},
        {"name": "service", "label": "Service", "type": "text", "placeholder": "light.toggle"},
        {"name": "entity", "label": "Entity ID", "type": "text", "placeholder": "light.office"},
    ],
}


def run(p, ctx):
    domain, service = (p.get("service") or "").split(".", 1)
    url = f"{p['base'].rstrip('/')}/api/services/{domain}/{service}"
    req = urllib.request.Request(url, method="POST",
                                 data=json.dumps({"entity_id": p.get("entity")}).encode(),
                                 headers={"Authorization": f"Bearer {p.get('token', '')}",
                                          "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as r:
        ctx.log(f"{ctx.label}: {domain}.{service} -> HTTP {r.status}")

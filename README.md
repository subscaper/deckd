# deckd

A web-configured driver for the **Mirabox HSV293S V3** stream deck (USB `6603:1014`, also `6603:1005`).
15 LCD keys plus 3 side keys. It replaces Companion and the vendor software.

Not affiliated with or endorsed by Mirabox. This is an independent project.

## Run it (Docker)

```sh
docker compose up -d --build
```

Open `http://<this-machine>:9320` from anywhere on your network.

Keys can run commands, so anyone who can reach the page can run them. To require a password (any
username), put it in a `.env` file next to `docker-compose.yml`, then run `docker compose up -d`:

```sh
echo 'DECKD_PASSWORD=choose-something' > .env
```

To go back to localhost-only, change the port line to `"127.0.0.1:9320:9320"`.

The container gets the host's `/dev` and a device-cgroup rule for hidraw only (major `240`; check with
`grep hidraw /proc/devices` and set `HIDRAW_MAJOR` if yours differs). Unplugging and replugging is handled.
Companion or OpenDeck must not be running at the same time.

`data/` (config and icons), `scripts/` and `plugins/` are mounted from this folder, so edits take effect
without a rebuild. Click **⚙ → Reload plugins & scripts**. If your scripts need pip packages, add them
to `requirements.txt` and run `docker compose up -d --build`.

### Without Docker

```sh
sudo cp 99-deckd.rules /etc/udev/rules.d/ && sudo udevadm control --reload-rules && sudo udevadm trigger
python3 server.py            # needs only Python 3 + Pillow
```

The rule grants the `plugdev` group access, so it also works over SSH.

## What's in the UI

* **Look:** label, big glyph, colours, gradients (vertical, horizontal, diagonal, radial), border, outlined text,
  label position and size, icons. Animated GIFs play on the deck. You can drop an image file onto a key.
* **Effects:** idle effect (pulse, breathe, blink, rainbow border), press effect (dim, shrink, invert, flash),
  result flash (green on success, red on failure).
* **Action:** shell command, Python script, HTTP request/webhook, go to page, volume, deck brightness,
  plus anything from plugins.
* **Live:** run a script, command or URL every N seconds and restyle the key from its JSON output
  (the clock and CPU keys are examples).
* **Pages:** add, rename (double-click the tab), duplicate, delete. Settings has page transitions
  (wipe, cascade, from centre, rows) and a screensaver (dim or off after idle; the first press only wakes the deck), plus sleep: screen off with animations and live keys paused after 60 min untouched (configurable).
* Drag a key onto another to swap them (hold Alt to copy). Ctrl+C/V/X, Del and the arrow keys work. Enter runs the selected key.
  Double-click a key to run it. Pressing a physical key selects it in the editor.

## Extending

**Python scripts:** put `*.py` files in `scripts/` and choose "Run Python script". Arguments go to `sys.argv`.
The environment has `DECKD_KEY`, `DECKD_PAGE`, `DECKD_LABEL` and `DECKD_URL`. If the script prints a JSON
object as its last line, that object restyles the key:

```python
print(json.dumps({"label": "21°C", "bg": "#b91c1c", "effect": "pulse"}))
```

Keys: `label`, `glyph`, `bg`, `bg2`, `gradient`, `fg`, `icon`, `border`, `borderWidth`, `effect`.
Shell commands work the same way. HTTP actions can do it too: set "Update key from JSON response".

**Plugins:** a `plugins/*.py` file that defines `ACTION` (a form schema) and `run(params, ctx)` adds a new
action type, and the UI builds its form automatically. See `plugins/counter.py` and `plugins/webhook_json.py`.
`ctx` provides `key`, `page`, `label`, `log()`, `goto()`, `set_face()`, `set_brightness()` and `brightness`.
Field types are `text`, `textarea`, `number`, `select`, `color`, `checkbox`, `page` and `script`.

**HTTP API:** for other apps (examples are also in ⚙ Settings):

| | |
|---|---|
| `POST /api/press {"key":0}` | run a key's action |
| `POST /api/face {"key":2,"face":{...}}` | restyle a key live (`"face":null` resets it) |
| `POST /api/page {"page":"main"}` | switch page (`__back`, `__home` also work) |
| `PUT /api/brightness {"value":40}` | brightness 0-100 |
| `GET /api/events` | Server-Sent Events: key presses, logs, page changes |
| `GET /api/state` | full config and status |

## Files

| | |
|---|---|
| `deck.py` | USB HID driver (`/dev/hidraw`, Mirabox "CRT" protocol v3, JPEG key images) |
| `render.py` | key face renderer: also produces the browser previews, so they match the deck |
| `actions.py` | action registry, built-ins and plugin loader |
| `server.py` | HTTP API, SSE, effects animator, live-key poller, screensaver |
| `static/` | web UI (no build step) |

The protocol details come from the open-source [mirajazz](https://github.com/4ndv/mirajazz) and
[opendeck-akp153](https://github.com/4ndv/opendeck-akp153) projects.

## License

MIT, see [LICENSE](LICENSE).

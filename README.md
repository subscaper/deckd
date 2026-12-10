# deckd

A web-configured driver for stream decks. It replaces Companion and the vendor software.

| Deck | USB id | Keys | Status |
|---|---|---|---|
| Mirabox HSV293S V3 | `6603:1014`, `6603:1005` | 15 LCD + 3 side | tested |
| Elgato Stream Deck XL | `0fd9:006c` | 32 (4×8) | tested |
| Elgato Stream Deck XL 2022 / module | `0fd9:008f`, `0fd9:00ba` | 32 (4×8) | same protocol, not yet tested |
| Elgato Stream Deck MK.2 / Original v2 | `0fd9:0080`, `0fd9:00a5`, `0fd9:00b9`, `0fd9:006d` | 15 (3×5) | same protocol, not yet tested |

Plug in as many as you like: every deck runs at once, each with its own pages, brightness and sleep
timer. Switch between them at the top of the web UI.

Not affiliated with or endorsed by Mirabox or Elgato. This is an independent project.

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
Only one program can drive a deck: stop Companion, OpenDeck, the Elgato app or streamdeck-ui first.

`data/` (config and icons), `scripts/` and `plugins/` are mounted from this folder, so edits take effect
without a rebuild. Click **⚙ → Reload plugins & scripts**. If your scripts need pip packages, add them
to `requirements.txt` and run `docker compose up -d --build`.

### Why Docker

deckd started out as a plain `python3 server.py`. It moved into Docker for these reasons:

* **Device access without changing the host.** Most Linux setups give USB devices to whoever is logged in
  at the screen (`TAG+="uaccess"`). This machine is used over SSH with no desktop session, so that never
  applies. Running deckd directly means installing a udev rule and joining the `plugdev` group. In the
  container deckd runs as root, and a device-cgroup rule lets it use hidraw devices (and nothing else in `/dev`).
* **Nothing to install on the host.** The image has Python, Pillow, the fonts used for key labels, `pactl`
  for the volume keys, and `curl`/`jq` for shell-command keys.
* **Starts on boot and restarts after a crash** (`restart: unless-stopped`), with no systemd unit to write.
  A health check also confirms the web UI is answering.
* **Unplug and replug just work.** The host's `/dev` is mounted live, so a deck that comes back gets a
  new `/dev/hidraw*` node that the container can see.
* **Easy to update or remove:** `docker compose up -d --build` after a change, `docker compose down`
  to stop it. Your config, icons, scripts and plugins live in this folder, not in the image.

The trade-off: shell commands and Python scripts on keys run **inside the container**, not on the host. They
can't see host programs or files outside the mounted folders. Volume keys reach the host's sound server
through its PulseAudio/PipeWire socket. If your keys need to run host programs, use the
[Without Docker](#without-docker) setup.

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
  (wipe, cascade, from centre, rows).
* **Screensaver and sleep:** optionally dim (or blank) a deck after a few idle minutes, and put it to
  sleep after 60 untouched minutes (configurable): screen off, animations and live keys paused. The
  first press only wakes the deck; it doesn't run the key.
* Drag a key onto another to swap them (hold Alt to copy). Ctrl+C/V/X, Del and the arrow keys work. Enter runs the selected key.
  Double-click a key to run it. Pressing a physical key selects it in the editor.

## Multiple decks

Every supported deck that is plugged in runs at the same time. Each deck is remembered by its model and
serial number and keeps its own pages, keys, brightness, live keys and sleep timer. Transition,
screensaver and sleep settings are shared.

* With more than one deck, tabs at the top of the web UI switch which deck you are editing. The grid
  matches the deck: 4×8 for the XL, 3×5 plus the side column for the Mirabox.
* A deck that is unplugged keeps its pages, and you can still edit them. It picks them up when it's back.
* **⚙ Settings → Decks** renames a deck or forgets an unplugged one (its pages are deleted).
* A new deck starts with the example pages. A config from before multi-deck support (one top-level
  `pages` list) is given to the first Mirabox that connects.

## Extending

**Python scripts:** put `*.py` files in `scripts/` and choose "Run Python script". Arguments go to `sys.argv`.
The environment has `DECKD_KEY`, `DECKD_PAGE`, `DECKD_DECK`, `DECKD_LABEL` and `DECKD_URL`. If the script prints a JSON
object as its last line, that object restyles the key:

```python
print(json.dumps({"label": "21°C", "bg": "#b91c1c", "effect": "pulse"}))
```

Keys: `label`, `glyph`, `bg`, `bg2`, `gradient`, `fg`, `icon`, `border`, `borderWidth`, `effect`.
Shell commands work the same way. HTTP actions can do it too: set "Update key from JSON response".

**Plugins:** a `plugins/*.py` file that defines `ACTION` (a form schema) and `run(params, ctx)` adds a new
action type, and the UI builds its form automatically. See `plugins/counter.py` and `plugins/webhook_json.py`.
`ctx` provides `key`, `page`, `deck`, `label`, `log()`, `goto()`, `set_face()`, `set_brightness()` and `brightness`.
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
| `GET /api/decks` | connected and known decks, with their ids |
| `PUT /api/deck {"name":"Desk XL"}` | rename a deck |

With more than one deck, add `"deck":"<id>"` to the JSON (or `?deck=<id>` to the URL). Without it, calls go to
the first connected deck. Scripts get their deck's id in `DECKD_DECK`.

## Files

| | |
|---|---|
| `deck.py` | USB HID drivers over `/dev/hidraw` (Mirabox "CRT" protocol v3, Elgato gen-2 protocol) and device discovery |
| `render.py` | key face renderer: also produces the browser previews, so they match the deck |
| `actions.py` | action registry, built-ins and plugin loader |
| `server.py` | per-deck sessions, HTTP API, SSE, effects animator, live-key poller, screensaver and sleep |
| `static/` | web UI (no build step) |

The protocol details come from the open-source [mirajazz](https://github.com/4ndv/mirajazz) and
[opendeck-akp153](https://github.com/4ndv/opendeck-akp153) projects (Mirabox) and
[python-elgato-streamdeck](https://github.com/abcminiuser/python-elgato-streamdeck) (Elgato).

## License

MIT, see [LICENSE](LICENSE).

"""Drivers for the supported stream decks, talking straight to /dev/hidraw*.

No hidapi needed. Each connected deck gets its own driver object; find_decks()
lists every supported deck that is plugged in.

Mirabox HSV293S V3 (USB 6603:1014 / 6603:1005), protocol from the open-source
mirajazz crate / opendeck-akp153 plugin:

* Every output report is 1 byte report-id (0x00) + 1024 bytes payload.
* Commands start with b"CRT\\0\\0" followed by a 3-letter opcode.
* Images are JPEG, sent as a BAT header (length + key) followed by raw chunks,
  then committed to the screen with STP.
* Input reports (512 bytes) start with b"ACK"; byte 9 is the device key id
  (1-based), byte 10 is 1 for press / 0 for release.

Elgato Stream Deck XL / MK.2 / Original v2 ("gen 2" protocol), from the
open-source python-elgato-streamdeck library:

* Brightness and reset are 32-byte feature reports (0x03 0x08 pct / 0x03 0x02).
* Images are JPEG, rotated 180 degrees, sent as 1024-byte output reports:
  0x02 0x07 key is_last len_lo len_hi page_lo page_hi + up to 1016 bytes.
* Input report 0x01 0x00 len_lo len_hi, then one byte per key (1 = down),
  keys numbered row-major from the top left.
"""

from __future__ import annotations

import fcntl
import io
import os
import re
import select
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from PIL import Image

PACKET = 1024


@dataclass
class KeyEvent:
    key: int
    pressed: bool


@dataclass(frozen=True)
class Model:
    id: str
    name: str
    vid: int
    pids: tuple[int, ...]
    rows: int
    cols: int
    key_px: int
    side_keys: frozenset[int] = frozenset()
    side_px: int = 0
    tested: bool = True
    driver: type = field(default=None, compare=False)  # set below

    @property
    def key_count(self) -> int:
        return self.rows * self.cols

    def image_size(self, key: int) -> int:
        return self.side_px if key in self.side_keys else self.key_px

    def layout(self) -> dict:
        return {"rows": self.rows, "cols": self.cols, "side": sorted(self.side_keys)}


# ------------------------------------------------------------------ base
class HidDeck:
    """One plugged-in deck. run() blocks until it is unplugged or stop() is called."""

    model: Model
    keepalive_every = 0.0  # seconds; 0 = never

    def __init__(self, path: str, serial: str, model: Model, on_key: Callable[[KeyEvent], None],
                 brightness: int = 70):
        self.path, self.serial, self.model = path, serial, model
        self.on_key = on_key
        self.brightness = brightness
        self._fd: int | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()

    @property
    def connected(self) -> bool:
        return self._fd is not None

    # ------------------------------------------------------------ lifecycle
    def open(self) -> None:
        """Open and initialise the device. Raises OSError (e.g. PermissionError)."""
        fd = os.open(self.path, os.O_RDWR)
        with self._lock:
            self._fd = fd
            try:
                self._init()
                self._set_brightness(self.brightness)
                self._clear()
            except OSError:
                pass

    def run(self) -> None:
        fd = self._fd
        assert fd is not None, "call open() first"
        try:
            self._read_loop(fd)
        finally:
            with self._lock:
                if self._fd == fd:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    self._fd = None

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            if self._fd is not None:
                try:
                    self._clear()
                except OSError:
                    pass

    def _read_loop(self, fd: int) -> None:
        import time
        last_ping = time.monotonic()
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select([fd], [], [], 1.0)
                if self.keepalive_every and time.monotonic() - last_ping > self.keepalive_every:
                    self._locked(self._keep_alive)
                    last_ping = time.monotonic()
                if not ready:
                    continue
                data = os.read(fd, 512)
            except OSError:
                return  # unplugged
            for ev in self._parse(data):
                try:
                    self.on_key(ev)
                except Exception as e:  # noqa: BLE001
                    print("key handler failed:", e)

    # ---------------------------------------------------------- raw writes
    def _write(self, report: bytes) -> None:
        assert self._fd is not None
        os.write(self._fd, report)

    def _locked(self, fn: Callable[[], None]) -> bool:
        with self._lock:
            if self._fd is None:
                return False
            try:
                fn()
                return True
            except OSError as e:
                print(f"deck write failed ({self.path}):", e)
                return False

    # ----------------------------------------------------------- public API
    def set_brightness(self, percent: int, remember: bool = True) -> None:
        value = max(0, min(100, int(percent)))
        if remember:
            self.brightness = value
        self._locked(lambda: self._set_brightness(value))

    def clear(self) -> None:
        self._locked(self._clear)

    def set_images(self, images: dict[int, Image.Image]) -> None:
        """Send several key images in one go."""
        encoded = {k: self.encode(img, k) for k, img in images.items()}
        self._locked(lambda: self._send_images(encoded))

    # ------------------------------------------------- per-protocol pieces
    def _init(self) -> None: ...
    def _keep_alive(self) -> None: ...
    def _set_brightness(self, value: int) -> None: raise NotImplementedError
    def _clear(self) -> None: raise NotImplementedError
    def _send_images(self, encoded: dict[int, bytes]) -> None: raise NotImplementedError
    def encode(self, img: Image.Image, key: int) -> bytes: raise NotImplementedError
    def _parse(self, data: bytes) -> list[KeyEvent]: raise NotImplementedError


def _jpeg(img: Image.Image, size: int, transpose) -> bytes:
    img = img.convert("RGB").resize((size, size), Image.LANCZOS).transpose(transpose)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


# --------------------------------------------------------------- Mirabox
HEADER = b"CRT\x00\x00"
# Our key index (row-major, 3x6) -> device key id (0-based; +1 on the wire).
_MIRA_TO_DEVICE = [12, 9, 6, 3, 0, 15, 13, 10, 7, 4, 1, 16, 14, 11, 8, 5, 2, 17]
_MIRA_FROM_DEVICE = {dev + 1: idx for idx, dev in enumerate(_MIRA_TO_DEVICE)}


class MiraboxDeck(HidDeck):
    keepalive_every = 10.0

    def _cmd(self, body: bytes) -> None:
        self._write(b"\x00" + (HEADER + body).ljust(PACKET, b"\x00"))

    def _init(self) -> None:
        self._cmd(b"DIS")

    def _keep_alive(self) -> None:
        self._cmd(b"CONNECT")

    def _set_brightness(self, value: int) -> None:
        self._cmd(b"LIG\x00\x00" + bytes([value]))

    def _clear(self) -> None:
        self._cmd(b"CLE\x00\x00\x00\xff")
        self._cmd(b"STP")

    def encode(self, img: Image.Image, key: int) -> bytes:
        # Device expects rot90 cw + flip both = 90 degrees counter-clockwise.
        return _jpeg(img, self.model.image_size(key), Image.ROTATE_90)

    def _send_images(self, encoded: dict[int, bytes]) -> None:
        for key, jpeg in encoded.items():
            n = len(jpeg)
            self._cmd(b"BAT\x00\x00" + bytes([n >> 8 & 0xFF, n & 0xFF, _MIRA_TO_DEVICE[key] + 1]))
            for i in range(0, n, PACKET):
                self._write(b"\x00" + jpeg[i : i + PACKET].ljust(PACKET, b"\x00"))
        self._cmd(b"STP")

    def _parse(self, data: bytes) -> list[KeyEvent]:
        if not data.startswith(b"ACK") or len(data) < 11:
            return []
        key = _MIRA_FROM_DEVICE.get(data[9])
        return [] if key is None else [KeyEvent(key, data[10] != 0)]


# ---------------------------------------------------------------- Elgato
def _hidiocsfeature(length: int) -> int:
    # _IOC(_IOC_WRITE | _IOC_READ, 'H', 0x06, length)
    return (3 << 30) | (length << 16) | (ord("H") << 8) | 0x06


class ElgatoDeck(HidDeck):
    """Stream Deck XL, MK.2, Original v2 (same "gen 2" protocol, different grids)."""

    IMAGE_HEADER = 8

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._states = [False] * self.model.key_count
        self._black: bytes | None = None

    def _feature(self, payload: bytes) -> None:
        assert self._fd is not None
        buf = bytearray(payload.ljust(32, b"\x00"))
        fcntl.ioctl(self._fd, _hidiocsfeature(len(buf)), buf)

    def _init(self) -> None:
        self._feature(b"\x03\x02")  # reset (also stops any running image stream)

    def _set_brightness(self, value: int) -> None:
        self._feature(bytes([0x03, 0x08, value]))

    def _clear(self) -> None:
        if self._black is None:
            self._black = self.encode(Image.new("RGB", (self.model.key_px,) * 2), 0)
        self._send_images({k: self._black for k in range(self.model.key_count)})

    def encode(self, img: Image.Image, key: int) -> bytes:
        return _jpeg(img, self.model.image_size(key), Image.ROTATE_180)

    def _send_images(self, encoded: dict[int, bytes]) -> None:
        chunk = PACKET - self.IMAGE_HEADER
        for key, jpeg in encoded.items():
            page, sent = 0, 0
            while sent < len(jpeg) or page == 0:
                part = jpeg[sent : sent + chunk]
                sent += len(part)
                last = 1 if sent >= len(jpeg) else 0
                hdr = bytes([0x02, 0x07, key, last, len(part) & 0xFF, len(part) >> 8, page & 0xFF, page >> 8])
                self._write((hdr + part).ljust(PACKET, b"\x00"))
                page += 1

    def _parse(self, data: bytes) -> list[KeyEvent]:
        n = self.model.key_count
        if len(data) < 4 + n or data[0] != 0x01 or data[1] != 0x00:
            return []
        out = []
        for i, b in enumerate(data[4 : 4 + n]):
            down = b != 0
            if down != self._states[i]:
                self._states[i] = down
                out.append(KeyEvent(i, down))
        return out


# ---------------------------------------------------------------- models
MODELS: list[Model] = [
    Model("mirabox-293s", "Mirabox HSV293S", 0x6603, (0x1014, 0x1005), 3, 6, 95,
          frozenset({5, 11, 17}), 82, driver=MiraboxDeck),
    Model("elgato-xl", "Stream Deck XL", 0x0FD9, (0x006C, 0x008F, 0x00BA), 4, 8, 96,
          driver=ElgatoDeck),
    Model("elgato-mk2", "Stream Deck MK.2", 0x0FD9, (0x0080, 0x00A5, 0x00B9, 0x006D), 3, 5, 72,
          tested=False, driver=ElgatoDeck),
]
MODELS_BY_ID = {m.id: m for m in MODELS}


def _model_for(vid: int, pid: int) -> Model | None:
    return next((m for m in MODELS if m.vid == vid and pid in m.pids), None)


@dataclass
class Found:
    path: str
    serial: str
    model: Model

    @property
    def id(self) -> str:
        """Stable id for config: model + serial (falls back to the hidraw node)."""
        tail = re.sub(r"[^A-Za-z0-9_-]+", "", self.serial) or Path(self.path).name
        return f"{self.model.id}-{tail}"


def find_decks() -> list[Found]:
    """Every supported deck that is plugged in (its control interface only)."""
    base = Path("/sys/class/hidraw")
    if not base.exists():
        return []
    out = []
    for node in sorted(base.iterdir()):
        try:
            uevent = (node / "device" / "uevent").read_text()
            desc = (node / "device" / "report_descriptor").read_bytes()
        except OSError:
            continue
        info = dict(line.split("=", 1) for line in uevent.splitlines() if "=" in line)
        try:
            _bus, vid, pid = info.get("HID_ID", "").split(":")
            model = _model_for(int(vid, 16), int(pid, 16))
        except ValueError:
            continue
        if not model:
            continue
        # Mirabox also exposes a keyboard interface; vendor usage page 0xFFA0 marks the control one.
        if model.driver is MiraboxDeck and desc[:3] != b"\x06\xa0\xff":
            continue
        out.append(Found(f"/dev/{node.name}", info.get("HID_UNIQ", ""), model))
    return out

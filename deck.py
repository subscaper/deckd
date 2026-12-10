"""Driver for the Mirabox HSV293S V3 (USB 6603:1014) and protocol-v3 siblings.

Talks straight to /dev/hidraw*, no hidapi needed. Protocol details from the
open-source mirajazz crate / opendeck-akp153 plugin:

* Every output report is 1 byte report-id (0x00) + 1024 bytes payload.
* Commands start with b"CRT\\0\\0" followed by a 3-letter opcode.
* Images are JPEG, sent as a BAT header (length + key) followed by raw chunks,
  then committed to the screen with STP.
* Input reports (512 bytes) start with b"ACK"; byte 9 is the device key id
  (1-based), byte 10 is 1 for press / 0 for release.
"""

from __future__ import annotations

import io
import os
import select
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from PIL import Image

SUPPORTED = {(0x6603, 0x1014), (0x6603, 0x1005)}

ROWS, COLS = 3, 6
KEY_COUNT = ROWS * COLS  # 15 LCD keys + 3 side keys (column 6)
SIDE_KEYS = {5, 11, 17}

PACKET = 1024
HEADER = b"CRT\x00\x00"

# Our key index (row-major, 3x6) -> device key id (0-based; +1 on the wire).
_TO_DEVICE = [12, 9, 6, 3, 0, 15, 13, 10, 7, 4, 1, 16, 14, 11, 8, 5, 2, 17]
_FROM_DEVICE = {dev + 1: idx for idx, dev in enumerate(_TO_DEVICE)}


def image_size(key: int) -> int:
    return 82 if key in SIDE_KEYS else 95


def encode_image(img: Image.Image, key: int) -> bytes:
    """Resize, orient and JPEG-encode an image for one key."""
    size = image_size(key)
    img = img.convert("RGB").resize((size, size), Image.LANCZOS)
    # Device expects rot90 cw + flip both = 90 degrees counter-clockwise.
    img = img.transpose(Image.ROTATE_90)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=90)
    return buf.getvalue()


def find_hidraw() -> tuple[str, str] | None:
    """Return (/dev/hidrawN, serial) for the deck's vendor interface."""
    base = Path("/sys/class/hidraw")
    if not base.exists():
        return None
    for node in sorted(base.iterdir()):
        try:
            uevent = (node / "device" / "uevent").read_text()
            desc = (node / "device" / "report_descriptor").read_bytes()
        except OSError:
            continue
        info = dict(line.split("=", 1) for line in uevent.splitlines() if "=" in line)
        try:
            _bus, vid, pid = info.get("HID_ID", "").split(":")
            vid, pid = int(vid, 16), int(pid, 16)
        except ValueError:
            continue
        # Vendor usage page 0xFFA0 marks the control interface (not the keyboard one).
        if (vid, pid) in SUPPORTED and desc[:3] == b"\x06\xa0\xff":
            return f"/dev/{node.name}", info.get("HID_UNIQ", "")
    return None


@dataclass
class KeyEvent:
    key: int
    pressed: bool


class Deck:
    """Thread-safe handle to the deck that survives unplug/replug.

    Call start(); it connects in the background and invokes on_connect()
    each time the device (re)appears, so the app can repaint it.
    """

    def __init__(
        self,
        on_key: Callable[[KeyEvent], None],
        on_connect: Callable[[], None] = lambda: None,
        on_status: Callable[[str], None] = lambda s: None,
    ):
        self.on_key = on_key
        self.on_connect = on_connect
        self.on_status = on_status
        self._fd: int | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.status = "searching"
        self.path = ""
        self.serial = ""
        self.brightness = 70

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        threading.Thread(target=self._run, name="deck", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()
        with self._lock:
            if self._fd is not None:
                try:
                    self._cmd(b"CLE\x00\x00\x00\xff")
                    self._cmd(b"STP")
                except OSError:
                    pass
                os.close(self._fd)
                self._fd = None

    @property
    def connected(self) -> bool:
        return self._fd is not None

    def _set_status(self, status: str) -> None:
        if status != self.status:
            self.status = status
            self.on_status(status)

    def _run(self) -> None:
        while not self._stop.is_set():
            found = find_hidraw()
            if not found:
                self._set_status("not found")
                time.sleep(2)
                continue
            path, serial = found
            try:
                fd = os.open(path, os.O_RDWR)
            except PermissionError:
                self._set_status(f"no permission for {path} (install the udev rule)")
                time.sleep(3)
                continue
            except OSError as e:
                self._set_status(f"cannot open {path}: {e}")
                time.sleep(2)
                continue

            with self._lock:
                self._fd, self.path, self.serial = fd, path, serial
                try:
                    self._cmd(b"DIS")
                    self._cmd(b"LIG\x00\x00" + bytes([self.brightness]))
                    self._cmd(b"CLE\x00\x00\x00\xff")
                    self._cmd(b"STP")
                except OSError:
                    pass
            self._set_status("connected")
            try:
                self.on_connect()
            except Exception as e:  # noqa: BLE001 - never kill the device loop
                print("on_connect failed:", e)
            self._read_loop(fd)
            with self._lock:
                if self._fd == fd:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    self._fd = None
            self._set_status("disconnected")
            time.sleep(1)

    def _read_loop(self, fd: int) -> None:
        last_ping = time.monotonic()
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select([fd], [], [], 1.0)
                if time.monotonic() - last_ping > 10:
                    self.keep_alive()
                    last_ping = time.monotonic()
                if not ready:
                    continue
                data = os.read(fd, 512)
            except OSError:
                return  # unplugged
            if not data.startswith(b"ACK") or len(data) < 11:
                continue
            key = _FROM_DEVICE.get(data[9])
            if key is None:
                continue
            try:
                self.on_key(KeyEvent(key, data[10] != 0))
            except Exception as e:  # noqa: BLE001
                print("key handler failed:", e)

    # ---------------------------------------------------------- raw writes
    def _write(self, payload: bytes) -> None:
        assert self._fd is not None
        os.write(self._fd, b"\x00" + payload.ljust(PACKET, b"\x00"))

    def _cmd(self, body: bytes) -> None:
        self._write(HEADER + body)

    def _locked(self, fn: Callable[[], None]) -> bool:
        with self._lock:
            if self._fd is None:
                return False
            try:
                fn()
                return True
            except OSError as e:
                print("deck write failed:", e)
                return False

    # ----------------------------------------------------------- public API
    def set_brightness(self, percent: int, remember: bool = True) -> None:
        value = max(0, min(100, int(percent)))
        if remember:
            self.brightness = value
        self._locked(lambda: self._cmd(b"LIG\x00\x00" + bytes([value])))

    def keep_alive(self) -> None:
        self._locked(lambda: self._cmd(b"CONNECT"))

    def clear(self) -> None:
        def go():
            self._cmd(b"CLE\x00\x00\x00\xff")
            self._cmd(b"STP")

        self._locked(go)

    def set_images(self, images: dict[int, Image.Image]) -> None:
        """Send several key images, then commit them in one refresh."""
        encoded = {k: encode_image(img, k) for k, img in images.items()}

        def go():
            for key, jpeg in encoded.items():
                n = len(jpeg)
                self._cmd(b"BAT\x00\x00" + bytes([n >> 8 & 0xFF, n & 0xFF, _TO_DEVICE[key] + 1]))
                for i in range(0, n, PACKET):
                    self._write(jpeg[i : i + PACKET])
            self._cmd(b"STP")

        self._locked(go)

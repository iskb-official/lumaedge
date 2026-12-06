"""USB CDC serial protocol for Artery AT32 ARGB LED controllers (0x2E3C:0x5740)."""

from __future__ import annotations

import glob
from typing import Sequence

import serial
import serial.tools.list_ports

TOTAL_LEDS = 180
MAX_ACTIVE_LEDS = 60
FRAME_SIZE = 3 + TOTAL_LEDS * 3  # 543 bytes

PREFIX_COLOR = b"Adl"
PREFIX_OFF = b"Ada"
INIT_FRAME = b"Add"

DEFAULT_BAUD = 115200
AT32_VID = 0x2E3C
AT32_PID = 0x5740


def _validate_channel(value: int, name: str) -> int:
    if not isinstance(value, int) or not (0 <= value <= 255):
        raise ValueError(f"{name} must be an integer 0-255, got {value!r}")
    return value


def find_default_port() -> str | None:
    """Auto-detect an AT32 Virtual COM Port ARGB controller on macOS."""
    for info in serial.tools.list_ports.comports():
        if info.vid == AT32_VID and info.pid == AT32_PID:
            return info.device

    candidates = sorted(glob.glob("/dev/cu.usbmodem*"))
    return candidates[0] if candidates else None


def list_serial_ports() -> list[dict[str, object]]:
    """Return candidate USB serial ports, prioritizing AT32 controllers."""
    ports: list[dict[str, object]] = []
    for info in serial.tools.list_ports.comports():
        is_at32 = info.vid == AT32_VID and info.pid == AT32_PID
        if is_at32 or "usbmodem" in info.device or "usbserial" in info.device:
            ports.append(
                {
                    "device": info.device,
                    "description": info.description or "USB Serial",
                    "is_controller": is_at32,
                }
            )
    ports.sort(key=lambda item: (not bool(item["is_controller"]), str(item["device"])))
    return ports


def build_multi_color_frame(colors: Sequence[tuple[int, int, int]]) -> bytes:
    """Build a 543-byte RGB frame; unused slots up to 180 are zero-padded."""
    if len(colors) > MAX_ACTIVE_LEDS:
        raise ValueError(f"colors length {len(colors)} exceeds max {MAX_ACTIVE_LEDS}")

    data = bytearray(PREFIX_COLOR)
    for r, g, b in colors:
        data.extend(
            (
                _validate_channel(r, "R"),
                _validate_channel(g, "G"),
                _validate_channel(b, "B"),
            )
        )
    data.extend(b"\x00\x00\x00" * (TOTAL_LEDS - len(colors)))
    return bytes(data)


def build_off_frame() -> bytes:
    """Build a 543-byte all-off frame."""
    return PREFIX_OFF + (b"\x00\x00\x00" * TOTAL_LEDS)


def open_serial(port: str, baud: int = DEFAULT_BAUD) -> serial.Serial:
    """Open a USB CDC serial session to the controller."""
    return serial.Serial(
        port,
        baud,
        timeout=1,
        write_timeout=2,
        dsrdtr=False,
        rtscts=False,
    )

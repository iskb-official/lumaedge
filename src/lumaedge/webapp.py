#!/usr/bin/env python3
"""LumaEdge local web server, lighting engine, SSE stream, and macOS coordinator."""

from __future__ import annotations

import argparse
import atexit
import importlib.util
import json
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import numpy as np
import serial

from .ambilight import (
    allocate_edge_leds,
    apply_color_tuning,
    breathing_brightness,
    build_calibration_colors,
    build_sampling_rects,
    colors_to_tuples,
    compute_rainbow_colors,
    detect_black_capture,
    detect_letterbox_insets,
    list_monitors_info,
    normalize_custom_edges,
    open_screen_capture,
    rotate_colors,
    sample_edge_colors,
    scale_rgb,
    smooth_colors,
)
from .audio_sync import AudioReactiveEngine
from .protocol import (
    INIT_FRAME,
    MAX_ACTIVE_LEDS,
    build_multi_color_frame,
    build_off_frame,
    find_default_port,
    list_serial_ports,
    open_serial,
)
from .sck_capture import SCK_AVAILABLE, SCKCaptureSession
from .system_mac import (
    DEFAULT_PLIST_PATH,
    has_screen_capture_permission,
    is_display_asleep_or_locked,
    is_launch_at_login_enabled,
    open_screen_recording_settings,
    request_screen_capture_permission,
    set_launch_at_login,
)
from .telemetry import collect_telemetry

def _resource_path(filename: str) -> Path:
    direct = Path(__file__).with_name(filename)
    if direct.exists():
        return direct
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "lumaedge" / filename
        if candidate.exists():
            return candidate
    return direct


UI_HTML_PATH = _resource_path("webapp_ui.html")
ICON_PNG_PATH = _resource_path("icon.png")
APP_SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "LumaEdge"
DEFAULT_CONFIG_PATH = APP_SUPPORT_DIR / "config.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "mode": "ambilight",
    "port": "auto",
    "monitor": 1,
    "leds": 50,
    "edge_mode": "auto",
    "custom_edges": {"right": 9, "top": 16, "left": 9, "bottom": 16},
    "start": "bottom-left",
    "direction": "cw",
    "mirror": False,
    "rotate": 0,
    "fps": 30,
    "brightness": 1.0,
    "smooth": 0.5,
    "edge_thickness": 0.08,
    "gamma": 2.2,
    "saturation": 1.25,
    "black_threshold": 8,
    "auto_letterbox": True,
    "sleep_auto_off": True,
    "color": [255, 90, 20],
    "breathing_period": 3.0,
    "rainbow_speed": 0.35,
    "audio_style": "spectrum",
    "audio_sensitivity": 1.2,
    "menubar_enabled": True,
}

VALID_MODES = {"off", "ambilight", "audio", "solid", "breathing", "rainbow"}
VALID_AUDIO_STYLES = {"spectrum", "pulse", "wave"}
VALID_EDGE_MODES = {"auto", "custom"}
VALID_STARTS = {"bottom-right", "top-right", "top-left", "bottom-left"}
VALID_DIRECTIONS = {"ccw", "cw"}


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    try:
        num = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


def _clamp_float(value: Any, low: float, high: float, default: float) -> float:
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    if num != num:
        return default
    return max(low, min(high, num))


def sanitize_config(raw: dict[str, Any], base: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate and clamp configuration values."""
    cfg = dict(base or DEFAULT_CONFIG)
    cfg["custom_edges"] = dict(cfg.get("custom_edges", DEFAULT_CONFIG["custom_edges"]))

    if "mode" in raw and raw["mode"] in VALID_MODES:
        cfg["mode"] = raw["mode"]
    if "port" in raw and isinstance(raw["port"], str) and raw["port"].strip():
        cfg["port"] = raw["port"].strip()
    if "monitor" in raw:
        cfg["monitor"] = _clamp_int(raw["monitor"], 0, 16, cfg["monitor"])
    if "edge_mode" in raw and raw["edge_mode"] in VALID_EDGE_MODES:
        cfg["edge_mode"] = raw["edge_mode"]
    if "custom_edges" in raw and isinstance(raw["custom_edges"], dict):
        cfg["custom_edges"] = normalize_custom_edges(raw["custom_edges"], cfg["leds"])
    if "leds" in raw:
        cfg["leds"] = _clamp_int(raw["leds"], 4, MAX_ACTIVE_LEDS, cfg["leds"])
    if cfg["edge_mode"] == "custom":
        cfg["leds"] = sum(cfg["custom_edges"].values())

    if "start" in raw and raw["start"] in VALID_STARTS:
        cfg["start"] = raw["start"]
    if "direction" in raw and raw["direction"] in VALID_DIRECTIONS:
        cfg["direction"] = raw["direction"]
    if "mirror" in raw:
        cfg["mirror"] = bool(raw["mirror"])
    if "rotate" in raw:
        cfg["rotate"] = _clamp_int(raw["rotate"], -MAX_ACTIVE_LEDS, MAX_ACTIVE_LEDS, cfg["rotate"])
    if "fps" in raw:
        cfg["fps"] = _clamp_int(raw["fps"], 5, 60, cfg["fps"])
    if "brightness" in raw:
        cfg["brightness"] = round(_clamp_float(raw["brightness"], 0.0, 1.0, cfg["brightness"]), 3)
    if "smooth" in raw:
        cfg["smooth"] = round(_clamp_float(raw["smooth"], 0.05, 1.0, cfg["smooth"]), 3)
    if "edge_thickness" in raw:
        cfg["edge_thickness"] = round(
            _clamp_float(raw["edge_thickness"], 0.02, 0.3, cfg["edge_thickness"]), 3
        )
    if "gamma" in raw:
        cfg["gamma"] = round(_clamp_float(raw["gamma"], 1.0, 3.2, cfg["gamma"]), 2)
    if "saturation" in raw:
        cfg["saturation"] = round(_clamp_float(raw["saturation"], 0.5, 2.0, cfg["saturation"]), 2)
    if "black_threshold" in raw:
        cfg["black_threshold"] = _clamp_int(raw["black_threshold"], 0, 40, cfg["black_threshold"])
    if "auto_letterbox" in raw:
        cfg["auto_letterbox"] = bool(raw["auto_letterbox"])
    if "sleep_auto_off" in raw:
        cfg["sleep_auto_off"] = bool(raw["sleep_auto_off"])
    if "color" in raw and isinstance(raw["color"], (list, tuple)) and len(raw["color"]) == 3:
        cfg["color"] = [_clamp_int(c, 0, 255, 255) for c in raw["color"]]
    if "breathing_period" in raw:
        cfg["breathing_period"] = round(
            _clamp_float(raw["breathing_period"], 0.5, 15.0, cfg["breathing_period"]), 2
        )
    if "rainbow_speed" in raw:
        cfg["rainbow_speed"] = round(
            _clamp_float(raw["rainbow_speed"], 0.05, 3.0, cfg["rainbow_speed"]), 2
        )
    if "audio_style" in raw and raw["audio_style"] in VALID_AUDIO_STYLES:
        cfg["audio_style"] = raw["audio_style"]
    if "audio_sensitivity" in raw:
        cfg["audio_sensitivity"] = round(
            _clamp_float(raw["audio_sensitivity"], 0.3, 3.0, cfg["audio_sensitivity"]), 2
        )
    if "menubar_enabled" in raw:
        cfg["menubar_enabled"] = bool(raw["menubar_enabled"])
    return cfg


def _has_rumps() -> bool:
    if sys.platform != "darwin":
        return False
    if importlib.util.find_spec("rumps") is not None:
        return True
    try:
        import rumps  # noqa: F401
        return True
    except Exception:
        return False


class MenuBarManager:
    """Manage the optional macOS rumps menu bar subprocess."""

    def __init__(self, host: str = "127.0.0.1", port: int = 8765) -> None:
        self._host = host
        self._port = port
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()
        self.available = _has_rumps()

    def set_endpoint(self, host: str, port: int) -> None:
        self._host = host
        self._port = port

    def sync(self, enabled: bool) -> None:
        with self._lock:
            if not self.available:
                return
            running = self._proc is not None and self._proc.poll() is None
            if enabled and not running:
                try:
                    if getattr(sys, "frozen", False):
                        cmd = [
                            sys.executable,
                            "--menubar-worker",
                            "--host",
                            self._host,
                            "--http-port",
                            str(self._port),
                        ]
                    else:
                        cmd = [
                            sys.executable,
                            "-m",
                            "lumaedge.menubar",
                            "--host",
                            self._host,
                            "--http-port",
                            str(self._port),
                        ]
                    self._proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                except Exception:
                    self._proc = None
            elif not enabled and running and self._proc is not None:
                self._stop_locked()

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=1.5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None

    def status(self, enabled: bool) -> dict[str, Any]:
        with self._lock:
            running = self._proc is not None and self._proc.poll() is None
            return {
                "available": self.available,
                "running": running,
                "enabled": enabled,
            }


class LightingController:
    """Thread-safe lighting engine with SSE notifications, telemetry, sleep pause, and calibration."""

    def __init__(
        self,
        config_path: Path = DEFAULT_CONFIG_PATH,
        plist_path: Path = DEFAULT_PLIST_PATH,
        menubar: MenuBarManager | None = None,
        enable_telemetry: bool = True,
    ) -> None:
        self._config_path = config_path
        self._plist_path = plist_path
        self._menubar = menubar
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._notify_cond = threading.Condition()
        self._stop_event = threading.Event()
        self._telemetry_stop = threading.Event()
        self._shutdown_event = threading.Event()
        self._worker: threading.Thread | None = None
        self._telemetry_thread: threading.Thread | None = None
        self._generation = 0

        self._config = self._load_config()
        self._active_port: str | None = None
        self._last_colors: list[list[int]] = [[0, 0, 0]] * self._config["leds"]
        self._fps: float = 0.0
        self._error: str | None = None
        self._permission_issue: bool = False
        self._paused_sleep: bool = False
        self._calibrating_until: float = 0.0
        self._letterbox: dict[str, int] = {"top": 0, "bottom": 0}
        self._audio_levels: dict[str, float] = {"bass": 0.0, "mid": 0.0, "treble": 0.0, "level": 0.0}
        self._edge_counts: dict[str, int] = self._compute_initial_counts()
        self._telemetry: dict[str, Any] = collect_telemetry() if enable_telemetry else {}

        if enable_telemetry:
            self._telemetry_thread = threading.Thread(
                target=self._telemetry_loop, name="lumaedge-telemetry", daemon=True
            )
            self._telemetry_thread.start()

    def _compute_initial_counts(self) -> dict[str, int]:
        if self._config["edge_mode"] == "custom":
            return dict(self._config["custom_edges"])
        return allocate_edge_leds(self._config["leds"], 1920, 1080)

    def _notify_listeners(self) -> None:
        with self._notify_cond:
            self._notify_cond.notify_all()

    def wait_for_update(self, timeout: float = 4.0) -> bool:
        """Wait for a state change or timeout for SSE stream keepalive."""
        if self._shutdown_event.is_set():
            return False
        with self._notify_cond:
            self._notify_cond.wait(timeout=timeout)
        return not self._shutdown_event.is_set()

    def _telemetry_loop(self) -> None:
        while not self._telemetry_stop.is_set():
            snap = collect_telemetry()
            with self._state_lock:
                self._telemetry = snap
            self._notify_listeners()
            self._telemetry_stop.wait(1.5)

    def _load_config(self) -> dict[str, Any]:
        if self._config_path.exists():
            try:
                loaded = json.loads(self._config_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return sanitize_config(loaded, DEFAULT_CONFIG)
            except Exception:
                pass
        return dict(DEFAULT_CONFIG)

    def _save_config(self) -> None:
        try:
            self._config_path.parent.mkdir(parents=True, exist_ok=True)
            self._config_path.write_text(
                json.dumps(self._config, indent=2) + "\n", encoding="utf-8"
            )
        except Exception:
            pass

    def _resolve_port(self, port_cfg: str) -> str | None:
        return find_default_port() if port_cfg == "auto" else port_cfg

    def get_config(self) -> dict[str, Any]:
        with self._state_lock:
            return dict(self._config)

    def get_status(self) -> dict[str, Any]:
        with self._state_lock:
            cfg = dict(self._config)
            menubar_info = (
                self._menubar.status(cfg["menubar_enabled"])
                if self._menubar is not None
                else {"available": False, "running": False, "enabled": False}
            )
            return {
                "config": cfg,
                "active_port": self._active_port,
                "fps": round(self._fps, 1),
                "error": self._error,
                "permission_issue": self._permission_issue,
                "paused_sleep": self._paused_sleep,
                "calibrating": time.monotonic() < self._calibrating_until,
                "letterbox": dict(self._letterbox),
                "audio": dict(self._audio_levels),
                "sck_available": SCK_AVAILABLE,
                "colors": list(self._last_colors),
                "edge_counts": dict(self._edge_counts),
                "telemetry": dict(self._telemetry),
                "menubar": menubar_info,
                "launch_at_login": {
                    "enabled": is_launch_at_login_enabled(self._plist_path),
                    "plist_path": str(self._plist_path),
                },
            }

    def start(self) -> None:
        """Start lighting worker and optional menu bar companion."""
        with self._lock:
            self._start_locked()
            if self._menubar is not None:
                self._menubar.sync(self._config["menubar_enabled"])
        self._notify_listeners()

    def update_config(self, patch: dict[str, Any], restart_if_needed: bool = True) -> dict[str, Any]:
        """Update config, sync menu bar toggle, and restart worker when required."""
        with self._lock:
            old = dict(self._config)
            new_cfg = sanitize_config(patch, old)
            self._config = new_cfg
            self._save_config()
            with self._state_lock:
                self._edge_counts = self._compute_initial_counts()

            if self._menubar is not None and "menubar_enabled" in patch:
                self._menubar.sync(new_cfg["menubar_enabled"])

            needs_restart = restart_if_needed and (
                old["mode"] != new_cfg["mode"]
                or old["port"] != new_cfg["port"]
                or old["monitor"] != new_cfg["monitor"]
                or old["leds"] != new_cfg["leds"]
                or old["edge_mode"] != new_cfg["edge_mode"]
                or old["custom_edges"] != new_cfg["custom_edges"]
                or old["start"] != new_cfg["start"]
                or old["direction"] != new_cfg["direction"]
                or old["mirror"] != new_cfg["mirror"]
                or abs(old["edge_thickness"] - new_cfg["edge_thickness"]) > 1e-6
                or self._worker is None
                or not self._worker.is_alive()
            )
            if needs_restart:
                self._start_locked()
            res = dict(self._config)
        self._notify_listeners()
        return res

    def trigger_calibration(self, duration: float = 3.5) -> None:
        """Flash LED #0 white and #1..4 cyan to verify physical corner & direction."""
        dur = max(1.0, min(10.0, float(duration)))
        cfg = self.get_config()
        cal_colors = build_calibration_colors(cfg["leds"])
        with self._state_lock:
            self._calibrating_until = time.monotonic() + dur
            self._last_colors = [[r, g, b] for r, g, b in cal_colors]
        self._notify_listeners()

        if cfg["mode"] == "off":
            threading.Thread(
                target=self._run_standalone_calibration,
                args=(cal_colors, dur),
                daemon=True,
            ).start()

    def _run_standalone_calibration(
        self, cal_colors: list[tuple[int, int, int]], duration: float
    ) -> None:
        port = self._resolve_port(self.get_config()["port"])
        if not port:
            return
        try:
            with open_serial(port) as ser:
                ser.write(INIT_FRAME)
                ser.write(build_multi_color_frame(cal_colors))
                ser.flush()
                time.sleep(duration)
                if self.get_config()["mode"] == "off":
                    ser.write(build_off_frame())
                    ser.flush()
                    with self._state_lock:
                        self._last_colors = [[0, 0, 0]] * len(cal_colors)
                    self._notify_listeners()
        except Exception:
            pass

    def set_login_item(self, enabled: bool, apply_launchctl: bool = True) -> bool:
        """Enable or disable macOS LaunchAgent auto-start."""
        res = set_launch_at_login(
            enabled, plist_path=self._plist_path, apply_launchctl=apply_launchctl
        )
        self._notify_listeners()
        return res

    def stop(self, turn_off_strip: bool = True) -> None:
        """Stop worker, telemetry, SSE stream, menu bar companion, and optionally power off strip."""
        self._shutdown_event.set()
        self._telemetry_stop.set()
        if self._menubar is not None:
            self._menubar.stop()
        with self._lock:
            self._stop_worker_locked()
            if turn_off_strip:
                self._send_off_once()
            with self._state_lock:
                self._fps = 0.0
                self._last_colors = [[0, 0, 0]] * self._config["leds"]
        self._notify_listeners()

    def _stop_worker_locked(self) -> None:
        self._generation += 1
        self._stop_event.set()
        if self._worker is not None and self._worker.is_alive():
            self._worker.join(timeout=2.5)
        self._worker = None

    def _send_off_once(self) -> None:
        port = self._resolve_port(self._config["port"])
        if not port:
            return
        try:
            with open_serial(port) as ser:
                ser.write(INIT_FRAME)
                ser.write(build_off_frame())
                ser.flush()
        except Exception:
            pass

    def _start_locked(self) -> None:
        self._stop_worker_locked()
        cfg = dict(self._config)
        with self._state_lock:
            self._error = None
            self._permission_issue = False
            self._paused_sleep = False
            self._fps = 0.0
            self._letterbox = {"top": 0, "bottom": 0}

        if cfg["mode"] == "off":
            self._send_off_once()
            with self._state_lock:
                self._active_port = self._resolve_port(cfg["port"])
                self._last_colors = [[0, 0, 0]] * cfg["leds"]
            return

        self._stop_event.clear()
        gen = self._generation
        self._worker = threading.Thread(
            target=self._run_worker,
            args=(gen,),
            name=f"lumaedge-worker-{gen}",
            daemon=True,
        )
        self._worker.start()

    def _set_error(self, message: str | None, permission_issue: bool = False) -> None:
        with self._state_lock:
            self._error = message
            self._permission_issue = permission_issue
            if message:
                self._fps = 0.0
        self._notify_listeners()

    def _publish_frame(
        self,
        colors: list[tuple[int, int, int]],
        fps: float,
        counts: dict[str, int] | None = None,
        letterbox: tuple[int, int] | None = None,
        audio: dict[str, float] | None = None,
    ) -> None:
        with self._state_lock:
            self._last_colors = [[r, g, b] for r, g, b in colors]
            self._fps = fps
            self._error = None
            self._permission_issue = False
            self._paused_sleep = False
            if counts is not None:
                self._edge_counts = dict(counts)
            if letterbox is not None:
                self._letterbox = {"top": letterbox[0], "bottom": letterbox[1]}
            if audio is not None:
                self._audio_levels = dict(audio)
        self._notify_listeners()

    def _wait_if_display_sleeping(self, ser: serial.Serial, gen: int, led_count: int) -> bool:
        """Pause LEDs if macOS display is asleep/locked; returns True if it slept."""
        cfg = self.get_config()
        if not cfg["sleep_auto_off"] or not is_display_asleep_or_locked():
            return False

        ser.write(build_off_frame())
        ser.flush()
        with self._state_lock:
            self._paused_sleep = True
            self._fps = 0.0
            self._last_colors = [[0, 0, 0]] * led_count
        self._notify_listeners()

        while gen == self._generation and not self._stop_event.is_set():
            if not self.get_config()["sleep_auto_off"] or not is_display_asleep_or_locked():
                break
            self._stop_event.wait(1.0)

        with self._state_lock:
            self._paused_sleep = False
        if gen == self._generation and not self._stop_event.is_set():
            ser.write(INIT_FRAME)
            ser.flush()
        self._notify_listeners()
        return True

    def _maybe_send_calibration(
        self, ser: serial.Serial, led_count: int, counts: dict[str, int] | None = None
    ) -> bool:
        with self._state_lock:
            active = time.monotonic() < self._calibrating_until
        if not active:
            return False
        cal_colors = build_calibration_colors(led_count)
        ser.write(build_multi_color_frame(cal_colors))
        ser.flush()
        self._publish_frame(cal_colors, 0.0, counts)
        return True

    def _run_worker(self, gen: int) -> None:
        while gen == self._generation and not self._stop_event.is_set():
            cfg = self.get_config()
            port = self._resolve_port(cfg["port"])
            if not port:
                self._set_error("Waiting for USB LED controller (AT32 0x2E3C:0x5740)...")
                self._stop_event.wait(2.0)
                continue

            with self._state_lock:
                self._active_port = port

            try:
                with open_serial(port) as ser:
                    ser.write(INIT_FRAME)
                    ser.flush()

                    mode = cfg["mode"]
                    if mode == "ambilight":
                        should_retry = self._loop_ambilight(ser, gen)
                        if not should_retry:
                            return
                    elif mode == "audio":
                        should_retry = self._loop_audio(ser, gen)
                        if not should_retry:
                            return
                    elif mode == "solid":
                        self._loop_solid(ser, gen)
                    elif mode == "breathing":
                        self._loop_breathing(ser, gen)
                    elif mode == "rainbow":
                        self._loop_rainbow(ser, gen)
            except (FileNotFoundError, OSError, serial.SerialException) as exc:
                if gen == self._generation and not self._stop_event.is_set():
                    self._set_error(f"Reconnecting ({port}): {exc}")
                    self._stop_event.wait(2.0)
            except Exception as exc:
                if gen == self._generation and not self._stop_event.is_set():
                    self._set_error(f"Worker error: {exc}")
                    return

    def _loop_ambilight(self, ser: serial.Serial, gen: int) -> bool:
        init_cfg = self.get_config()
        if sys.platform == "darwin" and not has_screen_capture_permission():
            self._set_error(
                "Screen Recording permission is required. Click 'Request Permission' (or toggle LumaEdge ON in "
                "System Settings -> Privacy & Security -> Screen Recording), then click Quit App and reopen.",
                permission_issue=True,
            )
            return False

        if sys.platform == "darwin" and SCK_AVAILABLE:
            return self._loop_ambilight_sck(ser, gen, init_cfg)
        return self._loop_ambilight_mss(ser, gen, init_cfg)

    def _loop_ambilight_sck(self, ser: serial.Serial, gen: int, init_cfg: dict[str, Any]) -> bool:
        mon_idx = max(1, init_cfg["monitor"])
        custom_edges = init_cfg["custom_edges"] if init_cfg["edge_mode"] == "custom" else None
        try:
            with SCKCaptureSession(
                display_index=mon_idx,
                target_fps=init_cfg["fps"],
                capture_video=True,
                capture_audio=False,
            ) as sck:
                first_frame = None
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and not self._stop_event.is_set():
                    first_frame = sck.get_latest_frame()
                    if first_frame is not None:
                        break
                    self._stop_event.wait(0.02)

                if first_frame is None or detect_black_capture(first_frame):
                    self._set_error(
                        "Screen capture returned black or empty frames. Enable LumaEdge in System Settings -> "
                        "Privacy & Security -> Screen Recording, then click Quit App and reopen.",
                        permission_issue=True,
                    )
                    return False

                height, width = first_frame.shape[:2]
                top_inset, bot_inset = (
                    detect_letterbox_insets(first_frame) if init_cfg["auto_letterbox"] else (0, 0)
                )
                rects, counts = build_sampling_rects(
                    width,
                    height,
                    init_cfg["edge_thickness"],
                    init_cfg["mirror"],
                    leds=init_cfg["leds"],
                    start=init_cfg["start"],
                    direction=init_cfg["direction"],
                    custom_edges=custom_edges,
                    top_inset=top_inset,
                    bottom_inset=bot_inset,
                )

                previous: np.ndarray | None = None
                last_frame_at: float | None = None
                last_sleep_check = 0.0
                frame_counter = 0

                while gen == self._generation and not self._stop_event.is_set():
                    loop_started = time.monotonic()
                    cfg = self.get_config()

                    if sck.stream_error:
                        self._set_error(f"ScreenCaptureKit stream stopped: {sck.stream_error}")
                        return True

                    if (loop_started - last_sleep_check) >= 0.8:
                        last_sleep_check = loop_started
                        if self._wait_if_display_sleeping(ser, gen, cfg["leds"]):
                            previous = None
                            last_frame_at = None
                            continue

                    if self._maybe_send_calibration(ser, cfg["leds"], counts):
                        self._stop_event.wait(0.08)
                        continue

                    frame = sck.get_latest_frame()
                    if frame is None:
                        self._stop_event.wait(0.01)
                        continue

                    frame_counter += 1
                    if frame_counter % 12 == 0:
                        if cfg["auto_letterbox"]:
                            new_top, new_bot = detect_letterbox_insets(frame)
                            if abs(new_top - top_inset) >= 6 or abs(new_bot - bot_inset) >= 6:
                                top_inset, bot_inset = new_top, new_bot
                                rects, counts = build_sampling_rects(
                                    width,
                                    height,
                                    cfg["edge_thickness"],
                                    cfg["mirror"],
                                    leds=cfg["leds"],
                                    start=cfg["start"],
                                    direction=cfg["direction"],
                                    custom_edges=custom_edges,
                                    top_inset=top_inset,
                                    bottom_inset=bot_inset,
                                )
                        elif top_inset != 0 or bot_inset != 0:
                            top_inset, bot_inset = 0, 0
                            rects, counts = build_sampling_rects(
                                width,
                                height,
                                cfg["edge_thickness"],
                                cfg["mirror"],
                                leds=cfg["leds"],
                                start=cfg["start"],
                                direction=cfg["direction"],
                                custom_edges=custom_edges,
                            )

                    current = sample_edge_colors(frame, rects)
                    previous = smooth_colors(current, previous, cfg["smooth"])
                    tuned = apply_color_tuning(
                        previous,
                        gamma=cfg["gamma"],
                        saturation=cfg["saturation"],
                        black_threshold=cfg["black_threshold"],
                    )
                    output_colors = colors_to_tuples(tuned, cfg["brightness"])
                    output_colors = rotate_colors(output_colors, cfg["rotate"])

                    ser.write(build_multi_color_frame(output_colors))
                    ser.flush()

                    now = time.monotonic()
                    fps = 0.0 if last_frame_at is None else 1.0 / max(1e-4, now - last_frame_at)
                    last_frame_at = now
                    self._publish_frame(output_colors, fps, counts, (top_inset, bot_inset))

                    interval = 1.0 / max(5, cfg["fps"])
                    wait = interval - (time.monotonic() - loop_started)
                    if wait > 0:
                        self._stop_event.wait(wait)
        except PermissionError as exc:
            self._set_error(
                f"Screen Recording permission denied ({exc}). Enable LumaEdge in System Settings -> Privacy & Security -> Screen Recording.",
                permission_issue=True,
            )
            return False
        return True

    def _loop_ambilight_mss(self, ser: serial.Serial, gen: int, init_cfg: dict[str, Any]) -> bool:
        with open_screen_capture() as sct:
            monitors = sct.monitors
            mon_idx = init_cfg["monitor"]
            if not (0 <= mon_idx < len(monitors)):
                if len(monitors) > 1:
                    mon_idx = 1
                    with self._state_lock:
                        self._config["monitor"] = mon_idx
                    self._save_config()
                else:
                    self._set_error("No active displays detected for screen capture.")
                    return False

            monitor = monitors[mon_idx]
            width = int(monitor["width"])
            height = int(monitor["height"])
            custom_edges = (
                init_cfg["custom_edges"] if init_cfg["edge_mode"] == "custom" else None
            )

            first_frame = np.asarray(sct.grab(monitor))
            if detect_black_capture(first_frame):
                self._set_error(
                    "Screen capture returned black frames. Grant Screen Recording permission in "
                    "System Settings -> Privacy & Security -> Screen Recording (for LumaEdge, "
                    "Python, or Terminal), then quit and reopen.",
                    permission_issue=True,
                )
                return False

            top_inset, bot_inset = (
                detect_letterbox_insets(first_frame) if init_cfg["auto_letterbox"] else (0, 0)
            )
            rects, counts = build_sampling_rects(
                width,
                height,
                init_cfg["edge_thickness"],
                init_cfg["mirror"],
                leds=init_cfg["leds"],
                start=init_cfg["start"],
                direction=init_cfg["direction"],
                custom_edges=custom_edges,
                top_inset=top_inset,
                bottom_inset=bot_inset,
            )

            previous: np.ndarray | None = None
            last_frame_at: float | None = None
            last_sleep_check = 0.0
            frame_counter = 0

            while gen == self._generation and not self._stop_event.is_set():
                loop_started = time.monotonic()
                cfg = self.get_config()

                if (loop_started - last_sleep_check) >= 0.8:
                    last_sleep_check = loop_started
                    if self._wait_if_display_sleeping(ser, gen, cfg["leds"]):
                        previous = None
                        last_frame_at = None
                        continue

                if self._maybe_send_calibration(ser, cfg["leds"], counts):
                    self._stop_event.wait(0.08)
                    continue

                frame = np.asarray(sct.grab(monitor))
                frame_counter += 1

                if frame_counter % 12 == 0:
                    if cfg["auto_letterbox"]:
                        new_top, new_bot = detect_letterbox_insets(frame)
                        if abs(new_top - top_inset) >= 12 or abs(new_bot - bot_inset) >= 12:
                            top_inset, bot_inset = new_top, new_bot
                            rects, counts = build_sampling_rects(
                                width,
                                height,
                                cfg["edge_thickness"],
                                cfg["mirror"],
                                leds=cfg["leds"],
                                start=cfg["start"],
                                direction=cfg["direction"],
                                custom_edges=custom_edges,
                                top_inset=top_inset,
                                bottom_inset=bot_inset,
                            )
                    elif top_inset != 0 or bot_inset != 0:
                        top_inset, bot_inset = 0, 0
                        rects, counts = build_sampling_rects(
                            width,
                            height,
                            cfg["edge_thickness"],
                            cfg["mirror"],
                            leds=cfg["leds"],
                            start=cfg["start"],
                            direction=cfg["direction"],
                            custom_edges=custom_edges,
                        )

                current = sample_edge_colors(frame, rects)
                previous = smooth_colors(current, previous, cfg["smooth"])
                tuned = apply_color_tuning(
                    previous,
                    gamma=cfg["gamma"],
                    saturation=cfg["saturation"],
                    black_threshold=cfg["black_threshold"],
                )
                output_colors = colors_to_tuples(tuned, cfg["brightness"])
                output_colors = rotate_colors(output_colors, cfg["rotate"])

                ser.write(build_multi_color_frame(output_colors))
                ser.flush()

                now = time.monotonic()
                fps = 0.0 if last_frame_at is None else 1.0 / max(1e-4, now - last_frame_at)
                last_frame_at = now
                self._publish_frame(output_colors, fps, counts, (top_inset, bot_inset))

                interval = 1.0 / max(5, cfg["fps"])
                wait = interval - (time.monotonic() - loop_started)
                if wait > 0:
                    self._stop_event.wait(wait)
        return True

    def _loop_audio(self, ser: serial.Serial, gen: int) -> bool:
        if not SCK_AVAILABLE:
            self._set_error("System Sound Sync requires macOS ScreenCaptureKit.")
            return False
        if sys.platform == "darwin" and not has_screen_capture_permission():
            self._set_error(
                "System Audio & Screen Recording permission is required for Sound Sync. "
                "Click 'Request Permission', enable LumaEdge in System Settings, then reopen.",
                permission_issue=True,
            )
            return False

        engine = AudioReactiveEngine(sample_rate=48000, window_size=2048)
        started_at = time.monotonic()
        last_frame_at: float | None = None
        last_sleep_check = 0.0

        try:
            with SCKCaptureSession(
                display_index=1,
                capture_video=False,
                capture_audio=True,
                sample_rate=48000,
                audio_window=2048,
            ) as sck:
                while gen == self._generation and not self._stop_event.is_set():
                    loop_started = time.monotonic()
                    cfg = self.get_config()

                    if sck.stream_error:
                        self._set_error(f"Audio capture stopped: {sck.stream_error}")
                        return True

                    if (loop_started - last_sleep_check) >= 0.8:
                        last_sleep_check = loop_started
                        if self._wait_if_display_sleeping(ser, gen, cfg["leds"]):
                            last_frame_at = None
                            continue

                    if self._maybe_send_calibration(ser, cfg["leds"]):
                        self._stop_event.wait(0.08)
                        continue

                    samples = sck.get_audio_samples()
                    metrics = engine.analyze(samples, sensitivity=cfg["audio_sensitivity"])
                    phase = ((loop_started - started_at) * 0.28) % 1.0
                    colors = engine.render_leds(
                        metrics,
                        cfg["leds"],
                        style=cfg["audio_style"],
                        brightness=cfg["brightness"],
                        phase=phase,
                    )
                    ser.write(build_multi_color_frame(colors))
                    ser.flush()

                    now = time.monotonic()
                    fps = 0.0 if last_frame_at is None else 1.0 / max(1e-4, now - last_frame_at)
                    last_frame_at = now
                    self._publish_frame(
                        colors,
                        fps,
                        self._compute_initial_counts(),
                        audio={
                            "bass": round(metrics.bass, 2),
                            "mid": round(metrics.mid, 2),
                            "treble": round(metrics.treble, 2),
                            "level": round(metrics.level, 2),
                        },
                    )

                    wait = max(0.0, 0.025 - (time.monotonic() - loop_started))
                    if wait > 0:
                        self._stop_event.wait(wait)
        except PermissionError as exc:
            self._set_error(
                f"System Audio permission denied ({exc}). Enable LumaEdge in System Settings -> Privacy & Security -> Screen & System Audio Recording.",
                permission_issue=True,
            )
            return False
        return True

    def _loop_solid(self, ser: serial.Serial, gen: int) -> None:
        last_sent_rgb: tuple[int, int, int] | None = None
        last_sent_at = 0.0
        last_sleep_check = 0.0
        while gen == self._generation and not self._stop_event.is_set():
            now = time.monotonic()
            cfg = self.get_config()
            if (now - last_sleep_check) >= 0.8:
                last_sleep_check = now
                if self._wait_if_display_sleeping(ser, gen, cfg["leds"]):
                    last_sent_rgb = None
                    continue

            if self._maybe_send_calibration(ser, cfg["leds"]):
                last_sent_rgb = None
                self._stop_event.wait(0.08)
                continue

            rgb = scale_rgb(tuple(cfg["color"]), cfg["brightness"])
            if rgb != last_sent_rgb or (now - last_sent_at) >= 1.5:
                colors = [rgb] * cfg["leds"]
                ser.write(build_multi_color_frame(colors))
                ser.flush()
                last_sent_rgb = rgb
                last_sent_at = now
                self._publish_frame(colors, 0.0, self._compute_initial_counts())
            self._stop_event.wait(0.05)

    def _loop_breathing(self, ser: serial.Serial, gen: int) -> None:
        started_at = time.monotonic()
        last_frame_at: float | None = None
        last_sleep_check = 0.0
        while gen == self._generation and not self._stop_event.is_set():
            loop_started = time.monotonic()
            cfg = self.get_config()
            if (loop_started - last_sleep_check) >= 0.8:
                last_sleep_check = loop_started
                if self._wait_if_display_sleeping(ser, gen, cfg["leds"]):
                    last_frame_at = None
                    continue

            if self._maybe_send_calibration(ser, cfg["leds"]):
                self._stop_event.wait(0.08)
                continue

            level = breathing_brightness(
                loop_started - started_at,
                cfg["breathing_period"],
                0.05 * cfg["brightness"],
                cfg["brightness"],
            )
            rgb = scale_rgb(tuple(cfg["color"]), level)
            colors = [rgb] * cfg["leds"]
            ser.write(build_multi_color_frame(colors))
            ser.flush()

            now = time.monotonic()
            fps = 0.0 if last_frame_at is None else 1.0 / max(1e-4, now - last_frame_at)
            last_frame_at = now
            self._publish_frame(colors, fps, self._compute_initial_counts())

            wait = max(0.0, 0.03 - (time.monotonic() - loop_started))
            if wait > 0:
                self._stop_event.wait(wait)

    def _loop_rainbow(self, ser: serial.Serial, gen: int) -> None:
        started_at = time.monotonic()
        last_frame_at: float | None = None
        last_sleep_check = 0.0
        while gen == self._generation and not self._stop_event.is_set():
            loop_started = time.monotonic()
            cfg = self.get_config()
            if (loop_started - last_sleep_check) >= 0.8:
                last_sleep_check = loop_started
                if self._wait_if_display_sleeping(ser, gen, cfg["leds"]):
                    last_frame_at = None
                    continue

            if self._maybe_send_calibration(ser, cfg["leds"]):
                self._stop_event.wait(0.08)
                continue

            phase = ((loop_started - started_at) * cfg["rainbow_speed"]) % 1.0
            colors = compute_rainbow_colors(cfg["leds"], phase, cfg["brightness"])
            ser.write(build_multi_color_frame(colors))
            ser.flush()

            now = time.monotonic()
            fps = 0.0 if last_frame_at is None else 1.0 / max(1e-4, now - last_frame_at)
            last_frame_at = now
            self._publish_frame(colors, fps, self._compute_initial_counts())

            interval = 1.0 / max(5, cfg["fps"])
            wait = interval - (time.monotonic() - loop_started)
            if wait > 0:
                self._stop_event.wait(wait)


def make_handler(
    controller: LightingController,
    on_quit: Callable[[], None] | None = None,
    on_show_window: Callable[[], None] | None = None,
) -> type[BaseHTTPRequestHandler]:
    """Create HTTP handler bound to a LightingController instance."""

    class LumaEdgeHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def _send_json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _send_bytes(self, payload: bytes, content_type: str) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _handle_sse_stream(self) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.end_headers()

            last_sent = 0.0
            try:
                while True:
                    payload = json.dumps(controller.get_status())
                    msg = f"event: status\ndata: {payload}\n\n".encode("utf-8")
                    self.wfile.write(msg)
                    self.wfile.flush()
                    last_sent = time.monotonic()

                    if not controller.wait_for_update(timeout=4.0):
                        break
                    # Cap SSE push rate to ~25 Hz to keep browser UI smooth
                    elapsed = time.monotonic() - last_sent
                    if elapsed < 0.04:
                        time.sleep(0.04 - elapsed)
            except (BrokenPipeError, ConnectionResetError, OSError):
                return

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                if not UI_HTML_PATH.exists():
                    self._send_json({"error": "webapp_ui.html not found"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_bytes(UI_HTML_PATH.read_bytes(), "text/html; charset=utf-8")
            elif path == "/icon.png":
                if not ICON_PNG_PATH.exists():
                    self._send_json({"error": "icon.png not found"}, HTTPStatus.NOT_FOUND)
                    return
                self._send_bytes(ICON_PNG_PATH.read_bytes(), "image/png")
            elif path == "/api/status":
                self._send_json(controller.get_status())
            elif path == "/api/stream":
                self._handle_sse_stream()
            elif path == "/api/devices":
                self._send_json(
                    {
                        "ports": list_serial_ports(),
                        "monitors": list_monitors_info(),
                    }
                )
            else:
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            length = int(self.headers.get("Content-Length", "0") or 0)
            body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                data = json.loads(body.decode("utf-8")) if body else {}
            except json.JSONDecodeError:
                self._send_json({"error": "Invalid JSON"}, HTTPStatus.BAD_REQUEST)
                return

            if not isinstance(data, dict):
                self._send_json({"error": "JSON object required"}, HTTPStatus.BAD_REQUEST)
                return

            if path == "/api/config":
                updated = controller.update_config(data)
                self._send_json({"ok": True, "config": updated, "status": controller.get_status()})
            elif path == "/api/off":
                updated = controller.update_config({"mode": "off"})
                self._send_json({"ok": True, "config": updated, "status": controller.get_status()})
            elif path == "/api/restart":
                controller.start()
                self._send_json({"ok": True, "status": controller.get_status()})
            elif path == "/api/test-leds":
                duration = _clamp_float(data.get("duration", 3.5), 1.0, 10.0, 3.5)
                controller.trigger_calibration(duration=duration)
                self._send_json({"ok": True, "status": controller.get_status()})
            elif path == "/api/login-item":
                enabled = bool(data.get("enabled", False))
                controller.set_login_item(enabled)
                self._send_json({"ok": True, "status": controller.get_status()})
            elif path == "/api/open-screen-recording":
                opened = open_screen_recording_settings()
                self._send_json({"ok": opened})
            elif path == "/api/request-screen-recording":
                granted = request_screen_capture_permission()
                if not granted:
                    open_screen_recording_settings()
                self._send_json({"ok": True, "granted": granted})
            elif path == "/api/open-url":
                target = str(data.get("url", ""))
                if target.startswith(("https://", "http://", "mailto:")):
                    webbrowser.open(target)
                    self._send_json({"ok": True})
                else:
                    self._send_json({"error": "Invalid URL scheme"}, HTTPStatus.BAD_REQUEST)
            elif path == "/api/show-window":
                if on_show_window is not None:
                    on_show_window()
                self._send_json({"ok": True})
            elif path == "/api/quit":
                self._send_json({"ok": True})
                if on_quit is not None:
                    threading.Timer(0.15, on_quit).start()
            else:
                self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    return LumaEdgeHandler


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="LumaEdge macOS Screen-Sync & ARGB Studio")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default 127.0.0.1)")
    parser.add_argument("--http-port", type=int, default=8765, help="HTTP port (default 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser")
    parser.add_argument("--no-menubar", action="store_true", help="Disable macOS menu bar helper")
    parser.add_argument("--menubar-worker", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args()


def _is_already_running(url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/api/status", timeout=0.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def run_web_server(
    host: str = "127.0.0.1",
    http_port: int = 8765,
    no_browser: bool = False,
    no_menubar: bool = False,
) -> None:
    """Run LumaEdge in headless / browser-UI mode."""
    url = f"http://{host}:{http_port}"
    if _is_already_running(url):
        if not no_browser:
            webbrowser.open(url)
        return

    menubar = None if no_menubar else MenuBarManager(host, http_port)
    controller = LightingController(menubar=menubar)
    server_ref: list[ThreadingHTTPServer] = []

    def request_shutdown() -> None:
        if server_ref:
            threading.Thread(target=server_ref[0].shutdown, daemon=True).start()

    handler = make_handler(controller, on_quit=request_shutdown)
    try:
        server = ThreadingHTTPServer((host, http_port), handler)
    except OSError as exc:
        if _is_already_running(url):
            if not no_browser:
                webbrowser.open(url)
            return
        sys.exit(f"Failed to bind http://{host}:{http_port}: {exc}")

    server_ref.append(server)
    actual_port = server.server_address[1]
    if menubar is not None:
        menubar.set_endpoint(host, actual_port)

    actual_url = f"http://{host}:{actual_port}"
    atexit.register(lambda: controller.stop(turn_off_strip=True))

    def _handle_signal(_signum: int, _frame: Any) -> None:
        request_shutdown()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    print(f"LumaEdge running at {actual_url}", flush=True)
    controller.start()

    if not no_browser:
        threading.Timer(0.35, lambda: webbrowser.open(actual_url)).start()

    try:
        server.serve_forever()
    finally:
        server.server_close()
        controller.stop(turn_off_strip=True)


def main() -> None:
    args = parse_args()
    if args.menubar_worker:
        from .menubar import LumaEdgeMenuBar

        LumaEdgeMenuBar(f"http://{args.host}:{args.http_port}").run()
        return

    run_web_server(
        host=args.host,
        http_port=args.http_port,
        no_browser=args.no_browser,
        no_menubar=args.no_menubar,
    )


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""LumaEdge local web server, lighting engine, telemetry, and menu bar coordinator."""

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
    breathing_brightness,
    build_sampling_rects,
    colors_to_tuples,
    compute_rainbow_colors,
    detect_black_capture,
    list_monitors_info,
    open_screen_capture,
    rotate_colors,
    sample_edge_colors,
    scale_rgb,
    smooth_colors,
)
from .protocol import (
    INIT_FRAME,
    MAX_ACTIVE_LEDS,
    build_multi_color_frame,
    build_off_frame,
    find_default_port,
    list_serial_ports,
    open_serial,
)
from .telemetry import collect_telemetry

UI_HTML_PATH = Path(__file__).with_name("webapp_ui.html")
ICON_PNG_PATH = Path(__file__).with_name("icon.png")
APP_SUPPORT_DIR = Path.home() / "Library" / "Application Support" / "LumaEdge"
DEFAULT_CONFIG_PATH = APP_SUPPORT_DIR / "config.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "mode": "ambilight",
    "port": "auto",
    "monitor": 1,
    "leds": 50,
    "start": "bottom-left",
    "direction": "cw",
    "mirror": False,
    "rotate": 0,
    "fps": 30,
    "brightness": 1.0,
    "smooth": 0.5,
    "edge_thickness": 0.08,
    "color": [255, 90, 20],
    "breathing_period": 3.0,
    "rainbow_speed": 0.35,
    "menubar_enabled": True,
}

VALID_MODES = {"off", "ambilight", "solid", "breathing", "rainbow"}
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
    if "mode" in raw and raw["mode"] in VALID_MODES:
        cfg["mode"] = raw["mode"]
    if "port" in raw and isinstance(raw["port"], str) and raw["port"].strip():
        cfg["port"] = raw["port"].strip()
    if "monitor" in raw:
        cfg["monitor"] = _clamp_int(raw["monitor"], 0, 16, cfg["monitor"])
    if "leds" in raw:
        cfg["leds"] = _clamp_int(raw["leds"], 4, MAX_ACTIVE_LEDS, cfg["leds"])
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
    if "menubar_enabled" in raw:
        cfg["menubar_enabled"] = bool(raw["menubar_enabled"])
    return cfg


class MenuBarManager:
    """Manage the optional macOS rumps menu bar subprocess."""

    def __init__(self, host: str = "127.0.0.1", port: int = 8765) -> None:
        self._host = host
        self._port = port
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()
        self.available = sys.platform == "darwin" and importlib.util.find_spec("rumps") is not None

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
                    self._proc = subprocess.Popen(
                        [
                            sys.executable,
                            "-m",
                            "lumaedge.menubar",
                            "--host",
                            self._host,
                            "--http-port",
                            str(self._port),
                        ],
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
    """Thread-safe lighting engine with telemetry caching and USB auto-reconnect."""

    def __init__(
        self,
        config_path: Path = DEFAULT_CONFIG_PATH,
        menubar: MenuBarManager | None = None,
        enable_telemetry: bool = True,
    ) -> None:
        self._config_path = config_path
        self._menubar = menubar
        self._lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._telemetry_stop = threading.Event()
        self._worker: threading.Thread | None = None
        self._telemetry_thread: threading.Thread | None = None
        self._generation = 0

        self._config = self._load_config()
        self._active_port: str | None = None
        self._last_colors: list[list[int]] = [[0, 0, 0]] * self._config["leds"]
        self._fps: float = 0.0
        self._error: str | None = None
        self._edge_counts: dict[str, int] = allocate_edge_leds(self._config["leds"], 1920, 1080)
        self._telemetry: dict[str, Any] = collect_telemetry() if enable_telemetry else {}

        if enable_telemetry:
            self._telemetry_thread = threading.Thread(
                target=self._telemetry_loop, name="lumaedge-telemetry", daemon=True
            )
            self._telemetry_thread.start()

    def _telemetry_loop(self) -> None:
        while not self._telemetry_stop.is_set():
            snap = collect_telemetry()
            with self._state_lock:
                self._telemetry = snap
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
                "colors": list(self._last_colors),
                "edge_counts": dict(self._edge_counts),
                "telemetry": dict(self._telemetry),
                "menubar": menubar_info,
            }

    def start(self) -> None:
        """Start lighting worker and optional menu bar companion."""
        with self._lock:
            self._start_locked()
            if self._menubar is not None:
                self._menubar.sync(self._config["menubar_enabled"])

    def update_config(self, patch: dict[str, Any], restart_if_needed: bool = True) -> dict[str, Any]:
        """Update config, sync menu bar toggle, and restart worker when required."""
        with self._lock:
            old = dict(self._config)
            new_cfg = sanitize_config(patch, old)
            self._config = new_cfg
            self._save_config()

            if self._menubar is not None and "menubar_enabled" in patch:
                self._menubar.sync(new_cfg["menubar_enabled"])

            needs_restart = restart_if_needed and (
                old["mode"] != new_cfg["mode"]
                or old["port"] != new_cfg["port"]
                or old["monitor"] != new_cfg["monitor"]
                or old["leds"] != new_cfg["leds"]
                or old["start"] != new_cfg["start"]
                or old["direction"] != new_cfg["direction"]
                or old["mirror"] != new_cfg["mirror"]
                or abs(old["edge_thickness"] - new_cfg["edge_thickness"]) > 1e-6
                or self._worker is None
                or not self._worker.is_alive()
            )
            if needs_restart:
                self._start_locked()
            return dict(self._config)

    def stop(self, turn_off_strip: bool = True) -> None:
        """Stop worker, telemetry, menu bar companion, and optionally power off strip."""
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
            self._fps = 0.0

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

    def _set_error(self, message: str | None) -> None:
        with self._state_lock:
            self._error = message
            if message:
                self._fps = 0.0

    def _publish_frame(
        self, colors: list[tuple[int, int, int]], fps: float, counts: dict[str, int] | None = None
    ) -> None:
        with self._state_lock:
            self._last_colors = [[r, g, b] for r, g, b in colors]
            self._fps = fps
            self._error = None
            if counts is not None:
                self._edge_counts = dict(counts)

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
            rects, counts = build_sampling_rects(
                width,
                height,
                init_cfg["edge_thickness"],
                init_cfg["mirror"],
                leds=init_cfg["leds"],
                start=init_cfg["start"],
                direction=init_cfg["direction"],
            )

            first_frame = np.asarray(sct.grab(monitor))
            if detect_black_capture(first_frame):
                self._set_error(
                    "Screen capture returned black frames. Grant Screen Recording permission in "
                    "System Settings -> Privacy & Security -> Screen Recording (for LumaEdge, "
                    "Python, or Terminal), then quit and reopen."
                )
                return False

            previous: np.ndarray | None = None
            last_frame_at: float | None = None
            while gen == self._generation and not self._stop_event.is_set():
                loop_started = time.monotonic()
                cfg = self.get_config()
                frame = np.asarray(sct.grab(monitor))
                current = sample_edge_colors(frame, rects)
                previous = smooth_colors(current, previous, cfg["smooth"])
                output_colors = colors_to_tuples(previous, cfg["brightness"])
                output_colors = rotate_colors(output_colors, cfg["rotate"])

                ser.write(build_multi_color_frame(output_colors))
                ser.flush()

                now = time.monotonic()
                fps = 0.0 if last_frame_at is None else 1.0 / max(1e-4, now - last_frame_at)
                last_frame_at = now
                self._publish_frame(output_colors, fps, counts)

                interval = 1.0 / max(5, cfg["fps"])
                wait = interval - (time.monotonic() - loop_started)
                if wait > 0:
                    self._stop_event.wait(wait)
        return True

    def _loop_solid(self, ser: serial.Serial, gen: int) -> None:
        last_sent_rgb: tuple[int, int, int] | None = None
        last_sent_at = 0.0
        while gen == self._generation and not self._stop_event.is_set():
            cfg = self.get_config()
            rgb = scale_rgb(tuple(cfg["color"]), cfg["brightness"])
            now = time.monotonic()
            if rgb != last_sent_rgb or (now - last_sent_at) >= 1.5:
                colors = [rgb] * cfg["leds"]
                ser.write(build_multi_color_frame(colors))
                ser.flush()
                last_sent_rgb = rgb
                last_sent_at = now
                counts = allocate_edge_leds(cfg["leds"], 1920, 1080)
                self._publish_frame(colors, 0.0, counts)
            self._stop_event.wait(0.05)

    def _loop_breathing(self, ser: serial.Serial, gen: int) -> None:
        started_at = time.monotonic()
        last_frame_at: float | None = None
        while gen == self._generation and not self._stop_event.is_set():
            loop_started = time.monotonic()
            cfg = self.get_config()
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
            counts = allocate_edge_leds(cfg["leds"], 1920, 1080)
            self._publish_frame(colors, fps, counts)

            wait = max(0.0, 0.03 - (time.monotonic() - loop_started))
            if wait > 0:
                self._stop_event.wait(wait)

    def _loop_rainbow(self, ser: serial.Serial, gen: int) -> None:
        started_at = time.monotonic()
        last_frame_at: float | None = None
        while gen == self._generation and not self._stop_event.is_set():
            loop_started = time.monotonic()
            cfg = self.get_config()
            phase = ((loop_started - started_at) * cfg["rainbow_speed"]) % 1.0
            colors = compute_rainbow_colors(cfg["leds"], phase, cfg["brightness"])
            ser.write(build_multi_color_frame(colors))
            ser.flush()

            now = time.monotonic()
            fps = 0.0 if last_frame_at is None else 1.0 / max(1e-4, now - last_frame_at)
            last_frame_at = now
            counts = allocate_edge_leds(cfg["leds"], 1920, 1080)
            self._publish_frame(colors, fps, counts)

            interval = 1.0 / max(5, cfg["fps"])
            wait = interval - (time.monotonic() - loop_started)
            if wait > 0:
                self._stop_event.wait(wait)


def make_handler(
    controller: LightingController, on_quit: Callable[[], None] | None = None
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
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    menubar = None if args.no_menubar else MenuBarManager(args.host, args.http_port)
    controller = LightingController(menubar=menubar)
    server_ref: list[ThreadingHTTPServer] = []

    def request_shutdown() -> None:
        if server_ref:
            threading.Thread(target=server_ref[0].shutdown, daemon=True).start()

    handler = make_handler(controller, on_quit=request_shutdown)
    try:
        server = ThreadingHTTPServer((args.host, args.http_port), handler)
    except OSError as exc:
        sys.exit(f"Failed to bind http://{args.host}:{args.http_port}: {exc}")

    server_ref.append(server)
    actual_port = server.server_address[1]
    if menubar is not None:
        menubar.set_endpoint(args.host, actual_port)

    url = f"http://{args.host}:{actual_port}"
    atexit.register(lambda: controller.stop(turn_off_strip=True))

    def _handle_signal(_signum: int, _frame: Any) -> None:
        request_shutdown()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    print(f"LumaEdge running at {url}", flush=True)
    controller.start()

    if not args.no_browser:
        threading.Timer(0.35, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    finally:
        server.server_close()
        controller.stop(turn_off_strip=True)


if __name__ == "__main__":
    main()

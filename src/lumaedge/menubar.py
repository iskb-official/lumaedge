#!/usr/bin/env python3
"""Optional macOS Menu Bar companion for LumaEdge (requires rumps)."""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

try:
    import rumps
except ModuleNotFoundError:
    raise SystemExit("rumps is required for the macOS menu bar icon: pip install rumps")

def _resolve_icon_path() -> Path:
    direct = Path(__file__).with_name("icon.png")
    if direct.exists():
        return direct
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "lumaedge" / "icon.png"
        if candidate.exists():
            return candidate
    return direct


ICON_PATH = _resolve_icon_path()


def _http_json(url: str, payload: dict[str, Any] | None = None, timeout: float = 0.8) -> dict[str, Any]:
    if payload is None:
        req = urllib.request.Request(url, method="GET")
    else:
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class LumaEdgeMenuBar(rumps.App):
    """Lightweight macOS menu bar controller synced to the LumaEdge web server."""

    def __init__(self, base_url: str) -> None:
        super().__init__("LumaEdge", title="◈", quit_button=None)
        if ICON_PATH.exists():
            try:
                self.icon = str(ICON_PATH)
                self.title = ""
            except Exception:
                pass
        self._base_url = base_url

        self.status_item = rumps.MenuItem("Connecting…")
        self.status_item.set_callback(None)
        self.sync_item = rumps.MenuItem("Screen Sync", callback=lambda _: self._set_mode("ambilight"))
        self.audio_item = rumps.MenuItem("Sound Sync", callback=lambda _: self._set_mode("audio"))
        self.solid_item = rumps.MenuItem("Solid Color", callback=lambda _: self._set_mode("solid"))
        self.breath_item = rumps.MenuItem("Breathing", callback=lambda _: self._set_mode("breathing"))
        self.rainbow_item = rumps.MenuItem("Rainbow Flow", callback=lambda _: self._set_mode("rainbow"))
        self.off_item = rumps.MenuItem("Turn Off LEDs", callback=lambda _: self._set_mode("off"))
        self.open_item = rumps.MenuItem("Open LumaEdge Studio…", callback=lambda _: webbrowser.open(self._base_url))
        self.hide_item = rumps.MenuItem("Hide Menu Bar Icon", callback=self._hide_self)
        self.quit_item = rumps.MenuItem("Quit LumaEdge", callback=self._quit_all)

        self.menu = [
            self.status_item,
            rumps.separator,
            self.open_item,
            rumps.separator,
            self.sync_item,
            self.audio_item,
            self.solid_item,
            self.breath_item,
            self.rainbow_item,
            self.off_item,
            rumps.separator,
            self.hide_item,
            self.quit_item,
        ]
        self._miss_count = 0
        self._timer = rumps.Timer(self._poll, 1.5)
        self._timer.start()

    def _set_mode(self, mode: str) -> None:
        try:
            _http_json(f"{self._base_url}/api/config", {"mode": mode})
            self._poll(None)
        except Exception:
            pass

    def _hide_self(self, _sender: Any) -> None:
        try:
            _http_json(f"{self._base_url}/api/config", {"menubar_enabled": False})
        except Exception:
            pass
        rumps.quit_application()

    def _quit_all(self, _sender: Any) -> None:
        try:
            _http_json(f"{self._base_url}/api/quit", {})
        except Exception:
            pass
        rumps.quit_application()

    def _poll(self, _sender: Any) -> None:
        try:
            status = _http_json(f"{self._base_url}/api/status")
            self._miss_count = 0
        except Exception:
            self._miss_count += 1
            if self._miss_count >= 3:
                rumps.quit_application()
            return

        cfg = status.get("config", {})
        if cfg.get("menubar_enabled") is False:
            rumps.quit_application()
            return

        mode = cfg.get("mode", "off")
        fps = status.get("fps", 0)
        err = status.get("error")
        if err:
            self.status_item.title = "Attention needed (open UI)"
        elif mode == "off":
            self.status_item.title = "Status: LEDs Off"
        elif fps:
            self.status_item.title = f"Mode: {mode} · {fps} FPS"
        else:
            self.status_item.title = f"Mode: {mode}"

        for item, key in (
            (self.sync_item, "ambilight"),
            (self.audio_item, "audio"),
            (self.solid_item, "solid"),
            (self.breath_item, "breathing"),
            (self.rainbow_item, "rainbow"),
            (self.off_item, "off"),
        ):
            item.state = 1 if mode == key else 0


def main() -> None:
    parser = argparse.ArgumentParser(description="LumaEdge macOS Menu Bar Helper")
    parser.add_argument("--http-port", type=int, default=8765)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    LumaEdgeMenuBar(f"http://{args.host}:{args.http_port}").run()


if __name__ == "__main__":
    main()

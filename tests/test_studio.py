"""Unit and integration tests for LumaEdge (no physical LED hardware required)."""

from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lumaedge import ambilight, protocol, telemetry, webapp  # noqa: E402


class TestProtocol(unittest.TestCase):
    def test_multi_color_frame_50_leds(self) -> None:
        colors = [(10, 20, 30)] * 50
        frame = protocol.build_multi_color_frame(colors)
        self.assertEqual(len(frame), protocol.FRAME_SIZE)
        self.assertEqual(frame[:3], b"Adl")
        self.assertEqual(frame[3:6], bytes((10, 20, 30)))
        self.assertEqual(frame[3 + 50 * 3 :], b"\x00" * (130 * 3))

    def test_off_frame(self) -> None:
        frame = protocol.build_off_frame()
        self.assertEqual(len(frame), protocol.FRAME_SIZE)
        self.assertEqual(frame[:3], b"Ada")
        self.assertEqual(frame[3:], b"\x00" * (protocol.TOTAL_LEDS * 3))


class TestAmbilightGeometry(unittest.TestCase):
    def test_50_leds_all_starts_and_directions(self) -> None:
        for start in ("bottom-right", "top-right", "top-left", "bottom-left"):
            for direction in ("ccw", "cw"):
                rects, counts = ambilight.build_sampling_rects(
                    1920, 1080, 0.08, False, leds=50, start=start, direction=direction
                )
                self.assertEqual(counts, {"right": 9, "top": 16, "left": 9, "bottom": 16})
                self.assertEqual(len(rects), 50)


class TestTelemetry(unittest.TestCase):
    def test_collect_telemetry_shape(self) -> None:
        snap = telemetry.collect_telemetry()
        for key in (
            "cpu_brand",
            "app_memory_mb",
            "app_cpu_pct",
            "mem_total_gb",
            "mem_used_gb",
            "mem_used_pct",
            "gpu_model",
            "gpu_util_pct",
        ):
            self.assertIn(key, snap)
        self.assertIsNotNone(snap["app_memory_mb"])
        self.assertIsNotNone(snap["mem_total_gb"])


class TestWebApp(unittest.TestCase):
    def test_sanitize_config_clamps_values(self) -> None:
        cfg = webapp.sanitize_config(
            {
                "mode": "invalid",
                "leds": 999,
                "fps": 120,
                "brightness": 2.5,
                "start": "bottom-left",
                "direction": "cw",
                "menubar_enabled": False,
            }
        )
        self.assertEqual(cfg["mode"], "ambilight")
        self.assertEqual(cfg["leds"], protocol.MAX_ACTIVE_LEDS)
        self.assertEqual(cfg["fps"], 60)
        self.assertEqual(cfg["brightness"], 1.0)
        self.assertEqual(cfg["start"], "bottom-left")
        self.assertEqual(cfg["direction"], "cw")
        self.assertFalse(cfg["menubar_enabled"])

    def test_http_endpoints(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctrl = webapp.LightingController(
                config_path=Path(td) / "config.json",
                enable_telemetry=False,
            )
            handler_cls = webapp.make_handler(ctrl)

            def call(method: str, path: str, body: bytes = b"") -> tuple[int, bytes]:
                out = io.BytesIO()
                h = object.__new__(handler_cls)
                h.path = path
                h.headers = {"Content-Length": str(len(body))}
                h.rfile = io.BytesIO(body)
                h.wfile = out
                h.request_version = "HTTP/1.1"
                h.command = method
                h.send_response = lambda code, msg=None: setattr(h, "_status", code)
                h.send_header = lambda k, v: None
                h.end_headers = lambda: None
                getattr(h, f"do_{method}")()
                return h._status, out.getvalue()

            code, html = call("GET", "/")
            self.assertEqual(code, 200)
            self.assertIn(b"LumaEdge", html)
            self.assertIn(b"Md Shakib Hasan", html)

            code, icon_bytes = call("GET", "/icon.png")
            self.assertEqual(code, 200)
            self.assertTrue(icon_bytes.startswith(b"\x89PNG"))

            code, raw = call("GET", "/api/status")
            self.assertEqual(code, 200)
            status = json.loads(raw)
            self.assertIn("telemetry", status)
            self.assertIn("menubar", status)

            code, raw = call(
                "POST",
                "/api/config",
                json.dumps({"mode": "solid", "leds": 50, "color": [12, 34, 56]}).encode(),
            )
            self.assertEqual(code, 200)
            res = json.loads(raw)
            self.assertTrue(res["ok"])
            self.assertEqual(res["config"]["color"], [12, 34, 56])

            ctrl.stop(turn_off_strip=False)


if __name__ == "__main__":
    unittest.main()

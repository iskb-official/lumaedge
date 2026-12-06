"""Unit and integration tests for LumaEdge (no physical LED hardware required)."""

from __future__ import annotations

import io
import json
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from lumaedge import ambilight, audio_sync, protocol, system_mac, telemetry, webapp  # noqa: E402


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


class TestAmbilightAndColorEngine(unittest.TestCase):
    def test_50_leds_all_starts_and_directions(self) -> None:
        for start in ("bottom-right", "top-right", "top-left", "bottom-left"):
            for direction in ("ccw", "cw"):
                rects, counts = ambilight.build_sampling_rects(
                    1920, 1080, 0.08, False, leds=50, start=start, direction=direction
                )
                self.assertEqual(counts, {"right": 9, "top": 16, "left": 9, "bottom": 16})
                self.assertEqual(len(rects), 50)

    def test_custom_edges_three_sided_zero_bottom(self) -> None:
        rects, counts = ambilight.build_sampling_rects(
            1920,
            1080,
            0.08,
            False,
            start="bottom-left",
            direction="cw",
            custom_edges={"left": 12, "top": 26, "right": 12, "bottom": 0},
        )
        self.assertEqual(counts, {"right": 12, "top": 26, "left": 12, "bottom": 0})
        self.assertEqual(len(rects), 50)

    def test_color_tuning_gamma_sat_black_cutoff(self) -> None:
        arr = np.array([[4.0, 5.0, 6.0], [200.0, 100.0, 50.0]], dtype=np.float32)
        tuned = ambilight.apply_color_tuning(arr, gamma=2.2, saturation=1.3, black_threshold=8)
        self.assertTrue(np.allclose(tuned[0], [0.0, 0.0, 0.0]))
        self.assertGreater(tuned[1, 0], tuned[1, 1])
        self.assertGreater(tuned[1, 1], tuned[1, 2])

    def test_letterbox_detection(self) -> None:
        img = np.zeros((200, 320, 4), dtype=np.uint8)
        img[32:168, :, :3] = 180
        top, bottom = ambilight.detect_letterbox_insets(img)
        self.assertGreaterEqual(top, 24)
        self.assertGreaterEqual(bottom, 24)

        all_dark = np.zeros((200, 320, 4), dtype=np.uint8)
        self.assertEqual(ambilight.detect_letterbox_insets(all_dark), (0, 0))

    def test_calibration_pattern(self) -> None:
        cal = ambilight.build_calibration_colors(50)
        self.assertEqual(len(cal), 50)
        self.assertEqual(cal[0], (255, 255, 255))
        self.assertEqual(cal[1], (0, 220, 255))


class TestAudioSync(unittest.TestCase):
    def test_fft_and_render_styles(self) -> None:
        engine = audio_sync.AudioReactiveEngine(sample_rate=48000, window_size=2048)
        t = np.arange(2048, dtype=np.float32) / 48000.0
        bass_tone = 0.6 * np.sin(2.0 * np.pi * 80.0 * t)
        metrics = engine.analyze(bass_tone, sensitivity=1.5)
        self.assertGreater(metrics.bass, metrics.treble)
        self.assertGreater(metrics.level, 0.0)

        for style in ("spectrum", "pulse", "wave"):
            leds = engine.render_leds(metrics, 50, style=style, brightness=1.0, phase=0.25)
            self.assertEqual(len(leds), 50)
            self.assertTrue(any(sum(rgb) > 0 for rgb in leds))

        silent = np.zeros(2048, dtype=np.float32)
        m_silent = engine.analyze(silent)
        self.assertEqual(m_silent.level, 0.0)


class TestMacHelpersAndTelemetry(unittest.TestCase):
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

    def test_launch_agent_plist_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            plist_path = Path(td) / "org.aiedtech.lumaedge.plist"
            self.assertFalse(system_mac.is_launch_at_login_enabled(plist_path))
            enabled = system_mac.set_launch_at_login(
                True, plist_path=plist_path, python_executable="/usr/bin/python3", apply_launchctl=False
            )
            self.assertTrue(enabled)
            self.assertTrue(plist_path.exists())
            parsed = plistlib.loads(plist_path.read_bytes())
            self.assertEqual(parsed["Label"], system_mac.LAUNCH_AGENT_LABEL)
            self.assertTrue(parsed["RunAtLoad"])

            disabled = system_mac.set_launch_at_login(
                False, plist_path=plist_path, apply_launchctl=False
            )
            self.assertFalse(disabled)
            self.assertFalse(plist_path.exists())


class TestWebApp(unittest.TestCase):
    def test_sanitize_config_clamps_values(self) -> None:
        cfg = webapp.sanitize_config(
            {
                "mode": "invalid",
                "leds": 999,
                "fps": 120,
                "gamma": 9.0,
                "saturation": 5.0,
                "black_threshold": 99,
                "edge_mode": "custom",
                "custom_edges": {"left": 12, "top": 26, "right": 12, "bottom": 0},
                "sleep_auto_off": False,
                "auto_letterbox": False,
                "audio_style": "pulse",
                "audio_sensitivity": 9.9,
            }
        )
        self.assertEqual(cfg["mode"], "ambilight")
        self.assertEqual(cfg["leds"], 50)
        self.assertEqual(cfg["fps"], 60)
        self.assertEqual(cfg["gamma"], 3.2)
        self.assertEqual(cfg["saturation"], 2.0)
        self.assertEqual(cfg["black_threshold"], 40)
        self.assertFalse(cfg["sleep_auto_off"])
        self.assertFalse(cfg["auto_letterbox"])
        self.assertEqual(cfg["audio_style"], "pulse")
        self.assertEqual(cfg["audio_sensitivity"], 3.0)

    def test_http_endpoints_and_calibration(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            ctrl = webapp.LightingController(
                config_path=Path(td) / "config.json",
                plist_path=Path(td) / "login.plist",
                enable_telemetry=False,
            )
            shown = []
            handler_cls = webapp.make_handler(ctrl, on_show_window=lambda: shown.append(True))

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
            self.assertIn(b"Test LED #0", html)
            self.assertIn(b"EventSource", html)

            code, raw = call("GET", "/api/status")
            self.assertEqual(code, 200)
            status = json.loads(raw)
            self.assertIn("launch_at_login", status)
            self.assertIn("letterbox", status)

            code, raw = call("POST", "/api/show-window", b"{}")
            self.assertEqual(code, 200)
            self.assertEqual(shown, [True])

            code, raw = call("POST", "/api/test-leds", json.dumps({"duration": 2.0}).encode())
            self.assertEqual(code, 200)
            cal_res = json.loads(raw)
            self.assertTrue(cal_res["ok"])
            self.assertTrue(cal_res["status"]["calibrating"])
            self.assertEqual(cal_res["status"]["colors"][0], [255, 255, 255])

            ctrl.stop(turn_off_strip=False)


class TestSCKHelpers(unittest.TestCase):
    def test_as_void_p_variants(self) -> None:
        from types import SimpleNamespace
        from lumaedge.sck_capture import _as_void_p

        self.assertIsNone(_as_void_p(None))
        self.assertIsNone(_as_void_p(0))
        self.assertEqual(_as_void_p(0x1234).value, 0x1234)
        fake_ptr = SimpleNamespace(pointerAsInteger=0xABCD00)
        self.assertEqual(_as_void_p(fake_ptr).value, 0xABCD00)

    def test_sck_synthetic_video_frame(self) -> None:
        from lumaedge.sck_capture import SCK_AVAILABLE, SCKCaptureSession, _SCKOutputDelegate, _get_corevideo
        if not SCK_AVAILABLE:
            self.skipTest("ScreenCaptureKit PyObjC not available")
        import CoreMedia as CM
        import ScreenCaptureKit as SCK
        import ctypes, numpy as np, objc

        cv = _get_corevideo()
        self.assertIsNotNone(cv)
        cv.CVPixelBufferCreate.argtypes = [
            ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t,
            ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        ]
        cv.CVPixelBufferCreate.restype = ctypes.c_int32
        pb_ptr = ctypes.c_void_p()
        self.assertEqual(cv.CVPixelBufferCreate(None, 32, 24, 0x42475241, None, ctypes.byref(pb_ptr)), 0)
        self.assertEqual(cv.CVPixelBufferLockBaseAddress(pb_ptr, 0), 0)
        addr = cv.CVPixelBufferGetBaseAddress(pb_ptr)
        bpr = int(cv.CVPixelBufferGetBytesPerRow(pb_ptr))
        buf = (ctypes.c_ubyte * (bpr * 24)).from_address(addr)
        arr = np.frombuffer(buf, dtype=np.uint8).reshape((24, bpr))
        arr[:, : 32 * 4].reshape((24, 32, 4))[:, :] = [12, 34, 200, 255]
        cv.CVPixelBufferUnlockBaseAddress(pb_ptr, 0)

        cm_cdll = ctypes.CDLL("/System/Library/Frameworks/CoreMedia.framework/CoreMedia")
        cm_cdll.CMVideoFormatDescriptionCreateForImageBuffer.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
        ]
        cm_cdll.CMVideoFormatDescriptionCreateForImageBuffer.restype = ctypes.c_int32
        cm_cdll.CMSampleBufferCreateReadyWithImageBuffer.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p),
        ]
        cm_cdll.CMSampleBufferCreateReadyWithImageBuffer.restype = ctypes.c_int32
        class Timing(ctypes.Structure):
            _fields_ = [("d", ctypes.c_int64 * 3), ("p", ctypes.c_int64 * 3), ("dt", ctypes.c_int64 * 3)]
        fmt_ptr = ctypes.c_void_p()
        self.assertEqual(cm_cdll.CMVideoFormatDescriptionCreateForImageBuffer(None, pb_ptr, ctypes.byref(fmt_ptr)), 0)
        sbuf_ptr = ctypes.c_void_p()
        t = Timing()
        self.assertEqual(cm_cdll.CMSampleBufferCreateReadyWithImageBuffer(None, pb_ptr, fmt_ptr, ctypes.byref(t), ctypes.byref(sbuf_ptr)), 0)
        sbuf_obj = objc.objc_object(c_void_p=sbuf_ptr)

        sess = SCKCaptureSession(capture_video=True)
        sess._started = True
        delegate = _SCKOutputDelegate.alloc().initWithSession_(sess)
        delegate.stream_didOutputSampleBuffer_ofType_(None, sbuf_obj, SCK.SCStreamOutputTypeScreen)
        frame = sess.get_latest_frame()
        self.assertIsNotNone(frame)
        self.assertEqual(frame.shape, (24, 32, 4))
        self.assertEqual(tuple(int(x) for x in frame[12, 16]), (12, 34, 200, 255))
        self.assertIsNone(sess.stream_error)


if __name__ == "__main__":
    unittest.main()

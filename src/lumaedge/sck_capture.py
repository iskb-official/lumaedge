"""macOS ScreenCaptureKit capture for low-overhead display video and system audio."""

from __future__ import annotations

import ctypes
import threading
import time
from typing import Any

import numpy as np

try:
    import CoreMedia as CM
    import Foundation
    import objc
    import ScreenCaptureKit as SCK

    SCK_AVAILABLE = True
except Exception:
    CM = None  # type: ignore[assignment]
    Foundation = None  # type: ignore[assignment]
    objc = None  # type: ignore[assignment]
    SCK = None  # type: ignore[assignment]
    SCK_AVAILABLE = False

_CV = None
_CV_INIT = False
_LIB_DISPATCH = None
_BGRA_FOURCC = 0x42475241  # kCVPixelFormatType_32BGRA


def _create_serial_queue(label: bytes) -> Any:
    """Create a GCD serial dispatch queue wrapped as an ObjC object for PyObjC."""
    global _LIB_DISPATCH
    if _LIB_DISPATCH is None:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        lib.dispatch_queue_create.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
        lib.dispatch_queue_create.restype = ctypes.c_void_p
        _LIB_DISPATCH = lib
    ptr = _LIB_DISPATCH.dispatch_queue_create(label, None)
    if not ptr:
        raise RuntimeError("dispatch_queue_create failed")
    return objc.objc_object(c_void_p=ptr)


def _get_corevideo() -> ctypes.CDLL | None:
    global _CV, _CV_INIT
    if _CV_INIT:
        return _CV
    _CV_INIT = True
    try:
        cv = ctypes.CDLL("/System/Library/Frameworks/CoreVideo.framework/CoreVideo")
        cv.CVPixelBufferLockBaseAddress.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        cv.CVPixelBufferLockBaseAddress.restype = ctypes.c_int32
        cv.CVPixelBufferUnlockBaseAddress.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
        cv.CVPixelBufferUnlockBaseAddress.restype = ctypes.c_int32
        cv.CVPixelBufferGetBaseAddress.argtypes = [ctypes.c_void_p]
        cv.CVPixelBufferGetBaseAddress.restype = ctypes.c_void_p
        cv.CVPixelBufferGetBytesPerRow.argtypes = [ctypes.c_void_p]
        cv.CVPixelBufferGetBytesPerRow.restype = ctypes.c_size_t
        cv.CVPixelBufferGetWidth.argtypes = [ctypes.c_void_p]
        cv.CVPixelBufferGetWidth.restype = ctypes.c_size_t
        cv.CVPixelBufferGetHeight.argtypes = [ctypes.c_void_p]
        cv.CVPixelBufferGetHeight.restype = ctypes.c_size_t
        _CV = cv
    except Exception:
        _CV = None
    return _CV


if SCK_AVAILABLE:

    class _SCKOutputDelegate(
        Foundation.NSObject,
        protocols=[
            objc.protocolNamed("SCStreamOutput"),
            objc.protocolNamed("SCStreamDelegate"),
        ],
    ):
        session: Any = objc.ivar()

        def initWithSession_(self, session: Any) -> Any:
            self = objc.super(_SCKOutputDelegate, self).init()
            if self is None:
                return None
            self.session = session
            return self

        def stream_didOutputSampleBuffer_ofType_(
            self, _stream: Any, sample_buffer: Any, sample_type: int
        ) -> None:
            if sample_buffer is None:
                return
            try:
                if not CM.CMSampleBufferIsValid(sample_buffer):
                    return
            except Exception:
                return

            if sample_type == SCK.SCStreamOutputTypeScreen:
                self.session._on_video_sample(sample_buffer)
            elif sample_type == SCK.SCStreamOutputTypeAudio:
                self.session._on_audio_sample(sample_buffer)

        def stream_didStopWithError_(self, _stream: Any, error: Any) -> None:
            if error is not None:
                self.session._on_stream_error(str(error))


class SCKCaptureSession:
    """Capture macOS display video and/or system audio using ScreenCaptureKit."""

    def __init__(
        self,
        *,
        display_index: int = 1,
        target_fps: int = 30,
        capture_video: bool = True,
        capture_audio: bool = False,
        sample_rate: int = 48000,
        audio_window: int = 2048,
    ) -> None:
        self._display_index = max(1, int(display_index))
        self._target_fps = max(2, min(60, int(target_fps)))
        self._capture_video = capture_video
        self._capture_audio = capture_audio
        self._sample_rate = sample_rate
        self._audio_window = audio_window

        self._lock = threading.Lock()
        self._latest_frame: np.ndarray | None = None
        self._audio_ring = np.zeros(audio_window, dtype=np.float32)
        self._last_audio_at = 0.0
        self._stream_error: str | None = None
        self._stream: Any = None
        self._delegate: Any = None
        self._queue: Any = None
        self._started = False

    @property
    def stream_error(self) -> str | None:
        with self._lock:
            return self._stream_error

    def start(self, timeout: float = 4.0) -> None:
        if not SCK_AVAILABLE:
            raise RuntimeError("ScreenCaptureKit framework is not available")

        ready = threading.Event()
        holder: dict[str, Any] = {}

        def on_content(content: Any, err: Any) -> None:
            holder["content"] = content
            holder["error"] = err
            ready.set()

        SCK.SCShareableContent.getShareableContentWithCompletionHandler_(on_content)
        if not ready.wait(timeout=timeout):
            raise TimeoutError("Timed out querying ScreenCaptureKit displays")
        if holder.get("error") is not None:
            raise PermissionError(str(holder["error"]))

        content = holder.get("content")
        displays = list(content.displays()) if content is not None else []
        if not displays:
            raise RuntimeError("No displays found via ScreenCaptureKit")

        idx = min(self._display_index - 1, len(displays) - 1)
        target_display = displays[max(0, idx)]
        disp_w = int(target_display.width())
        disp_h = int(target_display.height())

        sc_filter = SCK.SCContentFilter.alloc().initWithDisplay_excludingWindows_(
            target_display, []
        )
        cfg = SCK.SCStreamConfiguration.alloc().init()
        if self._capture_video:
            out_w = 480
            out_h = max(120, int(round(out_w * disp_h / max(1, disp_w))))
            cfg.setWidth_(out_w)
            cfg.setHeight_(out_h)
            cfg.setPixelFormat_(_BGRA_FOURCC)
            cfg.setMinimumFrameInterval_(CM.CMTimeMake(1, self._target_fps))
            cfg.setQueueDepth_(3)
        else:
            cfg.setWidth_(16)
            cfg.setHeight_(16)
            cfg.setPixelFormat_(_BGRA_FOURCC)
            cfg.setMinimumFrameInterval_(CM.CMTimeMake(1, 2))
            cfg.setQueueDepth_(2)

        if self._capture_audio:
            cfg.setCapturesAudio_(True)
            cfg.setExcludesCurrentProcessAudio_(False)
            cfg.setSampleRate_(self._sample_rate)
            cfg.setChannelCount_(1)

        delegate = _SCKOutputDelegate.alloc().initWithSession_(self)
        stream = SCK.SCStream.alloc().initWithFilter_configuration_delegate_(
            sc_filter, cfg, delegate
        )
        queue = _create_serial_queue(b"org.aiedtech.lumaedge.sck")

        if self._capture_video:
            ok, err = stream.addStreamOutput_type_sampleHandlerQueue_error_(
                delegate, SCK.SCStreamOutputTypeScreen, queue, None
            )
            if not ok:
                raise RuntimeError(f"Failed to attach video stream output: {err}")

        if self._capture_audio:
            ok, err = stream.addStreamOutput_type_sampleHandlerQueue_error_(
                delegate, SCK.SCStreamOutputTypeAudio, queue, None
            )
            if not ok:
                raise RuntimeError(f"Failed to attach audio stream output: {err}")

        start_evt = threading.Event()
        start_err: dict[str, Any] = {}

        def on_started(err: Any) -> None:
            start_err["error"] = err
            start_evt.set()

        stream.startCaptureWithCompletionHandler_(on_started)
        if not start_evt.wait(timeout=timeout):
            raise TimeoutError("Timed out starting ScreenCaptureKit stream")
        if start_err.get("error") is not None:
            raise PermissionError(str(start_err["error"]))

        self._stream = stream
        self._delegate = delegate
        self._queue = queue
        self._started = True

    def stop(self) -> None:
        stream = self._stream
        self._stream = None
        self._started = False
        if stream is not None:
            done = threading.Event()
            try:
                stream.stopCaptureWithCompletionHandler_(lambda _err: done.set())
                done.wait(timeout=1.5)
            except Exception:
                pass
        self._delegate = None
        self._queue = None

    def get_latest_frame(self) -> np.ndarray | None:
        with self._lock:
            return None if self._latest_frame is None else self._latest_frame.copy()

    def get_audio_samples(self, max_age: float = 0.25) -> np.ndarray:
        with self._lock:
            if (time.monotonic() - self._last_audio_at) > max_age:
                return np.zeros(self._audio_window, dtype=np.float32)
            return self._audio_ring.copy()

    def _on_stream_error(self, message: str) -> None:
        with self._lock:
            self._stream_error = message

    def _on_video_sample(self, sample_buffer: Any) -> None:
        cv = _get_corevideo()
        if cv is None:
            return
        pixel_buf = CM.CMSampleBufferGetImageBuffer(sample_buffer)
        if pixel_buf is None:
            return
        ptr = ctypes.c_void_p(objc.pyobjc_id(pixel_buf))
        if not ptr.value:
            return
        if cv.CVPixelBufferLockBaseAddress(ptr, 1) != 0:
            return
        try:
            addr = cv.CVPixelBufferGetBaseAddress(ptr)
            width = int(cv.CVPixelBufferGetWidth(ptr))
            height = int(cv.CVPixelBufferGetHeight(ptr))
            bpr = int(cv.CVPixelBufferGetBytesPerRow(ptr))
            if not addr or width <= 0 or height <= 0 or bpr < width * 4:
                return
            buf = (ctypes.c_ubyte * (bpr * height)).from_address(addr)
            arr = np.frombuffer(buf, dtype=np.uint8).reshape((height, bpr))
            bgra = arr[:, : width * 4].reshape((height, width, 4)).copy()
            with self._lock:
                self._latest_frame = bgra
        finally:
            cv.CVPixelBufferUnlockBaseAddress(ptr, 1)

    def _on_audio_sample(self, sample_buffer: Any) -> None:
        block_buf = CM.CMSampleBufferGetDataBuffer(sample_buffer)
        if block_buf is None:
            return
        length = int(CM.CMBlockBufferGetDataLength(block_buf))
        if length < 4:
            return
        status, raw = CM.CMBlockBufferCopyDataBytes(block_buf, 0, length, None)
        if status != 0 or not raw:
            return

        # ScreenCaptureKit outputs float32 PCM by default; check ASBD if int16
        samples = np.frombuffer(raw, dtype=np.float32)
        if samples.size == 0:
            return
        # Handle stereo fallback gracefully if >1 channel delivered
        if samples.size > self._audio_window:
            samples = samples[-self._audio_window :]

        n = samples.size
        with self._lock:
            if n >= self._audio_window:
                self._audio_ring[:] = samples[-self._audio_window :]
            else:
                self._audio_ring[:-n] = self._audio_ring[n:]
                self._audio_ring[-n:] = samples
            self._last_audio_at = time.monotonic()

    def __enter__(self) -> SCKCaptureSession:
        self.start()
        return self

    def __exit__(self, _exc_type: Any, _exc_val: Any, _exc_tb: Any) -> None:
        self.stop()

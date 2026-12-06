"""macOS-native helpers: display sleep/lock detection, LaunchAgent login item, and System Settings."""

from __future__ import annotations

import ctypes
import os
import plistlib
import subprocess
import sys
from pathlib import Path

LAUNCH_AGENT_LABEL = "org.aiedtech.lumaedge"
DEFAULT_PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"
LOG_PATH = Path.home() / "Library" / "Logs" / "LumaEdge.log"

_CG = None
_CF = None
_CF_INIT = False


def _load_mac_frameworks() -> tuple[ctypes.CDLL | None, ctypes.CDLL | None]:
    global _CG, _CF, _CF_INIT
    if _CF_INIT:
        return _CG, _CF
    _CF_INIT = True
    if sys.platform != "darwin":
        return None, None
    try:
        cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        cg.CGMainDisplayID.restype = ctypes.c_uint32
        cg.CGDisplayIsAsleep.argtypes = [ctypes.c_uint32]
        cg.CGDisplayIsAsleep.restype = ctypes.c_bool
        cg.CGSessionCopyCurrentDictionary.restype = ctypes.c_void_p
        cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
        cg.CGRequestScreenCaptureAccess.restype = ctypes.c_bool

        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_uint32,
        ]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFBooleanGetValue.argtypes = [ctypes.c_void_p]
        cf.CFBooleanGetValue.restype = ctypes.c_bool
        cf.CFRelease.argtypes = [ctypes.c_void_p]

        _CG, _CF = cg, cf
    except Exception:
        _CG, _CF = None, None
    return _CG, _CF


def is_display_asleep_or_locked() -> bool:
    """Return True when the macOS main display is asleep or the session screen is locked."""
    cg, cf = _load_mac_frameworks()
    if cg is None or cf is None:
        return False
    try:
        display_id = cg.CGMainDisplayID()
        if cg.CGDisplayIsAsleep(display_id):
            return True

        session_dict = cg.CGSessionCopyCurrentDictionary()
        if not session_dict:
            return False
        key = None
        try:
            key = cf.CFStringCreateWithCString(None, b"CGSSessionScreenIsLocked", 0x08000100)
            val = cf.CFDictionaryGetValue(session_dict, key) if key else None
            return bool(cf.CFBooleanGetValue(val)) if val else False
        finally:
            if key:
                cf.CFRelease(key)
            cf.CFRelease(session_dict)
    except Exception:
        return False


def has_screen_capture_permission() -> bool:
    """Check macOS Screen Recording TCC status without triggering a prompt."""
    cg, _cf = _load_mac_frameworks()
    if cg is None:
        return True
    try:
        return bool(cg.CGPreflightScreenCaptureAccess())
    except Exception:
        return True


def request_screen_capture_permission() -> bool:
    """Trigger the macOS Screen Recording permission prompt once."""
    cg, _cf = _load_mac_frameworks()
    if cg is None:
        return True
    try:
        return bool(cg.CGRequestScreenCaptureAccess())
    except Exception:
        return False


def open_screen_recording_settings() -> bool:
    """Open macOS System Settings directly to the Screen Recording privacy pane."""
    if sys.platform != "darwin":
        return False
    try:
        res = subprocess.run(
            [
                "open",
                "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return res.returncode == 0
    except Exception:
        return False


def is_launch_at_login_enabled(plist_path: Path = DEFAULT_PLIST_PATH) -> bool:
    """Check whether the user LaunchAgent plist exists."""
    return plist_path.exists()


def set_launch_at_login(
    enabled: bool,
    plist_path: Path = DEFAULT_PLIST_PATH,
    python_executable: str | None = None,
    apply_launchctl: bool = True,
) -> bool:
    """Create or remove the macOS LaunchAgent plist for auto-start at login."""
    if sys.platform != "darwin" and apply_launchctl:
        return False

    uid = os.getuid() if hasattr(os, "getuid") else 0
    domain_target = f"gui/{uid}/{LAUNCH_AGENT_LABEL}"

    if enabled:
        py_bin = python_executable or sys.executable
        if getattr(sys, "frozen", False) and python_executable is None:
            prog_args = [py_bin, "--background"]
        else:
            prog_args = [py_bin, "-m", "lumaedge.mac_app", "--background"]
        plist_data = {
            "Label": LAUNCH_AGENT_LABEL,
            "ProgramArguments": prog_args,
            "RunAtLoad": True,
            "KeepAlive": False,
            "StandardOutPath": str(LOG_PATH),
            "StandardErrorPath": str(LOG_PATH),
        }
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with plist_path.open("wb") as fp:
            plistlib.dump(plist_data, fp)

        if apply_launchctl and sys.platform == "darwin":
            subprocess.run(
                ["launchctl", "bootout", domain_target],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            subprocess.run(
                ["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        return True

    if apply_launchctl and sys.platform == "darwin" and plist_path.exists():
        subprocess.run(
            ["launchctl", "bootout", domain_target],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    if plist_path.exists():
        plist_path.unlink()
    return False

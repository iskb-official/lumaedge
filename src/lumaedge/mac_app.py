#!/usr/bin/env python3
"""Native macOS desktop app for LumaEdge (Cocoa NSWindow + WKWebView + NSStatusBar)."""

from __future__ import annotations

import argparse
import atexit
import signal
import sys
import threading
import urllib.request
import webbrowser
from http.server import ThreadingHTTPServer
from typing import Any

import AppKit
import Foundation
import objc
import WebKit

from .webapp import ICON_PNG_PATH, LightingController, make_handler


class InProcessMenuBarAdapter:
    """Expose native NSStatusBar state through LightingController's menubar interface."""

    available = True

    def __init__(self) -> None:
        self._on_sync: Any = None

    def bind(self, callback: Any) -> None:
        self._on_sync = callback

    def sync(self, enabled: bool) -> None:
        if self._on_sync is not None:
            self._on_sync(enabled)

    def stop(self) -> None:
        return

    def status(self, enabled: bool) -> dict[str, Any]:
        return {
            "available": True,
            "running": bool(enabled),
            "enabled": bool(enabled),
        }


class _DragRegionsBridge(
    AppKit.NSObject,
    protocols=[objc.protocolNamed("WKScriptMessageHandler")],
):
    """Receives live interactive/drag element rects from WKWebView."""

    target_window: Any = objc.ivar()

    def initWithWindow_(self, window: Any) -> Any:
        self = objc.super(_DragRegionsBridge, self).init()
        if self is None:
            return None
        self.target_window = window
        return self

    def userContentController_didReceiveScriptMessage_(
        self, _controller: Any, message: Any
    ) -> None:
        try:
            win = self.target_window
            if win is not None and message is not None:
                win.updateDragRegions_(message.body())
        except Exception:
            pass


class _LumaEdgeWindow(AppKit.NSWindow):
    """Borderless-titlebar NSWindow supporting native dragging across WKWebView."""

    def initWithContentRect_styleMask_backing_defer_(
        self, rect: Any, style: int, backing: int, defer: bool
    ) -> Any:
        self = objc.super(
            _LumaEdgeWindow, self
        ).initWithContentRect_styleMask_backing_defer_(rect, style, backing, defer)
        if self is None:
            return None
        self._drag_rects: list[tuple[float, float, float, float]] = []
        self._no_drag_rects: list[tuple[float, float, float, float]] = []
        self._modal_open = False
        return self

    def updateDragRegions_(self, body: Any) -> None:
        try:
            drag_list = []
            for r in body.get("drag", []) or []:
                drag_list.append(
                    (float(r[0]), float(r[1]), float(r[2]), float(r[3]))
                )
            no_drag_list = []
            for r in body.get("noDrag", []) or []:
                no_drag_list.append(
                    (float(r[0]), float(r[1]), float(r[2]), float(r[3]))
                )
            self._drag_rects = drag_list
            self._no_drag_rects = no_drag_list
            self._modal_open = bool(body.get("modalOpen", False))
        except Exception:
            pass

    def _should_drag_at(self, vx: float, vy: float, width: float, height: float) -> bool:
        # Leave window border resize zone, traffic lights, and modal overlays to AppKit/WebKit
        if vx < 6.0 or vx > width - 6.0 or vy < 6.0 or vy > height - 6.0:
            return False
        if vx <= 88.0 and vy <= 38.0:
            return False
        if self._modal_open:
            return False
        for x1, y1, x2, y2 in self._no_drag_rects:
            if x1 <= vx <= x2 and y1 <= vy <= y2:
                return False
        if self._drag_rects:
            for x1, y1, x2, y2 in self._drag_rects:
                if x1 <= vx <= x2 and y1 <= vy <= y2:
                    return True
            return False
        return (vy <= 52.0 and vx < width - 330.0) or (vx <= 228.0 and vy <= 105.0)

    def sendEvent_(self, event: Any) -> None:
        try:
            if (
                event is not None
                and event.type() == AppKit.NSEventTypeLeftMouseDown
                and event.clickCount() == 1
            ):
                cv = self.contentView()
                if cv is not None:
                    bounds = cv.bounds()
                    width = float(bounds.size.width)
                    height = float(bounds.size.height)
                    loc = event.locationInWindow()
                    vx = float(loc.x)
                    vy = float(height - loc.y)
                    if self._should_drag_at(vx, vy, width, height):
                        self.performWindowDragWithEvent_(event)
                        return
        except Exception:
            pass
        objc.super(_LumaEdgeWindow, self).sendEvent_(event)


class LumaEdgeAppDelegate(
    AppKit.NSObject,
    protocols=[objc.protocolNamed("WKUIDelegate")],
):
    """Cocoa application delegate managing the native window, WKWebView, and menu bar."""

    controller: LightingController = objc.ivar()
    server: ThreadingHTTPServer = objc.ivar()
    base_url: str = objc.ivar()
    start_hidden: bool = objc.ivar()

    window: AppKit.NSWindow = objc.ivar()
    webview: WebKit.WKWebView = objc.ivar()
    drag_bridge: Any = objc.ivar()
    status_item: Any = objc.ivar()
    status_menu_info: Any = objc.ivar()
    mode_items: dict[str, Any] = objc.ivar()
    timer: Any = objc.ivar()

    def initWithState_server_url_hidden_(
        self,
        controller: LightingController,
        server: ThreadingHTTPServer,
        base_url: str,
        start_hidden: bool,
    ) -> Any:
        self = objc.super(LumaEdgeAppDelegate, self).init()
        if self is None:
            return None
        self.controller = controller
        self.server = server
        self.base_url = base_url
        self.start_hidden = bool(start_hidden)
        self.status_item = None
        self.mode_items = {}
        return self

    def applicationDidFinishLaunching_(self, _notification: Any) -> None:
        self._apply_app_icon()
        self._build_main_menu()
        self._build_window()
        self._sync_menubar(self.controller.get_config().get("menubar_enabled", True))

        self.timer = Foundation.NSTimer.scheduledTimerWithTimeInterval_target_selector_userInfo_repeats_(
            1.0, self, "pollTimer:", None, True
        )

        if self.start_hidden and self.controller.get_config().get("menubar_enabled", True):
            AppKit.NSApp.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
        else:
            self.showWindow_(None)

    def applicationShouldHandleReopen_hasVisibleWindows_(self, _sender: Any, _flag: bool) -> bool:
        self.showWindow_(None)
        return True

    def applicationWillTerminate_(self, _notification: Any) -> None:
        if self.timer is not None:
            self.timer.invalidate()
            self.timer = None
        try:
            if self.webview is not None:
                self.webview.configuration().userContentController().removeScriptMessageHandlerForName_("dragRegions")
            if self.drag_bridge is not None:
                self.drag_bridge.target_window = None
                self.drag_bridge = None
        except Exception:
            pass
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass
        try:
            self.controller.stop(turn_off_strip=True)
        except Exception:
            pass

    def windowShouldClose_(self, _sender: Any) -> bool:
        if self.controller.get_config().get("menubar_enabled", True):
            self.window.orderOut_(None)
            AppKit.NSApp.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
            return False
        self.quitApp_(None)
        return True

    # WKUIDelegate (handles target="_blank" external links safely without ObjC block callbacks)
    def webView_createWebViewWithConfiguration_forNavigationAction_windowFeatures_(
        self, _webview: Any, _config: Any, action: Any, _features: Any
    ) -> Any:
        url = action.request().URL()
        if url is not None:
            AppKit.NSWorkspace.sharedWorkspace().openURL_(url)
        return None

    # Actions
    @objc.IBAction
    def showWindow_(self, _sender: Any) -> None:
        AppKit.NSApp.setActivationPolicy_(AppKit.NSApplicationActivationPolicyRegular)
        self.window.makeKeyAndOrderFront_(None)
        AppKit.NSApp.activateIgnoringOtherApps_(True)

    @objc.IBAction
    def hideWindow_(self, _sender: Any) -> None:
        self.window.performClose_(None)

    @objc.IBAction
    def openInBrowser_(self, _sender: Any) -> None:
        webbrowser.open(self.base_url)

    @objc.IBAction
    def setModeSync_(self, _sender: Any) -> None:
        self.controller.update_config({"mode": "ambilight"})
        self._refresh_menubar()

    @objc.IBAction
    def setModeAudio_(self, _sender: Any) -> None:
        self.controller.update_config({"mode": "audio"})
        self._refresh_menubar()

    @objc.IBAction
    def setModeSolid_(self, _sender: Any) -> None:
        self.controller.update_config({"mode": "solid"})
        self._refresh_menubar()

    @objc.IBAction
    def setModeBreathing_(self, _sender: Any) -> None:
        self.controller.update_config({"mode": "breathing"})
        self._refresh_menubar()

    @objc.IBAction
    def setModeRainbow_(self, _sender: Any) -> None:
        self.controller.update_config({"mode": "rainbow"})
        self._refresh_menubar()

    @objc.IBAction
    def setModeOff_(self, _sender: Any) -> None:
        self.controller.update_config({"mode": "off"})
        self._refresh_menubar()

    @objc.IBAction
    def hideMenuBar_(self, _sender: Any) -> None:
        self.controller.update_config({"menubar_enabled": False})
        self._sync_menubar(False)

    @objc.IBAction
    def quitApp_(self, _sender: Any) -> None:
        AppKit.NSApp.terminate_(None)

    def syncMenuBarFromWorker_(self, enabled: Any) -> None:
        self._sync_menubar(bool(enabled))

    def requestQuitFromWeb_(self, _arg: Any) -> None:
        self.quitApp_(None)

    def pollTimer_(self, _timer: Any) -> None:
        self._refresh_menubar()

    # Setup helpers
    def _apply_app_icon(self) -> None:
        if ICON_PNG_PATH.exists():
            img = AppKit.NSImage.alloc().initWithContentsOfFile_(str(ICON_PNG_PATH))
            if img is not None:
                AppKit.NSApp.setApplicationIconImage_(img)

    def _build_main_menu(self) -> None:
        menubar = AppKit.NSMenu.alloc().init()

        app_menu_item = AppKit.NSMenuItem.alloc().init()
        menubar.addItem_(app_menu_item)
        app_menu = AppKit.NSMenu.alloc().initWithTitle_("LumaEdge")
        app_menu.addItemWithTitle_action_keyEquivalent_("Show LumaEdge Window", "showWindow:", "")
        app_menu.addItemWithTitle_action_keyEquivalent_("Close Window", "hideWindow:", "w")
        app_menu.addItem_(AppKit.NSMenuItem.separatorItem())
        app_menu.addItemWithTitle_action_keyEquivalent_("Quit LumaEdge", "quitApp:", "q")
        app_menu_item.setSubmenu_(app_menu)

        edit_item = AppKit.NSMenuItem.alloc().init()
        menubar.addItem_(edit_item)
        edit_menu = AppKit.NSMenu.alloc().initWithTitle_("Edit")
        edit_menu.addItemWithTitle_action_keyEquivalent_("Cut", "cut:", "x")
        edit_menu.addItemWithTitle_action_keyEquivalent_("Copy", "copy:", "c")
        edit_menu.addItemWithTitle_action_keyEquivalent_("Paste", "paste:", "v")
        edit_menu.addItemWithTitle_action_keyEquivalent_("Select All", "selectAll:", "a")
        edit_item.setSubmenu_(edit_menu)

        win_item = AppKit.NSMenuItem.alloc().init()
        menubar.addItem_(win_item)
        win_menu = AppKit.NSMenu.alloc().initWithTitle_("Window")
        win_menu.addItemWithTitle_action_keyEquivalent_("Minimize", "performMiniaturize:", "m")
        win_menu.addItemWithTitle_action_keyEquivalent_("Zoom", "performZoom:", "")
        win_item.setSubmenu_(win_menu)

        AppKit.NSApp.setMainMenu_(menubar)

    def _build_window(self) -> None:
        style = (
            AppKit.NSWindowStyleMaskTitled
            | AppKit.NSWindowStyleMaskClosable
            | AppKit.NSWindowStyleMaskMiniaturizable
            | AppKit.NSWindowStyleMaskResizable
            | AppKit.NSWindowStyleMaskFullSizeContentView
        )
        rect = Foundation.NSMakeRect(0, 0, 1140, 748)
        self.window = _LumaEdgeWindow.alloc().initWithContentRect_styleMask_backing_defer_(
            rect, style, AppKit.NSBackingStoreBuffered, False
        )
        self.window.setTitle_("LumaEdge")
        self.window.setTitleVisibility_(AppKit.NSWindowTitleHidden)
        self.window.setMinSize_(Foundation.NSMakeSize(880, 600))
        self.window.setAppearance_(
            AppKit.NSAppearance.appearanceNamed_(AppKit.NSAppearanceNameDarkAqua)
        )
        self.window.setOpaque_(False)
        self.window.setBackgroundColor_(AppKit.NSColor.clearColor())
        self.window.setTitlebarAppearsTransparent_(True)
        self.window.setMovableByWindowBackground_(True)
        self.window.center()
        self.window.setFrameAutosaveName_("LumaEdgeMainWindow")
        self.window.setDelegate_(self)

        bounds = self.window.contentView().bounds()
        fx_view = AppKit.NSVisualEffectView.alloc().initWithFrame_(bounds)
        fx_view.setAutoresizingMask_(
            AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable
        )
        fx_view.setMaterial_(AppKit.NSVisualEffectMaterialUnderWindowBackground)
        fx_view.setBlendingMode_(AppKit.NSVisualEffectBlendingModeBehindWindow)
        fx_view.setState_(AppKit.NSVisualEffectStateActive)

        cfg = WebKit.WKWebViewConfiguration.alloc().init()
        self.drag_bridge = _DragRegionsBridge.alloc().initWithWindow_(self.window)
        cfg.userContentController().addScriptMessageHandler_name_(
            self.drag_bridge, "dragRegions"
        )
        self.webview = WebKit.WKWebView.alloc().initWithFrame_configuration_(bounds, cfg)
        self.webview.setAutoresizingMask_(
            AppKit.NSViewWidthSizable | AppKit.NSViewHeightSizable
        )
        self.webview.setUIDelegate_(self)
        self.webview.setValue_forKey_(False, "drawsBackground")

        fx_view.addSubview_(self.webview)
        self.window.setContentView_(fx_view)

        ns_url = Foundation.NSURL.URLWithString_(f"{self.base_url}?native=1")
        req = Foundation.NSURLRequest.requestWithURL_(ns_url)
        self.webview.loadRequest_(req)

    def _sync_menubar(self, enabled: bool) -> None:
        if enabled and self.status_item is None:
            bar = AppKit.NSStatusBar.systemStatusBar()
            item = bar.statusItemWithLength_(AppKit.NSVariableStatusItemLength)
            btn = item.button()
            if ICON_PNG_PATH.exists():
                img = AppKit.NSImage.alloc().initWithContentsOfFile_(str(ICON_PNG_PATH))
                if img is not None:
                    img.setSize_(Foundation.NSMakeSize(18, 18))
                    btn.setImage_(img)
                else:
                    btn.setTitle_("◈")
            else:
                btn.setTitle_("◈")
            btn.setToolTip_("LumaEdge")

            menu = AppKit.NSMenu.alloc().init()
            self.status_menu_info = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Connecting…", None, ""
            )
            self.status_menu_info.setEnabled_(False)
            menu.addItem_(self.status_menu_info)
            menu.addItem_(AppKit.NSMenuItem.separatorItem())

            open_win = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Open LumaEdge Window", "showWindow:", ""
            )
            open_win.setTarget_(self)
            menu.addItem_(open_win)

            open_web = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Open in Browser…", "openInBrowser:", ""
            )
            open_web.setTarget_(self)
            menu.addItem_(open_web)
            menu.addItem_(AppKit.NSMenuItem.separatorItem())

            self.mode_items = {}
            for key, title, sel in (
                ("ambilight", "Screen Sync", "setModeSync:"),
                ("audio", "Sound Sync", "setModeAudio:"),
                ("solid", "Solid Color", "setModeSolid:"),
                ("breathing", "Breathing", "setModeBreathing:"),
                ("rainbow", "Rainbow Flow", "setModeRainbow:"),
                ("off", "Turn Off LEDs", "setModeOff:"),
            ):
                mi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, sel, "")
                mi.setTarget_(self)
                menu.addItem_(mi)
                self.mode_items[key] = mi

            menu.addItem_(AppKit.NSMenuItem.separatorItem())
            hide_mb = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Hide Menu Bar Icon", "hideMenuBar:", ""
            )
            hide_mb.setTarget_(self)
            menu.addItem_(hide_mb)

            quit_mi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Quit LumaEdge", "quitApp:", "q"
            )
            quit_mi.setTarget_(self)
            menu.addItem_(quit_mi)

            item.setMenu_(menu)
            self.status_item = item
            self._refresh_menubar()
        elif not enabled and self.status_item is not None:
            AppKit.NSStatusBar.systemStatusBar().removeStatusItem_(self.status_item)
            self.status_item = None
            self.mode_items = {}
            # Ensure user still has the window visible if menu bar is turned off
            if not self.window.isVisible():
                self.showWindow_(None)

    def _refresh_menubar(self) -> None:
        if self.status_item is None:
            return
        status = self.controller.get_status()
        cfg = status.get("config", {})
        mode = cfg.get("mode", "off")
        fps = status.get("fps", 0)
        err = status.get("error")
        if status.get("paused_sleep"):
            self.status_menu_info.setTitle_("Paused (Display Sleep / Locked)")
        elif err:
            self.status_menu_info.setTitle_("Attention needed (open window)")
        elif mode == "off":
            self.status_menu_info.setTitle_("Status: LEDs Off")
        elif fps:
            self.status_menu_info.setTitle_(f"Mode: {mode} · {fps} FPS")
        else:
            self.status_menu_info.setTitle_(f"Mode: {mode}")

        for key, mi in self.mode_items.items():
            mi.setState_(AppKit.NSControlStateValueOn if mode == key else AppKit.NSControlStateValueOff)


def _ping_and_show_existing(url: str) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/api/status", timeout=0.5) as resp:
            if resp.status != 200:
                return False
        req = urllib.request.Request(
            f"{url}/api/show-window",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(req, timeout=0.8).read()
        return True
    except Exception:
        return False


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="LumaEdge Native macOS Desktop App")
    parser.add_argument("--host", default="127.0.0.1", help="Local backend host (default 127.0.0.1)")
    parser.add_argument("--http-port", type=int, default=8765, help="Local backend port (default 8765)")
    parser.add_argument("--background", "--no-browser", dest="background", action="store_true", help="Start hidden in macOS menu bar")
    parser.add_argument("--web", action="store_true", help="Run browser-only web mode instead of native macOS window")
    parser.add_argument("--no-menubar", action="store_true", help="Disable menu bar helper (browser mode)")
    parser.add_argument("--menubar-worker", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    if args.menubar_worker:
        from .menubar import LumaEdgeMenuBar

        LumaEdgeMenuBar(f"http://{args.host}:{args.http_port}").run()
        return

    if args.web:
        from .webapp import run_web_server

        run_web_server(
            host=args.host,
            http_port=args.http_port,
            no_browser=args.background,
            no_menubar=args.no_menubar,
        )
        return

    url = f"http://{args.host}:{args.http_port}"
    if _ping_and_show_existing(url):
        return

    menubar_adapter = InProcessMenuBarAdapter()
    controller = LightingController(menubar=menubar_adapter)
    delegate_ref: list[LumaEdgeAppDelegate] = []

    def on_quit() -> None:
        if delegate_ref:
            delegate_ref[0].performSelectorOnMainThread_withObject_waitUntilDone_(
                "requestQuitFromWeb:", None, False
            )

    def on_show_window() -> None:
        if delegate_ref:
            delegate_ref[0].performSelectorOnMainThread_withObject_waitUntilDone_(
                "showWindow:", None, False
            )

    handler = make_handler(controller, on_quit=on_quit, on_show_window=on_show_window)
    try:
        server = ThreadingHTTPServer((args.host, args.http_port), handler)
    except OSError as exc:
        if _ping_and_show_existing(url):
            return
        sys.exit(f"Failed to bind http://{args.host}:{args.http_port}: {exc}")

    actual_port = server.server_address[1]
    actual_url = f"http://{args.host}:{actual_port}"

    server_thread = threading.Thread(target=server.serve_forever, name="lumaedge-http", daemon=True)
    server_thread.start()

    app = AppKit.NSApplication.sharedApplication()
    delegate = LumaEdgeAppDelegate.alloc().initWithState_server_url_hidden_(
        controller, server, actual_url, args.background
    )
    delegate_ref.append(delegate)

    def _on_menubar_toggle(enabled: bool) -> None:
        delegate.performSelectorOnMainThread_withObject_waitUntilDone_(
            "syncMenuBarFromWorker:", enabled, False
        )

    menubar_adapter.bind(_on_menubar_toggle)
    atexit.register(lambda: controller.stop(turn_off_strip=True))
    signal.signal(signal.SIGINT, lambda _s, _f: on_quit())
    signal.signal(signal.SIGTERM, lambda _s, _f: on_quit())

    controller.start()
    app.setDelegate_(delegate)
    app.run()


if __name__ == "__main__":
    main()

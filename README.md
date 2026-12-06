# LumaEdge

**Precision Screen-Sync & Ambient ARGB Control for macOS**

Developed by **Md Shakib Hasan** (`shakib@mails.ccnu.edu.cn` · [www.aiedtech.org](https://www.aiedtech.org))

LumaEdge is a lightweight, native macOS desktop app (`NSWindow` + `WKWebView` + Menu Bar) and ARGB controller for USB CDC LED strips (`AT32 Virtual Com Port`, `0x2E3C:0x5740`). No strip cutting, soldering, or Windows VM required — works on both Apple Silicon and Intel Macs.

---

## Features

- **Screen Sync & Color Engine:** Real-time edge sampling (5–60 FPS) powered by native macOS **ScreenCaptureKit** (with `mss` fallback), configurable **Gamma**, **Saturation Boost**, **Black-Crush Cutoff**, exponential smoothing, and **Auto Letterbox Crop** for 21:9 widescreen movies.
- **System Sound Sync:** Native macOS system-audio reactive lighting via **ScreenCaptureKit** (no virtual audio driver required) with FFT Bass/Mid/Treble meters and **Spectrum Perimeter**, **Beat Pulse**, and **Energy Wave** styles.
- **Flexible Strip Geometry:** Auto aspect-ratio split or **Custom Per-Edge Counts** (including 3-sided monitor setups with `Bottom = 0`), configurable start corner (`bottom-left`, `bottom-right`, `top-left`, `top-right`), `CW`/`CCW` direction, corner offset, L/R mirror, and a 1-click **`Test LED #0`** calibration flash.
- **macOS Power & Integration:**
  - **Auto-Off on Display Sleep / Screen Lock** with automatic resume on wake.
  - **Launch at Login** toggle (`LaunchAgent` plist).
  - **macOS Menu Bar Icon** toggle (`LumaEdge` status item).
  - Direct shortcut to **System Settings → Screen Recording**.
- **Live Telemetry & SSE Streaming:** Real-time Server-Sent Events UI stream with live Apple Silicon / Intel GPU utilization, Unified/Physical System RAM, and LumaEdge process RSS/CPU footprint.
- **Standalone Effects & Presets:** Solid Color, Breathing, Rainbow Flow, and 1-click presets (*Cinema 24Hz*, *Gaming 60Hz*, *Warm Desk Glow*).

## Quick Install (macOS)

### Option 1: Direct Drag-and-Drop DMG (Apple Silicon M1/M2/M3/M4 — Recommended)
1. Open **`LumaEdge-1.0.0-arm64.dmg`**.
2. Drag **`LumaEdge.app`** into the **`Applications`** folder (no Python installation required).
3. Launch **LumaEdge** from `/Applications` or **Spotlight** (`Cmd + Space`). *(If macOS says the app is from an unidentified developer, **Right-click → Open** once, or run `xattr -dr com.apple.quarantine "/Applications/LumaEdge.app"`.)*
4. On first use of **Screen Sync**, click **Open Screen Recording Settings** in the UI (or go to **System Settings → Privacy & Security → Screen Recording**), enable **LumaEdge**, then click **Quit App** and reopen **LumaEdge**.

### Option 2: Source Installer (Apple Silicon & Intel Macs)
1. Unzip `LumaEdge-macOS.zip`.
2. Double-click **`macos/Install.command`** *(if macOS Gatekeeper blocks it, **Right-click → Open**, or run `xattr -dr com.apple.quarantine .` in Terminal first)*.
3. Launch **LumaEdge** from `/Applications/LumaEdge.app` or **Spotlight** (`Cmd + Space`).

To uninstall later, drag `LumaEdge.app` to Trash (or run **`macos/Uninstall.command`**).

### Option 3: Install via `pipx` / `pip`
Requires Python 3.10+:

```zsh
pipx install ".[menubar]"
lumaedge
```

Or without the menu bar helper:

```zsh
pip install .
lumaedge --no-menubar
```

## Supported Hardware

- USB CDC ARGB controllers using Artery **AT32 Virtual Com Port** (`VID: 0x2E3C`, `PID: 0x5740`, macOS `/dev/cu.usbmodem*`), commonly sold with Ansnake / 幻蛇 screen-sync 5V 3-pin LED strips.

## Known macOS Limitation

macOS blocks software screen capture of DRM/HDCP-protected video (such as Netflix or Apple TV+ in Safari/apps), which appears dark during software Screen Sync.

## Developer & Credits

- **Developer:** **Md Shakib Hasan** — M.S. Candidate in Computer Technology, Faculty of Artificial Intelligence in Education, Central China Normal University (CCNU), Wuhan, China; Lead Researcher at the **AIEDTech Research Forum** ([www.aiedtech.org](https://www.aiedtech.org)).
- **Email:** [shakib@mails.ccnu.edu.cn](mailto:shakib@mails.ccnu.edu.cn)
- **License:** [MIT](LICENSE)
- **Protocol Credit:** USB serial protocol (`Add` / `Adl` / `Ada`, `0x2E3C:0x5740`) based on the reverse-engineering documented in [`zanescope/ansnake`](https://github.com/zanescope/ansnake).

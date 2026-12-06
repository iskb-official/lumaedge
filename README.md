# LumaEdge

**Precision Screen-Sync & Ambient ARGB Control for macOS**

Developed by **Md Shakib Hasan** (`shakib@mails.ccnu.edu.cn` · [www.aiedtech.org](https://www.aiedtech.org))

LumaEdge is a lightweight, native macOS screen-sync (Ambilight) studio and controller for USB CDC ARGB LED strips (`AT32 Virtual Com Port`, `0x2E3C:0x5740`). No strip cutting, soldering, or Windows VM required — works on both Apple Silicon and Intel Macs.

---

## Features

- **Screen Sync (Ambilight):** Real-time edge sampling (5–60 FPS) with exponential smoothing, adjustable edge depth, and multi-monitor selection.
- **Custom Strip Geometry:** Configure LED count (`4–60`), start corner (`bottom-left`, `bottom-right`, `top-left`, `top-right`), direction (`CW` / `CCW`), corner offset, and L/R mirror.
- **Live Telemetry:** Real-time macOS GPU utilization (Device / Renderer / Tiler / VRAM), Unified/Physical System RAM, and LumaEdge process RSS & CPU footprint.
- **macOS Menu Bar Toggle:** Built-in menu bar companion (`LumaEdge` status item) that can be toggled ON/OFF live from the web UI.
- **Standalone Effects & Presets:** Solid Color, Breathing, Rainbow Flow, and 1-click presets (*Cinema 24Hz*, *Gaming 60Hz*, *Warm Desk Glow*).
- **Auto-Reconnect:** Automatically recovers after macOS sleep/wake or USB cable replug.

## Quick Install (macOS)

### Option 1: One-Click Installer (Recommended)
1. Unzip `LumaEdge-macOS.zip`.
2. Double-click **`macos/Install.command`** *(if macOS Gatekeeper blocks it, **Right-click → Open**, or run `xattr -dr com.apple.quarantine .` in Terminal first)*.
3. Open **LumaEdge** from `/Applications/LumaEdge.app` or **Spotlight** (`Cmd + Space`).
4. On first use of **Screen Sync**, allow **Screen Recording** in **System Settings → Privacy & Security → Screen Recording**, then click **Quit App** in the web UI and reopen **LumaEdge**.

To uninstall later, run **`macos/Uninstall.command`**.

### Option 2: Install via `pipx` / `pip`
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

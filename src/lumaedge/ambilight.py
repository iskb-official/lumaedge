"""Screen-edge sampling, letterbox detection, color grading, and layout math."""

from __future__ import annotations

import colorsys
import math
from typing import Mapping, Sequence

import mss
import numpy as np

from .protocol import MAX_ACTIVE_LEDS

Rect = tuple[int, int, int, int]


def open_screen_capture() -> mss.base.MSSBase:
    """Create an mss screen-capture session."""
    factory = getattr(mss, "MSS", None)
    return factory() if factory is not None else mss.mss()


def list_monitors_info() -> list[dict[str, object]]:
    """Enumerate displays visible to mss."""
    try:
        with open_screen_capture() as sct:
            return [
                {
                    "index": idx,
                    "label": "All Displays Combined" if idx == 0 else f"Display {idx}",
                    "width": int(mon["width"]),
                    "height": int(mon["height"]),
                    "left": int(mon["left"]),
                    "top": int(mon["top"]),
                }
                for idx, mon in enumerate(sct.monitors)
            ]
    except Exception:
        return []


def allocate_edge_leds(total_leds: int, width: int, height: int) -> dict[str, int]:
    """Distribute LEDs across all four monitor edges proportional to aspect ratio."""
    if width <= 0 or height <= 0:
        raise ValueError("Monitor dimensions must be positive")
    if total_leds < 4:
        raise ValueError("total_leds must be at least 4")

    perimeter = 2 * width + 2 * height
    horizontal = int(round(total_leds * width / perimeter))
    horizontal = max(1, min(horizontal, (total_leds - 2) // 2))
    vertical = max(1, (total_leds - 2 * horizontal) // 2)

    right = vertical
    top = horizontal
    left = vertical
    bottom = total_leds - right - top - left
    if bottom <= 0:
        raise ValueError("Failed to allocate LEDs across monitor edges")

    return {"right": right, "top": top, "left": left, "bottom": bottom}


def normalize_custom_edges(
    custom_edges: Mapping[str, object] | None, fallback_total: int = 50
) -> dict[str, int]:
    """Validate per-edge LED counts (allows 0 on any edge, total 4..MAX_ACTIVE_LEDS)."""
    if not isinstance(custom_edges, Mapping):
        return allocate_edge_leds(fallback_total, 1920, 1080)

    counts: dict[str, int] = {}
    for side in ("right", "top", "left", "bottom"):
        try:
            val = int(custom_edges.get(side, 0))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            val = 0
        counts[side] = max(0, min(MAX_ACTIVE_LEDS, val))

    total = sum(counts.values())
    if total < 4 or total > MAX_ACTIVE_LEDS:
        return allocate_edge_leds(fallback_total, 1920, 1080)
    return counts


def _segment_bounds(length: int, count: int, index: int, offset: int = 0) -> tuple[int, int]:
    start = offset + max(0, min(int(round(index * length / count)), length - 1))
    end = offset + max(
        (start - offset) + 1, min(int(round((index + 1) * length / count)), length)
    )
    return start, end


def _mirror_rect(rect: Rect, width: int) -> Rect:
    x0, y0, x1, y1 = rect
    return width - x1, y0, width - x0, y1


def build_sampling_rects(
    width: int,
    height: int,
    edge_thickness: float,
    mirror: bool,
    leds: int = MAX_ACTIVE_LEDS,
    start: str = "bottom-right",
    direction: str = "ccw",
    custom_edges: Mapping[str, int] | None = None,
    top_inset: int = 0,
    bottom_inset: int = 0,
) -> tuple[list[Rect], dict[str, int]]:
    """Generate screen-edge sampling rectangles for automatic or custom edge LED counts."""
    counts = (
        normalize_custom_edges(custom_edges, leds)
        if custom_edges is not None
        else allocate_edge_leds(leds, width, height)
    )
    thickness = min(max(1, int(round(min(width, height) * edge_thickness))), width, height)

    top_inset = max(0, min(top_inset, height // 3))
    bottom_inset = max(0, min(bottom_inset, height // 3))
    active_h = max(thickness * 2, height - top_inset - bottom_inset)
    top_y0 = top_inset
    top_y1 = min(height, top_y0 + thickness)
    bot_y1 = height - bottom_inset
    bot_y0 = max(0, bot_y1 - thickness)

    rects: list[Rect] = []

    for i in range(counts["right"]):
        y0, y1 = _segment_bounds(active_h, counts["right"], i, offset=top_inset)
        rects.append((width - thickness, top_inset + (bot_y1 - y1), width, top_inset + (bot_y1 - y0)))

    for i in range(counts["top"]):
        x0, x1 = _segment_bounds(width, counts["top"], i)
        rects.append((width - x1, top_y0, width - x0, top_y1))

    for i in range(counts["left"]):
        y0, y1 = _segment_bounds(active_h, counts["left"], i, offset=top_inset)
        rects.append((0, y0, thickness, y1))

    for i in range(counts["bottom"]):
        x0, x1 = _segment_bounds(width, counts["bottom"], i)
        rects.append((x0, bot_y0, x1, bot_y1))

    if mirror:
        rects = [_mirror_rect(rect, width) for rect in rects]

    start_offsets = {
        "bottom-right": 0,
        "top-right": counts["right"],
        "top-left": counts["right"] + counts["top"],
        "bottom-left": counts["right"] + counts["top"] + counts["left"],
    }
    if start not in start_offsets:
        raise ValueError(f"Unsupported start corner: {start}")
    if direction not in ("ccw", "cw"):
        raise ValueError(f"Unsupported direction: {direction}")

    offset = start_offsets[start]
    rects = rects[offset:] + rects[:offset]
    if direction == "cw":
        rects = rects[::-1]

    return rects, counts


def detect_black_capture(image_bgra: np.ndarray) -> bool:
    """Return True if captured screen buffer appears completely black (TCC blocked)."""
    if image_bgra.ndim != 3 or image_bgra.shape[2] < 3:
        return True
    return bool(image_bgra[:, :, :3].max() < 5)


def detect_letterbox_insets(
    image_bgra: np.ndarray,
    max_crop_ratio: float = 0.22,
    luma_threshold: int = 16,
) -> tuple[int, int]:
    """Detect widescreen letterbox black bars at top and bottom of the frame."""
    if image_bgra.ndim != 3 or image_bgra.shape[0] < 40 or image_bgra.shape[1] < 40:
        return 0, 0

    h, w = image_bgra.shape[:2]
    band = image_bgra[::4, w // 4 : (3 * w) // 4 : 8, :3]
    # Center brightness check so completely dark frames don't falsely report letterbox bars
    mid_start = band.shape[0] // 3
    mid_end = (2 * band.shape[0]) // 3
    if band[mid_start:mid_end].max() <= luma_threshold:
        return 0, 0

    row_peaks = band.max(axis=(1, 2))
    max_rows = int(band.shape[0] * max_crop_ratio)
    min_rows = max(2, int(band.shape[0] * 0.02))

    top_rows = 0
    while top_rows < max_rows and row_peaks[top_rows] <= luma_threshold:
        top_rows += 1

    bot_rows = 0
    while bot_rows < max_rows and row_peaks[-(bot_rows + 1)] <= luma_threshold:
        bot_rows += 1

    top_inset = top_rows * 4 if top_rows >= min_rows else 0
    bottom_inset = bot_rows * 4 if bot_rows >= min_rows else 0
    return top_inset, bottom_inset


def sample_edge_colors(image_bgra: np.ndarray, rects: Sequence[Rect]) -> np.ndarray:
    """Average BGRA pixel regions into an (N, 3) float32 RGB array."""
    colors = np.zeros((len(rects), 3), dtype=np.float32)
    for idx, (x0, y0, x1, y1) in enumerate(rects):
        region = image_bgra[y0:y1, x0:x1, :3]
        if region.size == 0:
            continue
        bgr = region.mean(axis=(0, 1))
        colors[idx] = (bgr[2], bgr[1], bgr[0])
    return colors


def smooth_colors(
    current: np.ndarray, previous: np.ndarray | None, smooth: float
) -> np.ndarray:
    """Exponential moving average across frames."""
    if previous is None or previous.shape != current.shape:
        return current.astype(np.float32, copy=True)
    return smooth * current + (1.0 - smooth) * previous


def apply_color_tuning(
    colors: np.ndarray,
    gamma: float = 2.2,
    saturation: float = 1.25,
    black_threshold: int = 8,
) -> np.ndarray:
    """Apply black-crush threshold, saturation boost, and gamma curve to RGB floats."""
    if colors.size == 0:
        return colors

    out = np.clip(colors, 0.0, 255.0).astype(np.float32)
    if black_threshold > 0:
        dark_mask = out.max(axis=1) < float(black_threshold)
        out[dark_mask] = 0.0

    norm = out / 255.0
    if abs(saturation - 1.0) > 1e-3:
        luma = (
            0.2126 * norm[:, 0:1] + 0.7152 * norm[:, 1:2] + 0.0722 * norm[:, 2:3]
        )
        norm = np.clip(luma + saturation * (norm - luma), 0.0, 1.0)

    if abs(gamma - 1.0) > 1e-3:
        norm = np.power(norm, gamma)

    return norm * 255.0


def colors_to_tuples(colors: np.ndarray, brightness: float) -> list[tuple[int, int, int]]:
    """Apply brightness scaling and convert RGB float array to 0-255 tuples."""
    scaled = np.clip(colors * brightness, 0, 255).astype(np.uint8)
    return [(int(r), int(g), int(b)) for r, g, b in scaled]


def rotate_colors(colors: list[tuple[int, int, int]], offset: int) -> list[tuple[int, int, int]]:
    """Circularly shift LED colors by offset positions."""
    if not colors:
        return colors
    shift = offset % len(colors)
    return colors if shift == 0 else colors[-shift:] + colors[:-shift]


def breathing_brightness(
    elapsed: float, period: float, min_level: float, max_level: float
) -> float:
    """Cosine breathing brightness curve."""
    phase = 2.0 * math.pi * elapsed / period
    return min_level + (max_level - min_level) * 0.5 * (1.0 - math.cos(phase))


def scale_rgb(rgb: tuple[int, int, int], brightness: float) -> tuple[int, int, int]:
    """Scale an RGB triple by a 0.0-1.0 brightness factor."""
    return (
        max(0, min(255, int(rgb[0] * brightness))),
        max(0, min(255, int(rgb[1] * brightness))),
        max(0, min(255, int(rgb[2] * brightness))),
    )


def compute_rainbow_colors(leds: int, phase: float, brightness: float) -> list[tuple[int, int, int]]:
    """Generate a smooth rainbow gradient across all active LEDs."""
    out: list[tuple[int, int, int]] = []
    for idx in range(leds):
        hue = (phase + idx / leds) % 1.0
        r_f, g_f, b_f = colorsys.hsv_to_rgb(hue, 1.0, brightness)
        out.append((int(r_f * 255), int(g_f * 255), int(b_f * 255)))
    return out


def build_calibration_colors(leds: int) -> list[tuple[int, int, int]]:
    """Generate LED #0 + direction marker pattern (white #0, cyan #1..4, dim indigo rest)."""
    colors: list[tuple[int, int, int]] = []
    for idx in range(leds):
        if idx == 0:
            colors.append((255, 255, 255))
        elif 1 <= idx <= 4:
            colors.append((0, 220, 255))
        else:
            colors.append((18, 22, 55))
    return colors

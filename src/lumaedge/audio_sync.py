"""System audio DSP (FFT frequency bands + AGC) and LED visualizer modes."""

from __future__ import annotations

import colorsys
from dataclasses import dataclass

import numpy as np


@dataclass
class AudioMetrics:
    bass: float
    mid: float
    treble: float
    level: float


class AudioReactiveEngine:
    """Convert mono PCM samples into smooth LED RGB frames for audio-reactive modes."""

    def __init__(self, sample_rate: int = 48000, window_size: int = 2048) -> None:
        self._sample_rate = sample_rate
        self._window_size = window_size
        self._hann = np.hanning(window_size).astype(np.float32)
        freqs = np.fft.rfftfreq(window_size, d=1.0 / sample_rate)
        self._bass_mask = (freqs >= 24.0) & (freqs < 180.0)
        self._mid_mask = (freqs >= 180.0) & (freqs < 2000.0)
        self._treble_mask = (freqs >= 2000.0) & (freqs <= 10000.0)

        self._peak_env = 0.08
        self._smooth_bass = 0.0
        self._smooth_mid = 0.0
        self._smooth_treble = 0.0

    def analyze(self, samples: np.ndarray, sensitivity: float = 1.2) -> AudioMetrics:
        """Compute normalized Bass / Mid / Treble levels with adaptive gain control."""
        if samples.size != self._window_size:
            padded = np.zeros(self._window_size, dtype=np.float32)
            copy_n = min(samples.size, self._window_size)
            if copy_n > 0:
                padded[-copy_n:] = samples[-copy_n:]
            samples = padded
        else:
            samples = samples.astype(np.float32, copy=False)

        rms = float(np.sqrt(np.mean(samples * samples)))
        if rms < 1e-4:
            self._smooth_bass *= 0.82
            self._smooth_mid *= 0.82
            self._smooth_treble *= 0.82
            self._peak_env = max(0.05, self._peak_env * 0.992)
            return AudioMetrics(
                bass=self._smooth_bass,
                mid=self._smooth_mid,
                treble=self._smooth_treble,
                level=0.0,
            )

        spec = np.abs(np.fft.rfft(samples * self._hann))
        raw_bass = float(np.mean(spec[self._bass_mask])) if np.any(self._bass_mask) else 0.0
        raw_mid = float(np.mean(spec[self._mid_mask])) if np.any(self._mid_mask) else 0.0
        raw_treble = float(np.mean(spec[self._treble_mask])) if np.any(self._treble_mask) else 0.0

        # Scale treble slightly since natural music spectrum rolls off at high frequencies
        raw_treble *= 1.8
        raw_mid *= 1.2

        instant_peak = max(raw_bass, raw_mid, raw_treble, 1e-4)
        if instant_peak > self._peak_env:
            self._peak_env = 0.35 * instant_peak + 0.65 * self._peak_env
        else:
            self._peak_env = max(0.05, 0.992 * self._peak_env)

        gain = sensitivity / max(0.05, self._peak_env)
        b_norm = min(1.0, (raw_bass * gain) ** 0.85)
        m_norm = min(1.0, (raw_mid * gain) ** 0.85)
        t_norm = min(1.0, (raw_treble * gain) ** 0.85)

        self._smooth_bass = 0.55 * b_norm + 0.45 * self._smooth_bass
        self._smooth_mid = 0.50 * m_norm + 0.50 * self._smooth_mid
        self._smooth_treble = 0.50 * t_norm + 0.50 * self._smooth_treble
        overall = min(1.0, 0.55 * self._smooth_bass + 0.30 * self._smooth_mid + 0.15 * self._smooth_treble)

        return AudioMetrics(
            bass=self._smooth_bass,
            mid=self._smooth_mid,
            treble=self._smooth_treble,
            level=overall,
        )

    def render_leds(
        self,
        metrics: AudioMetrics,
        leds: int,
        style: str = "spectrum",
        brightness: float = 1.0,
        phase: float = 0.0,
    ) -> list[tuple[int, int, int]]:
        """Render LED RGB tuples for 'spectrum', 'pulse', or 'wave' audio styles."""
        if leds <= 0:
            return []

        if style == "pulse":
            r = int(255 * min(1.0, 0.95 * metrics.bass + 0.25 * metrics.mid) * brightness)
            g = int(255 * min(1.0, 0.85 * metrics.mid + 0.20 * metrics.treble) * brightness)
            b = int(255 * min(1.0, 0.95 * metrics.treble + 0.35 * metrics.bass) * brightness)
            return [(max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b)))] * leds

        if style == "wave":
            out: list[tuple[int, int, int]] = []
            half = max(1.0, leds / 2.0)
            for idx in range(leds):
                dist = abs(idx - half) / half
                hue = (phase + dist * 0.45 + 0.12 * metrics.treble) % 1.0
                energy = max(0.04, metrics.level * (1.0 - 0.55 * dist) + 0.25 * metrics.bass)
                val = min(1.0, energy) * brightness
                rf, gf, bf = colorsys.hsv_to_rgb(hue, 0.95, val)
                out.append((int(rf * 255), int(gf * 255), int(bf * 255)))
            return out

        # Default: 'spectrum' — mirrored Bass -> Mid -> Treble meter around perimeter
        out = []
        half = max(1, leds // 2)
        for idx in range(leds):
            pos = idx if idx < half else (leds - 1 - idx)
            frac = pos / max(1, half - 1)
            if frac < 0.35:
                band_val = metrics.bass
                hue = 0.97 - frac * 0.25  # warm crimson -> orange
            elif frac < 0.72:
                band_val = metrics.mid
                hue = 0.42 + (frac - 0.35) * 0.22  # emerald -> cyan
            else:
                band_val = metrics.treble
                hue = 0.62 + (frac - 0.72) * 0.45  # electric blue -> violet

            lit = max(0.03, band_val) * brightness if (frac <= band_val * 1.15 or band_val > 0.08) else 0.0
            rf, gf, bf = colorsys.hsv_to_rgb(hue % 1.0, 0.96, min(1.0, lit))
            out.append((int(rf * 255), int(gf * 255), int(bf * 255)))
        return out

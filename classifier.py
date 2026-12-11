"""Speech-vs-noise classifier: decides whether a short audio frame is speech.

Why not just "loud = talking"?
------------------------------
Keyboard clicks are loud, but they are not speech. A plain volume gate
keeps the mic open while you type -- exactly what we do not want.

Speech (voiced parts: vowels, etc.) has three properties keyboard
clicks do not:

1. Periodicity -- voiced speech repeats at the pitch rate (about
   60-400 Hz). Measured with Pearson autocorrelation between the
   frame and a pitch-shifted copy of itself.
2. Little very-high-frequency energy -- clicks are broadband with
   lots of energy above 5 kHz. Measured as HF energy ratio.
(Spectral flatness is computed for diagnostics/logs, but the
confirming evidence above is what gates a frame: on synthetic
signals it separates speech from clicks by a wide margin, while
flatness alone is mushy once room noise fills the spectrum.)

One frame is not enough: a single misjudged click must not count as
"someone spoke". So frames are confirmed in a sliding window --
speech only counts when sustained (several voiced frames in a row).

This module is pure DSP on numpy arrays. It knows nothing about
microphones, Windows, or clocks; callers pass timestamps in. That
makes it unit-testable with synthetic sounds, and the same logic is
ported to Rust in the Silence fork (see voice_activity.rs there).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

SAMPLE_RATE = 16000
FRAME_MS = 25
FRAME_SAMPLES = SAMPLE_RATE * FRAME_MS // 1000  # 400

# Pitch (fundamental frequency) range for voiced speech, in Hz.
PITCH_MIN_HZ = 60.0
PITCH_MAX_HZ = 400.0

# Decision thresholds, tuned on synthetic speech/keyboard signals
# (see tests/). They mirror the Rust port exactly -- keep in sync.
AUTOCORR_MIN = 0.50        # periodicity of voiced speech (keys/noise: <0.3)
HF_RATIO_MAX = 0.40        # energy above 5 kHz / total (clean speech: <0.1)
ABS_MIN_DB = -45.0         # ignore anything quieter than this
ABOVE_FLOOR_DB = 12.0      # ... and quieter than this above the room floor

# Confirmation window: sustained speech, not one lucky frame.
WINDOW_FRAMES = 8          # 8 x 25 ms = 200 ms
CONFIRM_FRAMES = 5         # >= 5 voiced frames inside the window


@dataclass(frozen=True)
class FrameVerdict:
    voiced: bool
    rms_db: float
    autocorr: float
    flatness: float
    hf_ratio: float


def frame_features(samples: np.ndarray) -> tuple[float, float, float, float]:
    """Return (rms_db, autocorr_peak, flatness, hf_ratio) for one frame."""
    x = np.asarray(samples, dtype=np.float64).ravel()
    if x.size != FRAME_SAMPLES:
        # Pad/truncate defensively; callers normally feed exact frames.
        if x.size < FRAME_SAMPLES:
            x = np.pad(x, (0, FRAME_SAMPLES - x.size))
        else:
            x = x[:FRAME_SAMPLES]

    rms = float(np.sqrt(np.mean(x * x)))
    rms_db = 20.0 * np.log10(rms + 1e-12)

    x = x - x.mean()
    windowed = x * np.hanning(FRAME_SAMPLES)

    # --- periodicity: Pearson correlation with a pitch-shifted copy.
    # Vectorised over all lags using cumulative sums (per-lag segment
    # means/variances), so silence/edges cannot inflate the score the
    # way a plain biased autocorrelation does at large lags.
    lag_min = int(SAMPLE_RATE / PITCH_MAX_HZ)   # 40 samples  (400 Hz)
    lag_max = int(SAMPLE_RATE / PITCH_MIN_HZ)   # 266 samples (60 Hz)
    lags = np.arange(lag_min, lag_max)
    n = FRAME_SAMPLES - lags                      # overlap length per lag
    corr = np.correlate(x, x, mode="full")[FRAME_SAMPLES - 1 + lags]
    csum = np.concatenate([[0.0], np.cumsum(x)])
    csum2 = np.concatenate([[0.0], np.cumsum(x * x)])
    sum_a = csum[FRAME_SAMPLES - lags]            # x[0 : N-L]
    sum_b = csum[FRAME_SAMPLES] - csum[lags]      # x[L : N]
    sq_a = csum2[FRAME_SAMPLES - lags]
    sq_b = csum2[FRAME_SAMPLES] - csum2[lags]
    mean_a = sum_a / n
    mean_b = sum_b / n
    cov = corr - n * mean_a * mean_b
    var_a = np.maximum(sq_a - n * mean_a * mean_a, 0.0)
    var_b = np.maximum(sq_b - n * mean_b * mean_b, 0.0)
    denom = np.sqrt(var_a * var_b)
    with np.errstate(divide="ignore", invalid="ignore"):
        pearson = np.where(denom > 1e-18, cov / np.maximum(denom, 1e-18), 0.0)
    autocorr_peak = float(np.max(pearson)) if pearson.size else 0.0

    # --- spectrum: flatness + HF ratio
    mag = np.abs(np.fft.rfft(windowed))
    power = mag * mag
    freqs = np.fft.rfftfreq(FRAME_SAMPLES, d=1.0 / SAMPLE_RATE)
    band = (freqs >= 50.0) & (freqs <= 7900.0)
    mag_b = mag[band] + 1e-12
    flatness = float(np.exp(np.mean(np.log(mag_b))) / np.mean(mag_b))
    total_power = float(np.sum(power[band])) + 1e-18
    hf_ratio = float(np.sum(power[band & (freqs > 5000.0)])) / total_power

    return rms_db, autocorr_peak, flatness, hf_ratio


class SpeechDetector:
    """Stateful frame-by-frame speech detector with a noise floor.

    Feed it fixed-size frames with a monotonic timestamp (seconds).
    `last_speech_at` only moves when speech is *confirmed* in the
    sliding window, so isolated clicks/impacts never reset the
    auto-mute timer.
    """

    def __init__(
        self,
        window_frames: int = WINDOW_FRAMES,
        confirm_frames: int = CONFIRM_FRAMES,
        abs_min_db: float = ABS_MIN_DB,
        above_floor_db: float = ABOVE_FLOOR_DB,
    ) -> None:
        self.window_frames = window_frames
        self.confirm_frames = confirm_frames
        self.abs_min_db = abs_min_db
        self.above_floor_db = above_floor_db
        self._recent: deque[bool] = deque(maxlen=window_frames)
        self._floor_db = -65.0
        self.last_speech_at: float | None = None
        self.frames_seen = 0
        self.voiced_frames = 0
        self.confirmed_frames = 0

    def reset(self, now: float) -> None:
        """Start a fresh silence countdown from `now`."""
        self._recent.clear()
        self.last_speech_at = now

    @property
    def noise_floor_db(self) -> float:
        return self._floor_db

    def _update_floor(self, db: float) -> None:
        if db < self._floor_db:
            self._floor_db += 0.20 * (db - self._floor_db)   # fall fast
        else:
            self._floor_db += 0.002 * (db - self._floor_db)  # rise slow
        self._floor_db = max(-70.0, min(-30.0, self._floor_db))

    def process_frame(self, samples: np.ndarray, now: float) -> FrameVerdict:
        rms_db, autocorr, flatness, hf_ratio = frame_features(samples)
        self._update_floor(rms_db)
        gate_db = max(self.abs_min_db, self._floor_db + self.above_floor_db)
        voiced = (
            rms_db > gate_db
            and autocorr >= AUTOCORR_MIN
            and hf_ratio <= HF_RATIO_MAX
        )
        self.frames_seen += 1
        if voiced:
            self.voiced_frames += 1
        self._recent.append(voiced)
        if sum(self._recent) >= self.confirm_frames:
            self.confirmed_frames += 1
            self.last_speech_at = now
            return FrameVerdict(True, rms_db, autocorr, flatness, hf_ratio)
        return FrameVerdict(voiced, rms_db, autocorr, flatness, hf_ratio)

    def silence_seconds(self, now: float) -> float | None:
        """Seconds since confirmed speech, or None before reset/first frame."""
        if self.last_speech_at is None:
            return None
        return max(0.0, now - self.last_speech_at)

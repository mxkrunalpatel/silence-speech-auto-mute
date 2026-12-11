"""Synthetic-signal tests for the speech/keyboard classifier.

No microphone needed: we synthesise
  * vowel-like voiced speech (harmonic stack with syllable gating)
  * keyboard clicks (short high-frequency noise bursts)
  * silence, steady fan-like noise
  * speech + clicks mixed, as when typing while talking
and check the detector only counts real speech.

Run:  python -m unittest discover -s tests -v
"""

import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from classifier import FRAME_SAMPLES, SAMPLE_RATE, SpeechDetector  # noqa: E402

rng = np.random.default_rng(7)


def voiced_speech(seconds: float, level: float = 0.25, f0: float = 120.0) -> np.ndarray:
    """Harmonic vowel-ish signal with 4 Hz syllable gating."""
    t = np.arange(int(seconds * SAMPLE_RATE)) / SAMPLE_RATE
    sig = np.zeros_like(t)
    # Harmonics with a formant-ish envelope (peaks near 500 Hz / 1500 Hz).
    for k in range(1, 25):
        formant = 1.0 + 2.0 * np.exp(-((k * f0 - 500) ** 2) / (2 * 250**2))
        formant += 1.2 * np.exp(-((k * f0 - 1500) ** 2) / (2 * 400**2))
        sig += (formant / k) * np.sin(2 * np.pi * k * f0 * t + 0.3 * k)
    sig /= np.max(np.abs(sig)) + 1e-12
    gate = 0.35 + 0.65 * (np.sin(2 * np.pi * 4 * t) > -0.2)
    noise = 0.02 * rng.standard_normal(t.shape)
    return (sig * gate * level + noise).astype(np.float32)


def keyboard_clicks(seconds: float, level: float = 0.5, per_second: float = 6.0) -> np.ndarray:
    """Short HF-emphasised noise bursts, like key presses."""
    n = int(seconds * SAMPLE_RATE)
    sig = np.zeros(n, dtype=np.float64)
    burst_len = int(0.018 * SAMPLE_RATE)  # 18 ms click
    starts = rng.uniform(0, n, int(seconds * per_second)).astype(int)
    for s in starts:
        burst = rng.standard_normal(burst_len)
        burst = np.diff(np.concatenate([[0.0], burst]))  # crude HF emphasis
        burst *= np.hanning(burst_len)
        lo, hi = s, min(n, s + burst_len)
        sig[lo:hi] += burst[: hi - lo] * level
    return sig.astype(np.float32)


def feed(detector: SpeechDetector, sig: np.ndarray, t0: float = 0.0) -> float:
    """Feed a signal as 25 ms frames stamped from t0; return end time."""
    t = t0
    for i in range(0, len(sig) - FRAME_SAMPLES + 1, FRAME_SAMPLES):
        detector.process_frame(sig[i : i + FRAME_SAMPLES], t)
        t += FRAME_SAMPLES / SAMPLE_RATE
    return t


class TestSpeechNotCountedAsKeyboard(unittest.TestCase):
    def test_silence_never_confirms(self):
        d = SpeechDetector()
        d.reset(0.0)
        end = feed(d, np.zeros(SAMPLE_RATE * 3, dtype=np.float32))
        self.assertEqual(d.confirmed_frames, 0)
        self.assertAlmostEqual(d.silence_seconds(end), 3.0, places=1)

    def test_keyboard_clicks_never_confirm(self):
        # The core requirement: typing must not count as speaking.
        d = SpeechDetector()
        d.reset(0.0)
        end = feed(d, keyboard_clicks(5.0))
        self.assertEqual(d.confirmed_frames, 0, "keyboard clicks counted as speech!")
        # ... so after 5 s of pure typing the silence timer must fire.
        self.assertGreaterEqual(d.silence_seconds(end), 5.0 - 0.2)

    def test_steady_noise_never_confirms(self):
        d = SpeechDetector()
        d.reset(0.0)
        noise = (0.12 * rng.standard_normal(SAMPLE_RATE * 4)).astype(np.float32)
        feed(d, noise)
        self.assertEqual(d.confirmed_frames, 0)

    def test_voiced_speech_confirms(self):
        d = SpeechDetector()
        d.reset(0.0)
        feed(d, voiced_speech(2.0))
        self.assertGreater(d.confirmed_frames, 20)
        self.assertGreater(d.voiced_frames, 20)

    def test_silence_after_speech_times_out(self):
        d = SpeechDetector()
        d.reset(0.0)
        t = feed(d, voiced_speech(2.0))
        last = d.last_speech_at
        self.assertIsNotNone(last)
        t2 = feed(d, np.zeros(SAMPLE_RATE * 6, dtype=np.float32), t0=t)
        # The 200 ms confirmation window may spill a few frames past the
        # end of speech (intended hangover), but never keeps advancing.
        self.assertLessEqual(d.last_speech_at, last + 0.2)
        self.assertGreaterEqual(d.silence_seconds(t2), 5.0)

    def test_speech_with_typing_still_confirms(self):
        d = SpeechDetector()
        d.reset(0.0)
        mixed = voiced_speech(3.0) + keyboard_clicks(3.0)
        feed(d, mixed)
        self.assertGreater(d.confirmed_frames, 20)

    def test_soft_speech_after_quiet_room(self):
        d = SpeechDetector()
        d.reset(0.0)
        t = feed(d, np.zeros(SAMPLE_RATE, dtype=np.float32))  # settle floor low
        feed(d, voiced_speech(2.0, level=0.05), t0=t)  # ~-30 dBFS speech
        self.assertGreater(d.confirmed_frames, 10)

    def test_single_loud_click_does_not_confirm(self):
        d = SpeechDetector()
        d.reset(0.0)
        sig = np.zeros(SAMPLE_RATE, dtype=np.float32)
        burst = keyboard_clicks(0.05, level=1.0, per_second=1.0)
        sig[: len(burst)] = burst
        feed(d, sig)
        self.assertEqual(d.confirmed_frames, 0)


if __name__ == "__main__":
    unittest.main()

"""Controller tests with a fake microphone backend + resampler tests.

Simulates the user's exact scenario on a fake clock:
  talk -> stop talking (keep typing) -> 5 s pass -> all mics mute
  Alt+Q (external unmute)           -> countdown restarts
"""

import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from audio_control import LinearResampler  # noqa: E402
from classifier import FRAME_SAMPLES, SAMPLE_RATE, SpeechDetector  # noqa: E402
from controller import AutoMuteController, PushToTalk  # noqa: E402
from test_classifier import feed, keyboard_clicks, voiced_speech  # noqa: E402


class FakeBackend:
    def __init__(self, unmuted: bool = True, active: int = 2):
        self.unmuted = unmuted
        self.active = active
        self.mute_calls: list[bool] = []

    def active_capture_count(self):
        return self.active

    def any_unmuted(self):
        return None if self.active == 0 else self.unmuted

    def set_all_muted(self, muted):
        self.mute_calls.append(muted)
        self.unmuted = not muted
        return self.active


def run_frames(controller, sig, t0):
    t = t0
    for i in range(0, len(sig) - FRAME_SAMPLES + 1, FRAME_SAMPLES):
        controller.feed_frame(sig[i : i + FRAME_SAMPLES], t)
        t += FRAME_SAMPLES / SAMPLE_RATE
    return t


class TestController(unittest.TestCase):
    def make(self, **kw):
        backend = FakeBackend(**kw)
        det = SpeechDetector()
        det.reset(0.0)
        ctl = AutoMuteController(backend, det, silence_seconds=5.0)
        ctl.observe_mute_state(0.0)
        return ctl, backend, det

    def test_speech_then_silence_mutes_at_5s(self):
        ctl, backend, _ = self.make()
        t = run_frames(ctl, voiced_speech(2.0), 0.0)
        self.assertIsNone(ctl.tick(t))
        t = run_frames(ctl, np.zeros(SAMPLE_RATE * 4, dtype=np.float32), t)
        self.assertIsNone(ctl.tick(t))  # ~4s of silence: not yet
        t = run_frames(ctl, np.zeros(SAMPLE_RATE * 4, dtype=np.float32), t)
        self.assertEqual(ctl.tick(t), "auto_muted")
        self.assertEqual(backend.mute_calls, [True])
        # And it does not fire repeatedly while already muted.
        ctl.observe_mute_state(t)
        self.assertIsNone(ctl.tick(t + 30))

    def test_typing_alone_still_mutes(self):
        # Headline behaviour: keyboard noise is NOT speech.
        ctl, backend, _ = self.make()
        t = run_frames(ctl, voiced_speech(1.0), 0.0)
        t = run_frames(ctl, keyboard_clicks(6.0), t)  # type for 6 s, say nothing
        self.assertEqual(ctl.tick(t), "auto_muted")
        self.assertEqual(backend.mute_calls, [True])

    def test_external_unmute_restarts_countdown(self):
        ctl, backend, _ = self.make()
        t = run_frames(ctl, voiced_speech(1.0), 0.0)
        t = run_frames(ctl, np.zeros(SAMPLE_RATE * 6, dtype=np.float32), t)
        self.assertEqual(ctl.tick(t), "auto_muted")
        # User presses Alt+Q in Silence:
        backend.unmuted = True
        self.assertEqual(ctl.observe_mute_state(t), "external_unmute")
        self.assertIsNone(ctl.tick(t + 4.9))
        self.assertEqual(ctl.tick(t + 5.1), "auto_muted")

    def test_no_microphone_no_action(self):
        ctl, backend, _ = self.make(active=0)
        t = run_frames(ctl, np.zeros(SAMPLE_RATE * 10, dtype=np.float32), 0.0)
        self.assertIsNone(ctl.tick(t))
        self.assertEqual(backend.mute_calls, [])

    def test_disabled_never_mutes(self):
        ctl, backend, _ = self.make()
        ctl.enabled = False
        run_frames(ctl, np.zeros(SAMPLE_RATE * 10, dtype=np.float32), 0.0)
        self.assertIsNone(ctl.tick(100.0))
        self.assertEqual(backend.mute_calls, [])

    def test_force_unmute_resets(self):
        ctl, backend, _ = self.make(unmuted=False)
        ctl.observe_mute_state(0.0)
        ctl.force_mute()
        ctl.force_unmute(10.0)
        self.assertFalse(backend.unmuted is False)
        self.assertIsNone(ctl.tick(12.0))  # only 2s since unmute
        self.assertEqual(ctl.tick(16.0), "auto_muted")


class TestPushToTalk(unittest.TestCase):
    def test_pure_hold_release_mutes(self):
        p = PushToTalk()
        self.assertEqual(p.press(True), "unmute")
        self.assertEqual(p.release(), "mute")

    def test_repeat_press_ignored(self):
        p = PushToTalk()
        p.press(False)
        self.assertIsNone(p.press(False))
        self.assertEqual(p.release(), "mute")

    def test_combo_restores_muted(self):
        p = PushToTalk()
        p.press(True)
        p.other_key()  # e.g. Alt+Tab while held
        self.assertEqual(p.release(), "restore_mute")

    def test_combo_from_live_stays_live(self):
        p = PushToTalk()
        p.press(False)
        p.other_key()
        self.assertEqual(p.release(), "stay_live")

    def test_alt_q_during_hold_stays_live(self):
        p = PushToTalk()
        p.press(True)
        p.hotkey_unmute()
        self.assertEqual(p.release(), "stay_live")

    def test_release_without_press_is_noop(self):
        self.assertIsNone(PushToTalk().release())


class TestResampler(unittest.TestCase):
    def test_44100_to_16000_length_and_pitch(self):
        t = np.arange(44100) / 44100
        sig = (0.5 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        r = LinearResampler(44100)
        # Feed in awkward chunks, as a live stream would.
        pieces = [r.process(sig[i : i + 997]) for i in range(0, len(sig), 997)]
        out = np.concatenate([p for p in pieces if p.size])
        self.assertAlmostEqual(len(out), 16000, delta=40)
        # 440 Hz must still be 440 Hz: count zero crossings.
        crossings = int(np.sum(np.diff(np.sign(out)) != 0))
        self.assertAlmostEqual(crossings / 2, 440, delta=15)

    def test_8000_to_16000_upsamples(self):
        t = np.arange(8000) / 8000
        sig = (0.5 * np.sin(2 * np.pi * 220 * t)).astype(np.float32)
        r = LinearResampler(8000)
        out = r.process(sig)
        self.assertAlmostEqual(len(out), 16000, delta=40)


if __name__ == "__main__":
    unittest.main()

"""Voice-command parsing tests (no audio/model needed)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from voice_commands import sanitize_wake_word, voice_command_action  # noqa: E402


class TestVoiceCommandAction(unittest.TestCase):
    def test_wake_word_alone(self):
        self.assertEqual(voice_command_action("delta", "delta"), "wake")

    def test_wake_word_in_sentence(self):
        self.assertEqual(voice_command_action("hey delta please", "delta"), "wake")

    def test_case_insensitive(self):
        self.assertEqual(voice_command_action("DELTA", "Delta"), "wake")

    def test_wake_then_mute(self):
        self.assertEqual(voice_command_action("delta mute", "delta"), "mute")
        self.assertEqual(voice_command_action("delta mute please", "delta"), "mute")
        self.assertEqual(voice_command_action("ok delta mute now thanks", "delta"), "mute")

    def test_mute_before_wake_is_just_wake(self):
        self.assertEqual(voice_command_action("mute delta", "delta"), "wake")

    def test_substring_is_not_a_match(self):
        self.assertIsNone(voice_command_action("deltaplane", "delta"))
        self.assertIsNone(voice_command_action("model deltaic", "delta"))

    def test_no_wake_word(self):
        self.assertIsNone(voice_command_action("hello there mute", "delta"))
        self.assertIsNone(voice_command_action("", "delta"))

    def test_custom_wake_word(self):
        self.assertEqual(voice_command_action("echo echo", "echo"), "wake")
        self.assertIsNone(voice_command_action("delta", "echo"))

    def test_sanitize(self):
        self.assertEqual(sanitize_wake_word("  Delta! "), "delta")
        self.assertEqual(sanitize_wake_word("two words"), "two")
        self.assertIsNone(sanitize_wake_word(""))
        self.assertIsNone(sanitize_wake_word("123"))


if __name__ == "__main__":
    unittest.main()

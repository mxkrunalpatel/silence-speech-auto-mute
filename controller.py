"""Auto-mute decision logic, kept free of real hardware.

The controller owns the "5 seconds of no speech -> mute everything"
rule. It talks to a backend only through three calls (active capture
count / is anything unmuted / set all muted), so tests can use a
fake backend and the real program uses the Windows (pycaw) backend.

Rules encoded here:

* Speech (confirmed by the detector) resets the countdown.
* Keyboard noise never confirms speech, so it never resets it.
* When muted (by us, by Silence, or by hand) the countdown pauses:
  we cannot hear speech through a muted Windows endpoint anyway.
* When the mic becomes live again (Alt+Q in Silence, unplugging
  muting, ...) the countdown restarts from zero -- you get the full
  `silence_seconds` before it can auto-mute again.
* With no active microphone, do nothing (retry next poll).
"""

from __future__ import annotations

from typing import Protocol

from classifier import SpeechDetector


class MicBackend(Protocol):
    def active_capture_count(self) -> int: ...
    def any_unmuted(self) -> bool | None: ...
        # None  = no active microphone
    def set_all_muted(self, muted: bool) -> int: ...


class AutoMuteController:
    def __init__(
        self,
        backend: MicBackend,
        detector: SpeechDetector | None = None,
        silence_seconds: float = 5.0,
        enabled: bool = True,
    ) -> None:
        self.backend = backend
        self.detector = detector or SpeechDetector()
        self.silence_seconds = float(silence_seconds)
        self.enabled = enabled
        self._muted: bool | None = None  # last observed state
        self.we_muted = False
        self.auto_mute_count = 0

    # -- inputs ------------------------------------------------------
    def feed_frame(self, samples, now: float) -> bool:
        """Feed one 25 ms frame; True when speech was confirmed by it."""
        self.detector.process_frame(samples, now)
        return self.detector.last_speech_at == now

    def observe_mute_state(self, now: float) -> str | None:
        """Poll the backend; handle external mute/unmute transitions."""
        live = self.backend.any_unmuted()
        if live is None:
            self._muted = None
            return None
        muted = not live
        transition = None
        if self._muted is True and muted is False:
            # Someone unmuted (Silence hotkey Alt+Q, Windows, ...):
            # restart the countdown from now.
            self.detector.reset(now)
            self.we_muted = False
            transition = "external_unmute"
        elif muted is True and self._muted is not True:
            self.we_muted = False
            transition = "external_mute"
        self._muted = muted
        return transition

    @property
    def is_muted(self) -> bool | None:
        return self._muted

    def seconds_to_mute(self, now: float) -> float | None:
        """Countdown for the overlay; None when not counting."""
        if not self.enabled or self._muted is not False:
            return None
        silence = self.detector.silence_seconds(now)
        if silence is None:
            return None
        return max(0.0, self.silence_seconds - silence)

    # -- decision ----------------------------------------------------
    def tick(self, now: float) -> str | None:
        """Call every poll cycle. Returns 'auto_muted' when it fires."""
        if not self.enabled:
            return None
        if self._muted is None:
            self.observe_mute_state(now)
            if self._muted is None:
                return None  # no microphone right now
        if self._muted:
            return None
        silence = self.detector.silence_seconds(now)
        if silence is None:
            self.detector.reset(now)
            return None
        if silence >= self.silence_seconds:
            acted = self.backend.set_all_muted(True)
            if acted > 0:
                self._muted = True
                self.we_muted = True
                self.auto_mute_count += 1
                return "auto_muted"
        return None

    def force_mute(self) -> int:
        acted = self.backend.set_all_muted(True)
        if acted > 0:
            self._muted = True
            self.we_muted = True
        return acted

    def force_unmute(self, now: float) -> int:
        acted = self.backend.set_all_muted(False)
        if acted > 0:
            self._muted = False
            self.we_muted = False
            self.detector.reset(now)
        return acted

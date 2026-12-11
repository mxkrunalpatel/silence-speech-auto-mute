"""Windows microphone control via pycaw (Core Audio endpoints).

Mirrors what Silence does in Rust: enumerate ACTIVE capture
endpoints and set the endpoint mute on each one. That is what
"mute all my microphones in every app" means on Windows -- Discord,
Teams, browsers, games all hear the same muted endpoint.

Only capture endpoints are ever touched, never render (speakers).
"""

from __future__ import annotations

import logging

log = logging.getLogger("speech_automute")


class PycawMicBackend:
    """Real backend. pycaw is imported lazily so tests stay light."""

    def _active_captures(self) -> list:
        from pycaw.constants import DEVICE_STATE, EDataFlow
        from pycaw.pycaw import AudioUtilities

        return AudioUtilities.GetAllDevices(
            data_flow=EDataFlow.eCapture.value,
            device_state=DEVICE_STATE.ACTIVE.value,
        )

    def active_capture_count(self) -> int:
        try:
            return len(self._active_captures())
        except Exception as exc:  # COM can fail transiently on sleep/plug
            log.warning("could not list microphones: %s", exc)
            return 0

    def any_unmuted(self) -> bool | None:
        try:
            devices = self._active_captures()
        except Exception as exc:
            log.warning("could not read microphone state: %s", exc)
            return None
        if not devices:
            return None
        for dev in devices:
            try:
                if not dev.EndpointVolume.GetMute():
                    return True
            except Exception as exc:
                log.warning("could not read mute state of %s: %s", dev.FriendlyName, exc)
        return False

    def set_all_muted(self, muted: bool) -> int:
        acted = 0
        try:
            devices = self._active_captures()
        except Exception as exc:
            log.error("could not list microphones to mute: %s", exc)
            return 0
        for dev in devices:
            try:
                dev.EndpointVolume.SetMute(int(muted), None)
                acted += 1
                log.info("%s %s", "Muted" if muted else "Unmuted", dev.FriendlyName)
            except Exception as exc:
                log.warning("failed to mute %s: %s", dev.FriendlyName, exc)
        return acted


class DryRunBackend:
    """Wraps a real backend for read-only checks; never actually mutes."""

    def __init__(self, inner) -> None:
        self.inner = inner
        self.calls: list[bool] = []

    def active_capture_count(self) -> int:
        return self.inner.active_capture_count()

    def any_unmuted(self) -> bool | None:
        return self.inner.any_unmuted()

    def set_all_muted(self, muted: bool) -> int:
        self.calls.append(muted)
        log.info("[dry-run] would have %s all microphones", "muted" if muted else "unmuted")
        return 1


class LinearResampler:
    """Streaming linear-interpolation resampler to 16 kHz mono.

    PortAudio often only gives us the device's native rate (44.1/48
    kHz, or 8 kHz for Bluetooth headsets). The classifier works at a
    fixed 16 kHz, so every chunk is resampled here with a one-sample
    carry-over between chunks to avoid boundary clicks.
    """

    def __init__(self, src_rate: float, dst_rate: float = 16000.0) -> None:
        self.src_rate = float(src_rate)
        self.dst_rate = float(dst_rate)
        self._step = self.src_rate / self.dst_rate
        self._buf = None        # unconsumed input, starts at abs index _buf_start
        self._buf_start = 0.0
        self._next_pos = 0.0    # absolute input position of next output sample
        self._seen = 0          # total input samples fed

    def process(self, chunk):
        import numpy as np

        x = np.asarray(chunk, dtype=np.float64).ravel()
        if x.size == 0:
            return np.empty(0, dtype=np.float32)
        if self._buf is None:
            self._buf = x
        else:
            self._buf = np.concatenate([self._buf, x])
        self._seen += int(x.size)
        last_index = self._buf_start + self._buf.size - 1  # absolute
        if self._next_pos > last_index:
            return np.empty(0, dtype=np.float32)
        positions = np.arange(self._next_pos, last_index + 1e-9, self._step)
        local = positions - self._buf_start
        out = np.interp(local, np.arange(self._buf.size), self._buf).astype(np.float32)
        self._next_pos = float(positions[-1] + self._step)
        # Drop input that can no longer be needed, keep one sample of slack.
        drop = int(self._next_pos) - int(self._buf_start)
        if drop > 0:
            self._buf = self._buf[drop:]
            self._buf_start += drop
        return out

"""Speech Auto-Mute companion for Silence (Windows).

What it does, in plain terms
----------------------------
* Starts with Windows (install with install.ps1).
* Listens to your default microphone and decides, frame by frame,
  whether someone is actually *speaking* -- keyboard clicks and
  other noise do not count (see classifier.py).
* If nobody has spoken for 5 seconds (configurable) while the mic
  is live, it mutes ALL active microphones in Windows, in every app
  at once -- the same endpoints Silence controls.
* Unmute with your Silence hotkey Alt+Q (already set up in Silence;
  Alt+Z force-mutes). The moment the mic goes live again, the
  5-second countdown restarts.
* Shows a small always-on-top corner icon (overlay.py): green when
  live (with the countdown), red when muted, grey when no mic.

It stores nothing, records nothing, and sends nothing anywhere.
Audio is analysed in memory only and thrown away frame by frame.

Run modes:
  python speech_automute.py                normal (console log)
  pythonw speech_automute.py               normal, hidden (autostart)
  python speech_automute.py --dry-run      log what it *would* do; never mutes
  python speech_automute.py --check-devices  list mics + probe the mic for a few seconds
"""

from __future__ import annotations

import argparse
import ctypes
import json
import logging
import os
import queue
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from classifier import FRAME_SAMPLES, SAMPLE_RATE, SpeechDetector  # noqa: E402
from controller import AutoMuteController, PushToTalk  # noqa: E402

DEFAULT_CONFIG = {
    "enabled": True,
    "silence_seconds": 5,
    "input_device_contains": "",   # substring match; empty = auto (Windows default mic)
    "mute_on_startup": False,      # companion only; Silence has its own setting too
    "dry_run": False,
    "overlay_enabled": True,
    "overlay_scale": 1.0,
    "enable_hotkeys": False,       # Silence already owns Alt+Z / Alt+Q -- see README
    "push_to_talk_key": "left_alt",  # hold to talk; "" disables. left_alt/right_alt/left_ctrl/...
    "mouse_circle_gesture": True,  # hold right button + draw a circle = toggle
    "mouse_gesture_button": "right",  # or "middle"
    "voice_commands": True,        # say the wake word while live to stay live
    "voice_debug": False,          # log everything the recognizer hears
    "wake_word": "delta",
    "voice_model_path": "",        # empty = ./vosk-model-small-en-us-0.15 (auto-downloaded once)
    "poll_seconds": 0.5,
}

log = logging.getLogger("speech_automute")


def load_config(path: str) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(path):
        with open(path, encoding="utf-8") as fh:
            cfg.update(json.load(fh))
    cfg["silence_seconds"] = max(1, min(120, int(cfg.get("silence_seconds", 5))))
    return cfg


def setup_logging(log_path: str) -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
        handlers=[
            logging.FileHandler(log_path, encoding="utf-8"),
            logging.StreamHandler(sys.stderr),
        ],
        force=True,
    )


def acquire_singleton() -> bool:
    """True if we are the only copy. Prevents double autostart mishaps."""
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.CreateMutexW(None, False, "SpeechAutoMuteSingleton")
    if not handle:
        return True  # cannot tell; let it run rather than never run
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        return False
    return True


# ----------------------------------------------------------------------
# Microphone capture (sounddevice / PortAudio)
# ----------------------------------------------------------------------

def list_input_devices() -> list[tuple[int, dict]]:
    import sounddevice as sd

    out = []
    for idx, dev in enumerate(sd.query_devices()):
        if dev.get("max_input_channels", 0) > 0:
            out.append((idx, dict(dev)))
    return out


def resolve_input_candidates(cfg: dict) -> list[tuple[int, dict]]:
    """Ordered mics to try, best first. Callers try each until one opens --
    some listed devices (notably disconnected Bluetooth headsets)
    cannot actually be opened."""
    try:
        import sounddevice as sd
    except Exception as exc:
        log.error("sounddevice unavailable: %s", exc)
        return []
    inputs = list_input_devices()
    if not inputs:
        return []

    def hostapi_name(dev: dict) -> str:
        try:
            return sd.query_hostapis(dev["hostapi"])["name"]
        except Exception:
            return ""

    ordered: list[tuple[int, dict]] = []
    seen: set[int] = set()

    def add(idx: int, dev: dict) -> None:
        if idx not in seen:
            seen.add(idx)
            ordered.append((idx, dev))

    wanted = (cfg.get("input_device_contains") or "").strip().lower()
    if wanted:
        for idx, dev in inputs:
            if wanted in dev["name"].lower():
                add(idx, dev)
        if ordered:
            return ordered
        log.warning("no mic matching %r; falling back to auto-detect", wanted)

    # 1) PortAudio's default input, when Windows has one set.
    try:
        default_idx = sd.default.device[0]
    except Exception:
        default_idx = -1
    if isinstance(default_idx, int) and default_idx >= 0:
        for idx, dev in inputs:
            if idx == default_idx:
                add(idx, dev)

    # 2) WASAPI mics (the Windows-native path Silence uses too).
    for idx, dev in inputs:
        if hostapi_name(dev) == "Windows WASAPI":
            add(idx, dev)

    # 3) Devices that call themselves a microphone, then headsets.
    skip = ("stereo mix", "line in", "what u hear")
    for needle in ("microphone", "mic input", "mic", "headset"):
        for idx, dev in inputs:
            name = dev["name"].lower()
            if any(s in name for s in skip):
                continue
            if needle in name:
                add(idx, dev)

    # 4) Anything else that can record.
    for idx, dev in inputs:
        add(idx, dev)
    return ordered


def resolve_input_device(cfg: dict) -> tuple[int | None, dict | None]:
    """Best mic candidate (see resolve_input_candidates for the full order)."""
    candidates = resolve_input_candidates(cfg)
    return candidates[0] if candidates else (None, None)


def open_stream(index: int, info: dict, chunk_q: queue.Queue):
    """Open a mic stream at its native rate; callback queues mono chunks."""
    import sounddevice as sd

    def callback(indata, frames, _time_info, status):
        if status:
            log.warning("audio stream status: %s", status)
        mono = indata.mean(axis=1).astype("float32") if indata.shape[1] > 1 else indata[:, 0]
        try:
            chunk_q.put_nowait((time.monotonic(), np_copy(mono)))
        except queue.Full:
            try:
                chunk_q.get_nowait()  # drop oldest: staying current beats completeness
            except queue.Empty:
                pass
            try:
                chunk_q.put_nowait((time.monotonic(), np_copy(mono)))
            except queue.Full:
                pass

    last_exc: Exception | None = None
    for channels in (1, int(info.get("max_input_channels") or 1)):
        try:
            stream = sd.InputStream(
                device=index,
                samplerate=None,  # device default
                channels=channels,
                dtype="float32",
                callback=callback,
                blocksize=0,
            )
            stream.start()
            rate = float(stream.samplerate or info.get("default_samplerate") or 44100)
            log.info("listening on %s (%s, %.0f Hz, %d ch)", info["name"],
                     sd.query_hostapis(info["hostapi"])["name"], rate, channels)
            return stream, rate
        except Exception as exc:
            last_exc = exc
            continue
    raise RuntimeError(f"could not open microphone {info.get('name')!r}: {last_exc}")


def np_copy(arr):
    import numpy as np

    return np.array(arr, dtype="float32", copy=True)


# ----------------------------------------------------------------------
# Optional global hotkeys (Alt+Z mute / Alt+Q unmute)
# ----------------------------------------------------------------------

def hotkey_thread(action_q: queue.Queue, stop: threading.Event) -> None:
    """Win32 RegisterHotKey pump (Alt+Z mute all, Alt+Q unmute all).

    Enabled in config when Silence's own hotkeys are paused/disabled
    (Silence's mute verification falsely fails on Bluetooth
    hands-free endpoints such as AirPods; this path sets the mute
    without that read-back check)."""
    user32 = ctypes.windll.user32
    MOD_ALT = 0x0001
    MOD_CONTROL = 0x0002
    WM_HOTKEY = 0x0312
    PM_REMOVE = 1
    # (id, modifiers, vk, action, label)
    bindings = [
        (1, MOD_ALT, ord("Z"), "mute", "Alt+Z"),
        (2, MOD_ALT, ord("Q"), "unmute", "Alt+Q"),
        (3, MOD_ALT | MOD_CONTROL, 0x26, "sec_up", "Ctrl+Alt+Up"),
        (4, MOD_ALT | MOD_CONTROL, 0x28, "sec_down", "Ctrl+Alt+Down"),
    ]
    ok = True
    for hotkey_id, modifiers, vk, _action, label in bindings:
        if not user32.RegisterHotKey(None, hotkey_id, modifiers, vk):
            log.warning("could not register %s (another app has it?)", label)
            ok = False
    if not ok:
        return
    log.info("hotkeys registered: Alt+Z mute all, Alt+Q unmute all, "
             "Ctrl+Alt+Up/Down adjust delay")

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("message", ctypes.c_uint),
            ("wParam", ctypes.c_size_t),
            ("lParam", ctypes.c_size_t),
            ("time", ctypes.c_ulong),
            ("pt_x", ctypes.c_long),
            ("pt_y", ctypes.c_long),
        ]

    msg = MSG()
    while not stop.is_set():
        # GetMessage blocks; use a short peek loop so stop stays responsive.
        got = user32.PeekMessageW(
            ctypes.byref(msg), None, WM_HOTKEY, WM_HOTKEY, PM_REMOVE
        )
        if got:
            if msg.message == WM_HOTKEY:
                action_by_id = {hid: act for hid, _m, _v, act, _l in bindings}
                action_name = action_by_id.get(int(msg.wParam))
                if action_name:
                    action_q.put(action_name)
        else:
            time.sleep(0.05)
    for hotkey_id, _m, _v, _a, _l in bindings:
        user32.UnregisterHotKey(None, hotkey_id)


PTT_VK = {
    "left_alt": 0xA4,
    "right_alt": 0xA5,
    "left_ctrl": 0xA2,
    "right_ctrl": 0xA3,
    "left_shift": 0xA0,
    "right_shift": 0xA1,
    "caps_lock": 0x14,
    "space": 0x20,
}
_MODIFIER_VKS = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5}


def ptt_thread(action_q: queue.Queue, stop: threading.Event, vk: int, label: str) -> None:
    """Low-level keyboard hook for hold-to-talk.

    Never swallows keys (always CallNextHookEx), so shortcuts like
    Alt+Tab keep working; the main loop decides what a press/hold/
    release means via PushToTalk. Events are also reported for
    other keys pressed while the PTT key is held ("combo" detection).
    """
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    WH_KEYBOARD_LL = 13
    WM_KEYDOWN, WM_KEYUP = 0x0100, 0x0101
    WM_SYSKEYDOWN, WM_SYSKEYUP = 0x0104, 0x0105  # Alt arrives as SYSKEY

    class KBDLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("vkCode", ctypes.c_ulong),
            ("scanCode", ctypes.c_ulong),
            ("flags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    HOOKPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_size_t
    )

    def proc(n_code, w_param, l_param):
        if n_code >= 0 and l_param:
            kb = ctypes.cast(l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            is_down = w_param in (WM_KEYDOWN, WM_SYSKEYDOWN)
            is_up = w_param in (WM_KEYUP, WM_SYSKEYUP)
            if kb.vkCode == vk:
                if is_down:
                    action_q.put("ptt_down")
                elif is_up:
                    action_q.put("ptt_up")
            elif is_down and int(kb.vkCode) not in _MODIFIER_VKS:
                action_q.put("ptt_combo")
        return user32.CallNextHookEx(None, n_code, w_param, l_param)

    callback = HOOKPROC(proc)  # kept alive for the thread's lifetime
    # 64-bit handles: ctypes defaults truncate these to c_int, which
    # makes SetWindowsHookEx fail / overflow (observed live).
    kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p
    user32.SetWindowsHookExW.argtypes = [
        ctypes.c_int, HOOKPROC, ctypes.c_void_p, ctypes.c_ulong,
    ]
    user32.SetWindowsHookExW.restype = ctypes.c_void_p
    user32.CallNextHookEx.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_size_t,
    ]
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
    hook = user32.SetWindowsHookExW(
        WH_KEYBOARD_LL, callback, kernel32.GetModuleHandleW(None), 0
    )
    if not hook:
        log.warning("could not install push-to-talk keyboard hook")
        return
    log.info("push-to-talk: hold %s to talk, release to mute", label)

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("message", ctypes.c_uint),
            ("wParam", ctypes.c_size_t),
            ("lParam", ctypes.c_size_t),
            ("time", ctypes.c_ulong),
            ("pt_x", ctypes.c_long),
            ("pt_y", ctypes.c_long),
        ]

    msg = MSG()
    try:
        while not stop.is_set():
            got = user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1)
            if got:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            else:
                time.sleep(0.01)
    finally:
        user32.UnhookWindowsHookEx(hook)


def mouse_gesture_thread(
    action_q: queue.Queue, stop: threading.Event, button: str = "right"
) -> None:
    """WH_MOUSE_LL hook: hold `button`, draw a circle, release = toggle.

    Never swallows events (always CallNextHookEx): the app under the
    cursor receives the drag exactly as usual. Only a completed
    circle on release posts a toggle.
    """
    from gesture import is_circle_gesture

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    WH_MOUSE_LL = 14
    WM_MOUSEMOVE = 0x0200
    down_msg, up_msg = (
        (0x0207, 0x0208) if button == "middle" else (0x0204, 0x0205)
    )  # WM_RBUTTONDOWN/UP (middle: WM_MBUTTONDOWN/UP)

    class POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", POINT),
            ("mouseData", ctypes.c_ulong),
            ("flags", ctypes.c_ulong),
            ("time", ctypes.c_ulong),
            ("dwExtraInfo", ctypes.c_size_t),
        ]

    HOOKPROC = ctypes.WINFUNCTYPE(
        ctypes.c_ssize_t, ctypes.c_int, ctypes.c_size_t, ctypes.c_size_t
    )
    points: list[tuple[int, int]] = []
    tracking = [False]

    def proc(n_code, w_param, l_param):
        if n_code >= 0 and l_param:
            info = ctypes.cast(l_param, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            if w_param == down_msg:
                tracking[0] = True
                points.clear()
                points.append((info.pt.x, info.pt.y))
            elif w_param == WM_MOUSEMOVE and tracking[0]:
                points.append((info.pt.x, info.pt.y))
            elif w_param == up_msg and tracking[0]:
                tracking[0] = False
                points.append((info.pt.x, info.pt.y))
                if is_circle_gesture(points):
                    action_q.put("gesture_circle")
                points.clear()
        return user32.CallNextHookEx(None, n_code, w_param, l_param)

    callback = HOOKPROC(proc)
    kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetModuleHandleW.restype = ctypes.c_void_p
    user32.SetWindowsHookExW.argtypes = [
        ctypes.c_int, HOOKPROC, ctypes.c_void_p, ctypes.c_ulong,
    ]
    user32.SetWindowsHookExW.restype = ctypes.c_void_p
    user32.CallNextHookEx.argtypes = [
        ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t, ctypes.c_size_t,
    ]
    user32.CallNextHookEx.restype = ctypes.c_ssize_t
    user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
    hook = user32.SetWindowsHookExW(
        WH_MOUSE_LL, callback, kernel32.GetModuleHandleW(None), 0
    )
    if not hook:
        log.warning("could not install mouse gesture hook")
        return
    log.info("mouse circle gesture on (%s button): hold and draw a circle to toggle",
             button)

    class MSG(ctypes.Structure):
        _fields_ = [
            ("hwnd", ctypes.c_void_p),
            ("message", ctypes.c_uint),
            ("wParam", ctypes.c_size_t),
            ("lParam", ctypes.c_size_t),
            ("time", ctypes.c_ulong),
            ("pt_x", ctypes.c_long),
            ("pt_y", ctypes.c_long),
        ]

    msg = MSG()
    try:
        while not stop.is_set():
            got = user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1)
            if got:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
            else:
                time.sleep(0.008)
    finally:
        user32.UnhookWindowsHookEx(hook)


# ----------------------------------------------------------------------
# --check-devices
# ----------------------------------------------------------------------

def check_devices(cfg: dict, probe_seconds: float) -> int:
    from audio_control import PycawMicBackend

    print("== Windows active capture endpoints (what gets muted) ==")
    backend = PycawMicBackend()
    try:
        devices = backend._active_captures()
    except Exception as exc:
        devices = []
        print(f"  ! could not list endpoints: {exc}")
    if not devices:
        print("  (none active) -- Windows currently has no active/default microphone.")
        print("  Plug in / enable a mic in Windows Settings > Sound > Input,")
        print("  otherwise there is nothing to listen to or mute yet.")
    for dev in devices:
        try:
            print(f"  {dev.FriendlyName}  muted={dev.EndpointVolume.GetMute()}")
        except Exception as exc:
            print(f"  {dev.FriendlyName}  (mute state unreadable: {exc})")

    print("\n== Audio devices PortAudio can open ==")
    try:
        for idx, dev in list_input_devices():
            print(f"  [{idx}] {dev['name']}  ({dev['default_samplerate']:.0f} Hz)")
    except Exception as exc:
        print(f"  ! {exc}")

    candidates = resolve_input_candidates(cfg)
    idx, info = candidates[0] if candidates else (None, None)
    print(f"\nCompanion would listen to (trying in order):")
    for c_idx, c_info in candidates[:4]:
        print(f"  [{c_idx}] {c_info['name']}")
    if info is None or probe_seconds <= 0:
        return 0 if info else 1

    print(f"Probing for {probe_seconds:.0f}s -- talk / type / click now...")
    chunk_q: queue.Queue = queue.Queue(maxsize=400)
    stream = rate = None
    last_exc = None
    for cand_idx, cand_info in candidates:
        try:
            stream, rate = open_stream(cand_idx, cand_info, chunk_q)
            idx, info = cand_idx, cand_info
            break
        except Exception as exc:
            last_exc = exc
            print(f"  ! {cand_info['name']}: could not open, trying next...")
    if stream is None:
        print(f"  ! no microphone could be opened: {last_exc}")
        return 1
    print(f"  opened: {info['name']} at {rate:.0f} Hz")
    try:
        import numpy as np

        from audio_control import LinearResampler

        resampler = LinearResampler(rate)
        detector = SpeechDetector()
        detector.reset(time.monotonic())
        buf = []
        buffered = 0
        end = time.monotonic() + probe_seconds
        peak = 0.0
        while time.monotonic() < end:
            try:
                ts, chunk = chunk_q.get(timeout=0.25)
            except queue.Empty:
                continue
            peak = max(peak, float(np.max(np.abs(chunk))) if chunk.size else 0.0)
            buf.append(resampler.process(chunk))
            buffered += sum(b.size for b in buf[-1:])
            data = np.concatenate(buf) if len(buf) > 1 else buf[0]
            buf = []
            while data.size >= FRAME_SAMPLES:
                verdict = detector.process_frame(data[:FRAME_SAMPLES], ts)
                data = data[FRAME_SAMPLES:]
                if verdict.voiced:
                    print(f"  speech! rms={verdict.rms_db:.1f}dB "
                          f"periodicity={verdict.autocorr:.2f} hf={verdict.hf_ratio:.2f}")
            if data.size:
                buf.append(data)
        print(f"  peak level {peak:.3f} ({20 * __import__('math').log10(peak + 1e-12):.1f} dBFS), "
              f"voiced frames {detector.voiced_frames}, confirmed {detector.confirmed_frames}")
        if detector.confirmed_frames:
            print("  -> speech recognised. Good: talking keeps the countdown reset,")
            print("     and keyboard noise alone will not.")
        elif peak > 0.01:
            print("  -> sound arrives but no confirmed speech: try talking louder/")
            print("     closer, or check this is the right mic (not Stereo Mix).")
        else:
            print("  -> near silence: check the mic is enabled/not muted in Windows,")
            print("     or pick another device with input_device_contains in config.json.")
        return 0
    finally:
        stream.stop()
        stream.close()


# ----------------------------------------------------------------------
# Main loop
# ----------------------------------------------------------------------

def run(cfg: dict, dry_run: bool, config_path: str = "") -> int:
    import numpy as np

    from audio_control import DryRunBackend, LinearResampler, PycawMicBackend

    backend = PycawMicBackend()
    if dry_run:
        backend = DryRunBackend(backend)
        log.warning("DRY RUN: nothing will actually be muted")

    detector = SpeechDetector()
    controller = AutoMuteController(
        backend=backend,
        detector=detector,
        silence_seconds=cfg["silence_seconds"],
        enabled=bool(cfg.get("enabled", True)),
    )

    stop = threading.Event()
    action_q: queue.Queue = queue.Queue()

    # Corner icon runs as its OWN process (python.exe + CREATE_NO_WINDOW).
    # A Tk thread inside this background process created its window but
    # never painted it (verified live: window existed, pixels never
    # arrived, while the same code as a separate process worked).
    # The companion writes status to a small JSON file every poll;
    # the overlay process reads it and requests quit via a file.
    overlay_proc = None
    overlay_state_file = os.path.join(HERE, ".overlay-state.json")
    overlay_quit_file = os.path.join(HERE, ".overlay-quit.request")
    seconds_request_file = os.path.join(HERE, ".seconds-request.json")
    wakeword_request_file = os.path.join(HERE, ".wakeword-request.json")
    toggle_request_file = os.path.join(HERE, ".mic-toggle-request.json")
    if cfg.get("overlay_enabled", True):
        import subprocess

        for stale in (overlay_quit_file, seconds_request_file, wakeword_request_file,
                      toggle_request_file):
            try:
                os.remove(stale)
            except OSError:
                pass
        try:
            overlay_proc = subprocess.Popen(
                [sys.executable, os.path.join(HERE, "overlay.py"),
                 "--state-file", overlay_state_file,
                 "--quit-file", overlay_quit_file,
                 "--scale", str(float(cfg.get("overlay_scale", 1.0)))],
                cwd=HERE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                close_fds=True,
            )
            log.info("status icon process started (PID %s)", overlay_proc.pid)
        except Exception as exc:
            log.warning("could not start status icon: %s", exc)
            overlay_proc = None

    def write_overlay_state(now: float) -> None:
        if overlay_proc is None:
            return
        if controller.is_muted is None:
            state = "unknown"
        elif controller.is_muted:
            state = "muted"
        else:
            state = "live"
        payload = json.dumps({
            "state": state,
            "countdown": controller.seconds_to_mute(now),
            "seconds": controller.silence_seconds,
            "wake_word": wake_word_holder[0],
        })
        try:
            tmp = overlay_state_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(payload)
            os.replace(tmp, overlay_state_file)
        except OSError:
            pass

    if cfg.get("enable_hotkeys"):
        threading.Thread(
            target=hotkey_thread, args=(action_q, stop), daemon=True, name="hotkeys"
        ).start()

    # Voice commands (only while live; muted mic sends silence).
    wake_word_holder = [str(cfg.get("wake_word") or "delta")]
    voice_q: queue.Queue | None = queue.Queue(maxsize=200)
    if cfg.get("voice_commands", True):
        from voice_commands import voice_thread

        model_dir = str(cfg.get("voice_model_path") or "").strip() or os.path.join(
            HERE, "vosk-model-small-en-us-0.15"
        )
        threading.Thread(
            target=voice_thread,
            args=(voice_q, action_q, stop, wake_word_holder, model_dir,
                  bool(cfg.get("voice_debug"))),
            daemon=True,
            name="voice-commands",
        ).start()
    else:
        voice_q = None

    if cfg.get("mouse_circle_gesture", True):
        threading.Thread(
            target=mouse_gesture_thread,
            args=(action_q, stop, str(cfg.get("mouse_gesture_button") or "right").lower()),
            daemon=True,
            name="mouse-gesture",
        ).start()

    ptt = PushToTalk()
    ptt_key_name = str(cfg.get("push_to_talk_key") or "").strip().lower()
    if ptt_key_name in PTT_VK:
        threading.Thread(
            target=ptt_thread,
            args=(action_q, stop, PTT_VK[ptt_key_name], ptt_key_name.replace("_", " ")),
            daemon=True,
            name="push-to-talk",
        ).start()
    elif ptt_key_name:
        log.warning("unknown push_to_talk_key %r (use one of %s or empty)",
                    ptt_key_name, ", ".join(sorted(PTT_VK)))

    if cfg.get("mute_on_startup") and not dry_run:
        n = controller.force_mute()
        log.info("muted on startup (%d mic(s))" if n else "mute-on-startup: no active mic yet", n)

    chunk_q: queue.Queue = queue.Queue(maxsize=400)
    stream = None
    resampler = None
    frame_parts: list = []
    frame_buffered = 0
    last_poll = 0.0
    last_stream_try = 0.0
    current_device_key = None

    def persist_config(key, value) -> None:
        if not config_path:
            return
        try:
            on_disk = json.load(open(config_path, encoding="utf-8"))
        except Exception:
            on_disk = {}
        on_disk[key] = value
        try:
            with open(config_path, "w", encoding="utf-8") as fh:
                json.dump(on_disk, fh, indent=2)
        except OSError as exc:
            log.warning("could not save %s to config: %s", key, exc)

    log.info("started: auto-mute after %.0fs without speech (enabled=%s, dry_run=%s)",
             cfg["silence_seconds"], controller.enabled, dry_run)
    try:
        while not stop.is_set():
            now = time.monotonic()

            # Double-click on the corner icon toggles the mic.
            if os.path.exists(toggle_request_file):
                try:
                    os.remove(toggle_request_file)
                except OSError:
                    pass
                if controller.is_muted is None:
                    log.info("icon double-click: no active microphone to toggle")
                elif controller.is_muted:
                    log.info("icon double-click: unmuting all microphones")
                    controller.force_unmute(now)
                else:
                    log.info("icon double-click: muting all microphones")
                    controller.force_mute()

            # Hotkeys / push-to-talk events.
            while True:
                try:
                    action = action_q.get_nowait()
                except queue.Empty:
                    break
                if action == "mute":
                    log.info("hotkey Alt+Z: muting all microphones")
                    controller.force_mute()
                elif action == "unmute":
                    log.info("hotkey Alt+Q: unmuting all microphones")
                    ptt.hotkey_unmute()
                    controller.force_unmute(now)
                elif action in ("sec_up", "sec_down"):
                    delta = 1 if action == "sec_up" else -1
                    new_seconds = max(1, min(120, int(controller.silence_seconds) + delta))
                    controller.silence_seconds = float(new_seconds)
                    cfg["silence_seconds"] = new_seconds
                    persist_config("silence_seconds", new_seconds)
                    log.info("auto-mute delay set to %ss (hotkey)", new_seconds)
                elif action == "gesture_circle":
                    if controller.is_muted is None:
                        log.info("mouse circle: no active microphone to toggle")
                    elif controller.is_muted:
                        log.info("mouse circle gesture: unmuting all microphones")
                        controller.force_unmute(now)
                    else:
                        log.info("mouse circle gesture: muting all microphones")
                        controller.force_mute()
                elif action == "voice_wake":
                    controller.detector.reset(now)
                    log.info("voice command %r heard -- staying live (timer reset)",
                             wake_word_holder[0])
                elif action == "voice_mute":
                    log.info("voice command %r + mute -- muting all microphones",
                             wake_word_holder[0])
                    controller.force_mute()
                elif action == "ptt_down":
                    if ptt.press(controller.is_muted) == "unmute":
                        log.info("push-to-talk: key held -- mic live")
                        controller.force_unmute(now)
                elif action == "ptt_combo":
                    ptt.other_key()
                elif action == "ptt_up":
                    outcome = ptt.release()
                    if outcome == "mute":
                        log.info("push-to-talk: released -- mic muted")
                        controller.detector.reset(now)
                        controller.force_mute()
                    elif outcome == "restore_mute":
                        log.info("push-to-talk: shortcut combo -- restoring muted")
                        controller.force_mute()
                    elif outcome == "stay_live":
                        log.info("push-to-talk: combo/hotkey -- staying live")

            # Poll Windows mute state (catches Silence hotkeys etc.).
            if now - last_poll >= float(cfg.get("poll_seconds", 0.5)):
                last_poll = now
                transition = controller.observe_mute_state(now)
                if transition == "external_unmute":
                    log.info("mic live again -- countdown restarted")
                elif transition == "external_mute":
                    log.info("mic muted (Silence/hotkey/Windows)")
                # Seconds change requested from the icon menu
                # (presets or typed custom value): apply + persist.
                if os.path.exists(seconds_request_file):
                    try:
                        with open(seconds_request_file, encoding="utf-8") as fh:
                            requested = int(json.load(fh)["seconds"])
                        requested = max(1, min(120, requested))
                        controller.silence_seconds = float(requested)
                        cfg["silence_seconds"] = requested
                        controller.detector.reset(now)
                        persist_config("silence_seconds", requested)
                        log.info("auto-mute delay set to %ss (from icon menu)", requested)
                    except Exception as exc:
                        log.warning("bad seconds request ignored: %s", exc)
                    try:
                        os.remove(seconds_request_file)
                    except OSError:
                        pass
                # Wake-word change requested from the icon menu.
                if os.path.exists(wakeword_request_file):
                    try:
                        from voice_commands import sanitize_wake_word

                        with open(wakeword_request_file, encoding="utf-8") as fh:
                            word = sanitize_wake_word(json.load(fh).get("word"))
                        if word:
                            wake_word_holder[0] = word
                            cfg["wake_word"] = word
                            persist_config("wake_word", word)
                            log.info("wake word set to %r (from icon menu)", word)
                        else:
                            log.warning("bad wake-word request ignored")
                    except Exception as exc:
                        log.warning("bad wake-word request ignored: %s", exc)
                    try:
                        os.remove(wakeword_request_file)
                    except OSError:
                        pass
                if ptt.active:
                    controller.detector.reset(now)  # spoken hold: never auto-mute mid-hold
                elif controller.tick(now) == "auto_muted":
                    log.info("no speech for %.0fs -- muted all microphones", cfg["silence_seconds"])
                write_overlay_state(now)
                if overlay_proc is not None and os.path.exists(overlay_quit_file):
                    log.info("quit requested from the status icon")
                    stop.set()

            # (Re)open the mic stream when Windows has an active mic.
            if stream is None and backend.active_capture_count() > 0 \
                    and now - last_stream_try >= 2.0:
                last_stream_try = now
                for idx, info in resolve_input_candidates(cfg):
                    try:
                        stream, rate = open_stream(idx, info, chunk_q)
                        resampler = LinearResampler(rate)
                        current_device_key = (idx, info["name"], rate)
                        detector.reset(now)
                        frame_parts, frame_buffered = [], 0
                        break
                    except Exception as exc:
                        log.warning("mic %r not openable yet (%s); trying next",
                                    info.get("name"), exc)
                        stream = None

            # Drain audio and classify.
            if stream is not None:
                got_any = False
                while True:
                    try:
                        ts, chunk = chunk_q.get_nowait()
                    except queue.Empty:
                        break
                    got_any = True
                    frame_parts.append(resampler.process(chunk))
                    frame_buffered += frame_parts[-1].size
                    if voice_q is not None and frame_parts[-1].size:
                        piece = np.array(frame_parts[-1], dtype="float32", copy=True)
                        try:
                            voice_q.put_nowait((ts, piece))
                        except queue.Full:
                            try:
                                voice_q.get_nowait()
                            except queue.Empty:
                                pass
                            try:
                                voice_q.put_nowait((ts, piece))
                            except queue.Full:
                                pass
                    while frame_buffered >= FRAME_SAMPLES:
                        data = np.concatenate(frame_parts) if len(frame_parts) > 1 else frame_parts[0]
                        frame = data[:FRAME_SAMPLES]
                        rest = data[FRAME_SAMPLES:]
                        frame_parts = [rest] if rest.size else []
                        frame_buffered = int(rest.size)
                        if controller.feed_frame(frame, ts):
                            controller.detector.last_speech_at = ts
                if not got_any:
                    time.sleep(0.05)
            else:
                time.sleep(0.2)
    except KeyboardInterrupt:
        log.info("stopping (Ctrl+C)")
    finally:
        stop.set()
        if stream is not None:
            try:
                stream.stop(); stream.close()
            except Exception:
                pass
        if overlay_proc is not None:
            try:
                overlay_proc.terminate()
            except Exception:
                pass
        for stale in (overlay_quit_file, overlay_state_file, seconds_request_file,
                      wakeword_request_file, toggle_request_file):
            try:
                os.remove(stale)
            except OSError:
                pass
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Speech-based auto-mute companion for Silence")
    parser.add_argument("--config", default=os.path.join(HERE, "config.json"))
    parser.add_argument("--dry-run", action="store_true", help="never actually mute; log intent")
    parser.add_argument("--check-devices", action="store_true", help="list mics and probe one")
    parser.add_argument("--probe-seconds", type=float, default=3.0)
    parser.add_argument("--no-overlay", action="store_true")
    args = parser.parse_args(argv)

    cfg = load_config(args.config)
    log_path = os.path.join(HERE, "speech_automute.log")
    setup_logging(log_path)

    if args.check_devices:
        return check_devices(cfg, args.probe_seconds)

    if not acquire_singleton():
        log.error("another copy is already running; exiting")
        return 2
    if args.no_overlay:
        cfg["overlay_enabled"] = False
    dry_run = bool(args.dry_run or cfg.get("dry_run"))
    return run(cfg, dry_run, args.config)


if __name__ == "__main__":
    raise SystemExit(main())

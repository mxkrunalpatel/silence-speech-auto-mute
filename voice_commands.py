"""Voice commands while the mic is live ("Delta" keeps you live).

Honest scope: this only works while the mic is *live*. When the
endpoint is muted, Windows sends silence to every app including
us, so no wake word can be heard from the muted state -- unmuting
from muted stays Alt+Q / hold-Alt. While live, saying the wake
word resets the no-speech countdown (you stay on air), and
"<wake word> mute" mutes immediately.

Recognition is offline (Vosk small English model, downloaded once
to ./vosk-model-small-en-us-0.15). Nothing leaves the PC. If Vosk
or the model is unavailable, the thread logs once and exits --
everything else keeps working.
"""

from __future__ import annotations

import logging
import os
import queue
import re
import threading
import time

log = logging.getLogger("speech_automute.voice")

HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_URL = "https://alphacephei.com/vosk/models/vosk-model-small-en-us-0.15.zip"
DEFAULT_MODEL_DIR = os.path.join(HERE, "vosk-model-small-en-us-0.15")
DEBOUNCE_SECONDS = 2.5


def sanitize_wake_word(value) -> str | None:
    """First alphabetic token, lowercased, or None if unusable."""
    if not value:
        return None
    match = re.search(r"[a-z][a-z'-]*", str(value).lower())
    return match.group(0) if match else None


def voice_command_action(text: str, wake_word: str) -> str | None:
    """Map recognised text to 'wake' / 'mute' / None.

    "<wake> mute ..." (mute within the next two words) wins;
    the wake word anywhere else means "stay live".
    """
    wake = sanitize_wake_word(wake_word)
    if not wake or not text:
        return None
    words = re.findall(r"[a-z']+", text.lower())
    if wake not in words:
        return None
    idx = words.index(wake)
    if "mute" in words[idx + 1 : idx + 3]:
        return "mute"
    return "wake"


def ensure_model(model_dir: str) -> bool:
    if os.path.isdir(model_dir):
        return True
    zip_path = model_dir + ".zip"
    try:
        import urllib.request
        import zipfile

        log.info("downloading offline speech model (one-time, ~40 MB)...")
        urllib.request.urlretrieve(MODEL_URL, zip_path)
        with zipfile.ZipFile(zip_path) as zf:
            zf.extractall(HERE)
        log.info("speech model ready")
        return os.path.isdir(model_dir)
    except Exception as exc:
        log.warning("speech model unavailable (%s); voice commands disabled", exc)
        return False


def _grammar_recognizer(KaldiRecognizer, model, wake_word: str):
    """Recognizer biased to just our phrases (+ unknown).

    Free-form decoding often misses a single wake word in noise;
    constraining the grammar to "<word>" / "<word> mute" makes the
    small model listen specifically for them.
    """
    import json

    grammar = json.dumps([f"{wake_word} mute", wake_word, "[unk]"])
    return KaldiRecognizer(model, 16000, grammar)


def voice_thread(
    chunk_q: "queue.Queue",
    action_q: "queue.Queue",
    stop: threading.Event,
    wake_word_holder: list,
    model_dir: str = DEFAULT_MODEL_DIR,
    debug: bool = False,
) -> None:
    """Feed 16 kHz mono chunks to Vosk; post wake/mute events."""
    try:
        from vosk import KaldiRecognizer, Model, SetLogLevel
    except Exception as exc:
        log.warning("vosk not installed (%s); voice commands disabled", exc)
        return
    if not ensure_model(model_dir):
        return
    try:
        SetLogLevel(-1)
        model = Model(model_dir)
        grammar_word = wake_word_holder[0]
        recognizer = _grammar_recognizer(KaldiRecognizer, model, grammar_word)
    except Exception as exc:
        log.warning("could not start speech recognizer (%s); voice commands disabled", exc)
        return
    log.info("voice commands on (wake word: %r)", wake_word_holder[0])

    import json

    import numpy as np

    last_posted: dict[str, float] = {}
    last_debug_text = ""
    while not stop.is_set():
        try:
            _ts, samples = chunk_q.get(timeout=0.25)
        except queue.Empty:
            continue
        if wake_word_holder[0] != grammar_word:
            grammar_word = wake_word_holder[0]
            try:
                recognizer = _grammar_recognizer(KaldiRecognizer, model, grammar_word)
            except Exception as exc:
                log.warning("could not rebuild recognizer for %r (%s)", grammar_word, exc)
                return
        pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2").tobytes()
        if not pcm:
            continue
        action = None
        try:
            if recognizer.AcceptWaveform(pcm):
                text = json.loads(recognizer.Result()).get("text", "")
            else:
                text = json.loads(recognizer.PartialResult()).get("partial", "")
            if text:
                if debug and text != last_debug_text:
                    last_debug_text = text
                    log.info("voice heard: %r", text)
                action = voice_command_action(text, wake_word_holder[0])
        except Exception as exc:
            log.warning("speech recognizer error (%s); voice commands stopping", exc)
            return
        if action:
            now = time.monotonic()
            # Debounce repeats of the same command (partials stream
            # the same word many times), but never swallow a
            # different command: "delta" then "delta mute" must mute.
            if now - last_posted.get(action, 0.0) >= DEBOUNCE_SECONDS:
                last_posted[action] = now
                action_q.put("voice_wake" if action == "wake" else "voice_mute")

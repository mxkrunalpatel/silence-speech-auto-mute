# Speech Auto-Mute (companion for Silence!)

**Auto-mute all your microphones after 5 seconds of nobody speaking.
Typing and keyboard noise do not count as speaking.**

Silence! already mutes microphones for you with hotkeys and can
auto-mute after keyboard/mouse *inactivity* — but that means typing
keeps your mic open. This companion adds the missing rule: it
listens for actual *speech*, and mutes every microphone in Windows
when the talking stops, even if you keep typing.

```
you talk ──► mic stays live
you stop, keep typing ──► 5 s later: ALL mics muted (every app)
Alt+Q (Silence hotkey) ──► live again, countdown restarts
```

## How it tells speech from keyboard noise

A volume meter cannot: key clicks are loud. So each 25 ms of audio
is checked for the things voiced speech has and clicks don't:

1. **Periodicity** — voiced speech repeats at your pitch (60–400 Hz).
   Measured by correlating the frame with a pitch-shifted copy of
   itself. Clicks and fan noise score near zero; vowels score high.
2. **Little energy above 5 kHz** — clicks are broadband bursts with
   heavy high-frequency energy; speech is mostly below that.
3. **Sustained** — one lucky frame never counts. Speech only resets
   the timer when several voiced frames land in a 200 ms window.
4. **Above the room** — an adaptive noise floor means fans/room tone
   don't count, and quiet speech still registers.

The same detector logic is also being added to Silence itself
(Rust) — see the PR linked from this repo's issues/PRs when ready.

## Controls

| Key | Action | Provided by |
|---|---|---|
| `Alt+Z` | Mute all microphones | Silence (Settings → Hotkeys → "Mute microphone", target *All microphones*) |
| `Alt+Q` | Unmute all microphones | Silence (Settings → Hotkeys → "Unmute microphone", target *All microphones*) |
| `Ctrl+Alt+M` | Toggle | Silence default (if configured) |
| **hold `Left Alt`** | **Push-to-talk: mic live while held, muted on release** | Companion (`push_to_talk_key` in config; change the key or set `""` to disable) |
| `Ctrl+Alt+↑` / `↓` | Delay +1s / −1s (saved instantly) | Companion hotkeys (with `enable_hotkeys`) |
| Double-click corner icon | Toggle mute/unmute | Left double-click, or double right-click (single right-click still opens the menu) |
| **Hold right mouse button + draw a circle, release** | **Toggle mute/unmute (mouse gesture, anywhere)** | Companion mouse hook (`mouse_circle_gesture`; button configurable to `middle`). The app still receives the drag — only a completed circle toggles |

Push-to-talk notes: the key is never swallowed, so shortcuts like
Alt+Tab still work — if you press another key while holding it, the
release restores whatever state you had before (or stays live if
you used Alt+Q). While held, the speech auto-mute timer is paused.

One honest limitation: after auto-mute it cannot auto-*unmute* when
you start talking again. Windows mutes the microphone endpoint
itself, so while muted there is no audio left to listen to — in
every app. That's why unmuting is a hotkey press. (Auto-unmute would
need a virtual microphone in the middle; possible future work.)
Hold-to-talk (above) is usually the better answer.

**Voice commands while live:** say the wake word (default
**"Delta"**, changeable via the icon menu → *Wake word…*) and the
no-speech countdown resets — you stay live. Say **"Delta mute"**
to mute by voice. Offline recognition (Vosk small model,
auto-downloaded once); nothing leaves the PC. As explained above,
this only works while the mic is already live.

## Corner status icon

A small always-on-top icon shows the state at a glance:

- **Green `MIC LIVE · mute in Ns`** — mic open, countdown running
- **Red `MIC MUTED`** — all mics muted
- **Grey `NO MIC`** — Windows has no active microphone

Right-click it for the menu: **Auto-mute after silence** lets you
pick a preset (3–60s) or **Custom seconds…** to type any value
1–120 — it applies immediately and is saved to `config.json`.
Quickest ways to change it: **mouse-wheel on the icon** (up =
longer, down = shorter, one notch = ±5s, Shift = fine ±1s) or
**Ctrl+Alt+↑ / ↓** (±1s).
The same menu changes size (Small/Medium/Large, or mouse-wheel),
corner position, opacity, and click-through. Drag it anywhere with
the left mouse button. Hide it from the same menu (the app keeps
running).

> Silence also has an overlay (Settings → Overlay). Use one or the
> other — running both shows two icons doing the same job.

## Install (starts with Windows)

Requires Windows 10/11, Python 3.10+, and
[Silence!](https://github.com/vertopolkaLF/silence) for its hotkeys —
unless `enable_hotkeys` is on, in which case the companion owns
Alt+Z/Alt+Q itself (the setup currently used on the test PC, where
Silence's mute verification fails on Bluetooth hands-free mics).

```powershell
.\install.ps1      # creates config.json if needed, task "SpeechAutoMute", starts now
.\uninstall.ps1    # removes the task and stops the companion (Silence untouched)
```

The task runs `pythonw` at every logon for your user — no admin
needed, no window on screen. Log file: `speech_automute.log` next
to the script.

## Try it / check your mic

```powershell
python speech_automute.py --check-devices   # lists mics, probes one for 3 s (talk/type!)
python speech_automute.py --dry-run         # runs for real but never mutes; logs intent
python speech_automute.py                   # normal console run
```

`--check-devices` is the best first test: talk, then just type, and
watch what it recognises. Typing alone should produce no "speech!".

## Settings (`config.json`)

| Key | Default | Meaning |
|---|---|---|
| `silence_seconds` | `5` | Seconds without speech before muting (1–120) |
| `enabled` | `true` | Master on/off |
| `input_device_contains` | `""` | Listen to a specific mic by part of its name (empty = Windows default) |
| `mute_on_startup` | `false` | Mute as soon as the companion starts (Silence has its own version of this too) |
| `overlay_enabled` / `overlay_scale` | `true` / `1.0` | Corner icon on/off and size |
| `enable_hotkeys` | `false` | Companion's own Alt+Z/Alt+Q. Leave off unless you run without Silence — Silence already owns these keys |
| `push_to_talk_key` | `"left_alt"` | Hold-to-talk key: `left_alt`, `right_alt`, `left_ctrl`, `right_ctrl`, `left_shift`, `right_shift`, `caps_lock`, `space`, or `""` to disable |
| `voice_commands` / `wake_word` | `true` / `"delta"` | Say the wake word while live to reset the timer; `"<word> mute"` mutes. Change the word from the icon menu (*Wake word…*) |
| `mouse_circle_gesture` / `mouse_gesture_button` | `true` / `"right"` | Hold the button and draw a circle anywhere to toggle mute |
| `dry_run` | `false` | Log instead of muting |

## Tests

```powershell
python -m unittest discover -s tests -v
```

Synthetic-signal tests (no mic needed) cover: speech counts, typing
doesn't, steady noise doesn't, speech+typing still counts as
speech, soft speech still counts, the 5-second rule, external
unmute restarting the countdown, and 44.1 kHz → 16 kHz resampling.

## Privacy

Audio is analysed in memory frame-by-frame and discarded. Nothing
is recorded, stored, or sent anywhere. The only file written is the
text log.

## License

Apache-2.0, same as Silence.

# Status — Speech Auto-Mute companion

Last updated: 2026-12-11 (evening session)

## What works now

- **Decision brain (tested):** detects real speech vs keyboard clicks,
  fan/room noise, and silence. Typing never resets the timer; talking
  does — even while typing at the same time. 16 automated tests pass
  (`python -m unittest discover -s tests -v`).
- **5-second rule (tested):** mic live + no speech for `silence_seconds`
  (default 5, in `config.json`) → mutes **all** active Windows
  microphones. All-mics mute uses the same Windows endpoints Silence uses.
- **Hotkeys:** `Alt+Z` = mute all, `Alt+Q` = unmute all. These already
  existed in the user's Silence config (`__all_microphones__` target),
  so the companion deliberately does not register them again (config
  option `enable_hotkeys` exists for running without Silence).
  **Update (Dec 14):** Silence's same-activation mute verification
  falsely fails on Bluetooth hands-free mics (AirPods), flashing
  "Couldn't mute microphone" on every press — upstream fix is PR
  vertopolkaLF/silence#80. Until that releases, this PC runs the
  companion as control layer: Silence hotkeys cleared + its speech
  timer off, companion `enable_hotkeys=true` owns Alt+Z/Alt+Q.
  **Push-to-talk:** hold Left Alt = live, release = muted (combo
  detection restores prior state; auto-mute paused while held).
  **Icon menu seconds:** right-click icon → Auto-mute after silence
  → presets or Custom… typed seconds (1–120), applied immediately
  and persisted to config.json. Both verified live on Yealink/AirPods.
  **Voice commands (while live only):** say the wake word (default
  "delta", changeable via icon menu → Wake word…) to reset the
  timer; "<word> mute" mutes by voice. Offline Vosk small model
  (auto-downloaded once, ~40 MB). Cannot wake from endpoint-muted
  state (Windows sends silence) — Alt+Q / hold-Alt remain the
  unmute path. Verified with recorded speech through the real
  recognizer thread (wake + mute events) and live request switching.
  Recognition is grammar-constrained to "<word>"/"<word> mute"
  (free-form small model missed the user's real voice; grammar
  version heard the user say "delta" repeatedly). Quick delay
  adjust: mouse wheel on icon (±1s, Shift ±5s) and Ctrl+Alt+↑/↓.
  Mouse circle gesture: hold right button + draw a circle anywhere
  (hook never swallows events) toggles mute on release. Verified
  live with a synthetic drawn circle toggling the headset mute.
  Double-click icon (left or right) toggles mute; single right-click
  menu delayed 400ms so double-right-click can cancel it. Overlay
  anchored to the primary monitor (virtual-desktop coords had put
  it on a secondary monitor, mostly off-screen).
- **Auto-start on PC:** `install.ps1` created scheduled task
  `SpeechAutoMute` (at logon, hidden `pythonw`) and started it.
  Silence itself was already set to launch on startup.
  Remove with `.\uninstall.ps1`.
- **Corner icon:** always-on-top status box, top-right by default.
  Green LIVE with countdown / red MUTED / grey NO MIC. Right-click:
  size, corner position, opacity, click-through, hide. Drag to move,
  mouse-wheel to resize. Verified on screen with a screenshot.
  Implementation note: the icon runs as its own small process — a Tk
  thread inside the background task created its window but never
  painted it on this PC (caught by screenshot, fixed, re-verified
  under the scheduled task: icon shows "NO MIC" while no mic active).
  Note: Silence's own overlay also exists — use one, not both.
- **Safety:** `--dry-run` logs instead of muting. No mic plugged in /
  no Windows default mic = app idles quietly and retries (verified:
  this PC currently has **no active Windows capture endpoint**).
  Nothing is recorded; audio is analysed in memory only.

## What's broken / not yet proven on this PC

- **Live-mic test pending:** this PC currently shows no active/default
  microphone in Windows, so the full chain (talk → stop → real mute)
  could not be proven against a real device here. The Realtek mic
  opens via PortAudio but returns digital silence while inactive.
  → Next step for the user: enable/select a mic in Windows Settings →
  Sound → Input, then run `python speech_automute.py --check-devices`
  (talk, then just type) and watch the log.
- **No auto-unmute on speech (by design):** once Windows endpoint-mute
  is on, there is no audio to listen to, so unmute stays on Alt+Q.
  Auto-unmute would need a virtual mic (e.g. VB-CABLE style) — possible
  future work, not built.

## Decisions made

- Built BOTH: this companion (works today, Python) **and** a fork of
  Silence with the same feature in Rust (branch + PR, see below).
- Speech detection = periodicity + HF-energy + sustained-window +
  adaptive noise floor. Not a volume gate, not an ML model (keeps the
  Rust port dependency-free and explainable).
- Companion never fights Silence: Silence owns hotkeys/sounds/overlay
  settings; companion owns the speech countdown and mutes the same
  endpoints. Existing Silence inactivity auto-mute (1 min) can stay —
  the 5 s speech rule simply fires first while you talk/type.
- Whispering mostly won't count as speech (unvoiced) — normal voice will.

## Silence fork (Rust) — PR open, CI awaiting maintainer approval

- Fork: `mxkrunalpatel/silence`, branch `feat/speech-silence-auto-mute`.
- Adds Auto-Mute settings "Mute after 5 s without speech" (seconds
  adjustable 1–120), WASAPI listening thread, same classifier in Rust
  with unit tests. Start-with-Windows and the adjustable always-on-top
  overlay already exist in Silence, so the PR reuses them.
- **Upstream PR: https://github.com/vertopolkaLF/silence/pull/78**
  Its build workflow sits in "action required" — fork PRs need a
  maintainer to approve the Actions run before it compiles there.
  Locally verified: Rust detector unit tests **5/5 pass** (run via a
  GNU-target standalone build: speech confirms, clicks never confirm,
  silence times out, speech+typing confirms, resampler correct).
  A full `cargo check` on this PC is blocked by Windows Smart App
  Control (error 4551 on unsigned build-script binaries) — hundreds
  of deps compiled fine before the policy stopped it; that is an
  environment limit, so the full-app compile is CI's job upstream.
- Companion repo PR (this project) was merged:
  https://github.com/mxkrunalpatel/silence-speech-auto-mute/pull/1

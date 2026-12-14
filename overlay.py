"""Always-on-top corner mic-status icon for Speech Auto-Mute.

Deliberately boring: a fixed-size label -- no animation, no
pulsing, no moving. Only the countdown digit changes, once a
second, inside a box that never moves or resizes.

  green  "MIC LIVE · 5s" -- microphones open, seconds until the
                            speech auto-mute fires if nobody talks
  red    "MIC MUTED"     -- all microphones muted
  grey   "NO MIC"        -- no active microphone found

Right-click for size (Small/Medium/Large), corner position,
opacity, click-through, or hide. Drag with the left mouse button.
Mouse wheel on the icon adjusts the delay (±5s per notch,
Shift = fine ±1s).

Silence itself also has an overlay (Settings -> Overlay) with a
pulsing halo animation; on the test PC that overlay is disabled
and this static one is the single indicator. Use one, not both.
"""

from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("speech_automute.overlay")

# Opacity cycle values for the right-click menu.
OPACITIES = [1.0, 0.85, 0.7, 0.5]
SIZES = {"Small": 0.75, "Medium": 1.0, "Large": 1.45}


class StatusOverlay:
    """Tk overlay running in its own thread.

    `get_status` is called with no arguments and must return a dict:
        {"state": "live"|"muted"|"unknown", "countdown": float|None}
    Callbacks (all optional): on_hide(), on_quit()
    """

    def __init__(self, get_status, scale: float = 1.0, on_hide=None, on_quit=None,
                 on_seconds_request=None, on_wake_word_request=None,
                 on_toggle_request=None):
        self._get_status = get_status
        self._scale = float(scale)
        self._on_hide = on_hide
        self._on_quit = on_quit
        self._on_seconds_request = on_seconds_request
        self._on_wake_word_request = on_wake_word_request
        self._on_toggle_request = on_toggle_request
        self._thread: threading.Thread | None = None
        self._quit_requested = threading.Event()
        self._root = None

    # -- lifecycle ---------------------------------------------------
    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="overlay", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._quit_requested.set()
        root = self._root
        if root is not None:
            try:
                root.after(0, root.destroy)
            except Exception:
                pass

    # -- Tk body (own thread) ---------------------------------------
    def _run(self) -> None:
        try:
            import tkinter as tk
        except Exception as exc:  # pragma: no cover - Tk missing
            log.warning("overlay unavailable (no Tk): %s", exc)
            return

        root = tk.Tk()
        self._root = root
        root.title("Speech Auto-Mute status")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.configure(bg="#111111")

        scale = [self._scale]
        opacity = [1.0]
        click_through = [False]
        drag_offset = [0, 0]
        hidden = [False]

        label = tk.Label(
            root, text="…", font=("Segoe UI", 13, "bold"),
            fg="#ffffff", bg="#111111",
        )
        label.pack(fill="both", expand=True)

        def window_size() -> tuple[int, int]:
            s = scale[0]
            return int(round(215 * s)), int(round(50 * s))

        def apply_scale() -> None:
            s = scale[0]
            label.config(font=("Segoe UI", max(9, int(round(13 * s))), "bold"))
            w, h = window_size()
            root.minsize(w, h)
            root.maxsize(w, h)
            root.update_idletasks()
            if anchor[0]:
                place(anchor[0])
            else:
                root.geometry(f"{w}x{h}+{root.winfo_rootx()}+{root.winfo_rooty()}")

        # Corner the window is anchored to ("top-right" initially).
        # Dragging sets this to None: the user owns the position then.
        anchor = ["top-right"]

        def primary_rect() -> tuple[int, int, int, int]:
            # Tk's screenwidth/height span the whole virtual desktop,
            # which put the icon on a secondary monitor (mostly
            # off-screen) when one sits above/right of the primary.
            try:
                import ctypes

                user32 = ctypes.windll.user32

                class RECT(ctypes.Structure):
                    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

                class MONITORINFO(ctypes.Structure):
                    _fields_ = [("cbSize", ctypes.c_ulong), ("rcMonitor", RECT),
                                ("rcWork", RECT), ("dwFlags", ctypes.c_ulong)]

                user32.MonitorFromWindow.restype = ctypes.c_void_p
                hmon = user32.MonitorFromWindow(root.winfo_id(), 1)  # MONITOR_DEFAULTTOPRIMARY
                info = MONITORINFO()
                info.cbSize = ctypes.sizeof(info)
                if hmon and user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                    r = info.rcMonitor
                    return r.left, r.top, r.right, r.bottom
            except Exception:
                pass
            return 0, 0, root.winfo_screenwidth(), root.winfo_screenheight()

        def place(corner: str) -> None:
            anchor[0] = corner
            w, h = window_size()
            left, top, right, bottom = primary_rect()
            margin = 12
            x = left + margin if "left" in corner else right - w - margin
            y = top + margin if "top" in corner else bottom - h - margin
            root.geometry(f"{w}x{h}+{x}+{y}")

        def set_click_through(on: bool) -> None:
            click_through[0] = on
            try:
                import ctypes

                hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
                if not hwnd:
                    hwnd = root.winfo_id()
                GWL_EXSTYLE, WS_EX_LAYERED, WS_EX_TRANSPARENT = -20, 0x80000, 0x20
                style = ctypes.windll.user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
                if on:
                    style |= WS_EX_LAYERED | WS_EX_TRANSPARENT
                else:
                    style &= ~WS_EX_TRANSPARENT
                ctypes.windll.user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style)
            except Exception as exc:
                log.warning("click-through toggle failed: %s", exc)

        def do_hide() -> None:
            hidden[0] = True
            root.withdraw()
            if self._on_hide:
                self._on_hide()

        def do_quit() -> None:
            self._quit_requested.set()
            if self._on_quit:
                self._on_quit()
            root.destroy()

        current_seconds = [5]
        current_wake = ["delta"]

        def request_seconds(value) -> None:
            if self._on_seconds_request is not None:
                self._on_seconds_request(int(value))

        def ask_custom_seconds() -> None:
            from tkinter import simpledialog

            value = simpledialog.askinteger(
                "Auto-mute delay",
                "Mute after no speech for (seconds, 1-120):",
                initialvalue=int(current_seconds[0]),
                minvalue=1,
                maxvalue=120,
                parent=root,
            )
            if value is not None:
                request_seconds(value)

        menu = tk.Menu(root, tearoff=0)
        delay_menu = tk.Menu(menu, tearoff=0)
        for preset in (3, 5, 10, 15, 30, 60):
            delay_menu.add_command(
                label=f"{preset} seconds",
                command=lambda v=preset: request_seconds(v),
            )
        delay_menu.add_separator()
        delay_menu.add_command(label="Custom seconds...", command=ask_custom_seconds)
        menu.add_cascade(label="Auto-mute after silence", menu=delay_menu)

        def ask_wake_word() -> None:
            from tkinter import simpledialog

            value = simpledialog.askstring(
                "Wake word",
                "Say this word while the mic is live to stay live\n"
                "('<word> mute' mutes). Single word:",
                initialvalue=current_wake[0],
                parent=root,
            )
            if value and self._on_wake_word_request is not None:
                self._on_wake_word_request(value)

        menu.add_command(label="Wake word...", command=ask_wake_word)
        size_menu = tk.Menu(menu, tearoff=0)
        for name, val in SIZES.items():
            size_menu.add_command(
                label=name,
                command=lambda v=val: (scale.__setitem__(0, v), apply_scale()),
            )
        menu.add_cascade(label="Size", menu=size_menu)
        pos_menu = tk.Menu(menu, tearoff=0)
        for corner in ("Top-right", "Top-left", "Bottom-right", "Bottom-left"):
            pos_menu.add_command(
                label=corner, command=lambda c=corner: place(c.lower())
            )
        menu.add_cascade(label="Move to corner", menu=pos_menu)
        menu.add_command(
            label="Opacity: cycle",
            command=lambda: (
                opacity.__setitem__(
                    0, OPACITIES[(OPACITIES.index(opacity[0]) + 1) % len(OPACITIES)]
                ),
                root.attributes("-alpha", opacity[0]),
            ),
        )
        menu.add_command(label="Click-through: toggle",
                         command=lambda: set_click_through(not click_through[0]))

        last_toggle_request = [0.0]

        def request_toggle() -> None:
            # Tk delivers clicks on the label via both the label and
            # toplevel bindtags, so one physical double-click can
            # fire twice microseconds apart. Debounce: one physical
            # double-click must toggle exactly once.
            now = time.monotonic()
            if now - last_toggle_request[0] < 0.4:
                return
            last_toggle_request[0] = now
            if self._on_toggle_request is not None:
                self._on_toggle_request()

        menu.add_command(label="Toggle mute (or double-click icon)",
                         command=request_toggle)
        menu.add_separator()
        menu.add_command(label="Hide icon (app keeps running)", command=do_hide)
        menu.add_command(label="Quit Speech Auto-Mute", command=do_quit)

        def on_button1(event):
            if not click_through[0]:
                drag_offset[0] = event.x
                drag_offset[1] = event.y

        def on_motion(event):
            if click_through[0]:
                return
            anchor[0] = None  # user dragged it; stop corner-snapping
            x = root.winfo_rootx() + event.x - drag_offset[0]
            y = root.winfo_rooty() + event.y - drag_offset[1]
            root.geometry(f"+{x}+{y}")

        # Single right-click opens the menu (after a short delay so a
        # second right-click can mean "toggle" instead of the menu).
        last_right_click = [0.0]
        pending_menu = [None]
        menu_pos = [(0, 0)]

        def show_menu() -> None:
            pending_menu[0] = None
            try:
                menu.tk_popup(menu_pos[0][0], menu_pos[0][1])
            finally:
                menu.grab_release()

        def on_button3(event):
            if click_through[0]:
                return
            now = time.monotonic()
            if now - last_right_click[0] < 0.03:
                return  # duplicate delivery (label + toplevel bindtags)
            if now - last_right_click[0] < 0.45:
                if pending_menu[0] is not None:
                    root.after_cancel(pending_menu[0])
                    pending_menu[0] = None
                last_right_click[0] = 0.0
                request_toggle()
                return
            last_right_click[0] = now
            menu_pos[0] = (event.x_root, event.y_root)
            pending_menu[0] = root.after(400, show_menu)

        last_wheel = [0.0]

        def on_wheel(event):
            # Mouse wheel on the icon = quick delay adjust:
            # one notch = ±5s; Shift+wheel = fine ±1s.
            # Icon size still lives in the Size menu.
            if click_through[0]:
                return
            now = time.monotonic()
            if now - last_wheel[0] < 0.05:
                return  # duplicate delivery (label + toplevel bindtags)
            last_wheel[0] = now
            by = 1 if event.state & 0x0001 else 5
            delta = by if event.delta > 0 else -by
            new_value = max(1, min(120, int(current_seconds[0]) + delta))
            current_seconds[0] = new_value  # optimistic: rapid notches stack
            request_seconds(new_value)

        for widget in (root, label):
            widget.bind("<Button-1>", on_button1)
            widget.bind("<B1-Motion>", on_motion)
            widget.bind("<Button-3>", on_button3)
            widget.bind("<MouseWheel>", on_wheel)
            widget.bind("<Double-Button-1>",
                        lambda e: None if click_through[0] else request_toggle())

        last_shown = [None]

        def refresh() -> None:
            # Fixed-size window: only the text inside can change.
            # The live countdown digit updates once a second (users
            # liked seeing it), but geometry/position never move, so
            # there is no pulsing, jumping, or flicker.
            if self._quit_requested.is_set() or hidden[0]:
                return
            try:
                status = self._get_status() or {}
            except Exception:
                status = {}
            state = status.get("state", "unknown")
            countdown = status.get("countdown")
            if status.get("seconds"):
                current_seconds[0] = status["seconds"]
            if status.get("wake_word"):
                current_wake[0] = status["wake_word"]
            if state == "live":
                bg, fg = "#14532d", "#bbf7d0"
                if countdown is not None:
                    shown = ("live", int(countdown + 0.999))
                    text = f"● MIC LIVE · {int(countdown + 0.999)}s"
                else:
                    shown = ("live", None)
                    text = "● MIC LIVE"
            elif state == "muted":
                bg, fg, text = "#7f1d1d", "#fecaca", "● MIC MUTED"
                shown = ("muted", None)
            else:
                bg, fg, text = "#27272a", "#d4d4d8", "● NO MIC"
                shown = ("unknown", None)
            if shown != last_shown[0]:
                last_shown[0] = shown
                root.configure(bg=bg)
                label.configure(text=text, bg=bg, fg=fg)
            root.after(250, refresh)

        apply_scale()
        refresh()  # sets the real text first, then anchors by its true width
        place("top-right")
        try:
            root.mainloop()
        except Exception as exc:  # pragma: no cover
            log.warning("overlay window ended: %s", exc)
        finally:
            self._root = None


def demo() -> None:  # pragma: no cover - manual visual check
    """Cycle fake states so you can see/adjust the icon: python overlay.py"""
    start = time.monotonic()

    def status():
        phase = int(time.monotonic() - start) % 3
        if phase == 0:
            left = 5 - (time.monotonic() - start) % 5
            return {"state": "live", "countdown": left}
        if phase == 1:
            return {"state": "muted", "countdown": None}
        return {"state": "unknown", "countdown": None}

    ov = StatusOverlay(status)
    ov.start()
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        ov.stop()


def file_demo(state_file: str, quit_file: str | None, scale: float = 1.0) -> None:  # pragma: no cover
    """Companion mode: read status JSON written by speech_automute.py.

    The overlay runs as its own process (not a thread) because Tk
    windows created in a thread of the background (pythonw, scheduled
    task) process were created but never painted on this machine.
    """
    import json

    def read_status():
        try:
            with open(state_file, encoding="utf-8") as fh:
                return json.load(fh)
        except Exception:
            return {"state": "unknown", "countdown": None}

    def on_quit():
        if quit_file:
            try:
                with open(quit_file, "w", encoding="utf-8") as fh:
                    fh.write("quit")
            except Exception:
                pass

    def on_seconds_request(value):
        import json
        import os

        request_file = os.path.join(
            os.path.dirname(os.path.abspath(state_file)), ".seconds-request.json"
        )
        try:
            tmp = request_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"seconds": int(value)}, fh)
            os.replace(tmp, request_file)
        except Exception:
            pass

    def on_wake_word_request(word):
        import json
        import os

        request_file = os.path.join(
            os.path.dirname(os.path.abspath(state_file)), ".wakeword-request.json"
        )
        try:
            tmp = request_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"word": str(word)}, fh)
            os.replace(tmp, request_file)
        except Exception:
            pass

    def on_toggle_request():
        import json
        import os

        request_file = os.path.join(
            os.path.dirname(os.path.abspath(state_file)), ".mic-toggle-request.json"
        )
        try:
            tmp = request_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"toggle": True}, fh)
            os.replace(tmp, request_file)
        except Exception:
            pass

    ov = StatusOverlay(read_status, scale=scale, on_quit=on_quit,
                       on_seconds_request=on_seconds_request,
                       on_wake_word_request=on_wake_word_request,
                       on_toggle_request=on_toggle_request)
    ov.start()
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        ov.stop()


if __name__ == "__main__":
    import argparse

    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser()
    parser.add_argument("--state-file")
    parser.add_argument("--quit-file")
    parser.add_argument("--scale", type=float, default=1.0)
    args = parser.parse_args()
    if args.state_file:
        file_demo(args.state_file, args.quit_file, args.scale)
    else:
        demo()

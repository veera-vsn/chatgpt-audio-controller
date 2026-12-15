import ctypes
import time
from datetime import datetime
from pathlib import Path

import customtkinter as ctk
from pynput.keyboard import Controller, Key

from screenshot_engine import capture_screenshot, copy_to_clipboard
from window_manager import (
    focus_message_box, force_foreground, reactivate, user32, window_pid,
    _process_exe
)

# Each numpad shortcut writes one line here, to diagnose cases where a key
# does not reach ChatGPT. Kept small: restarted once it passes 200 KB.
LOG_FILE = Path.home() / ".chatgpt-controller" / "shortcuts.log"
LOG_MAX_BYTES = 200_000


def log(message):
    try:
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > LOG_MAX_BYTES:
            LOG_FILE.unlink()

        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S.%f}"[:-3]
                    + f"  {message}\n")
    except OSError:
        pass


def describe(hwnd):
    """Window class + process name (no titles, to keep the log private)."""
    if not hwnd:
        return "none"

    buffer = ctypes.create_unicode_buffer(256)
    ctypes.windll.user32.GetClassNameW(ctypes.c_void_p(hwnd), buffer, 256)
    visible = "" if user32.IsWindowVisible(hwnd) else ",hidden"
    return f"{buffer.value}({_process_exe(window_pid(hwnd)) or '?'}{visible})"

# Pause after focusing ChatGPT before typing, and after typing before
# switching back: keystrokes go to whichever window has focus when Windows
# processes them, so switching back too early would send them to the
# previous app.
FOCUS_SETTLE_S = 0.06
KEYS_SETTLE_S = 0.15


class ScreenshotPanel(ctk.CTkFrame):

    def __init__(self, master, find_chatgpt):
        super().__init__(master)
        self.kb = Controller()  # Keyboard controller for simulating keys
        self.find_chatgpt = find_chatgpt

        ctk.CTkLabel(
            self,
            text="Screenshot Controls",
            font=("Segoe UI", 16, "bold")
        ).pack(pady=(6, 2))

        self.capture_button = ctk.CTkButton(
            self,
            text="Capture + Copy",
            command=self.capture_and_copy
        )
        self.capture_button.pack(
            fill="x", padx=15, pady=5
        )

        self.status = ctk.CTkLabel(
            self,
            text="Ready",
            text_color="#9CA3AF"
        )
        self.status.pack(pady=(4, 6))

    def set_status(self, text, color="#3B82F6"):
        self.status.configure(text=text, text_color=color)

    def capture_and_copy(self):
        try:
            image = capture_screenshot()
            copy_to_clipboard(image)
            self.set_status("Screenshot copied", "#22C55E")

        except Exception as e:
            self.set_status(str(e), "#EF4444")

    def capture(self):
        self.capture_and_copy()

    # --------------------------------------------------
    # Keys sent to ChatGPT, whichever app has focus
    # --------------------------------------------------

    def send_to_chatgpt(self, send_keys, done_message, needs_box=True):
        """Focuses ChatGPT and its message box, sends the keys, then
        returns focus to the app that had it. Sends nothing unless ChatGPT
        really has focus, so keys never land in the wrong app."""
        hwnd = self.find_chatgpt()
        steps = [
            f"{done_message!r}",
            f"foreground={describe(user32.GetForegroundWindow())}",
            f"chatgpt={describe(hwnd)}",
        ]

        if not hwnd:
            log("  ".join(steps + ["RESULT=chatgpt not found"]))
            self.set_status(
                "ChatGPT not open or hidden (Ctrl+Shift+Space)",
                "#EF4444"
            )
            return

        previous = user32.GetForegroundWindow()
        switched = previous != hwnd
        sent = False

        try:
            if switched:
                focused = force_foreground(hwnd)
                steps.append(f"switch={focused}")

                if not focused:
                    steps.append(
                        f"now={describe(user32.GetForegroundWindow())}")
                    self.set_status("Could not focus ChatGPT", "#EF4444")
                    return

            else:
                # Windows says ChatGPT already has focus, but it may be in
                # the state where it ignores keys (e.g. hidden and shown
                # again while focused). A fresh activation fixes that.
                steps.append(f"reactivate={reactivate(hwnd)}")

            time.sleep(FOCUS_SETTLE_S)

            if user32.GetForegroundWindow() != hwnd:
                steps.append(
                    f"lost focus to {describe(user32.GetForegroundWindow())}")
                self.set_status("Could not focus ChatGPT", "#EF4444")
                return

            box = focus_message_box(hwnd)
            steps.append(f"message_box={box}")

            if box is False and needs_box:
                self.set_status(
                    "ChatGPT message box not found", "#EF4444"
                )
                return

            send_keys()
            sent = True
            self.set_status(done_message)

        except Exception as e:
            steps.append(f"error={e!r}")
            self.set_status(str(e), "#EF4444")

        finally:
            steps.append(f"RESULT={'sent' if sent else 'NOT sent'}")
            log("  ".join(steps))

            if switched and previous and user32.IsWindow(previous):
                if sent:
                    time.sleep(KEYS_SETTLE_S)

                force_foreground(previous)

    def paste_clipboard(self):
        def keys():
            with self.kb.pressed(Key.ctrl):
                self.kb.tap('v')

        self.send_to_chatgpt(keys, "Pasted into ChatGPT")

    def press_enter(self):
        self.send_to_chatgpt(
            lambda: self.kb.tap(Key.enter),
            "Enter sent to ChatGPT"
        )

    def toggle_dictation(self):
        # Ctrl+Shift+D is ChatGPT's own dictation shortcut.
        def keys():
            with self.kb.pressed(Key.ctrl), self.kb.pressed(Key.shift):
                self.kb.tap('d')

        # A ChatGPT-wide shortcut: works even without the message box.
        self.send_to_chatgpt(
            keys, "Dictation toggled in ChatGPT", needs_box=False
        )

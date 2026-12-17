import ctypes
import time
from datetime import datetime
from pathlib import Path

import customtkinter as ctk
from pynput.keyboard import Controller, Key

from screenshot_engine import capture_screenshot, copy_to_clipboard
from window_manager import (
    dictate_button_state, focus_message_box, force_foreground, reactivate,
    send_button_state, user32, window_pid, _process_exe
)

CF_UNICODETEXT = 13

# Terminals treat Ctrl+C as "stop the running command" when nothing is
# selected, so Ctrl+Insert (copy only) is used there instead.
TERMINAL_CLASSES = {
    "ConsoleWindowClass",              # classic console
    "CASCADIA_HOSTING_WINDOW_CLASS",   # Windows Terminal
    "mintty",                          # Git Bash
    "VirtualConsoleClass",             # ConEmu
}

# Capture + send: after pasting, wait for ChatGPT's send button to become
# enabled (the screenshot has finished uploading) before pressing Enter.
SEND_FIRST_CHECK_MS = 500
SEND_POLL_MS = 250
SEND_TIMEOUT_S = 30
# If the send button cannot be found at all (UI changed, no UI Automation),
# press Enter after this long anyway.
SEND_BUTTON_GRACE_S = 3
# Chromium stops updating what UI Automation sees while its window is in
# the background and covered, so the button can look disabled long after
# the upload finished. From this point on, every FOCUSED_CHECK_EVERY_S,
# ChatGPT is focused for a moment and the button checked there instead.
FOCUSED_CHECK_AFTER_S = 5
FOCUSED_CHECK_EVERY_S = 4
FOCUSED_CHECK_SETTLE_S = 0.2

# Mic after send: after Enter, dictation is started again as soon as
# ChatGPT shows its Dictate button (i.e. dictation is off and available).
MIC_FIRST_TRY_S = 0.3
MIC_TIMEOUT_S = 30

# How long to wait for the source app to put the selection on the clipboard.
COPY_TIMEOUT_S = 0.6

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

    def __init__(self, master, find_chatgpt, apply_ghost=None, is_ghost=None):
        super().__init__(master)
        self.kb = Controller()  # Keyboard controller for simulating keys
        self.find_chatgpt = find_chatgpt
        # Numpad 6 toggles click-through: these let the panel drive the
        # controller's ghost state and read it back. Defaults keep the panel
        # usable on its own (no-op toggle).
        self.apply_ghost = apply_ghost or (lambda enabled: None)
        self.is_ghost = is_ghost or (lambda: False)
        self._send_pending = False  # capture + send waiting for upload
        self._cancel_send_wait = None
        self._cancel_mic_wait = None
        self._mic_started = False
        self._mic_wanted = False
        # Start dictation again after Numpad 0 / Numpad 4 send a message.
        # Set by the controller's "Mic on after send" switch.
        self.mic_after_send = True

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
            return True

        except Exception as e:
            self.set_status(str(e), "#EF4444")
            return False

    def capture(self):
        self.capture_and_copy()

    # --------------------------------------------------
    # Keys sent to ChatGPT, whichever app has focus
    # --------------------------------------------------

    def send_to_chatgpt(self, send_keys, done_message, needs_box=True):
        """Focuses ChatGPT and its message box, sends the keys, then
        returns focus to the app that had it. Sends nothing unless ChatGPT
        really has focus, so keys never land in the wrong app.

        Returns True if the keys were sent."""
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
            return False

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
                    return False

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
                return False

            box = focus_message_box(hwnd)
            steps.append(f"message_box={box}")

            if box is False and needs_box:
                self.set_status(
                    "ChatGPT message box not found", "#EF4444"
                )
                return False

            # send_keys may return False to decide, now that ChatGPT has
            # focus, not to send anything after all.
            sent = send_keys() is not False

            if sent:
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

        return sent

    def paste_clipboard(self, done_message="Pasted into ChatGPT"):
        def keys():
            with self.kb.pressed(Key.ctrl):
                self.kb.tap('v')

        return self.send_to_chatgpt(keys, done_message)

    # --------------------------------------------------
    # Waiting for a ChatGPT button without blocking the GUI
    # --------------------------------------------------

    def _when_enabled(self, name, button_state, keys, done_message,
                      timeout_s, on_timeout, none_ok_after=None,
                      needs_box=True):
        """Polls until the ChatGPT button read by button_state(hwnd) is
        enabled, then sends keys() with ChatGPT focused. The state is
        checked again once ChatGPT has focus, and nothing is sent if it is
        not ready after all.

        Chromium stops updating what UI Automation sees while its window
        is in the background and covered, so a button can look disabled
        long after it was enabled. From FOCUSED_CHECK_AFTER_S on, ChatGPT is
        therefore focused for a moment every FOCUSED_CHECK_EVERY_S to check
        the button where it is up to date.

        none_ok_after: seconds after which a button that cannot be found at
        all counts as ready. Returns a function that cancels the wait.
        """
        started = time.monotonic()
        wait = {"cancelled": False, "next_focused": FOCUSED_CHECK_AFTER_S}

        def ready(state, elapsed):
            return state is True or (
                state is None and none_ok_after is not None
                and elapsed >= none_ok_after)

        def attempt(elapsed, how, settle):
            def checked_keys():
                hwnd = user32.GetForegroundWindow()
                time.sleep(settle)
                state = button_state(hwnd)
                log(f"'{name}'  {how} after {elapsed:.1f}s  button={state}")

                if not ready(state, elapsed):
                    return False

                keys()

            return self.send_to_chatgpt(
                checked_keys, done_message, needs_box=needs_box)

        def poll():
            if wait["cancelled"]:
                return

            hwnd = self.find_chatgpt()
            elapsed = time.monotonic() - started

            if not hwnd:
                log(f"'{name}'  RESULT=chatgpt gone")
                self.set_status(
                    "ChatGPT not open or hidden (Ctrl+Shift+Space)",
                    "#EF4444")
                return on_timeout(silent=True)

            state = button_state(hwnd)

            if ready(state, elapsed):
                if attempt(elapsed, "ready", 0):
                    return on_timeout(silent=True, done=True)

            elif state is False and elapsed >= wait["next_focused"]:
                wait["next_focused"] = elapsed + FOCUSED_CHECK_EVERY_S

                if attempt(elapsed, "focused check", FOCUSED_CHECK_SETTLE_S):
                    return on_timeout(silent=True, done=True)

            if elapsed >= timeout_s:
                log(f"'{name}'  RESULT=timed out  button={state}")
                return on_timeout()

            self.after(SEND_POLL_MS, poll)

        self.after(SEND_FIRST_CHECK_MS, poll)

        def cancel():
            wait["cancelled"] = True

        return cancel

    # --------------------------------------------------
    # Numpad 4: capture the screen and send it to ChatGPT
    # --------------------------------------------------

    def capture_and_send(self):
        if self._send_pending:
            self.set_status("Still sending the last screenshot", "#F59E0B")
            return

        if not self.capture_and_copy():
            return

        self._stop_mic_wait()

        if not self.paste_clipboard("Screenshot pasted, uploading..."):
            return

        self._send_pending = True

        def finished(silent=False, done=False):
            self._send_pending = False
            self._cancel_send_wait = None

            if done:
                self._after_send()
            elif not silent:
                self.set_status(
                    "Upload is slow: press Numpad 0 to send", "#F59E0B")

        # The send button is disabled until the screenshot has uploaded.
        self._cancel_send_wait = self._when_enabled(
            "capture+send", send_button_state,
            lambda: self._enter_then_mic(),
            "Screenshot sent to ChatGPT",
            SEND_TIMEOUT_S, finished,
            none_ok_after=SEND_BUTTON_GRACE_S)

    # --------------------------------------------------
    # Numpad 0 / mic after send
    # --------------------------------------------------

    def press_enter(self, done_message="Enter sent to ChatGPT"):
        self._stop_mic_wait()

        # Sending by hand replaces a capture + send still waiting to send.
        if self._cancel_send_wait:
            self._cancel_send_wait()
            self._cancel_send_wait = None
            self._send_pending = False

        if self.send_to_chatgpt(self._enter_then_mic, done_message):
            self._after_send()
            return True

        return False

    def _enter_then_mic(self):
        """Presses Enter, then (with ChatGPT still focused) starts
        dictation right away if ChatGPT is already ready for it."""
        self._mic_started = False
        self._mic_wanted = False
        self.kb.tap(Key.enter)

        if not self.mic_after_send:
            return

        time.sleep(MIC_FIRST_TRY_S)
        state = dictate_button_state(user32.GetForegroundWindow())
        log(f"'mic after send'  first try  dictate_button={state}")

        if state is True:
            self._tap_dictation()
            self._mic_started = True

        # No Dictate button means dictation is already running: leave the
        # mic alone rather than toggling it once that dictation stops.
        self._mic_wanted = state is False

    def _after_send(self):
        """Runs once a message was sent: starts the mic, now or as soon as
        ChatGPT shows its Dictate button."""
        if not self.mic_after_send:
            return

        if self._mic_started:
            self.set_status(self.status.cget("text") + ", mic on")
            return

        if not self._mic_wanted:
            return

        def finished(silent=False, done=False):
            self._cancel_mic_wait = None

            if done:
                self.set_status("Sent to ChatGPT, mic on")
            elif not silent:
                self.set_status(
                    "Mic not started: press Numpad 1", "#F59E0B")

        self._cancel_mic_wait = self._when_enabled(
            "mic after send", dictate_button_state, self._tap_dictation,
            "Sent to ChatGPT, mic on", MIC_TIMEOUT_S, finished,
            needs_box=False)

    def _stop_mic_wait(self):
        if self._cancel_mic_wait:
            self._cancel_mic_wait()
            self._cancel_mic_wait = None

    def _tap_dictation(self):
        # Ctrl+Shift+D is ChatGPT's own dictation shortcut.
        with self.kb.pressed(Key.ctrl), self.kb.pressed(Key.shift):
            self.kb.tap('d')

    # --------------------------------------------------
    # Numpad 5: send the selected text to ChatGPT
    # --------------------------------------------------

    def send_selection(self):
        source = user32.GetForegroundWindow()
        chatgpt = self.find_chatgpt()

        if not chatgpt:
            log("'selection'  RESULT=chatgpt not found")
            self.set_status(
                "ChatGPT not open or hidden (Ctrl+Shift+Space)", "#EF4444")
            return

        if not source or source == chatgpt:
            self.set_status("Select text in another app first", "#F59E0B")
            return

        buffer = ctypes.create_unicode_buffer(256)
        ctypes.windll.user32.GetClassNameW(
            ctypes.c_void_p(source), buffer, 256)
        terminal = buffer.value in TERMINAL_CLASSES

        clipboard = ctypes.windll.user32
        before = clipboard.GetClipboardSequenceNumber()

        with self.kb.pressed(Key.ctrl):
            self.kb.tap(Key.insert if terminal else 'c')

        deadline = time.monotonic() + COPY_TIMEOUT_S

        while (clipboard.GetClipboardSequenceNumber() == before
               and time.monotonic() < deadline):
            time.sleep(0.02)

        copied = clipboard.GetClipboardSequenceNumber() != before
        is_text = bool(clipboard.IsClipboardFormatAvailable(CF_UNICODETEXT))
        log(f"'selection'  source={describe(source)}  "
            f"copied={copied}  text={is_text}")

        if not copied:
            self.set_status("No text selected", "#F59E0B")
            return

        if not is_text:
            self.set_status("The selection is not text", "#F59E0B")
            return

        self.paste_clipboard("Selected text pasted into ChatGPT")

    def toggle_dictation(self):
        """Numpad 1. Press once to turn the mic on (start ChatGPT
        dictation). Press again to turn it off AND send: it stops
        dictation and, once the transcribed text is in the box, presses
        Enter for you - so you don't need a separate Numpad 0.
        """
        # The user is driving the mic by hand: cancel any pending auto
        # mic wait, and any capture/dictation send still waiting to fire.
        self._stop_mic_wait()

        if self._cancel_send_wait:
            self._cancel_send_wait()
            self._cancel_send_wait = None
            self._send_pending = False

        decision = {"was_on": None}

        def keys():
            # ChatGPT is focused here, so the Dictate button state is
            # up to date: present (not None) means dictation is off.
            decision["was_on"] = (
                dictate_button_state(user32.GetForegroundWindow()) is None)
            self._tap_dictation()

        # A ChatGPT-wide shortcut: works even without the message box.
        if not self.send_to_chatgpt(
                keys, "Dictation toggled in ChatGPT", needs_box=False):
            return

        if not decision["was_on"]:
            # Dictation was off: we just started it. Mic on, nothing to send.
            self.set_status("Mic on")
            return

        # Dictation was on: we just stopped it. Send the dictated text as
        # soon as ChatGPT shows something to send (the Send button enables).
        self.set_status("Mic off, sending...")
        self._send_pending = True

        def finished(silent=False, done=False):
            self._send_pending = False
            self._cancel_send_wait = None

            if done:
                self._after_send()
            elif not silent:
                self.set_status("Press Numpad 0 to send", "#F59E0B")

        self._cancel_send_wait = self._when_enabled(
            "dictation+send", send_button_state,
            lambda: self._enter_then_mic(),
            "Sent to ChatGPT",
            SEND_TIMEOUT_S, finished,
            none_ok_after=SEND_BUTTON_GRACE_S)

    # --------------------------------------------------
    # Numpad 6: toggle click-through (type-through) on ChatGPT
    # --------------------------------------------------

    def toggle_type_through(self):
        """Numpad 6 toggle. First press turns ON click-through (ghost) and
        drops the keyboard cursor into ChatGPT's message box, so you can type
        straight through to the app underneath. Press again to turn it OFF
        (clicks hit ChatGPT normally again). The other numpad shortcuts keep
        working in either state."""
        hwnd = self.find_chatgpt()

        if not hwnd:
            self.set_status(
                "Pin ChatGPT first (Ctrl+Shift+Space)", "#EF4444")
            return

        if self.is_ghost():
            # Already on: turn click-through off and leave it clickable.
            self.apply_ghost(False)
            self.set_status("Click-through OFF (ChatGPT is clickable)")
            return

        # Turn click-through on, then focus the box so typing works at once.
        self.apply_ghost(True)
        focused = self._focus_message_box(hwnd)

        if focused:
            self.set_status("Click-through ON - type here (Numpad 6 to undo)")
        else:
            self.set_status(
                "Click-through ON (couldn't focus the box)", "#F59E0B")

    def _focus_message_box(self, hwnd):
        """Foreground ChatGPT and put the caret in its message box. Returns
        True if the box took focus."""
        if user32.GetForegroundWindow() == hwnd:
            focused = reactivate(hwnd)
        else:
            focused = force_foreground(hwnd)

        time.sleep(FOCUS_SETTLE_S)
        box = focus_message_box(hwnd) if focused else False
        log(f"'type'  focused={focused}  message_box={box}")
        return bool(focused) and box is not False

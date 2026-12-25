import ctypes
import time
from ctypes import wintypes
from datetime import datetime
from pathlib import Path

import customtkinter as ctk
from pynput.keyboard import Controller, Key

import capture_shield
from screenshot_engine import capture_screenshot, copy_to_clipboard
from window_manager import (
    dictate_button_state, focus_message_box, force_foreground, reactivate,
    send_button_state, user32, window_pid, _process_exe
)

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

# After stopping dictation to paste, how long to let ChatGPT leave voice mode
# before the paste, so the image / text actually goes into the message box.
DICTATION_STOP_SETTLE_S = 0.35

# Stopping dictation is not instant: ChatGPT finishes the transcription and
# only then returns the message box to a normal state that accepts an image
# paste. Poll (ChatGPT focused, so UI Automation is current) until its Dictate
# button comes back - proof it has left voice mode - before pasting, so the
# first screenshot is not dropped into a box still exiting dictation.
DICTATION_OFF_TIMEOUT_S = 2.0
DICTATION_OFF_POLL_S = 0.1

# Scrolling the ChatGPT conversation. One key press (or button click) sends
# this many mouse-wheel notches; positive scrolls up, negative down. The wheel
# is injected with the cursor briefly over the ChatGPT window and put straight
# back, so scrolling never leaves the pointer displaced and does not steal
# focus from whatever app you are typing in.
SCROLL_CLICKS = 3
WHEEL_DELTA = 120
MOUSEEVENTF_WHEEL = 0x0800
# A point this far down the ChatGPT window: over the conversation, clear of
# the message box at the bottom.
SCROLL_POINT_FRACTION = 0.4

# Per-window cap on excluding a window from a screenshot: short, so a busy
# ChatGPT cannot freeze the UI while a capture is set up (normal case is
# milliseconds).
CAPTURE_SHIELD_TIMEOUT_MS = 700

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
        # Numpad 3 toggles click-through: these let the panel drive the
        # controller's ghost state and read it back. Defaults keep the panel
        # usable on its own (no-op toggle).
        self.apply_ghost = apply_ghost or (lambda enabled: None)
        self.is_ghost = is_ghost or (lambda: False)
        self._send_pending = False  # capture + send waiting for upload
        self._cancel_send_wait = None
        self._cancel_mic_wait = None
        self._mic_started = False
        self._mic_wanted = False
        # Start dictation again after Numpad 0 / Numpad 2 send a message.
        # Set by the controller's "Mic on after send" switch.
        self.mic_after_send = True
        # Wheel notches sent per scroll key press / button click. Set by the
        # controller's "Scroll speed" slider.
        self.scroll_clicks = SCROLL_CLICKS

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
            image = self._capture_excluding_overlays()
            copy_to_clipboard(image)
            self.set_status("Screenshot copied", "#22C55E")
            return True

        except Exception as e:
            self.set_status(str(e), "#EF4444")
            return False

    def _capture_excluding_overlays(self):
        """Grab the screen with the app's own floating windows left out, so
        a screenshot sent to ChatGPT shows what is *behind* them.

        The pinned ChatGPT window and this controller sit on top of
        everything, so they would otherwise cover the content you want to
        capture. We briefly exclude each from capture (the same flag the
        shield uses - it changes only what capture sees, not the monitor,
        so there is no on-screen flicker), grab, then restore any we
        changed. A window the user has already shielded is left as it is.
        """
        changed = []

        # This controller window (same process: instant, no injection). Only
        # worth excluding when it is actually on screen - skip it while the
        # controller is minimized (winfo_viewable() == 0), so we never touch a
        # withdrawn window.
        own = None
        if self.winfo_viewable():
            try:
                own = capture_shield.top_level(self.winfo_id())
            except Exception:
                own = None

        for hwnd in (self.find_chatgpt(), own):
            if not hwnd:
                continue
            try:
                if not capture_shield.is_hidden(hwnd):
                    # Only the top-level window (children=False): excluding
                    # every child of an Electron app would mean one cross-
                    # process injection per child, freezing the UI for
                    # seconds on each screenshot. The short timeout stops a
                    # busy target from blocking the grab.
                    capture_shield.set_hidden(
                        hwnd, True, children=False,
                        timeout_ms=CAPTURE_SHIELD_TIMEOUT_MS)
                    changed.append(hwnd)
            except OSError:
                pass  # e.g. 32-bit target: fall back to a normal capture

        if changed:
            # Let the DWM drop the excluded windows from the next frame.
            time.sleep(0.06)

        try:
            return capture_screenshot()
        finally:
            for hwnd in changed:
                try:
                    capture_shield.set_hidden(
                        hwnd, False, children=False,
                        timeout_ms=CAPTURE_SHIELD_TIMEOUT_MS)
                except OSError:
                    pass

    def capture(self):
        self.capture_and_copy()

    # --------------------------------------------------
    # Scroll the ChatGPT conversation (arrow keys / buttons)
    # --------------------------------------------------

    def scroll_chatgpt(self, direction):
        """Scroll the pinned ChatGPT conversation up (direction > 0) or down
        (direction < 0).

        A mouse-wheel notch is injected with the cursor placed over the
        ChatGPT window for just that instant, then the cursor is returned to
        where it was. This scrolls ChatGPT even while it is in the background
        (Windows' "scroll inactive windows on hover" routes the wheel to the
        window under the pointer), so focus stays on whatever app you are
        using - nothing is typed and no window is activated."""
        hwnd = self.find_chatgpt()

        if not hwnd:
            self.set_status(
                "Pin ChatGPT first (Ctrl+Shift+Space)", "#EF4444")
            return

        # A minimized window reports an off-screen rect (around -32000), so a
        # wheel aimed there would land nowhere. Skip until it is restored.
        if user32.IsIconic(hwnd):
            self.set_status("ChatGPT is minimized", "#F59E0B")
            return

        rect = wintypes.RECT()
        if not user32.GetWindowRect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
            self.set_status("Could not scroll ChatGPT", "#EF4444")
            return

        # Remember the cursor so we can put it straight back.
        origin = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(origin))

        x = (rect.left + rect.right) // 2
        y = rect.top + int((rect.bottom - rect.top) * SCROLL_POINT_FRACTION)
        clicks = max(1, int(self.scroll_clicks))
        amount = WHEEL_DELTA * clicks * (1 if direction > 0 else -1)

        try:
            user32.SetCursorPos(x, y)
            user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, amount, 0)
            self.set_status(
                "Scrolled up" if direction > 0 else "Scrolled down")
        finally:
            user32.SetCursorPos(origin.x, origin.y)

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
            # ChatGPT won't accept a paste / image upload while dictation is
            # recording, so turn the mic off first if it is on. A hidden
            # Dictate button (state None) means dictation is running; ChatGPT
            # is focused here, so the read is reliable. We never tap when it
            # is already off, which would switch the mic ON by mistake.
            if dictate_button_state(user32.GetForegroundWindow()) is None:
                self._tap_dictation()
                time.sleep(DICTATION_STOP_SETTLE_S)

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
    # Numpad 2: capture the screen and send it to ChatGPT
    # --------------------------------------------------

    def _ensure_dictation_off(self):
        """Turn ChatGPT dictation off first - before anything else - and wait
        until ChatGPT confirms it has left voice mode before returning, so the
        screenshot paste that follows is not dropped into a message box still
        finishing dictation (which made the first Numpad 2 do nothing and
        needed a second press). A no-op if it is already off; it never taps
        when off, which would switch the mic on."""
        def keys():
            hwnd = user32.GetForegroundWindow()

            if dictate_button_state(hwnd) is not None:
                return  # already off (Dictate button is showing)

            self._tap_dictation()

            # Poll until the Dictate button comes back - proof dictation has
            # fully stopped and the box is ready for an image paste. ChatGPT
            # is focused here, so UI Automation is up to date.
            deadline = time.monotonic() + DICTATION_OFF_TIMEOUT_S
            while time.monotonic() < deadline:
                time.sleep(DICTATION_OFF_POLL_S)
                if dictate_button_state(hwnd) is not None:
                    break

            time.sleep(DICTATION_STOP_SETTLE_S)

        # Dictation is a ChatGPT-wide shortcut: it needs no message box.
        self.send_to_chatgpt(keys, "Mic off", needs_box=False)

    def capture_and_send(self):
        """Numpad 2: turn the mic off first, then capture the screen, paste it
        into ChatGPT and send it; the mic is turned back on after sending (via
        _enter_then_mic, when 'Mic on after send' is on)."""
        if self._send_pending:
            self.set_status("Still sending the last screenshot", "#F59E0B")
            return

        # Mic off first, before the capture and everything else.
        self._stop_mic_wait()
        self._ensure_dictation_off()

        if not self.capture_and_copy():
            return

        if not self.paste_clipboard("Screenshot pasted, uploading..."):
            return

        self._send_after_paste("capture+send", "Screenshot sent to ChatGPT")

    def _send_after_paste(self, name, done_message):
        """The clipboard is already pasted into ChatGPT; wait for the upload
        to finish (the send button stays disabled until it has), press Enter,
        then restart the mic."""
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
            name, send_button_state,
            lambda: self._enter_then_mic(),
            done_message,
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
    # Numpad 3: toggle click-through (type-through) on ChatGPT
    # --------------------------------------------------

    def toggle_type_through(self):
        """Numpad 3 toggle. First press turns ON click-through (ghost) and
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
            self.set_status("Click-through ON - type here (Numpad 3 to undo)")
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

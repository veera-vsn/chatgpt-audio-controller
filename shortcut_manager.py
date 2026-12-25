import ctypes
import time
from threading import Event

from pynput import keyboard

# Set to True to print every key the hook sees (vk code + flags) to the console.
DEBUG = False

# For the no-numpad fallback: read the live state of Ctrl and Alt.
_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.GetAsyncKeyState.restype = ctypes.c_short
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt


def _mod_down(vk):
    return bool(_user32.GetAsyncKeyState(vk) & 0x8000)

# Windows low-level keyboard hook constants
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
LLKHF_EXTENDED = 0x01
LLKHF_INJECTED = 0x10

DOWN_MESSAGES = (WM_KEYDOWN, WM_SYSKEYDOWN)

# Each action is bound to the numpad key with Num Lock ON and OFF.
# With Num Lock OFF the numpad sends navigation keys (Down, PgDn, Insert),
# but without the "extended" flag, so they can be told apart from the real
# arrow / Page Down / Insert keys, which are left alone.
#   (vk, must_be_non_extended)
# Paste, Enter, dictation, capture + send and send selection always go to
# ChatGPT, even when another app has focus (see ScreenshotPanel.send_to_chatgpt).
DICTATION_KEYS = {
    (0x61, False),  # VK_NUMPAD1  (Num Lock ON)
    (0x23, True),   # VK_END from numpad 1 (Num Lock OFF)
}
CAPTURE_SEND_KEYS = {
    (0x62, False),  # VK_NUMPAD2  (Num Lock ON)
    (0x28, True),   # VK_DOWN from numpad 2 (Num Lock OFF)
}
TYPE_KEYS = {
    (0x63, False),  # VK_NUMPAD3  (Num Lock ON)
    (0x22, True),   # VK_NEXT from numpad 3 (Num Lock OFF)
}
ENTER_KEYS = {
    (0x60, False),  # VK_NUMPAD0  (Num Lock ON)
    (0x2D, True),   # VK_INSERT from numpad 0 (Num Lock OFF)
}
# No-numpad fallback: Ctrl+Alt+<number-row digit> maps to the same actions,
# for laptops without a numpad. Active only when "No-numpad mode" is on, and
# only while both Ctrl and Alt are held, so it never eats a normal digit.
#   number-row VK -> action name
FALLBACK_KEYS = {
    0x31: "dictation",     # Ctrl+Alt+1
    0x32: "capture_send",  # Ctrl+Alt+2
    0x33: "type",          # Ctrl+Alt+3
    0x30: "enter",         # Ctrl+Alt+0
}

# Scroll mode: the real (extended) arrow keys scroll the ChatGPT conversation.
# Only the extended arrows match here, so the numpad 2 / 8 keys (non-extended
# with Num Lock off) are left to the other shortcuts / the focused app.
VK_UP = 0x26
VK_DOWN = 0x28


def _match(bindings, vk, extended):
    for key_vk, needs_non_extended in bindings:
        if vk == key_vk and not (needs_non_extended and extended):
            return True
    return False


class ShortcutManager:

    def __init__(self, root, screenshot_panel):
        self.root = root
        self.panel = screenshot_panel
        # Two independent gates. numpad: the numpad / Ctrl+Alt actions.
        # scroll: arrow-key scrolling of ChatGPT. The keyboard hook runs
        # while either is on.
        self.numpad = False
        self.scroll = False
        self._running = False     # the low-level keyboard hook is installed
        self.listener = None
        self.enter_requested = Event()
        self.dictation_requested = Event()
        self.capture_send_requested = Event()
        self.type_requested = Event()
        self.scroll_up_requested = Event()
        self.scroll_down_requested = Event()
        self._held = set()  # ignore auto-repeat while a key is held down
        self.no_numpad = False  # also accept Ctrl+Alt+<digit> fallbacks
        # In scroll mode the arrow keys are only captured while ChatGPT is
        # actually reachable; otherwise they pass through to the focused app.
        # Checked on the GUI thread (cheap when ChatGPT is pinned) and cached,
        # so the keyboard hook never does the lookup itself.
        self._chatgpt_available = False
        self._chatgpt_checked = 0.0

        # action name -> event, for the Ctrl+Alt fallback lookup
        self._events = {
            "dictation": self.dictation_requested,
            "enter": self.enter_requested,
            "capture_send": self.capture_send_requested,
            "type": self.type_requested,
        }
        # numpad bindings -> event
        self._numpad_map = (
            (DICTATION_KEYS, self.dictation_requested),
            (ENTER_KEYS, self.enter_requested),
            (CAPTURE_SEND_KEYS, self.capture_send_requested),
            (TYPE_KEYS, self.type_requested),
        )

        self.root.after(50, self.process_events)

    # --------------------------------------------------
    # Enabling / disabling the two gates
    # --------------------------------------------------

    def enable(self):
        """The "Numpad shortcuts" switch: turn the numpad / Ctrl+Alt actions
        on."""
        self.set_numpad(True)

    def disable(self):
        """Turn the numpad / Ctrl+Alt actions off (the hook stays up if scroll
        mode still needs it)."""
        self.set_numpad(False)

    def set_numpad(self, enabled):
        self.numpad = bool(enabled)
        self._sync_listener()

    def set_scroll(self, enabled):
        """Turn arrow-key scrolling of ChatGPT on / off."""
        self.scroll = bool(enabled)
        self._sync_listener()

    def set_no_numpad(self, enabled):
        """Enable / disable the Ctrl+Alt+<number> fallback shortcuts."""
        self.no_numpad = bool(enabled)
        self._held.clear()

    def stop_all(self):
        """Turn both gates off and remove the hook (used on shutdown)."""
        self.numpad = False
        self.scroll = False
        self._sync_listener()

    def _sync_listener(self):
        if self.numpad or self.scroll:
            self._start_listener()
        else:
            self._stop_listener()

    # --------------------------------------------------
    # Key resolution
    # --------------------------------------------------

    def _resolve_event(self, vk, extended):
        """The Event for this key, or None. Numpad bindings resolve only while
        numpad mode is on; the extended arrow keys only while scroll mode is
        on; Ctrl+Alt+<digit> fallbacks only in numpad + no-numpad mode and
        when the key was caught on its way down (so the matching key-up is also
        suppressed) or Ctrl and Alt are both held right now."""
        if self.numpad:
            for bindings, event in self._numpad_map:
                if _match(bindings, vk, extended):
                    return event

        if self.scroll and extended and self._chatgpt_available:
            if vk == VK_UP:
                return self.scroll_up_requested
            if vk == VK_DOWN:
                return self.scroll_down_requested

        if self.numpad and self.no_numpad and vk in FALLBACK_KEYS:
            if vk in self._held or (_mod_down(VK_CONTROL) and _mod_down(VK_MENU)):
                return self._events[FALLBACK_KEYS[vk]]

        return None

    # --------------------------------------------------
    # The low-level keyboard hook
    # --------------------------------------------------

    def _start_listener(self):
        if self._running:
            return

        self._running = True
        self._held.clear()

        listener = None

        def event_filter(msg, data):
            # Runs inside the Windows hook: keep it short.
            if DEBUG:
                print(f"msg=0x{msg:04X} vk=0x{data.vkCode:02X} "
                      f"flags=0x{data.flags:02X}")

            if not self._running or data.flags & LLKHF_INJECTED:
                return True  # ignore keys we synthesise (our own Ctrl+V / Enter)

            vk = data.vkCode
            extended = bool(data.flags & LLKHF_EXTENDED)

            event = self._resolve_event(vk, extended)

            if event is None:
                return True  # not ours, let it through untouched

            if msg in DOWN_MESSAGES:
                if vk not in self._held:
                    self._held.add(vk)
                    event.set()
            else:
                self._held.discard(vk)

            # Stop the key reaching the focused app (no stray digits / arrows).
            # suppress_event() raises internally, so it must be the last call.
            listener.suppress_event()

        listener = keyboard.Listener(win32_event_filter=event_filter)
        self.listener = listener
        listener.start()

    def _stop_listener(self):
        self._running = False
        self.enter_requested.clear()
        self.dictation_requested.clear()
        self.capture_send_requested.clear()
        self.type_requested.clear()
        self.scroll_up_requested.clear()
        self.scroll_down_requested.clear()
        self._held.clear()

        if self.listener:
            self.listener.stop()
            self.listener = None

    def _refresh_chatgpt_available(self):
        """Refresh the cached 'is ChatGPT reachable?' flag the hook reads to
        decide whether to capture the arrow keys. Throttled; runs on the GUI
        thread. find_chatgpt is cheap while ChatGPT is pinned (a handle check)
        and only enumerates windows when it is not connected."""
        now = time.monotonic()
        if now - self._chatgpt_checked < 0.5:
            return

        self._chatgpt_checked = now
        try:
            self._chatgpt_available = bool(self.panel.find_chatgpt())
        except Exception:
            self._chatgpt_available = False

    def process_events(self):
        if self._running:
            if self.scroll:
                self._refresh_chatgpt_available()

            if self.dictation_requested.is_set():
                self.dictation_requested.clear()
                self.panel.toggle_dictation()

            if self.enter_requested.is_set():
                self.enter_requested.clear()
                self.panel.press_enter()

            if self.capture_send_requested.is_set():
                self.capture_send_requested.clear()
                self.panel.capture_and_send()

            if self.type_requested.is_set():
                self.type_requested.clear()
                self.panel.toggle_type_through()

            if self.scroll_up_requested.is_set():
                self.scroll_up_requested.clear()
                self.panel.scroll_chatgpt(1)

            if self.scroll_down_requested.is_set():
                self.scroll_down_requested.clear()
                self.panel.scroll_chatgpt(-1)

        self.root.after(50, self.process_events)

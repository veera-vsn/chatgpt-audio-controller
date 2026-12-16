import ctypes
from threading import Event

from pynput import keyboard

from screenshot_panel import log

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
CAPTURE_KEYS = {
    (0x62, False),  # VK_NUMPAD2  (Num Lock ON)
    (0x28, True),   # VK_DOWN from numpad 2 (Num Lock OFF)
}
PASTE_KEYS = {
    (0x63, False),  # VK_NUMPAD3  (Num Lock ON)
    (0x22, True),   # VK_NEXT from numpad 3 (Num Lock OFF)
}
ENTER_KEYS = {
    (0x60, False),  # VK_NUMPAD0  (Num Lock ON)
    (0x2D, True),   # VK_INSERT from numpad 0 (Num Lock OFF)
}
CAPTURE_SEND_KEYS = {
    (0x64, False),  # VK_NUMPAD4  (Num Lock ON)
    (0x25, True),   # VK_LEFT from numpad 4 (Num Lock OFF)
}
SELECTION_KEYS = {
    (0x65, False),  # VK_NUMPAD5  (Num Lock ON)
    (0x0C, False),  # VK_CLEAR from numpad 5 (Num Lock OFF, numpad only)
}
TYPE_KEYS = {
    (0x66, False),  # VK_NUMPAD6  (Num Lock ON)
    (0x27, True),   # VK_RIGHT from numpad 6 (Num Lock OFF)
}
# No-numpad fallback: Ctrl+Alt+<number-row digit> maps to the same actions,
# for laptops without a numpad. Active only when "No-numpad mode" is on, and
# only while both Ctrl and Alt are held, so it never eats a normal digit.
#   number-row VK -> action name
FALLBACK_KEYS = {
    0x31: "dictation",     # Ctrl+Alt+1
    0x32: "capture",       # Ctrl+Alt+2
    0x33: "paste",         # Ctrl+Alt+3
    0x34: "capture_send",  # Ctrl+Alt+4
    0x35: "selection",     # Ctrl+Alt+5
    0x36: "type",          # Ctrl+Alt+6
    0x30: "enter",         # Ctrl+Alt+0
}


def _match(bindings, vk, extended):
    for key_vk, needs_non_extended in bindings:
        if vk == key_vk and not (needs_non_extended and extended):
            return True
    return False


class ShortcutManager:

    def __init__(self, root, screenshot_panel):
        self.root = root
        self.panel = screenshot_panel
        self.enabled = False
        self.listener = None
        self.capture_requested = Event()
        self.paste_requested = Event()
        self.enter_requested = Event()
        self.dictation_requested = Event()
        self.capture_send_requested = Event()
        self.selection_requested = Event()
        self.type_requested = Event()
        self._held = set()  # ignore auto-repeat while a key is held down
        self.no_numpad = False  # also accept Ctrl+Alt+<digit> fallbacks

        # action name -> event, for the Ctrl+Alt fallback lookup
        self._events = {
            "dictation": self.dictation_requested,
            "capture": self.capture_requested,
            "paste": self.paste_requested,
            "enter": self.enter_requested,
            "capture_send": self.capture_send_requested,
            "selection": self.selection_requested,
            "type": self.type_requested,
        }
        # numpad bindings -> event
        self._numpad_map = (
            (DICTATION_KEYS, self.dictation_requested),
            (CAPTURE_KEYS, self.capture_requested),
            (PASTE_KEYS, self.paste_requested),
            (ENTER_KEYS, self.enter_requested),
            (CAPTURE_SEND_KEYS, self.capture_send_requested),
            (SELECTION_KEYS, self.selection_requested),
            (TYPE_KEYS, self.type_requested),
        )

        self.root.after(50, self.process_events)

    def set_no_numpad(self, enabled):
        """Enable / disable the Ctrl+Alt+<number> fallback shortcuts."""
        self.no_numpad = bool(enabled)
        self._held.clear()

    def _resolve_event(self, vk, extended):
        """The Event for this key, or None. Numpad bindings are always live;
        Ctrl+Alt+<digit> fallbacks only when no-numpad mode is on and the key
        we already caught on its way down (so the matching key-up is also
        suppressed), or Ctrl and Alt are both held right now."""
        for bindings, event in self._numpad_map:
            if _match(bindings, vk, extended):
                return event

        if self.no_numpad and vk in FALLBACK_KEYS:
            if vk in self._held or (_mod_down(VK_CONTROL) and _mod_down(VK_MENU)):
                return self._events[FALLBACK_KEYS[vk]]

        return None

    def enable(self):
        if self.enabled:
            return

        self.enabled = True
        self._held.clear()

        listener = None

        def event_filter(msg, data):
            # Runs inside the Windows hook: keep it short.
            if DEBUG:
                print(f"msg=0x{msg:04X} vk=0x{data.vkCode:02X} "
                      f"flags=0x{data.flags:02X}")

            if not self.enabled or data.flags & LLKHF_INJECTED:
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

            # Stop the key reaching the focused app (no stray digits).
            # suppress_event() raises internally, so it must be the last call.
            listener.suppress_event()

        listener = keyboard.Listener(win32_event_filter=event_filter)
        self.listener = listener
        listener.start()

    def process_events(self):
        if self.enabled:
            if self.dictation_requested.is_set():
                self.dictation_requested.clear()
                self.panel.toggle_dictation()

            if self.capture_requested.is_set():
                self.capture_requested.clear()
                self.panel.capture_and_copy()
                log(f"'capture'  status={self.panel.status.cget('text')!r}")

            if self.paste_requested.is_set():
                self.paste_requested.clear()
                self.panel.paste_clipboard()

            if self.enter_requested.is_set():
                self.enter_requested.clear()
                self.panel.press_enter()

            if self.capture_send_requested.is_set():
                self.capture_send_requested.clear()
                self.panel.capture_and_send()

            if self.selection_requested.is_set():
                self.selection_requested.clear()
                self.panel.send_selection()

            if self.type_requested.is_set():
                self.type_requested.clear()
                self.panel.toggle_type_through()

        self.root.after(50, self.process_events)

    def disable(self):
        self.enabled = False
        self.capture_requested.clear()
        self.paste_requested.clear()
        self.enter_requested.clear()
        self.dictation_requested.clear()
        self.capture_send_requested.clear()
        self.selection_requested.clear()
        self.type_requested.clear()
        self._held.clear()

        if self.listener:
            self.listener.stop()
            self.listener = None
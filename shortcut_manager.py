from threading import Event

from pynput import keyboard

from screenshot_panel import log

# Set to True to print every key the hook sees (vk code + flags) to the console.
DEBUG = False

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
# No numpad on your keyboard? Use function keys instead, e.g.:
# DICTATION_KEYS = {(0x76, False)} # F7
# CAPTURE_KEYS = {(0x77, False)}  # F8
# PASTE_KEYS = {(0x78, False)}    # F9
# ENTER_KEYS = {(0x79, False)}    # F10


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

        self.root.after(50, self.process_events)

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

            if _match(DICTATION_KEYS, vk, extended):
                event = self.dictation_requested
            elif _match(CAPTURE_KEYS, vk, extended):
                event = self.capture_requested
            elif _match(PASTE_KEYS, vk, extended):
                event = self.paste_requested
            elif _match(ENTER_KEYS, vk, extended):
                event = self.enter_requested
            elif _match(CAPTURE_SEND_KEYS, vk, extended):
                event = self.capture_send_requested
            elif _match(SELECTION_KEYS, vk, extended):
                event = self.selection_requested
            elif _match(TYPE_KEYS, vk, extended):
                event = self.type_requested
            else:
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
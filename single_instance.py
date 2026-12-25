"""Single-instance guard with a "show me" signal.

Only one controller may run at a time (two would fight over the hotkeys,
audio and the ChatGPT window). Instead of just refusing a second launch, the
second process signals the running one to bring itself back on screen - handy
because the controller hides to the tray, so re-launching it is the natural
way a user tries to "reopen" it.

A named mutex enforces the single instance; a named auto-reset event carries
the "show yourself" signal. The running instance waits on the event on a
background thread and sets show_requested; the GUI loop polls that flag (so
the window is only ever touched from the main thread).
"""
import ctypes
import threading
from ctypes import wintypes

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

kernel32.CreateMutexW.restype = wintypes.HANDLE
kernel32.CreateMutexW.argtypes = [
    wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateEventW.restype = wintypes.HANDLE
kernel32.CreateEventW.argtypes = [
    wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.OpenEventW.restype = wintypes.HANDLE
kernel32.OpenEventW.argtypes = [
    wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.SetEvent.restype = wintypes.BOOL
kernel32.SetEvent.argtypes = [wintypes.HANDLE]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

ERROR_ALREADY_EXISTS = 183
EVENT_MODIFY_STATE = 0x0002
WAIT_OBJECT_0 = 0

MUTEX_NAME = "Local\\ChatGPTControllerV2"
SHOW_EVENT_NAME = "Local\\ChatGPTControllerV2_Show"

# How often the listener wakes to notice a shutdown request.
_WAIT_SLICE_MS = 400


def signal_existing_instance():
    """Ask an already-running instance to show itself. Returns True if one was
    signalled, False if there is no running instance listening (e.g. an older
    build without this feature)."""
    handle = kernel32.OpenEventW(EVENT_MODIFY_STATE, False, SHOW_EVENT_NAME)
    if not handle:
        return False

    try:
        return bool(kernel32.SetEvent(handle))
    finally:
        kernel32.CloseHandle(handle)


class SingleInstance:
    """Create once at startup. If already_running is True, this is a second
    launch: signal the first instance and exit. Otherwise call start() and
    poll show_requested from the GUI loop."""

    def __init__(self):
        ctypes.set_last_error(0)
        self._mutex = kernel32.CreateMutexW(None, True, MUTEX_NAME)
        self.already_running = (
            ctypes.get_last_error() == ERROR_ALREADY_EXISTS)

        # Set (on a background thread) whenever a second launch asks this
        # instance to show itself. The GUI loop clears it and restores.
        self.show_requested = threading.Event()

        self._event = None
        self._listener = None
        self._stop = threading.Event()

    def start(self):
        """First instance only: begin listening for 'show me' signals."""
        if self.already_running:
            return

        # Auto-reset event: each SetEvent releases exactly one wait.
        self._event = kernel32.CreateEventW(None, False, False, SHOW_EVENT_NAME)
        if not self._event:
            return

        def run():
            while not self._stop.is_set():
                result = kernel32.WaitForSingleObject(self._event, _WAIT_SLICE_MS)

                if self._stop.is_set():
                    break

                if result == WAIT_OBJECT_0:
                    self.show_requested.set()

        self._listener = threading.Thread(
            target=run, name="ShowSignalListener", daemon=True)
        self._listener.start()

    def close(self):
        self._stop.set()

        if self._event:
            kernel32.SetEvent(self._event)  # wake the wait so it exits promptly

        if self._listener:
            self._listener.join(timeout=1)
            self._listener = None

        for handle in (self._event, self._mutex):
            if handle:
                kernel32.CloseHandle(handle)

        self._event = None
        self._mutex = None

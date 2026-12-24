"""Keeps the ChatGPT desktop window always on top and out of the taskbar /
Alt+Tab, with global hotkeys to hide and show it.

Python port of the former ChatGPTWindowManager (C#) app. Uses only ctypes,
so it adds no dependencies to the PyInstaller build.
"""

import ctypes
import json
import os
import queue
import threading
import time
from ctypes import wintypes
from pathlib import Path

import capture_shield

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

# --------------------------------------------------
# Win32 API
# --------------------------------------------------

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_PROTOTYPES = {
    user32: {
        "IsWindow": (wintypes.BOOL, [wintypes.HWND]),
        "IsWindowVisible": (wintypes.BOOL, [wintypes.HWND]),
        "IsIconic": (wintypes.BOOL, [wintypes.HWND]),
        "GetWindowThreadProcessId": (
            wintypes.DWORD, [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]),
        "GetWindow": (wintypes.HWND, [wintypes.HWND, wintypes.UINT]),
        "EnumWindows": (wintypes.BOOL, [WNDENUMPROC, wintypes.LPARAM]),
        "GetWindowLongW": (wintypes.LONG, [wintypes.HWND, ctypes.c_int]),
        "SetWindowLongW": (
            wintypes.LONG, [wintypes.HWND, ctypes.c_int, wintypes.LONG]),
        "SetWindowPos": (wintypes.BOOL, [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT]),
        "ShowWindow": (wintypes.BOOL, [wintypes.HWND, ctypes.c_int]),
        "GetForegroundWindow": (wintypes.HWND, []),
        "SetForegroundWindow": (wintypes.BOOL, [wintypes.HWND]),
        "BringWindowToTop": (wintypes.BOOL, [wintypes.HWND]),
        "GetShellWindow": (wintypes.HWND, []),
        "AttachThreadInput": (
            wintypes.BOOL, [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]),
        "RegisterHotKey": (
            wintypes.BOOL,
            [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]),
        "UnregisterHotKey": (wintypes.BOOL, [wintypes.HWND, ctypes.c_int]),
        "GetMessageW": (wintypes.BOOL, [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND,
            wintypes.UINT, wintypes.UINT]),
        "PeekMessageW": (wintypes.BOOL, [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND,
            wintypes.UINT, wintypes.UINT, wintypes.UINT]),
        "PostThreadMessageW": (wintypes.BOOL, [
            wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]),
        "SetLayeredWindowAttributes": (wintypes.BOOL, [
            wintypes.HWND, wintypes.DWORD, ctypes.c_ubyte, wintypes.DWORD]),
        "RedrawWindow": (wintypes.BOOL, [
            wintypes.HWND, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]),
    },
    kernel32: {
        "OpenProcess": (
            wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]),
        "QueryFullProcessImageNameW": (wintypes.BOOL, [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD)]),
        "CloseHandle": (wintypes.BOOL, [wintypes.HANDLE]),
        "GetCurrentThreadId": (wintypes.DWORD, []),
    },
}

for _dll, _functions in _PROTOTYPES.items():
    for _name, (_restype, _argtypes) in _functions.items():
        _function = getattr(_dll, _name)
        _function.restype = _restype
        _function.argtypes = _argtypes

GWL_STYLE = -16
GWL_EXSTYLE = -20
GW_OWNER = 4

# Regular window styles. Windows 11 shows the Snap Layouts / Snap Assist bar
# only for windows that can be maximised, so dropping WS_MAXIMIZEBOX opts the
# pinned ChatGPT window out of the snap bar while leaving it resizable.
WS_MAXIMIZEBOX = 0x00010000

WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020   # with LAYERED: mouse clicks pass through
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_APPWINDOW = 0x00040000
WS_EX_LAYERED = 0x00080000       # allows a window-wide opacity
TASKBAR_STYLES = WS_EX_TOOLWINDOW | WS_EX_APPWINDOW
EFFECT_STYLES = WS_EX_LAYERED | WS_EX_TRANSPARENT
MANAGED_STYLES = TASKBAR_STYLES | EFFECT_STYLES

LWA_ALPHA = 0x2
RDW_REPAINT = 0x0001 | 0x0004 | 0x0080 | 0x0400  # INVALIDATE ERASE ALLCHILDREN FRAME

MIN_OPACITY = 20

HWND_TOPMOST = wintypes.HWND(-1)
HWND_NOTOPMOST = wintypes.HWND(-2)

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

SW_HIDE = 0
SW_SHOW = 5
SW_SHOWMINNOACTIVE = 7
SW_SHOWNA = 8
SW_RESTORE = 9

MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_NOREPEAT = 0x4000

VK_SPACE = 0x20
VK_C = 0x43
VK_G = 0x47
VK_H = 0x48
VK_M = 0x4D
VK_X = 0x58
VK_F12 = 0x7B

WM_QUIT = 0x0012
WM_USER = 0x0400
WM_HOTKEY = 0x0312
PM_NOREMOVE = 0x0000

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

PROCESS_EXE = "chatgpt.exe"

# The controller runs in this same process, and its own executable is
# "ChatGPT-Controller.exe" - which also contains "chatgpt". Remember our own
# PID so a tolerant name match can never mistake our window for ChatGPT's.
_OWN_PID = os.getpid()


def _is_chatgpt_exe(name):
    """True for ChatGPT's executable, tolerant of a rename such as
    "ChatGPT.exe" -> "ChatGPT Desktop.exe". Never matches our own
    "ChatGPT-Controller.exe"."""
    name = (name or "").lower()
    return "chatgpt" in name and "controller" not in name


STATE_FILE = Path.home() / ".chatgpt-controller" / "window_state.json"


def _style_to_int(value):
    # GetWindowLongW returns a signed LONG; keep the bits unsigned.
    return value & 0xFFFFFFFF


def _int_to_style(value):
    value &= 0xFFFFFFFF
    return value - 0x100000000 if value & 0x80000000 else value


def read_style(hwnd, which=GWL_EXSTYLE):
    ctypes.set_last_error(0)
    result = user32.GetWindowLongW(hwnd, which)
    error = ctypes.get_last_error()

    if result == 0 and error != 0:
        raise ctypes.WinError(error)

    return _style_to_int(result)


def write_style(hwnd, style, which=GWL_EXSTYLE):
    ctypes.set_last_error(0)
    result = user32.SetWindowLongW(hwnd, which, _int_to_style(style))
    error = ctypes.get_last_error()

    if result == 0 and error != 0:
        raise ctypes.WinError(error)


def set_topmost(hwnd, enabled):
    if not user32.SetWindowPos(
            hwnd,
            HWND_TOPMOST if enabled else HWND_NOTOPMOST,
            0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED):
        raise ctypes.WinError(ctypes.get_last_error())


def set_window_chrome(hwnd, tool_window=True, snappable=False):
    """For the app's OWN window. Optionally keep it off the taskbar and
    Alt+Tab (WS_EX_TOOLWINDOW, no WS_EX_APPWINDOW) and remove the Windows 11
    snap bar (WS_MAXIMIZEBOX). The caller hides / shows the window around
    this call so the taskbar notices the change."""
    ex = read_style(hwnd)
    desired_ex = ((ex | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW) if tool_window else ex
    if desired_ex != ex:
        write_style(hwnd, desired_ex)

    st = read_style(hwnd, GWL_STYLE)
    desired_st = st if snappable else (st & ~WS_MAXIMIZEBOX)
    if desired_st != st:
        write_style(hwnd, desired_st, GWL_STYLE)


def window_pid(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def _process_exe(pid):
    handle = kernel32.OpenProcess(
        PROCESS_QUERY_LIMITED_INFORMATION, False, pid)

    if not handle:
        return ""

    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)

        if not kernel32.QueryFullProcessImageNameW(
                handle, 0, buffer, ctypes.byref(size)):
            return ""

        return os.path.basename(buffer.value).lower()
    finally:
        kernel32.CloseHandle(handle)


def is_chatgpt_window(hwnd, expected_pid):
    """True if the window exists, even hidden, and belongs to ChatGPT."""
    if not hwnd or not user32.IsWindow(hwnd):
        return False

    pid = window_pid(hwnd)
    return (pid == expected_pid and pid != _OWN_PID
            and _is_chatgpt_exe(_process_exe(pid)))


def find_visible_chatgpt_window():
    """ChatGPT's visible, unowned top-level window, or None."""
    exe_by_pid = {}
    found = []

    def callback(hwnd, _):
        if (not user32.IsWindowVisible(hwnd)
                or user32.GetWindow(hwnd, GW_OWNER)):
            return True

        pid = window_pid(hwnd)

        if pid == _OWN_PID:
            return True  # our own controller window, never ChatGPT

        if pid not in exe_by_pid:
            exe_by_pid[pid] = _process_exe(pid)

        if not _is_chatgpt_exe(exe_by_pid[pid]):
            return True

        found.append(hwnd)
        return False

    user32.EnumWindows(WNDENUMPROC(callback), 0)
    return found[0] if found else None


def force_foreground(hwnd):
    """Brings a window to the front and gives it keyboard focus.

    Windows only lets the app that owns the foreground change it, so this
    briefly attaches to the current foreground thread's input. Returns
    True only if the window really is in the foreground afterwards.
    """
    if not hwnd or not user32.IsWindow(hwnd):
        return False

    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)

    if user32.GetForegroundWindow() == hwnd:
        return True

    foreground = user32.GetForegroundWindow()
    current_thread = kernel32.GetCurrentThreadId()
    foreground_thread = (
        user32.GetWindowThreadProcessId(foreground, None)
        if foreground else 0
    )

    attached = bool(
        foreground_thread
        and foreground_thread != current_thread
        and user32.AttachThreadInput(current_thread, foreground_thread, True)
    )

    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(current_thread, foreground_thread, False)

    return user32.GetForegroundWindow() == hwnd


# Chromium apps such as ChatGPT stop accepting keystrokes if they are hidden
# while focused and then shown again: Windows still reports them as the
# focused window, so they never get a fresh "activated" message. These
# helpers make sure focus really moves away on hide and really comes back.

def hide_window(hwnd):
    """Hides a window; if it had focus, hands focus to the desktop so the
    app sees itself lose focus properly."""
    had_focus = user32.GetForegroundWindow() == hwnd
    user32.ShowWindow(hwnd, SW_HIDE)

    if had_focus:
        force_foreground(user32.GetShellWindow())


def reactivate(hwnd):
    """Gives a window a genuine fresh activation (desktop, then back), so a
    Chromium window that stopped taking keys accepts them again."""
    force_foreground(user32.GetShellWindow())
    time.sleep(0.03)
    return force_foreground(hwnd)


# --------------------------------------------------
# ChatGPT message box (UI Automation)
# --------------------------------------------------

# Bringing ChatGPT to the front does not always put the text cursor in its
# message box: depending on what happened before (e.g. a hide / show), focus
# can land on the page itself, and Ctrl+V / Enter then go nowhere. UI
# Automation lets us find the message box and focus it directly.

_uia = None
_uia_module = None


def _get_uia():
    global _uia, _uia_module

    if _uia is None:
        import comtypes.client

        try:
            from comtypes.gen import UIAutomationClient as module
        except ImportError:
            module = comtypes.client.GetModule("UIAutomationCore.dll")

        _uia = comtypes.client.CreateObject(
            module.CUIAutomation, interface=module.IUIAutomation)
        _uia_module = module

    return _uia, _uia_module


def _text_field_focused(uia, module, pid):
    try:
        element = uia.GetFocusedElement()
        return (
            element.CurrentProcessId == pid
            and element.CurrentControlType == module.UIA_EditControlTypeId
        )
    except Exception:
        return False


# Class name of ChatGPT's composer (a rich-text editor). Kept here so a UI
# change is a one-line fix; if it stops matching, focus_message_box falls
# back to the first edit field in the window.
MESSAGE_BOX_CLASS = "ProseMirror"


def focus_message_box(hwnd):
    """Puts the text cursor in ChatGPT's message box, unless a text field
    in ChatGPT already has it.

    Returns True if a ChatGPT text field has focus afterwards, False if
    not, and None if UI Automation is unavailable.
    """
    try:
        uia, module = _get_uia()
    except Exception:
        return None

    pid = window_pid(hwnd)

    if _text_field_focused(uia, module, pid):
        return True

    any_edit = uia.CreatePropertyCondition(
        module.UIA_ControlTypePropertyId,
        module.UIA_EditControlTypeId)
    # Prefer the known composer class; fall back to any edit field in the
    # window if a UI update renamed or replaced it.
    composer = uia.CreateAndCondition(
        any_edit,
        uia.CreatePropertyCondition(
            module.UIA_ClassNamePropertyId, MESSAGE_BOX_CLASS),
    )

    # Chromium builds its accessibility tree on first request, so the box
    # may not be found on the very first try.
    for _ in range(3):
        try:
            root = uia.ElementFromHandle(hwnd)
            box = (root.FindFirst(module.TreeScope_Descendants, composer)
                   or root.FindFirst(module.TreeScope_Descendants, any_edit))

            if box:
                box.SetFocus()
                time.sleep(0.03)

                if _text_field_focused(uia, module, pid):
                    return True

        except Exception:
            pass

        time.sleep(0.1)

    return False


# Accessibility names (lower-case) of the "start dictation" control, which is
# shown only while dictation is OFF. A tuple so a rename is a one-line fix.
# It must NOT include the stop / submit controls shown WHILE dictating: mic-on
# detection relies on this control being absent (state None) during dictation.
DICTATE_NAMES = ("dictate", "start dictation", "dictation")


def is_send_button(name):
    # "Send prompt" / "Send message"; only present while the message box has
    # content (when empty, ChatGPT shows "Start Voice" in its place). Matched
    # by prefix so a label tweak still works; "send feedback" is excluded.
    # If this ever stops matching, capture+send still fires via its grace
    # timer, so a miss degrades rather than breaks.
    return name.startswith("send") and "feedback" not in name


def is_dictate_button(name):
    return name in DICTATE_NAMES


def send_button_state(hwnd):
    """True if ChatGPT's send button is enabled, False if disabled (e.g.
    while an attachment is still uploading), None if not found."""
    return button_state(hwnd, is_send_button)


def dictate_button_state(hwnd):
    """True if dictation is off and can be started, False if the Dictate
    button is disabled, None if it is not shown (e.g. already dictating)."""
    return button_state(hwnd, is_dictate_button)


def button_state(hwnd, matches):
    """Enabled state of the first ChatGPT button whose lower-case name
    satisfies matches(name): True / False, or None if there is no such
    button or UI Automation is unavailable."""
    try:
        uia, module = _get_uia()
        buttons = uia.ElementFromHandle(hwnd).FindAll(
            module.TreeScope_Descendants,
            uia.CreatePropertyCondition(
                module.UIA_ControlTypePropertyId,
                module.UIA_ButtonControlTypeId))

        for i in range(buttons.Length):
            button = buttons.GetElement(i)
            name = (button.CurrentName or "").lower()

            if matches(name):
                return bool(button.CurrentIsEnabled)

    except Exception:
        pass

    return None


# --------------------------------------------------
# Window manager
# --------------------------------------------------

class WindowManager:
    """Pins ChatGPT on top and removes it from the taskbar / Alt+Tab.

    All public methods are thread-safe. restore() puts the window back
    the way it was; a small state file lets a later run find and restore
    a window left modified (or hidden) by a run that did not exit cleanly.
    """

    def __init__(self):
        self._lock = threading.RLock()
        self._reset()
        self.active = False
        self.status = "Off"
        # Survive reconnects: they are settings, not window state.
        self.opacity = 100
        self.ghost = False
        self.shield = False
        self.shield_error = None

    def _reset(self):
        self.hwnd = None
        self.pid = 0
        self.original_style = 0
        self.original_wstyle = 0
        self.hidden_by_us = False
        self.was_minimized = False
        self._applied_alpha = None

    def _has_valid_window(self):
        return (
            bool(self.hwnd)
            and bool(user32.IsWindow(self.hwnd))
            and window_pid(self.hwnd) == self.pid
        )

    # ---- public API --------------------------------

    def start(self):
        with self._lock:
            self.active = True
            self.refresh()

    def stop(self):
        with self._lock:
            self.restore()
            self.active = False
            self.status = "Off"

    def refresh(self):
        with self._lock:
            if not self.active:
                return

            try:
                if not self._connect():
                    self.status = "Waiting for ChatGPT"
                    return

                # Shield first, before any style-change hide/show, so a
                # freshly reconnected window never flashes into a capture.
                self._reapply_shield()
                self._apply_styles()
                self._apply_effects()
                self._update_status()

            except OSError as e:
                self.status = f"Error: {e}"

    def set_opacity(self, percent):
        """Opacity of the pinned ChatGPT window, MIN_OPACITY..100."""
        with self._lock:
            self.opacity = max(MIN_OPACITY, min(100, int(round(percent))))
            self._apply_effects_if_connected()

    def set_ghost(self, enabled):
        """Ghost mode: ChatGPT is see-through and mouse clicks pass through
        it to the window below. Keyboard focus still works."""
        with self._lock:
            self.ghost = bool(enabled)
            self._apply_effects_if_connected()

    def set_shield(self, enabled):
        """Hide the pinned ChatGPT window from screen sharing, recording and
        screenshots (SetWindowDisplayAffinity). It stays visible on the
        physical monitor. A no-op until ChatGPT is connected; refresh()
        re-applies it whenever the window (re)connects."""
        with self._lock:
            self.shield = bool(enabled)
            self.shield_error = None
            self._apply_shield_if_connected()

    def _apply_shield_if_connected(self):
        if not self.active:
            return

        try:
            if self._has_valid_window():
                capture_shield.set_hidden(self.hwnd, self.shield)
                self.shield_error = None
        except OSError as e:
            self.shield_error = str(e)

    def _reapply_shield(self):
        """Called from refresh(): if shielding is on, make sure the current
        ChatGPT window is excluded from capture. Cheap (just a status read)
        when already applied; re-injects after a reconnect to a new window."""
        if not self.shield:
            return

        try:
            capture_shield.set_hidden(self.hwnd, True)
            self.shield_error = None
        except OSError as e:
            self.shield_error = str(e)

    def effective_opacity(self):
        # Opacity is driven solely by the slider now; ghost mode no longer
        # changes it. Click-through still needs a layered window, so ghost at
        # 100% keeps full opacity (alpha 255) - see _apply_effects.
        return self.opacity

    def toggle_visibility(self):
        with self._lock:
            if not self.active:
                return

            try:
                if not self._connect():
                    self.status = "Open ChatGPT first"
                    return

                if user32.IsWindowVisible(self.hwnd):
                    self._hide()
                else:
                    self._show()

            except OSError as e:
                self.status = f"Error: {e}"

    def set_visible(self, visible):
        """Force ChatGPT shown or hidden (not a toggle). Used by the panic
        key. A no-op if it is already in that state or not connected."""
        with self._lock:
            if not self.active:
                return

            try:
                if not self._connect():
                    return

                is_visible = bool(user32.IsWindowVisible(self.hwnd))

                if visible and not is_visible:
                    self._show()
                elif not visible and is_visible:
                    self._hide()

            except OSError as e:
                self.status = f"Error: {e}"

    def find_chatgpt(self):
        """ChatGPT's window if it is open and visible, else None."""
        with self._lock:
            if self._has_valid_window():
                return (
                    self.hwnd if user32.IsWindowVisible(self.hwnd) else None
                )

        return find_visible_chatgpt_window()

    def restore(self):
        with self._lock:
            if not self._has_valid_window():
                if self.hwnd:
                    _delete_state()

                self._reset()
                return

            try:
                self._restore_window()
            finally:
                self._reset()

    # ---- internals ---------------------------------

    def _update_status(self):
        if self.hidden_by_us and not user32.IsWindowVisible(self.hwnd):
            self.status = "ChatGPT hidden"
        else:
            self.status = "ChatGPT pinned on top"

    def _connect(self):
        if self._has_valid_window():
            return True

        self._reset()

        if self._resume_saved_state():
            return True

        hwnd = find_visible_chatgpt_window()

        if not hwnd:
            return False

        pid = window_pid(hwnd)
        style = read_style(hwnd)  # raises before anything is assigned
        wstyle = read_style(hwnd, GWL_STYLE)

        self.hwnd = hwnd
        self.pid = pid
        self.original_style = style
        self.original_wstyle = wstyle
        self._save_state()
        return True

    def _disable_snap(self):
        """Drop WS_MAXIMIZEBOX so Windows 11 does not pop its Snap Layouts /
        Snap Assist bar when the pinned window is grabbed and dragged. The
        window stays resizable. No hide / show or frame change is needed:
        the snap UI reads the live style when the drag begins."""
        current = read_style(self.hwnd, GWL_STYLE)

        if current & WS_MAXIMIZEBOX:
            write_style(self.hwnd, current & ~WS_MAXIMIZEBOX, GWL_STYLE)

    def _apply_styles(self):
        self._disable_snap()

        current = read_style(self.hwnd)
        desired = (current | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW

        # Only the taskbar styles need the hide / show below.
        style_changed = (current & TASKBAR_STYLES) != (desired & TASKBAR_STYLES)
        already_topmost = bool(current & WS_EX_TOPMOST)

        if not style_changed and already_topmost:
            return

        was_visible = bool(user32.IsWindowVisible(self.hwnd))
        was_minimized = bool(user32.IsIconic(self.hwnd))
        was_foreground = user32.GetForegroundWindow() == self.hwnd

        # The taskbar only notices the style change after hide + show.
        if style_changed and was_visible:
            hide_window(self.hwnd)

        try:
            if style_changed:
                write_style(self.hwnd, desired)

            set_topmost(self.hwnd, True)

        finally:
            if style_changed and was_visible:
                self._show_again(was_minimized, was_foreground)

    def _apply_effects_if_connected(self):
        if not self.active:
            return

        try:
            if self._has_valid_window():
                self._apply_effects()
        except OSError as e:
            self.status = f"Error: {e}"

    def _apply_effects(self):
        """Opacity and click-through. Needs no hide / show, unlike the
        taskbar styles."""
        current = read_style(self.hwnd)
        opacity = self.effective_opacity()
        # Click-through (WS_EX_TRANSPARENT) only works on a layered window, so
        # ghost forces the layer on even at 100% (fully opaque, alpha 255).
        layered = opacity < 100 or self.ghost

        desired = (
            (current & ~EFFECT_STYLES)
            | (self.original_style & EFFECT_STYLES)
            | (WS_EX_LAYERED if layered else 0)
            | (WS_EX_TRANSPARENT if self.ghost else 0)
        )

        if desired != current:
            write_style(self.hwnd, desired)

        if layered:
            alpha = round(opacity * 255 / 100)

            if desired != current or self._applied_alpha != alpha:
                if not user32.SetLayeredWindowAttributes(
                        self.hwnd, 0, alpha, LWA_ALPHA):
                    raise ctypes.WinError(ctypes.get_last_error())

                self._applied_alpha = alpha

        elif self._applied_alpha is not None:
            # Back to solid: make sure it repaints fully.
            user32.RedrawWindow(self.hwnd, None, None, RDW_REPAINT)
            self._applied_alpha = None

    def _show_again(self, minimized, activate):
        if minimized:
            user32.ShowWindow(self.hwnd, SW_SHOWMINNOACTIVE)
            return

        # SW_SHOW / SW_SHOWNA keep the maximized state.
        user32.ShowWindow(self.hwnd, SW_SHOW if activate else SW_SHOWNA)

        if activate:
            force_foreground(self.hwnd)

    def _hide(self):
        self.was_minimized = bool(user32.IsIconic(self.hwnd))
        hide_window(self.hwnd)
        self.hidden_by_us = not user32.IsWindowVisible(self.hwnd)
        self._save_state()

        self.status = (
            "ChatGPT hidden" if self.hidden_by_us else "Hide failed"
        )

    def _show(self):
        # Apply styles AND the capture shield while still hidden, so the
        # window is already excluded from capture the instant it appears:
        # otherwise it flashes into a screen share until the next refresh.
        self._apply_styles()
        self._apply_effects()
        self._reapply_shield()

        # SW_RESTORE only when minimized; it would un-maximize otherwise.
        user32.ShowWindow(
            self.hwnd,
            SW_RESTORE if user32.IsIconic(self.hwnd) else SW_SHOW)
        force_foreground(self.hwnd)

        # Re-assert after showing too: Chromium can recreate its render
        # surface (a child window) on show, and a new child would not carry
        # the exclusion. Covers those before the first frame is captured.
        self._reapply_shield()

        visible = bool(user32.IsWindowVisible(self.hwnd))
        self.hidden_by_us = not visible
        self.was_minimized = False
        self._save_state()

        self.status = "ChatGPT pinned on top" if visible else "Show failed"

    def _restore_window(self):
        hwnd = self.hwnd
        visible = bool(user32.IsWindowVisible(hwnd))
        minimized = bool(user32.IsIconic(hwnd))
        restore_visibility = visible or self.hidden_by_us
        restored = False

        # Put the window back into screen capture if we had excluded it.
        try:
            capture_shield.set_hidden(hwnd, False)
        except OSError:
            pass

        # Restore WS_MAXIMIZEBOX (and so the snap bar) if we removed it.
        try:
            if self.original_wstyle & WS_MAXIMIZEBOX:
                wstyle = read_style(hwnd, GWL_STYLE)
                if not (wstyle & WS_MAXIMIZEBOX):
                    write_style(hwnd, wstyle | WS_MAXIMIZEBOX, GWL_STYLE)
        except OSError:
            pass

        try:
            current = read_style(hwnd)
            restored_style = (
                (current & ~MANAGED_STYLES)
                | (self.original_style & MANAGED_STYLES)
            )
            style_changed = current != restored_style

            if style_changed and visible:
                hide_window(hwnd)

            if style_changed:
                write_style(hwnd, restored_style)

                if (current & WS_EX_LAYERED) and not (
                        restored_style & WS_EX_LAYERED):
                    user32.RedrawWindow(hwnd, None, None, RDW_REPAINT)

            set_topmost(hwnd, bool(self.original_style & WS_EX_TOPMOST))
            restored = True

        except OSError as e:
            self.status = f"Restore error: {e}"

        finally:
            if restore_visibility:
                user32.ShowWindow(
                    hwnd,
                    SW_SHOWMINNOACTIVE
                    if minimized or (self.hidden_by_us and self.was_minimized)
                    else SW_SHOWNA)

        # Keep the state file if restoring failed, so the next run still
        # knows the original style.
        if restored:
            _delete_state()

    # ---- saved state -------------------------------

    def _resume_saved_state(self):
        try:
            state = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            hwnd = int(state["hwnd"])
            pid = int(state["pid"])
            original_style = int(state["original_style"])
        except FileNotFoundError:
            return False
        except (OSError, ValueError, KeyError, TypeError):
            _delete_state()
            return False

        if not is_chatgpt_window(hwnd, pid):
            # ChatGPT was restarted: that window no longer exists.
            _delete_state()
            return False

        self.hwnd = hwnd
        self.pid = pid
        self.original_style = original_style
        # Older state files predate this key: assume the window had a maximise
        # box (the usual case) so restore re-adds it and the snap bar returns.
        try:
            self.original_wstyle = int(state.get("original_wstyle", WS_MAXIMIZEBOX))
        except (ValueError, TypeError):
            self.original_wstyle = WS_MAXIMIZEBOX
        self.hidden_by_us = bool(state.get("hidden_by_us"))
        self.was_minimized = bool(state.get("was_minimized"))
        return True

    def _save_state(self):
        try:
            STATE_FILE.parent.mkdir(exist_ok=True)
            STATE_FILE.write_text(json.dumps({
                "hwnd": self.hwnd,
                "pid": self.pid,
                "original_style": self.original_style,
                "original_wstyle": self.original_wstyle,
                "hidden_by_us": self.hidden_by_us,
                "was_minimized": self.was_minimized,
            }), encoding="utf-8")
        except OSError:
            pass


def _delete_state():
    try:
        STATE_FILE.unlink()
    except OSError:
        pass


# --------------------------------------------------
# Global hotkeys
# --------------------------------------------------

class GlobalHotkeys:
    """Registers system-wide hotkeys on a background thread.

    bindings: {id: (modifiers, virtual_key)}. Pressed ids are queued;
    read them from the GUI thread with poll().
    """

    def __init__(self, bindings):
        self._bindings = bindings
        self._pressed = queue.SimpleQueue()
        self._ready = threading.Event()
        self._thread = None
        self._thread_id = 0
        self.errors = []

    def start(self):
        self._thread = threading.Thread(
            target=self._run, name="GlobalHotkeys", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2)
        return not self.errors

    def poll(self):
        pressed = []

        while True:
            try:
                pressed.append(self._pressed.get_nowait())
            except queue.Empty:
                return pressed

    def stop(self):
        if self._thread and self._thread.is_alive():
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            self._thread.join(timeout=2)

        self._thread = None

    def _run(self):
        msg = wintypes.MSG()

        # Create this thread's message queue before anyone posts to it.
        user32.PeekMessageW(
            ctypes.byref(msg), None, WM_USER, WM_USER, PM_NOREMOVE)
        self._thread_id = kernel32.GetCurrentThreadId()

        registered = []

        for hotkey_id, (modifiers, key) in self._bindings.items():
            if user32.RegisterHotKey(None, hotkey_id, modifiers, key):
                registered.append(hotkey_id)
            else:
                self.errors.append(
                    f"hotkey {hotkey_id}: "
                    f"{ctypes.WinError(ctypes.get_last_error()).strerror}")

        self._ready.set()

        try:
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == WM_HOTKEY:
                    self._pressed.put(msg.wParam)
        finally:
            for hotkey_id in registered:
                user32.UnregisterHotKey(None, hotkey_id)

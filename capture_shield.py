"""Hides windows from screen sharing, screen recording and screenshots.

Uses SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) (Windows 10 2004+):
the window looks normal on the monitor but is left out of every capture
(Zoom, Teams, Meet, Discord, OBS, Snipping Tool, PrintScreen...).

Windows only lets a process set this on its own windows. For a window of
another process (ChatGPT) a tiny x64 stub that makes the call is written
into that process and run there with CreateRemoteThread. user32.dll is
loaded at the same address in every process of a session, so the function
address taken from this process is valid in the other one too.

Uses only ctypes, so it adds no dependencies to the PyInstaller build.
"""

import ctypes
import os
import struct
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WDA_NONE = 0x00
WDA_EXCLUDEFROMCAPTURE = 0x11

GA_ROOT = 2

PROCESS_CREATE_THREAD = 0x0002
PROCESS_VM_OPERATION = 0x0008
PROCESS_VM_READ = 0x0010
PROCESS_VM_WRITE = 0x0020
PROCESS_QUERY_INFORMATION = 0x0400
REMOTE_ACCESS = (
    PROCESS_CREATE_THREAD | PROCESS_VM_OPERATION | PROCESS_VM_READ
    | PROCESS_VM_WRITE | PROCESS_QUERY_INFORMATION
)

MEM_COMMIT = 0x1000
MEM_RESERVE = 0x2000
MEM_RELEASE = 0x8000
PAGE_READWRITE = 0x04
PAGE_EXECUTE_READ = 0x20

WAIT_OBJECT_0 = 0
REMOTE_TIMEOUT_MS = 3000

WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

_PROTOTYPES = {
    user32: {
        "SetWindowDisplayAffinity": (
            wintypes.BOOL, [wintypes.HWND, wintypes.DWORD]),
        "GetWindowDisplayAffinity": (
            wintypes.BOOL, [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]),
        "GetWindowThreadProcessId": (
            wintypes.DWORD, [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]),
        "GetAncestor": (wintypes.HWND, [wintypes.HWND, wintypes.UINT]),
        "IsWindow": (wintypes.BOOL, [wintypes.HWND]),
        "EnumChildWindows": (
            wintypes.BOOL, [wintypes.HWND, ctypes.c_void_p, wintypes.LPARAM]),
    },
    kernel32: {
        "OpenProcess": (
            wintypes.HANDLE, [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]),
        "CloseHandle": (wintypes.BOOL, [wintypes.HANDLE]),
        "IsWow64Process": (
            wintypes.BOOL, [wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]),
        "VirtualAllocEx": (ctypes.c_void_p, [
            wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t,
            wintypes.DWORD, wintypes.DWORD]),
        "VirtualProtectEx": (wintypes.BOOL, [
            wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t,
            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]),
        "VirtualFreeEx": (wintypes.BOOL, [
            wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t,
            wintypes.DWORD]),
        "WriteProcessMemory": (wintypes.BOOL, [
            wintypes.HANDLE, ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]),
        "FlushInstructionCache": (wintypes.BOOL, [
            wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t]),
        "CreateRemoteThread": (wintypes.HANDLE, [
            wintypes.HANDLE, ctypes.c_void_p, ctypes.c_size_t,
            ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD)]),
        "WaitForSingleObject": (
            wintypes.DWORD, [wintypes.HANDLE, wintypes.DWORD]),
        "GetExitCodeThread": (
            wintypes.BOOL, [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]),
        "GetModuleHandleW": (wintypes.HMODULE, [wintypes.LPCWSTR]),
        "GetProcAddress": (ctypes.c_void_p, [wintypes.HMODULE, ctypes.c_char_p]),
    },
}

for _dll, _functions in _PROTOTYPES.items():
    for _name, (_restype, _argtypes) in _functions.items():
        _function = getattr(_dll, _name)
        _function.restype = _restype
        _function.argtypes = _argtypes


def _window_pid(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def top_level(hwnd):
    """The top-level window containing hwnd (Tk's winfo_id() is a child)."""
    return user32.GetAncestor(hwnd, GA_ROOT) or hwnd


def is_hidden(hwnd):
    """True if the window is excluded from capture. Works for any process."""
    affinity = wintypes.DWORD()

    if not user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(affinity)):
        return False

    return affinity.value == WDA_EXCLUDEFROMCAPTURE


def child_windows(hwnd):
    """Every descendant window of hwnd (the Chromium render surfaces of an
    Electron app like ChatGPT live in child windows, not the top-level)."""
    found = []

    @WNDENUMPROC
    def callback(child, _):
        found.append(child)
        return True

    user32.EnumChildWindows(hwnd, callback, 0)
    return found


def _apply_one(hwnd, hidden, timeout_ms=REMOTE_TIMEOUT_MS):
    """Excludes a single window from (or returns it to) screen capture.
    A no-op if it is already in that state. Raises OSError on failure."""
    if not hwnd or not user32.IsWindow(hwnd):
        raise OSError("window no longer exists")

    if is_hidden(hwnd) == bool(hidden):
        return

    affinity = WDA_EXCLUDEFROMCAPTURE if hidden else WDA_NONE

    if _window_pid(hwnd) == os.getpid():
        if not user32.SetWindowDisplayAffinity(hwnd, affinity):
            raise ctypes.WinError(ctypes.get_last_error())
    else:
        _set_remote(hwnd, affinity, timeout_ms)

    if is_hidden(hwnd) != bool(hidden):
        raise OSError("Windows did not apply the change")


def set_hidden(hwnd, hidden, children=True, timeout_ms=REMOTE_TIMEOUT_MS):
    """Excludes a window from (or returns it to) screen capture.

    With children=True (the shield default) it also covers every child
    window, so an Electron app's render surface cannot flash into a capture
    during a slow hide / show. For another process that means one cross-
    process injection per child window, which is far too slow to do on every
    screenshot - so the screenshot path passes children=False to exclude
    only the top-level window (one injection), which is enough to keep the
    window out of a single grab.

    timeout_ms bounds how long each cross-process injection may block the
    caller; the screenshot path lowers it so a busy target cannot freeze
    the UI.

    Raises OSError if the top-level window fails. A child that cannot be
    set (e.g. it just vanished) is skipped rather than aborting the rest.
    """
    _apply_one(hwnd, hidden, timeout_ms)

    if not children:
        return

    for child in child_windows(hwnd):
        try:
            _apply_one(child, hidden, timeout_ms)
        except OSError:
            pass


def _build_stub(hwnd, affinity, function):
    """x64 thread routine: return SetWindowDisplayAffinity(hwnd, affinity)."""
    return (
        b"\x48\x83\xEC\x28"                          # sub  rsp, 0x28
        + b"\x48\xB9" + struct.pack("<Q", hwnd)      # mov  rcx, hwnd
        + b"\xBA" + struct.pack("<I", affinity)      # mov  edx, affinity
        + b"\x48\xB8" + struct.pack("<Q", function)  # mov  rax, function
        + b"\xFF\xD0"                                # call rax
        + b"\x48\x83\xC4\x28"                        # add  rsp, 0x28
        + b"\xC3"                                    # ret
    )


def _check(result, what):
    if not result:
        error = ctypes.get_last_error()
        raise OSError(f"{what} failed: {ctypes.WinError(error).strerror}")
    return result


def _set_remote(hwnd, affinity, timeout_ms=REMOTE_TIMEOUT_MS):
    if struct.calcsize("P") != 8:
        raise OSError("needs 64-bit Python")

    function = kernel32.GetProcAddress(
        kernel32.GetModuleHandleW("user32.dll"), b"SetWindowDisplayAffinity")
    _check(function, "GetProcAddress")

    process = _check(
        kernel32.OpenProcess(REMOTE_ACCESS, False, _window_pid(hwnd)),
        "OpenProcess")

    try:
        wow64 = wintypes.BOOL()
        if kernel32.IsWow64Process(process, ctypes.byref(wow64)) and wow64:
            raise OSError("target app is 32-bit")

        stub = _build_stub(hwnd, affinity, function)
        memory = _check(
            kernel32.VirtualAllocEx(
                process, None, len(stub), MEM_COMMIT | MEM_RESERVE,
                PAGE_READWRITE),
            "VirtualAllocEx")
        free_memory = True

        try:
            written = ctypes.c_size_t()
            _check(kernel32.WriteProcessMemory(
                process, memory, stub, len(stub), ctypes.byref(written)),
                "WriteProcessMemory")

            old = wintypes.DWORD()
            _check(kernel32.VirtualProtectEx(
                process, memory, len(stub), PAGE_EXECUTE_READ,
                ctypes.byref(old)),
                "VirtualProtectEx")
            kernel32.FlushInstructionCache(process, memory, len(stub))

            thread = _check(
                kernel32.CreateRemoteThread(
                    process, None, 0, memory, None, 0, None),
                "CreateRemoteThread")

            try:
                if kernel32.WaitForSingleObject(
                        thread, timeout_ms) != WAIT_OBJECT_0:
                    # Still running: freeing its code would crash ChatGPT.
                    free_memory = False
                    raise OSError("target app did not respond")

                result = wintypes.DWORD()
                kernel32.GetExitCodeThread(thread, ctypes.byref(result))

                if not result.value:
                    raise OSError("SetWindowDisplayAffinity was refused")
            finally:
                kernel32.CloseHandle(thread)

        finally:
            if free_memory:
                kernel32.VirtualFreeEx(process, memory, 0, MEM_RELEASE)

    finally:
        kernel32.CloseHandle(process)

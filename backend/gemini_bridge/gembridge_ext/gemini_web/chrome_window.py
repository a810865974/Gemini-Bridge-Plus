"""Windows Chrome process matching and top-level window discovery helpers."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from .virtual_desktop import (
    is_window_on_current_desktop,
    move_window_to_current_desktop,
)


def _matches_browser(args: list[str], cfg: Any, *, require_profile: bool = False) -> bool:
    # Match whole switches only, never a substring of a URL, path or longer port.
    switches = {}
    for arg in args[1:]:
        if arg == "--":
            break
        key, _, value = arg.partition("=")
        switches[key] = value
    if "--type" in switches:
        return False  # Only the browser process owns the profile and its windows.
    profile = switches.get("--user-data-dir")
    profile_matches = bool(
        profile and cfg.profile_dir and os.path.isabs(profile)
        and os.path.normcase(os.path.normpath(profile)) ==
        os.path.normcase(os.path.abspath(os.path.expanduser(cfg.profile_dir)))
    )
    if require_profile:
        return profile_matches
    if switches.get("--remote-debugging-port") == str(cfg.port):
        return True
    return profile_matches


def _windows_browser_action(cfg: Any, *, terminate: bool) -> int:
    import ctypes as ct
    from ctypes import wintypes as wt

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    user = ct.WinDLL("user32", use_last_error=True)
    kernel.OpenProcess.restype = wt.HANDLE
    split_args = ct.WinDLL("shell32").CommandLineToArgvW
    split_args.argtypes = [wt.LPCWSTR, ct.POINTER(ct.c_int)]
    split_args.restype = ct.POINTER(wt.LPWSTR)
    query = ct.WinDLL("ntdll").NtQueryInformationProcess
    names = {"chrome.exe", "msedge.exe", "brave.exe", "chromium.exe"}
    pids = (wt.DWORD * 1024)()
    size = wt.DWORD()
    while True:
        if not kernel.K32EnumProcesses(pids, ct.sizeof(pids), ct.byref(size)):
            raise ct.WinError(ct.get_last_error())
        if size.value < ct.sizeof(pids):
            break
        pids = (wt.DWORD * (2 * len(pids)))()

    def matches(handle):
        image = ct.create_unicode_buffer(32768)
        length = wt.DWORD(len(image))
        if not kernel.QueryFullProcessImageNameW(handle, 0, image, ct.byref(length)):
            return False
        if Path(image.value).name.lower() not in names:
            return False
        # ProcessCommandLineInformation (60) returns a UNICODE_STRING followed by its data.
        buf = ct.create_string_buffer(65536 + 2 * ct.sizeof(ct.c_void_p))
        if query(handle, 60, buf, ct.sizeof(buf), None) != 0:
            return False
        cmd = wt.LPWSTR.from_buffer(buf, ct.sizeof(ct.c_void_p)).value
        if not cmd:
            return False
        count = ct.c_int()
        argv = split_args(cmd, ct.byref(count))
        if not argv:
            return False
        try:
            return _matches_browser(argv[:count.value], cfg, require_profile=terminate)
        finally:
            kernel.LocalFree(argv)

    affected = 0
    current_pid = wt.DWORD()
    restore_hwnds: list[int] = []

    @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def restore(hwnd, pid):
        window = wt.HWND(hwnd)
        user.GetWindowThreadProcessId(window, ct.byref(current_pid))
        if current_pid.value == pid and user.IsWindowVisible(window):
            name = ct.create_unicode_buffer(256)
            user.GetClassNameW(window, name, len(name))
            if name.value.startswith("Chrome_WidgetWin_"):
                restore_hwnds.append(int(hwnd))
        return True

    # Keep the verified handle open through the action to prevent PID reuse.
    for pid in pids[:size.value // ct.sizeof(wt.DWORD)]:
        handle = wt.HANDLE(kernel.OpenProcess(0x1000, False, pid))  # QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            if not matches(handle):
                continue
            if terminate:
                target = wt.HANDLE(kernel.OpenProcess(0x100001, False, pid))  # SYNCHRONIZE | TERMINATE
                if not target:
                    raise ct.WinError(ct.get_last_error())
                try:
                    if not kernel.TerminateProcess(target, 0):
                        raise ct.WinError(ct.get_last_error())
                    if kernel.WaitForSingleObject(target, 3000) != 0:
                        raise TimeoutError("Chrome process did not exit")
                    affected += 1
                finally:
                    kernel.CloseHandle(target)
            elif not user.EnumWindows(restore, pid):
                raise ct.WinError(ct.get_last_error())
        finally:
            kernel.CloseHandle(handle)
    for hwnd_int in restore_hwnds:
        if is_window_on_current_desktop(hwnd_int) is not True:
            if not move_window_to_current_desktop(hwnd_int):
                continue
        window = wt.HWND(hwnd_int)
        user.ShowWindow(window, 9)  # SW_RESTORE
        user.SetForegroundWindow(window)
        affected += 1
    return affected


def _windows_find_chrome_pids(cfg: Any) -> set[int]:
    if os.name != "nt":
        return set()
    import ctypes as ct
    from ctypes import wintypes as wt

    kernel = ct.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wt.HANDLE
    split_args = ct.WinDLL("shell32").CommandLineToArgvW
    split_args.argtypes = [wt.LPCWSTR, ct.POINTER(ct.c_int)]
    split_args.restype = ct.POINTER(wt.LPWSTR)
    query = ct.WinDLL("ntdll").NtQueryInformationProcess
    names = {"chrome.exe", "msedge.exe", "brave.exe", "chromium.exe"}
    pids = (wt.DWORD * 1024)()
    size = wt.DWORD()
    while True:
        if not kernel.K32EnumProcesses(pids, ct.sizeof(pids), ct.byref(size)):
            return set()
        if size.value < ct.sizeof(pids):
            break
        pids = (wt.DWORD * (2 * len(pids)))()

    matched_pids: set[int] = set()
    for pid in pids[:size.value // ct.sizeof(wt.DWORD)]:
        handle = wt.HANDLE(kernel.OpenProcess(0x1000, False, pid))
        if not handle:
            continue
        try:
            image = ct.create_unicode_buffer(32768)
            length = wt.DWORD(len(image))
            if not kernel.QueryFullProcessImageNameW(handle, 0, image, ct.byref(length)):
                continue
            if Path(image.value).name.lower() not in names:
                continue
            buf = ct.create_string_buffer(65536 + 2 * ct.sizeof(ct.c_void_p))
            if query(handle, 60, buf, ct.sizeof(buf), None) != 0:
                continue
            cmd = wt.LPWSTR.from_buffer(buf, ct.sizeof(ct.c_void_p)).value
            if not cmd:
                continue
            count = ct.c_int()
            argv = split_args(cmd, ct.byref(count))
            if not argv:
                continue
            try:
                if _matches_browser(argv[:count.value], cfg, require_profile=False):
                    matched_pids.add(int(pid))
            finally:
                kernel.LocalFree(argv)
        finally:
            kernel.CloseHandle(handle)
    return matched_pids


def _windows_find_chrome_windows(cfg: Any) -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    matched_pids = _windows_find_chrome_pids(cfg)
    if not matched_pids:
        return []
    import ctypes as ct
    from ctypes import wintypes as wt

    user = ct.WinDLL("user32", use_last_error=True)
    raw_windows: list[tuple[int, bool]] = []
    current_pid = wt.DWORD()

    @ct.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def collect(hwnd, _lparam):
        window = wt.HWND(hwnd)
        user.GetWindowThreadProcessId(window, ct.byref(current_pid))
        if int(current_pid.value) in matched_pids and user.IsWindowVisible(window):
            name = ct.create_unicode_buffer(256)
            user.GetClassNameW(window, name, len(name))
            if name.value.startswith("Chrome_WidgetWin_") and user.GetWindowTextLengthW(window) > 0:
                raw_windows.append((int(hwnd), bool(user.IsIconic(window))))
        return True

    user.EnumWindows(collect, 0)
    return [
        {
            "hwnd": hwnd_int,
            "minimized": minimized,
            "onCurrentDesktop": is_window_on_current_desktop(hwnd_int),
        }
        for hwnd_int, minimized in raw_windows
    ]

"""Launch PowerShell 7 with its own Windows job and inherited desktop-app policy."""
from contextlib import ExitStack
import ctypes
from ctypes import wintypes
import msvcrt
import subprocess
import sys

import win32api
import win32con
import win32event
import win32job
import win32process


class StartupInfoEx(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE),
        ("lpAttributeList", ctypes.c_void_p),
    ]


class ProcessInfo(ctypes.Structure):
    _fields_ = [
        ("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD),
    ]


HANDLE_LIST = 0x20002
DESKTOP_APP_POLICY = 0x20012
DISABLE_PROCESS_TREE_BREAKAWAY = 2
EXTENDED_STARTUPINFO_PRESENT = 0x80000
CREATE_SUSPENDED = 0x00000004
ERROR_INVALID_PARAMETER = 87


def _configure_kernel32():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel.InitializeProcThreadAttributeList.restype = wintypes.BOOL
    kernel.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p, wintypes.DWORD, ctypes.c_size_t,
        ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p,
    ]
    kernel.UpdateProcThreadAttribute.restype = wintypes.BOOL
    kernel.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    kernel.DeleteProcThreadAttributeList.restype = None
    kernel.CreateProcessW.argtypes = [
        wintypes.LPCWSTR, wintypes.LPWSTR, ctypes.c_void_p, ctypes.c_void_p,
        wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p, wintypes.LPCWSTR,
        ctypes.POINTER(StartupInfoEx), ctypes.POINTER(ProcessInfo),
    ]
    kernel.CreateProcessW.restype = wintypes.BOOL
    return kernel


def check(success):
    if not success:
        raise ctypes.WinError(ctypes.get_last_error())


def _spawn_with_attributes(kernel, cmdline, streams, attributes, extra_flags=0):
    with ExitStack() as attr_cleanup:
        size = ctypes.c_size_t()
        kernel.InitializeProcThreadAttributeList(None, len(attributes), 0, ctypes.byref(size))
        if not size.value:
            raise ctypes.WinError(ctypes.get_last_error())
        buf = ctypes.create_string_buffer(size.value)
        check(kernel.InitializeProcThreadAttributeList(buf, len(attributes), 0, ctypes.byref(size)))
        attr_cleanup.callback(kernel.DeleteProcThreadAttributeList, buf)
        for key, value in attributes:
            check(kernel.UpdateProcThreadAttribute(
                buf, 0, ctypes.c_size_t(key), ctypes.byref(value),
                ctypes.c_size_t(ctypes.sizeof(value)), None, None,
            ))
        startup = StartupInfoEx()
        startup.cb = ctypes.sizeof(startup)
        startup.dwFlags = subprocess.STARTF_USESTDHANDLES | subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0  # SW_HIDE
        startup.hStdInput, startup.hStdOutput, startup.hStdError = streams
        startup.lpAttributeList = ctypes.addressof(buf)
        process = ProcessInfo()
        command = ctypes.create_unicode_buffer(cmdline)
        # Pass lpApplicationName=None so Windows resolves Store AppExecLink stubs cleanly.
        check(kernel.CreateProcessW(
            None, command, None, None, True,
            EXTENDED_STARTUPINFO_PRESENT | subprocess.CREATE_NO_WINDOW | extra_flags,
            None, None, ctypes.byref(startup), ctypes.byref(process),
        ))
        return process


def run(name, argv):
    kernel = _configure_kernel32()
    cmdline = subprocess.list2cmdline(argv)
    with ExitStack() as cleanup:
        job = win32job.OpenJobObject(
            win32job.JOB_OBJECT_ASSIGN_PROCESS | win32job.JOB_OBJECT_QUERY, False, name,
        )
        cleanup.callback(job.Close)
        owner = win32api.GetCurrentProcess()
        dup_handles = []
        streams = []
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            handle = win32api.DuplicateHandle(
                owner, msvcrt.get_osfhandle(stream.fileno()), owner, 0, True, win32con.DUPLICATE_SAME_ACCESS,
            )
            dup_handles.append(handle)
            streams.append(int(handle))

        def close_child_streams():
            while dup_handles:
                dup_handles.pop().Close()

        cleanup.callback(close_child_streams)
        unique_streams = list(dict.fromkeys(streams))
        handle_array = (wintypes.HANDLE * len(unique_streams))(*unique_streams)
        policy = wintypes.DWORD(DISABLE_PROCESS_TREE_BREAKAWAY)

        try:
            process = _spawn_with_attributes(
                kernel, cmdline, streams,
                ((HANDLE_LIST, handle_array), (DESKTOP_APP_POLICY, policy)),
                extra_flags=CREATE_SUSPENDED,
            )
        except OSError as exc:
            if getattr(exc, "winerror", None) != ERROR_INVALID_PARAMETER:
                raise
            process = _spawn_with_attributes(
                kernel, cmdline, streams,
                ((HANDLE_LIST, handle_array),),
                extra_flags=CREATE_SUSPENDED,
            )
        try:
            if not win32job.IsProcessInJob(int(process.hProcess), job):
                win32job.AssignProcessToJobObject(job, int(process.hProcess))
            win32process.ResumeThread(int(process.hThread))
        except BaseException:
            win32api.TerminateProcess(int(process.hProcess), 1)
            win32api.CloseHandle(process.hThread)
            win32api.CloseHandle(process.hProcess)
            raise

        win32api.CloseHandle(process.hThread)
        cleanup.callback(win32api.CloseHandle, process.hProcess)
        # Release duplicated child pipe ends in the wrapper immediately so EOF is never blocked.
        close_child_streams()
        win32event.WaitForSingleObject(process.hProcess, win32event.INFINITE)
        return win32process.GetExitCodeProcess(process.hProcess)


if __name__ == "__main__":
    sys.exit(run(sys.argv[1], sys.argv[2:]))

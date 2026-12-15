"""Windows job objects for cleaning up server process trees."""
from __future__ import annotations

from contextlib import suppress
import ctypes
import os
import threading


JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JobObjectExtendedLimitInformation = 9
PROCESS_SET_QUOTA = 0x0100
PROCESS_TERMINATE = 0x0001


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]
    # Some 32-bit Unix ABIs omit the trailing padding required by Win32.
    if ctypes.sizeof(ctypes.c_size_t) == 4 and ctypes.alignment(ctypes.c_int64) == 4:
        _fields_.append(("_padding", ctypes.c_uint32))


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _load_kernel32() -> ctypes.WinDLL:
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
    )
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.TerminateJobObject.argtypes = (wintypes.HANDLE, wintypes.UINT)
    kernel32.TerminateJobObject.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


class WinJobObject:
    """Own a job handle and serialize its use with close()."""

    def __init__(self, handle: int, kernel32: ctypes.WinDLL) -> None:
        self._lock = threading.Lock()
        self._kernel32 = kernel32
        self._handle: int | None = handle

    def assign_pid(self, pid: int) -> bool:
        # Reject values that would wrap to a different DWORD process ID.
        if not isinstance(pid, int) or isinstance(pid, bool) or not 0 < pid <= 0xFFFFFFFF:
            return False

        with self._lock:
            if self._handle is None:
                return False
            try:
                process = self._kernel32.OpenProcess(
                    PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, pid,
                )
                if not process:
                    return False
                try:
                    return bool(self._kernel32.AssignProcessToJobObject(self._handle, process))
                finally:
                    self._kernel32.CloseHandle(process)
            except Exception:
                return False

    def terminate(self, exit_code: int = 1) -> bool:
        with self._lock:
            if self._handle is None:
                return False
            try:
                return bool(self._kernel32.TerminateJobObject(self._handle, exit_code))
            except Exception:
                return False

    def close(self) -> None:
        with self._lock:
            handle = self._handle
            self._handle = None
            if handle is not None:
                with suppress(Exception):
                    self._kernel32.CloseHandle(handle)

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


def create_server_job_object() -> WinJobObject | None:
    """Create an anonymous kill-on-close job when supported."""
    if os.name != "nt":
        return None

    handle = None
    try:
        kernel32 = _load_kernel32()
        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            return None

        limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if kernel32.SetInformationJobObject(
            handle, JobObjectExtendedLimitInformation, ctypes.byref(limits), ctypes.sizeof(limits),
        ):
            return WinJobObject(handle, kernel32)
    except Exception:
        pass

    if handle:
        with suppress(Exception):
            kernel32.CloseHandle(handle)
    return None

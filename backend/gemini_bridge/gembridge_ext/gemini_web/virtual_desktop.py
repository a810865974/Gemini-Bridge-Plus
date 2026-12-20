"""Windows Virtual Desktop detection and best-effort window placement.

Uses the documented public ``IVirtualDesktopManager`` COM interface for
read-only current-desktop detection (stable across all Windows 10/11 builds),
and probes known Windows 10/11 ``IVirtualDesktopManagerInternal`` IIDs for
cross-process window moves with graceful fallback if a future build changes IIDs.
"""
from __future__ import annotations

import ctypes as ct
import logging
import os
from typing import Any

logger = logging.getLogger(__name__)

# Public documented COM CLSID / IID (stable across Win10 1507 through Win11 24H2+).
CLSID_VIRTUAL_DESKTOP_MANAGER = "{AA509086-5CA9-4C25-8F95-589D3C07B48A}"
IID_VIRTUAL_DESKTOP_MANAGER = "{A5CD92FF-29BE-454C-8D04-D82879FB3F1B}"

# Internal Shell service + view collection + object array (used for cross-process moves).
CLSID_IMMERSIVE_SHELL = "{C2F03A33-21F5-47FA-B4BB-156362A2F239}"
CLSID_VIRTUAL_DESKTOP_MANAGER_INTERNAL = "{C5E0CDCA-7B6E-41B2-9FC4-D93975CC467B}"
IID_SERVICE_PROVIDER = "{6D5140C1-7436-11CE-8034-00AA006009FA}"
IID_IAPPLICATION_VIEW_COLLECTION = "{1841C6D7-4F9D-42C0-AF41-8747538F10E5}"
IID_IOBJECT_ARRAY = "{92CA9DCD-5622-4BBA-A805-5E9F541BD8C9}"
IID_IUNKNOWN = "{00000000-0000-0000-C000-000000000046}"

# Ordered newest-first across Win11 24H2 -> Win11 23H2 -> Win11 22H2 -> Win10 2004-22H2.
# Tuple: (iid_str, label, has_monitor_arg, move_slot, current_slot, desktops_slot, create_slot)
_INTERNAL_MANAGER_SPECS: tuple[tuple[str, str, bool, int, int, int, int], ...] = (
    ("{53F5CA0B-158F-4124-900C-057158060B27}", "win11_24h2", False, 4, 6, 7, 11),
    ("{A3175F2D-239C-4BD2-8AA0-EEBA8B0B138E}", "win11_23h2", False, 4, 6, 7, 10),
    ("{B2F925B9-5A0F-4D2E-9F4D-2B1507593C10}", "win11_22h2", True, 4, 6, 8, 11),
    ("{F31574D6-B682-4CDC-BD56-1827860ABEC6}", "win10_2004", False, 4, 6, 7, 10),
)

_CLSCTX_ALL = 0x17
_COINIT_APARTMENTTHREADED = 0x2
_RPC_E_CHANGED_MODE = -2147417850  # 0x80010106


class _GUID(ct.Structure):
    _fields_ = [
        ("Data1", ct.c_uint32),
        ("Data2", ct.c_uint16),
        ("Data3", ct.c_uint16),
        ("Data4", ct.c_ubyte * 8),
    ]


def _guid_from_str(text: str) -> _GUID:
    ole32 = ct.WinDLL("ole32", use_last_error=True)
    ole32.IIDFromString.argtypes = [ct.c_wchar_p, ct.POINTER(_GUID)]
    ole32.IIDFromString.restype = ct.c_long
    guid = _GUID()
    hr = ole32.IIDFromString(text, ct.byref(guid))
    if hr != 0:
        raise OSError(f"IIDFromString failed for {text}: 0x{hr & 0xFFFFFFFF:08X}")
    return guid


def _vtable_fn(ptr: ct.c_void_p, slot: int, restype: Any, *argtypes: Any) -> Any:
    vtable = ct.cast(ptr, ct.POINTER(ct.POINTER(ct.c_void_p))).contents
    fn_type = ct.WINFUNCTYPE(restype, ct.c_void_p, *argtypes)
    return fn_type(vtable[slot])


def _com_release(ptr: ct.c_void_p | None) -> None:
    if ptr and ptr.value:
        try:
            _vtable_fn(ptr, 2, ct.c_ulong)(ptr)
        except Exception:
            pass


class _ComScope:
    def __init__(self) -> None:
        self._ole32: Any = None
        self._uninit = False

    def __enter__(self) -> "_ComScope":
        self._ole32 = ct.WinDLL("ole32", use_last_error=True)
        self._ole32.CoInitializeEx.argtypes = [ct.c_void_p, ct.c_uint32]
        self._ole32.CoInitializeEx.restype = ct.c_long
        self._ole32.CoUninitialize.argtypes = []
        self._ole32.CoUninitialize.restype = None
        hr = self._ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
        if hr in (0, 1):  # S_OK or S_FALSE
            self._uninit = True
        elif hr != _RPC_E_CHANGED_MODE:
            raise OSError(f"CoInitializeEx failed: 0x{hr & 0xFFFFFFFF:08X}")
        return self

    def __exit__(self, *_exc: Any) -> None:
        if self._uninit and self._ole32 is not None:
            try:
                self._ole32.CoUninitialize()
            except Exception:
                pass


def _co_create_instance(clsid_str: str, iid_str: str) -> ct.c_void_p:
    ole32 = ct.WinDLL("ole32", use_last_error=True)
    ole32.CoCreateInstance.argtypes = [
        ct.POINTER(_GUID), ct.c_void_p, ct.c_uint32, ct.POINTER(_GUID), ct.POINTER(ct.c_void_p),
    ]
    ole32.CoCreateInstance.restype = ct.c_long
    clsid = _guid_from_str(clsid_str)
    iid = _guid_from_str(iid_str)
    out = ct.c_void_p()
    hr = ole32.CoCreateInstance(ct.byref(clsid), None, _CLSCTX_ALL, ct.byref(iid), ct.byref(out))
    if hr != 0 or not out.value:
        raise OSError(f"CoCreateInstance({clsid_str}) failed: 0x{hr & 0xFFFFFFFF:08X}")
    return out


def _query_service(sp: ct.c_void_p, service_guid: str, iid_str: str) -> ct.c_void_p:
    svc = _guid_from_str(service_guid)
    iid = _guid_from_str(iid_str)
    out = ct.c_void_p()
    # IServiceProvider::QueryService is vtable slot 3.
    fn = _vtable_fn(
        sp, 3, ct.c_long,
        ct.POINTER(_GUID), ct.POINTER(_GUID), ct.POINTER(ct.c_void_p),
    )
    hr = fn(sp, ct.byref(svc), ct.byref(iid), ct.byref(out))
    if hr != 0 or not out.value:
        raise OSError(f"QueryService({iid_str}) failed: 0x{hr & 0xFFFFFFFF:08X}")
    return out


def is_window_on_current_desktop(hwnd: int) -> bool | None:
    """Return True if ``hwnd`` is on the active Windows Virtual Desktop, False if on another, None on failure."""
    if os.name != "nt" or not hwnd:
        return None
    try:
        with _ComScope():
            vdm = None
            try:
                vdm = _co_create_instance(CLSID_VIRTUAL_DESKTOP_MANAGER, IID_VIRTUAL_DESKTOP_MANAGER)
                on_current = ct.c_int(0)
                # IVirtualDesktopManager::IsWindowOnCurrentVirtualDesktop is vtable slot 3.
                fn = _vtable_fn(vdm, 3, ct.c_long, ct.c_void_p, ct.POINTER(ct.c_int))
                hr = fn(vdm, ct.c_void_p(int(hwnd)), ct.byref(on_current))
                if hr != 0:
                    return None
                return bool(on_current.value)
            finally:
                _com_release(vdm)
    except Exception:
        return None


def _acquire_internal_manager(sp: ct.c_void_p) -> tuple[ct.c_void_p, tuple[str, str, bool, int, int, int, int]] | None:
    for spec in _INTERNAL_MANAGER_SPECS:
        iid_str = spec[0]
        try:
            mgr = _query_service(sp, CLSID_VIRTUAL_DESKTOP_MANAGER_INTERNAL, iid_str)
            return mgr, spec
        except OSError:
            continue
    return None


def _get_view_for_hwnd(sp: ct.c_void_p, hwnd: int) -> ct.c_void_p:
    coll = _query_service(sp, IID_IAPPLICATION_VIEW_COLLECTION, IID_IAPPLICATION_VIEW_COLLECTION)
    try:
        view = ct.c_void_p()
        # IApplicationViewCollection::GetViewForHwnd is vtable slot 6.
        fn = _vtable_fn(coll, 6, ct.c_long, ct.c_void_p, ct.POINTER(ct.c_void_p))
        hr = fn(coll, ct.c_void_p(int(hwnd)), ct.byref(view))
        if hr != 0 or not view.value:
            raise OSError(f"GetViewForHwnd failed: 0x{hr & 0xFFFFFFFF:08X}")
        return view
    finally:
        _com_release(coll)


def _get_desktop_at(mgr: ct.c_void_p, spec: tuple[str, str, bool, int, int, int, int],
                    index: int, *, create_if_missing: bool) -> tuple[ct.c_void_p, bool]:
    _, _, has_mon, _, _, desktops_slot, create_slot = spec
    created = False
    arr = ct.c_void_p()
    try:
        if has_mon:
            get_desktops = _vtable_fn(mgr, desktops_slot, ct.c_long, ct.c_void_p, ct.POINTER(ct.c_void_p))
            hr = get_desktops(mgr, None, ct.byref(arr))
        else:
            get_desktops = _vtable_fn(mgr, desktops_slot, ct.c_long, ct.POINTER(ct.c_void_p))
            hr = get_desktops(mgr, ct.byref(arr))
        if hr != 0 or not arr.value:
            raise OSError(f"GetDesktops failed: 0x{hr & 0xFFFFFFFF:08X}")
        count = ct.c_uint(0)
        hr = _vtable_fn(arr, 3, ct.c_long, ct.POINTER(ct.c_uint))(arr, ct.byref(count))
        if hr != 0:
            raise OSError(f"IObjectArray::GetCount failed: 0x{hr & 0xFFFFFFFF:08X}")
        if count.value <= index:
            if not create_if_missing:
                raise OSError(f"Virtual desktop index {index} does not exist (count={count.value})")
            new_desktop = ct.c_void_p()
            if has_mon:
                create_fn = _vtable_fn(mgr, create_slot, ct.c_long, ct.c_void_p, ct.POINTER(ct.c_void_p))
                hr = create_fn(mgr, None, ct.byref(new_desktop))
            else:
                create_fn = _vtable_fn(mgr, create_slot, ct.c_long, ct.POINTER(ct.c_void_p))
                hr = create_fn(mgr, ct.byref(new_desktop))
            if hr != 0 or not new_desktop.value:
                raise OSError(f"CreateDesktop failed: 0x{hr & 0xFFFFFFFF:08X}")
            created = True
            return new_desktop, created
        iid_unk = _guid_from_str(IID_IUNKNOWN)
        desktop = ct.c_void_p()
        get_at = _vtable_fn(arr, 4, ct.c_long, ct.c_uint, ct.POINTER(_GUID), ct.POINTER(ct.c_void_p))
        hr = get_at(arr, ct.c_uint(index), ct.byref(iid_unk), ct.byref(desktop))
        if hr != 0 or not desktop.value:
            raise OSError(f"IObjectArray::GetAt({index}) failed: 0x{hr & 0xFFFFFFFF:08X}")
        return desktop, created
    finally:
        _com_release(arr)


def _com_same_object(ptr_a: ct.c_void_p | None, ptr_b: ct.c_void_p | None) -> bool:
    """Compare two COM interface pointers by canonical IUnknown identity (vtable slot 0)."""
    if not ptr_a or not ptr_a.value or not ptr_b or not ptr_b.value:
        return False
    unk_a = ct.c_void_p()
    unk_b = ct.c_void_p()
    try:
        iid_unk = _guid_from_str(IID_IUNKNOWN)
        qi_a = _vtable_fn(ptr_a, 0, ct.c_long, ct.POINTER(_GUID), ct.POINTER(ct.c_void_p))
        qi_b = _vtable_fn(ptr_b, 0, ct.c_long, ct.POINTER(_GUID), ct.POINTER(ct.c_void_p))
        if qi_a(ptr_a, ct.byref(iid_unk), ct.byref(unk_a)) != 0 or not unk_a.value:
            return False
        if qi_b(ptr_b, ct.byref(iid_unk), ct.byref(unk_b)) != 0 or not unk_b.value:
            return False
        return bool(unk_a.value == unk_b.value)
    except Exception:
        return False
    finally:
        _com_release(unk_a)
        _com_release(unk_b)


def move_window_to_secondary_desktop(hwnd: int, *, create_if_missing: bool = True) -> dict[str, Any]:
    """Move ``hwnd`` to fixed Virtual Desktop index 1 (Desktop 2); never bounce back to index 0. Never raises."""
    if os.name != "nt" or not hwnd:
        return {"ok": False, "moved": False, "reason": "unsupported_platform"}
    try:
        with _ComScope():
            sp = mgr = view = target_desktop = current_desktop = None
            try:
                sp = _co_create_instance(CLSID_IMMERSIVE_SHELL, IID_SERVICE_PROVIDER)
                acquired = _acquire_internal_manager(sp)
                if acquired is None:
                    return {"ok": False, "moved": False, "reason": "unsupported_windows_build"}
                mgr, spec = acquired
                _, _, has_mon, move_slot, current_slot, _, _ = spec
                view = _get_view_for_hwnd(sp, hwnd)
                target_desktop, created = _get_desktop_at(mgr, spec, 1, create_if_missing=create_if_missing)
                if not created:
                    cur = ct.c_void_p()
                    if has_mon:
                        get_cur = _vtable_fn(mgr, current_slot, ct.c_long, ct.c_void_p, ct.POINTER(ct.c_void_p))
                        hr_cur = get_cur(mgr, None, ct.byref(cur))
                    else:
                        get_cur = _vtable_fn(mgr, current_slot, ct.c_long, ct.POINTER(ct.c_void_p))
                        hr_cur = get_cur(mgr, ct.byref(cur))
                    if hr_cur == 0 and cur.value:
                        current_desktop = cur
                        if _com_same_object(current_desktop, target_desktop) and is_window_on_current_desktop(hwnd) is True:
                            res = {
                                "ok": True, "moved": True, "alreadyOnTarget": True,
                                "targetIndex": 1, "createdDesktop": False, "build": spec[1],
                            }
                            logger.info("virtual_desktop_move hwnd=%s target_index=1 result=%s", hwnd, res)
                            return res
                move_fn = _vtable_fn(mgr, move_slot, ct.c_long, ct.c_void_p, ct.c_void_p)
                hr = move_fn(mgr, view, target_desktop)
                if hr != 0:
                    res = {
                        "ok": False, "moved": False, "targetIndex": 1,
                        "reason": f"move_hr_0x{hr & 0xFFFFFFFF:08X}", "build": spec[1],
                    }
                    logger.info("virtual_desktop_move hwnd=%s target_index=1 result=%s", hwnd, res)
                    return res
                res = {
                    "ok": True, "moved": True, "alreadyOnTarget": False,
                    "targetIndex": 1, "createdDesktop": created, "build": spec[1],
                }
                logger.info("virtual_desktop_move hwnd=%s target_index=1 result=%s", hwnd, res)
                return res
            finally:
                _com_release(current_desktop)
                _com_release(target_desktop)
                _com_release(view)
                _com_release(mgr)
                _com_release(sp)
    except Exception as exc:
        res = {"ok": False, "moved": False, "reason": str(exc) or exc.__class__.__name__}
        logger.info("virtual_desktop_move hwnd=%s target_index=1 result=%s", hwnd, res)
        return res


def move_window_to_current_desktop(hwnd: int) -> bool:
    """Best-effort move ``hwnd`` back to the currently active Windows Virtual Desktop."""
    if os.name != "nt" or not hwnd:
        return False
    try:
        with _ComScope():
            sp = mgr = view = current_desktop = None
            try:
                sp = _co_create_instance(CLSID_IMMERSIVE_SHELL, IID_SERVICE_PROVIDER)
                acquired = _acquire_internal_manager(sp)
                if acquired is None:
                    return False
                mgr, spec = acquired
                _, _, has_mon, move_slot, current_slot, _, _ = spec
                view = _get_view_for_hwnd(sp, hwnd)
                current_desktop = ct.c_void_p()
                if has_mon:
                    get_cur = _vtable_fn(mgr, current_slot, ct.c_long, ct.c_void_p, ct.POINTER(ct.c_void_p))
                    hr = get_cur(mgr, None, ct.byref(current_desktop))
                else:
                    get_cur = _vtable_fn(mgr, current_slot, ct.c_long, ct.POINTER(ct.c_void_p))
                    hr = get_cur(mgr, ct.byref(current_desktop))
                if hr != 0 or not current_desktop.value:
                    return False
                move_fn = _vtable_fn(mgr, move_slot, ct.c_long, ct.c_void_p, ct.c_void_p)
                ok = move_fn(mgr, view, current_desktop) == 0
                logger.info("virtual_desktop_move_current hwnd=%s ok=%s", hwnd, ok)
                return ok
            finally:
                _com_release(current_desktop)
                _com_release(view)
                _com_release(mgr)
                _com_release(sp)
    except Exception:
        return False

"""Explicit thread-safe coordinator for desktop companion windows, handles, and broadcasts (MIT)."""

from __future__ import annotations

import json
import threading
from typing import Any, Callable


class DesktopRuntime:
    """Centralized runtime state for desktop companion windows, exclusion HWNDs, and broadcasts."""

    def __init__(
        self,
        *,
        hwnd_resolver: Callable[[Any], int] | None = None,
        main_window: Any = None,
        main_visible: bool = True,
    ) -> None:
        self._lock = threading.RLock()
        self._hwnd_resolver = hwnd_resolver
        self._main_window: Any = main_window
        self._main_visible: bool = bool(main_visible)
        self._hud_window: Any = None
        self._hud_visible: bool = False
        self._detail_window: Any = None
        self._detail_visible: bool = False
        self._detail_hide_seq: int = 0
        self._archive_window: Any = None
        self._archive_visible: bool = False
        self._plan_window: Any = None
        self._plan_visible: bool = False
        self._pill_window: Any = None
        self._tray_icon: Any = None
        self._watcher: Any = None
        self._state_notifier: Callable[[dict[str, Any]], None] | None = None

    @property
    def lock(self) -> threading.RLock:
        return self._lock

    def resolve_hwnd(self, window: Any) -> int:
        if window is None:
            return 0
        resolver = self._hwnd_resolver
        if resolver is None:
            from .win32_dock import get_pywebview_hwnd

            resolver = get_pywebview_hwnd
        try:
            return int(resolver(window) or 0)
        except Exception:
            return 0

    @property
    def main_window(self) -> Any:
        with self._lock:
            return self._main_window

    @property
    def main_visible(self) -> bool:
        with self._lock:
            return self._main_visible

    def set_main_window(self, window: Any, *, visible: bool | None = None) -> None:
        with self._lock:
            self._main_window = window
            if visible is not None:
                self._main_visible = bool(visible)

    def set_main_visible(self, visible: bool) -> None:
        with self._lock:
            self._main_visible = bool(visible)

    @property
    def hud_window(self) -> Any:
        with self._lock:
            return self._hud_window

    @property
    def hud_visible(self) -> bool:
        with self._lock:
            return self._hud_visible

    def set_hud_window(self, window: Any, *, visible: bool | None = None) -> None:
        with self._lock:
            self._hud_window = window
            if visible is not None:
                self._hud_visible = bool(visible)

    def set_hud_visible(self, visible: bool) -> None:
        with self._lock:
            self._hud_visible = bool(visible)

    def is_hud_open(self) -> bool:
        with self._lock:
            return bool(self._hud_window is not None and self._hud_visible)

    @property
    def detail_window(self) -> Any:
        with self._lock:
            return self._detail_window

    @property
    def detail_visible(self) -> bool:
        with self._lock:
            return self._detail_visible

    def set_detail_window(self, window: Any, *, visible: bool | None = None) -> None:
        with self._lock:
            self._detail_window = window
            if visible is not None:
                self._detail_visible = bool(visible)

    def set_detail_visible(self, visible: bool) -> None:
        with self._lock:
            self._detail_visible = bool(visible)

    def clear_detail_window_if(self, window: Any) -> None:
        with self._lock:
            if self._detail_window is window:
                self._detail_window = None
                self._detail_visible = False

    def bump_detail_hide_seq(self) -> int:
        with self._lock:
            self._detail_hide_seq += 1
            return self._detail_hide_seq

    def should_hide_detail(self, hide_seq: int) -> bool:
        with self._lock:
            return self._detail_hide_seq == hide_seq and not self._detail_visible

    @property
    def archive_window(self) -> Any:
        with self._lock:
            return self._archive_window

    @property
    def archive_visible(self) -> bool:
        with self._lock:
            return self._archive_visible

    def set_archive_window(self, window: Any, *, visible: bool | None = None) -> None:
        with self._lock:
            self._archive_window = window
            if visible is not None:
                self._archive_visible = bool(visible)

    def set_archive_visible(self, visible: bool) -> None:
        with self._lock:
            self._archive_visible = bool(visible)

    def is_archive_open(self) -> bool:
        with self._lock:
            return bool(self._archive_window is not None and self._archive_visible)

    @property
    def plan_window(self) -> Any:
        with self._lock:
            return self._plan_window

    @property
    def plan_visible(self) -> bool:
        with self._lock:
            return self._plan_visible

    def set_plan_window(self, window: Any, *, visible: bool | None = None) -> None:
        with self._lock:
            self._plan_window = window
            if visible is not None:
                self._plan_visible = bool(visible)

    def set_plan_visible(self, visible: bool) -> None:
        with self._lock:
            self._plan_visible = bool(visible)

    def is_plan_open(self) -> bool:
        with self._lock:
            return bool(self._plan_window is not None and self._plan_visible)

    @property
    def pill_window(self) -> Any:
        with self._lock:
            return self._pill_window

    def set_pill_window(self, pill: Any) -> None:
        with self._lock:
            self._pill_window = pill

    def get_pill_hwnd(self) -> int:
        with self._lock:
            pill = self._pill_window
        if pill is None:
            return 0
        try:
            return int(getattr(pill, "hwnd", 0) or 0)
        except Exception:
            return 0

    def get_main_hwnd(self) -> int:
        with self._lock:
            win = self._main_window
        return self.resolve_hwnd(win)

    def get_hud_hwnd(self) -> int:
        with self._lock:
            win = self._hud_window
        return self.resolve_hwnd(win)

    def get_exclude_hwnds(self) -> set[int]:
        with self._lock:
            main_w = self._main_window
            detail_w = self._detail_window
            archive_w = self._archive_window
            plan_w = self._plan_window
        hwnds = (
            self.resolve_hwnd(main_w),
            self.resolve_hwnd(detail_w),
            self.resolve_hwnd(archive_w),
            self.resolve_hwnd(plan_w),
            self.get_pill_hwnd(),
        )
        return {h for h in hwnds if h}

    def secondary_windows(self) -> tuple[Any, ...]:
        with self._lock:
            return tuple(
                w for w in (self._plan_window, self._archive_window, self._detail_window, self._hud_window)
                if w is not None
            )

    @property
    def tray_icon(self) -> Any:
        with self._lock:
            return self._tray_icon

    def set_tray_icon(self, icon: Any) -> None:
        with self._lock:
            self._tray_icon = icon

    @property
    def watcher(self) -> Any:
        with self._lock:
            return self._watcher

    def set_watcher(self, watcher: Any) -> None:
        with self._lock:
            self._watcher = watcher

    def has_active_calls(self) -> bool:
        with self._lock:
            watcher = self._watcher
        if watcher is None:
            return False
        try:
            return bool(watcher.active_calls_count)
        except Exception:
            return False

    def has_pending_approvals(self) -> bool:
        with self._lock:
            watcher = self._watcher
        if watcher is None:
            return False
        try:
            return bool(watcher.has_pending_approvals)
        except Exception:
            return False

    def set_state_notifier(self, notifier: Callable[[dict[str, Any]], None] | None) -> None:
        with self._lock:
            self._state_notifier = notifier

    def notify_state_change(self, payload: dict[str, Any]) -> None:
        with self._lock:
            fn = self._state_notifier
        if callable(fn):
            try:
                fn(payload)
            except Exception:
                pass

    def collect_broadcast_targets(self) -> list[Any]:
        with self._lock:
            targets: list[Any] = []
            if self._main_window is not None and self._main_visible:
                targets.append(self._main_window)
            if self._hud_window is not None and self._hud_visible:
                targets.append(self._hud_window)
            if self._detail_window is not None and self._detail_visible:
                targets.append(self._detail_window)
            if self._archive_window is not None and self._archive_visible:
                targets.append(self._archive_window)
            if self._plan_window is not None and self._plan_visible:
                targets.append(self._plan_window)
            return targets


def open_archive_window(
    webview: Any,
    assets: Any,
    api: Any,
    runtime: DesktopRuntime,
    exiting: threading.Event,
    lock: threading.Lock,
    title: str,
) -> dict[str, Any]:
    with lock:
        with runtime.lock:
            aw = runtime.archive_window
        if aw is not None:
            try:
                aw.show()
                aw.restore()
                runtime.set_archive_visible(True)
                aw.evaluate_js("window.__gbRefreshArchive && window.__gbRefreshArchive()")
                return {"ok": True, "created": False}
            except Exception:
                runtime.set_archive_window(None, visible=False)
        aw = webview.create_window(
            title=title,
            url=assets.archive_viewer_url,
            js_api=api,
            width=940,
            height=640,
            min_size=(700, 460),
            resizable=True,
        )

        def _on_archive_closing() -> bool:
            runtime.set_archive_visible(False)
            if not exiting.is_set():
                try:
                    aw.hide()
                except Exception:
                    pass
                return False
            return True

        aw.events.closing += _on_archive_closing
        runtime.set_archive_window(aw, visible=True)
        return {"ok": True, "created": True}


def open_plan_window(
    webview: Any,
    assets: Any,
    api: Any,
    runtime: DesktopRuntime,
    exiting: threading.Event,
    lock: threading.Lock,
    title: str,
    plan_id: str = "",
) -> dict[str, Any]:
    pid = str(plan_id or "")
    with lock:
        with runtime.lock:
            pw = runtime.plan_window
        if pw is not None:
            try:
                pw.show()
                pw.restore()
                runtime.set_plan_visible(True)
                pw.evaluate_js(f"window.__gbOpenPlanDetail && window.__gbOpenPlanDetail({json.dumps(pid)})")
                return {"ok": True, "created": False}
            except Exception:
                runtime.set_plan_window(None, visible=False)
        pw = webview.create_window(
            title=title,
            url=assets.plan_detail_url(pid),
            js_api=api,
            width=1040,
            height=700,
            min_size=(760, 480),
            resizable=True,
        )

        def _on_plan_closing() -> bool:
            runtime.set_plan_visible(False)
            if not exiting.is_set():
                try:
                    pw.hide()
                except Exception:
                    pass
                return False
            return True

        pw.events.closing += _on_plan_closing
        runtime.set_plan_window(pw, visible=True)
        return {"ok": True, "created": True}

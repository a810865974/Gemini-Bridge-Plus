"""Quota probe caching, model discovery caching, and engine connectivity checks."""
from __future__ import annotations

import asyncio
from concurrent.futures import Future
import os
from pathlib import Path
import threading
import time
from typing import Any
import uuid
from ...settings import read_json, write_json
from .agy_acp import _should_use_agy_acp, run_agy_acp_probe
from .agy_runner import _fetch_agy_models_official
from .codex_rpc import CodexRpcClient
from .common import (
    DEFAULT_GEMINI_WEB2_PORT,
    DEFAULT_GEMINI_WEB_PORT,
    MODELS_CACHE_FILENAME,
    MODELS_CACHE_TTL_SEC,
    NEW_MODELS_SEEN_TTL_SEC,
    QUOTA_CACHE_FILENAME,
    VALID_ENGINES,
    _now_iso,
    is_host_quota_enabled,
)
from .config import get_multi_engine_config
from .delegate_guard import format_pilot_guard_watermark
from ..copilot_web.driver import get_copilot_web_status
from .gemini_web_runner import get_gemini_web_status
from .prompt_hygiene import _resolve_cli_binary
from .quota import _fetch_agy_quota_official, _parse_codex_quota_payload

_DEFAULT_AGY_QUOTA_FN = _fetch_agy_quota_official
_DEFAULT_AGY_MODELS_FN = _fetch_agy_models_official

_MODEL_PROBE_TIMEOUT = 25.0
_QUOTA_5H_SLOTS = (
    ("codex", "gpt5h"),
    ("agy", "agy5h"),
    ("gemini_web", "web5h"),
    ("gemini_web_2", "web2_5h"),
)
_QUOTA_AFTER_SLOTS: dict[str, tuple[tuple[str, str], ...]] = {
    "codex": (("gpt5h", "codex5h"), ("gpt7d", "codex7d")),
    "agy": (("agy5h", "agy5h"), ("agy7d", "agy7d")),
    "gemini_web": (("web5h", "web5h"), ("web7d", "web7d")),
    "gemini_web_2": (("web5h", "web2_5h"), ("web7d", "web2_7d")),
}


async def _test_copilot_web(state: Any) -> dict[str, Any]:
    cfg = get_multi_engine_config(state, include_env=False)
    port = int(cfg.get("geminiWebPort") or DEFAULT_GEMINI_WEB_PORT)
    probe = get_copilot_web_status
    return await probe(port=port)


def _format_quota_remaining(parsed: dict[str, Any], slots: tuple[tuple[str, str], ...]) -> str:
    parts = [
        f"{label} {rem}%"
        for slot_key, label in slots
        if isinstance((rem := (parsed.get(slot_key) or {}).get("remaining")), int)
    ]
    return f"，{' · '.join(parts)}" if parts else ""


def _engine_test_result(ok: bool, engine: str, binary: str, message: str, latency_ms: int | None = None) -> dict[str, Any]:
    out: dict[str, Any] = {"ok": ok, "engine": engine, "binary": binary, "message": message}
    if latency_ms is not None:
        out["latencyMs"] = latency_ms
    return out


class QuotaModelsManager:
    """Handles dual-engine quota caching, model discovery refresh, and engine diagnostics."""

    def __init__(self, mgr: Any = None, *, state: Path | None = None) -> None:
        self._mgr = mgr
        if state is not None:
            self._state = Path(state).resolve()
        elif mgr is not None:
            self._state = Path(mgr.state).resolve()
        else:
            raise ValueError("QuotaModelsManager requires either mgr or state.")
        self._quota_cache: tuple[float, dict[str, Any]] | None = None
        self._latest_5h_quota: dict[str, int] = {}
        self._quota_file_lock = threading.Lock()
        self._models_cache: tuple[float, dict[str, Any]] | None = None
        self._models_guard = threading.Lock()
        self._models_inflight: Future | None = None
        self._disk_quota_loaded = False

    def _record_5h_quotas(self, snap: dict[str, Any]) -> None:
        for eng_k, slot_k in _QUOTA_5H_SLOTS:
            info = snap.get(slot_k)
            rem = info.get("remaining") if isinstance(info, dict) else None
            if isinstance(rem, (int, float)) and not isinstance(rem, bool):
                self._latest_5h_quota[eng_k] = int(rem)

    def get_cached_codex_models(self) -> list[dict[str, Any]]:
        with self._models_guard:
            cache = self._models_cache
        if cache is not None and isinstance(cache[1], dict):
            return list(cache[1].get("codexModels") or [])
        return []

    async def _invoke_codex_probe(self, fn: Any) -> Any:
        if self._mgr is not None:
            return await self._mgr._run_codex_probe(fn)
        return await self.run_codex_probe(fn)

    async def run_codex_probe(self, fn: Any) -> Any:
        """Run a short Codex RPC probe without touching/closing a live client owned by another event loop."""
        codex = getattr(self._mgr, "codex", None) if self._mgr is not None else None
        if codex is not None and codex._is_alive():
            return await fn(codex)
        probe = CodexRpcClient()
        try:
            return await fn(probe)
        finally:
            await probe.close()

    async def _fetch_agy_quota(self, *, timeout: float = 15.0) -> dict[str, Any]:
        agy = getattr(self._mgr, "agy", None) if self._mgr is not None else None
        if _should_use_agy_acp(agy, method_name="get_usage", fallback_fn=_fetch_agy_quota_official, default_fallback=_DEFAULT_AGY_QUOTA_FN):
            try:
                res = await asyncio.wait_for(run_agy_acp_probe(self._mgr, lambda c: c.get_usage(timeout=timeout), method_name="get_usage"), timeout=timeout)
                if isinstance(res, dict) and res.get("ok"):
                    return res
            except Exception:
                pass
        return await _fetch_agy_quota_official()

    async def _fetch_agy_models(self, *, timeout: float = 15.0) -> dict[str, Any]:
        agy = getattr(self._mgr, "agy", None) if self._mgr is not None else None
        if _should_use_agy_acp(agy, method_name="list_models", fallback_fn=_fetch_agy_models_official, default_fallback=_DEFAULT_AGY_MODELS_FN):
            try:
                items = await asyncio.wait_for(run_agy_acp_probe(self._mgr, lambda c: c.list_models(), method_name="list_models"), timeout=timeout)
                if isinstance(items, list) and items:
                    return {"ok": True, "models": items, "error": ""}
            except Exception:
                pass
        return await _fetch_agy_models_official()

    def quota_cache_path(self) -> Path:
        return self._state / QUOTA_CACHE_FILENAME

    def load_quota_disk_cache(self) -> dict[str, Any] | None:
        raw = read_json(self.quota_cache_path(), None)
        return dict(raw) if isinstance(raw, dict) else None

    def save_quota_cache(self, snap: dict[str, Any]) -> None:
        with self._quota_file_lock:
            self._quota_cache = (time.monotonic(), dict(snap))
            self._record_5h_quotas(snap)
            try:
                self.quota_cache_path().parent.mkdir(parents=True, exist_ok=True)
                write_json(self.quota_cache_path(), snap)
            except Exception:
                pass

    def get_latest_5h_quotas(self) -> dict[str, int | None]:
        out: dict[str, int | None] = {eng_k: self._latest_5h_quota.get(eng_k) for eng_k, _ in _QUOTA_5H_SLOTS}
        need_load = self._quota_cache is None and not self._disk_quota_loaded
        if need_load or any(out[k] is None for k in ("codex", "agy", "gemini_web")):
            if self._quota_cache is not None:
                snap = self._quota_cache[1]
            else:
                snap = self.load_quota_disk_cache()
                self._disk_quota_loaded = True
            if isinstance(snap, dict):
                for eng_k, slot_k in _QUOTA_5H_SLOTS:
                    if out[eng_k] is None:
                        info = snap.get(slot_k)
                        rem = info.get("remaining") if isinstance(info, dict) else None
                        if isinstance(rem, (int, float)) and not isinstance(rem, bool):
                            out[eng_k] = int(rem)
        return out

    def _update_quota_cache_atomic(
        self,
        *,
        cfg: dict[str, Any],
        fallback_base: dict[str, Any] | None = None,
        codex_res: dict[str, Any] | None = None,
        agy_res: dict[str, Any] | None = None,
        web_res: dict[str, Any] | None = None,
        web2_res: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Atomically read latest disk cache, merge new results, and persist under lock."""
        with self._quota_file_lock:
            p = self.quota_cache_path()
            disk = read_json(p, None) if p.is_file() else None
            base = disk if isinstance(disk, dict) else fallback_base
            snap = self.merge_quota_snapshot(
                base, cfg=cfg, codex_res=codex_res, agy_res=agy_res, web_res=web_res, web2_res=web2_res,
            )
            self._quota_cache = (time.monotonic(), dict(snap))
            self._disk_quota_loaded = True
            self._record_5h_quotas(snap)
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                write_json(p, snap)
                if web2_res is not None:
                    from .host_quota_history import record_host_quota_sample
                    record_host_quota_sample(self._state, web2_res)
            except Exception:
                pass
            return dict(snap)

    def sync_quota_cache_config(self, cfg: dict[str, Any]) -> bool:
        """Refresh enabled flags in existing quota cache without creating a blank cache on cold start."""
        with self._quota_file_lock:
            p = self.quota_cache_path()
            disk = read_json(p, None) if p.is_file() else None
            base = (
                disk
                if isinstance(disk, dict)
                else (dict(self._quota_cache[1]) if self._quota_cache is not None else None)
            )
            if not isinstance(base, dict):
                return False
            snap = self.merge_quota_snapshot(base, cfg=cfg)
            self._quota_cache = (time.monotonic(), dict(snap))
            self._disk_quota_loaded = True
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                write_json(p, snap)
                return True
            except Exception:
                return False

    def get_pilot_guard_watermark(self, cfg: dict[str, Any] | None = None) -> str:
        c = cfg if isinstance(cfg, dict) else get_multi_engine_config(self._state, include_env=False)
        q = self._mgr._get_latest_5h_quotas() if self._mgr is not None else self.get_latest_5h_quotas()
        pm = str(c.get("planMode") or "off").strip().lower()
        return format_pilot_guard_watermark(
            codex_5h=q.get("codex"), agy_5h=q.get("agy"), web_5h=q.get("gemini_web"),
            codex_enabled=bool(c.get("codexEnabled", True)), agy_enabled=bool(c.get("agyEnabled", True)),
            gemini_web_enabled=bool(c.get("geminiWebEnabled", True) or c.get("geminiWeb2Enabled", False)),
            copilot_web_enabled=bool(c.get("copilotWebEnabled", True)),
            closed_loop_review=c.get("geminiWebClosedLoopReview", "smart"),
            copilot_closed_loop_review=c.get("copilotWebClosedLoopReview", "smart"),
            codex_auto_call=bool(c.get("codexAutoCall", True)), agy_auto_call=bool(c.get("agyAutoCall", True)),
            git_auto_commit=bool(c.get("gitAutoCommit", False)),
            plan_mode=pm if pm in ("off", "major", "strict") else "off",
        )

    def merge_quota_snapshot(
        self,
        base: dict[str, Any] | None,
        *,
        cfg: dict[str, Any],
        codex_res: dict[str, Any] | None = None,
        agy_res: dict[str, Any] | None = None,
        web_res: dict[str, Any] | None = None,
        web2_res: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        snap: dict[str, Any] = {
            "fetchedAt": _now_iso(),
            "agy5h": None, "agy7d": None, "gpt7d": None, "gpt5h": None,
            "web5h": None, "web7d": None, "web2_5h": None, "web2_7d": None,
            "codexOk": False, "codexError": "", "agyOk": False, "agyError": "",
            "webOk": False, "webError": "", "web2Ok": False, "web2Error": "",
            "codexFetchedTs": 0.0, "agyFetchedTs": 0.0, "webFetchedTs": 0.0, "web2FetchedTs": 0.0,
        }
        if isinstance(base, dict):
            snap.update(base)
        now_ts = time.time()
        snap.update(
            fetchedAt=_now_iso(),
            mode=cfg.get("mode", "auto"),
            codexEnabled=bool(cfg.get("codexEnabled", True)),
            agyEnabled=bool(cfg.get("agyEnabled", True)),
            geminiWebEnabled=bool(cfg.get("geminiWebEnabled", True)),
            geminiWeb2Enabled=is_host_quota_enabled(cfg),
        )
        if codex_res is not None:
            snap.update(gpt7d=codex_res.get("gpt7d"), gpt5h=codex_res.get("gpt5h"),
                        codexOk=bool(codex_res.get("ok")), codexError=str(codex_res.get("error") or ""),
                        codexFetchedTs=now_ts)
        if agy_res is not None:
            snap.update(agy5h=agy_res.get("agy5h"), agy7d=agy_res.get("agy7d"),
                        agyOk=bool(agy_res.get("ok")), agyError=str(agy_res.get("error") or ""),
                        agyFetchedTs=now_ts)
        if web_res is not None:
            if web_res.get("ok"):
                snap.update(web5h=web_res.get("web5h"), web7d=web_res.get("web7d"))
            snap.update(webOk=bool(web_res.get("ok")), webError=str(web_res.get("error") or ""), webFetchedTs=now_ts)
        if web2_res is not None:
            if web2_res.get("ok"):
                snap.update(web2_5h=web2_res.get("web5h"), web2_7d=web2_res.get("web7d"))
            snap.update(web2Ok=bool(web2_res.get("ok")), web2Error=str(web2_res.get("error") or ""), web2FetchedTs=now_ts)
        return snap

    def _inflight_marker_path(self, engine: str) -> Path:
        return self._state / f".quota_inflight_{engine}"

    def _is_quota_fetch_inflight(self, engine: str, *, ttl_s: float = 20.0) -> bool:
        try:
            st = self._inflight_marker_path(engine).stat()
            age = time.time() - float(st.st_mtime)
            return -2.0 <= age < ttl_s
        except OSError:
            return False

    def _touch_inflight_marker(self, engine: str) -> tuple[Path, str] | None:
        try:
            path = self._inflight_marker_path(engine)
            token = uuid.uuid4().hex
            tmp = path.with_name(f"{path.name}.{token[:8]}.tmp")
            tmp.write_text(token, encoding="utf-8")
            os.replace(tmp, path)
            return (path, token)
        except OSError:
            return None

    @staticmethod
    def _clear_inflight_marker(marker: tuple[Path, str] | None) -> None:
        if marker is None:
            return
        path, token = marker
        try:
            if path.read_text(encoding="utf-8").strip() == token:
                path.unlink(missing_ok=True)
        except OSError:
            pass

    async def _read_gemini_web_quota(self, cfg: dict[str, Any], *, force_reload: bool = True, engine: str = "gemini_web") -> dict[str, Any]:
        from ..gemini_web.usage_quota import fetch_gemini_web_quota

        is_web2 = engine == "gemini_web_2"
        port = int(cfg.get("geminiWeb2Port") or DEFAULT_GEMINI_WEB2_PORT) if is_web2 else int(cfg.get("geminiWebPort") or DEFAULT_GEMINI_WEB_PORT)
        try:
            return await fetch_gemini_web_quota(
                port=port, force_reload=force_reload, timeout_s=12.0,
                auto_launch=is_web2 and is_host_quota_enabled(cfg),
                use_host_channel=is_web2, cfg=cfg if is_web2 else None,
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _cache_quota_snapshot(self, snap: dict[str, Any]) -> dict[str, Any]:
        with self._quota_file_lock:
            self._quota_cache = (time.monotonic(), dict(snap))
            self._record_5h_quotas(snap)
        return dict(snap)

    async def get_dual_quota(self, *, force: bool = False, engine: str | None = None) -> dict[str, Any]:
        cfg = get_multi_engine_config(self._state, include_env=False)
        target_eng = str(engine or "").strip().lower()
        if target_eng not in ("codex", "agy", "gemini_web", "gemini_web_2"):
            target_eng = ""

        disk = self.load_quota_disk_cache()
        mem = dict(self._quota_cache[1]) if self._quota_cache is not None else None
        base = disk or mem
        if disk is not None and mem is not None:
            disk_ts = max(
                float(disk.get("codexFetchedTs") or 0),
                float(disk.get("agyFetchedTs") or 0),
                float(disk.get("webFetchedTs") or 0),
                float(disk.get("web2FetchedTs") or 0),
            )
            mem_ts = max(
                float(mem.get("codexFetchedTs") or 0),
                float(mem.get("agyFetchedTs") or 0),
                float(mem.get("webFetchedTs") or 0),
                float(mem.get("web2FetchedTs") or 0),
            )
            base = disk if disk_ts >= mem_ts else mem

        now_ts = time.time()
        web_enabled = bool(cfg.get("geminiWebEnabled", True))
        web2_enabled = is_host_quota_enabled(cfg)
        web2_last_ts = float((base or {}).get("web2FetchedTs") or 0.0)

        if not force and target_eng in ("gemini_web", "gemini_web_2") and self._is_quota_fetch_inflight(target_eng):
            return self._cache_quota_snapshot(self.merge_quota_snapshot(base, cfg=cfg))

        if not force and base is not None:
            if not target_eng:
                missing_web2 = (
                    web2_enabled
                    and web2_last_ts <= 0.0
                    and not self._is_quota_fetch_inflight("gemini_web_2")
                )
                if not missing_web2:
                    return self._cache_quota_snapshot(self.merge_quota_snapshot(base, cfg=cfg))
                marker = self._touch_inflight_marker("gemini_web_2")
                try:
                    web2_res = await self._read_gemini_web_quota(cfg, force_reload=False, engine="gemini_web_2")
                    return await asyncio.to_thread(self._update_quota_cache_atomic, cfg=cfg, fallback_base=base, web2_res=web2_res)
                finally:
                    self._clear_inflight_marker(marker)
            ts_key = (
                "codexFetchedTs" if target_eng == "codex"
                else ("agyFetchedTs" if target_eng == "agy"
                      else ("web2FetchedTs" if target_eng == "gemini_web_2" else "webFetchedTs"))
            )
            min_ttl = 15.0
            if (now_ts - float(base.get(ts_key) or 0.0)) < min_ttl:
                return self._cache_quota_snapshot(self.merge_quota_snapshot(base, cfg=cfg))

        if target_eng == "gemini_web":
            if not web_enabled:
                return self._cache_quota_snapshot(self.merge_quota_snapshot(base, cfg=cfg))
            marker = self._touch_inflight_marker("gemini_web")
            try:
                web_res = await self._read_gemini_web_quota(cfg, force_reload=True, engine="gemini_web")
                return await asyncio.to_thread(self._update_quota_cache_atomic, cfg=cfg, fallback_base=base, web_res=web_res)
            finally:
                self._clear_inflight_marker(marker)

        if target_eng == "gemini_web_2":
            if not web2_enabled:
                return self._cache_quota_snapshot(self.merge_quota_snapshot(base, cfg=cfg))
            marker = self._touch_inflight_marker("gemini_web_2")
            try:
                web2_res = await self._read_gemini_web_quota(cfg, force_reload=True, engine="gemini_web_2")
                return await asyncio.to_thread(self._update_quota_cache_atomic, cfg=cfg, fallback_base=base, web2_res=web2_res)
            finally:
                self._clear_inflight_marker(marker)

        async def _read_codex() -> dict[str, Any]:
            try:
                payload = await self._invoke_codex_probe(lambda c: c.read_rate_limits())
                return _parse_codex_quota_payload(payload)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        codex_res: dict[str, Any] | None = None
        agy_res: dict[str, Any] | None = None
        web_res: dict[str, Any] | None = None
        web2_res: dict[str, Any] | None = None
        need_web = web_enabled and (force or not self._is_quota_fetch_inflight("gemini_web"))
        need_web2 = web2_enabled and (force or not self._is_quota_fetch_inflight("gemini_web_2"))
        markers: list[tuple[Path, str] | None] = []
        try:
            if target_eng == "codex":
                codex_res = await _read_codex()
            elif target_eng == "agy":
                agy_res = await self._fetch_agy_quota()
            else:
                tasks: list[tuple[str, Any]] = [("codex", _read_codex()), ("agy", self._fetch_agy_quota())]
                if need_web:
                    markers.append(self._touch_inflight_marker("gemini_web"))
                    tasks.append(("web", self._read_gemini_web_quota(cfg, force_reload=bool(force), engine="gemini_web")))
                if need_web2:
                    markers.append(self._touch_inflight_marker("gemini_web_2"))
                    tasks.append(("web2", self._read_gemini_web_quota(cfg, force_reload=bool(force), engine="gemini_web_2")))
                results = dict(zip((k for k, _ in tasks), await asyncio.gather(*(coro for _, coro in tasks))))
                codex_res = results.get("codex")
                agy_res = results.get("agy")
                web_res = results.get("web")
                web2_res = results.get("web2")

            return await asyncio.to_thread(
                self._update_quota_cache_atomic,
                cfg=cfg, fallback_base=base, codex_res=codex_res, agy_res=agy_res, web_res=web_res, web2_res=web2_res,
            )
        finally:
            for m in markers:
                self._clear_inflight_marker(m)

    def _extract_quota_after(self, engine: str, parsed: dict[str, Any] | None) -> dict[str, int]:
        out: dict[str, int] = {}
        if not isinstance(parsed, dict) or not parsed.get("ok"):
            return out
        record_cooldown = engine in ("codex", "agy") and self._mgr is not None
        for slot_key, out_key in _QUOTA_AFTER_SLOTS.get(engine, ()):
            info = parsed.get(slot_key) or {}
            rem = info.get("remaining")
            if isinstance(rem, int):
                out[out_key] = int(rem)
                if record_cooldown and rem <= 0 and isinstance(info.get("resetsAt"), (int, float)):
                    self._mgr._record_cooldown(engine, float(info["resetsAt"]), f"{slot_key}_exhausted")
        return out

    async def capture_post_run_quota(self, engine: str) -> dict[str, Any] | None:
        """Best-effort post-run remaining quota snapshot for the active engine only (never blocks or fails a job)."""
        out: dict[str, Any] = {}
        cfg = get_multi_engine_config(self._state, include_env=False)
        parsed: dict[str, Any] | None = None
        need_marker = (
            (engine == "gemini_web" and cfg.get("geminiWebEnabled", True))
            or (engine == "gemini_web_2" and is_host_quota_enabled(cfg))
        )
        inflight_marker = self._touch_inflight_marker(engine) if need_marker else None
        try:
            try:
                if engine == "codex":
                    payload = await asyncio.wait_for(
                        self._invoke_codex_probe(lambda c: c.read_rate_limits()),
                        timeout=10.0,
                    )
                    parsed = _parse_codex_quota_payload(payload)
                elif engine == "agy":
                    parsed = await asyncio.wait_for(self._fetch_agy_quota(timeout=12.0), timeout=22.0)
                elif engine == "gemini_web" and cfg.get("geminiWebEnabled", True):
                    parsed = await asyncio.wait_for(
                        self._read_gemini_web_quota(cfg, force_reload=True, engine="gemini_web"),
                        timeout=14.0,
                    )
                elif engine == "gemini_web_2" and is_host_quota_enabled(cfg):
                    parsed = await asyncio.wait_for(
                        self._read_gemini_web_quota(cfg, force_reload=True, engine="gemini_web_2"),
                        timeout=14.0,
                    )
                if parsed is not None:
                    if not isinstance(parsed, dict):
                        raise TypeError(f"unexpected quota payload: {type(parsed).__name__}")
                    out = self._extract_quota_after(engine, parsed)
            except Exception as exc:
                parsed = {"ok": False, "error": str(exc)}

            if parsed is not None and engine in VALID_ENGINES:
                fallback = dict(self._quota_cache[1]) if self._quota_cache is not None else None
                await asyncio.to_thread(
                    self._update_quota_cache_atomic,
                    cfg=cfg,
                    fallback_base=fallback,
                    codex_res=parsed if engine == "codex" else None,
                    agy_res=parsed if engine == "agy" else None,
                    web_res=parsed if engine == "gemini_web" else None,
                    web2_res=parsed if engine == "gemini_web_2" else None,
                )
        finally:
            self._clear_inflight_marker(inflight_marker)
        return out or None

    def models_cache_path(self) -> Path:
        return self._state / MODELS_CACHE_FILENAME

    def load_models_disk_cache(self) -> dict[str, Any] | None:
        raw = read_json(self.models_cache_path(), None)
        if not isinstance(raw, dict):
            return None
        # Auto-expire seen newModels 24h after first viewed
        seen_at = raw.get("newModelsSeenAt")
        if isinstance(seen_at, (int, float)) and seen_at > 0:
            if (time.time() - float(seen_at)) >= NEW_MODELS_SEEN_TTL_SEC:
                if raw.get("newModels"):
                    raw["newModels"] = []
                    raw["newModelsSeenAt"] = None
                    try:
                        write_json(self.models_cache_path(), raw)
                    except Exception:
                        pass
        return raw

    def get_new_models_status(self) -> dict[str, Any]:
        with self._models_guard:
            cached = self.load_models_disk_cache() or {}
        new_models = cached.get("newModels") if isinstance(cached.get("newModels"), list) else []
        seen_at = cached.get("newModelsSeenAt")
        fetched_ts = cached.get("fetchedTs")
        stale = not isinstance(fetched_ts, (int, float)) or (time.time() - float(fetched_ts)) >= MODELS_CACHE_TTL_SEC
        return {
            "newModels": new_models,
            "newModelsSeenAt": seen_at,
            "stale": stale,
        }

    def mark_new_models_seen(self) -> dict[str, Any]:
        with self._models_guard:
            cached = self.load_models_disk_cache() or {}
            new_models = cached.get("newModels") if isinstance(cached.get("newModels"), list) else []
            if new_models and not cached.get("newModelsSeenAt"):
                cached["newModelsSeenAt"] = time.time()
                try:
                    write_json(self.models_cache_path(), cached)
                except Exception:
                    pass
                if self._models_cache is not None:
                    self._models_cache = (self._models_cache[0], dict(cached))
        return {
            "ok": True,
            "newModels": new_models,
            "newModelsSeenAt": cached.get("newModelsSeenAt"),
        }

    @staticmethod
    def model_fallback(error: str, cached: dict[str, Any]) -> dict[str, Any]:
        return {
            **cached,
            "codexModels": cached.get("codexModels") or [],
            "agyModels": cached.get("agyModels") or [],
            "codexOk": False,
            "agyOk": False,
            "codexError": error,
            "agyError": error,
            "stale": True,
        }

    def start_models_refresh(self, *, force: bool = False) -> Future:
        with self._models_guard:
            if self._models_inflight is not None and not self._models_inflight.done():
                return self._models_inflight
            cached = self.load_models_disk_cache() or {}
            fetched = cached.get("fetchedTs")
            result: Future = Future()
            if cached:
                self._models_cache = (time.monotonic(), dict(cached))
            if not force and isinstance(fetched, (int, float)) and time.time() - fetched < MODELS_CACHE_TTL_SEC:
                result.set_result(cached)
                return result
            worker = threading.Thread(
                target=self.run_models_refresh, args=(result, cached),
                name="gb-models-refresh", daemon=True,
            )
            self._models_inflight = result
            try:
                worker.start()
            except RuntimeError:
                self._models_inflight = None
                raise
            return result

    def run_models_refresh(self, result: Future, cached: dict[str, Any]) -> None:
        probe_timeout = float(_MODEL_PROBE_TIMEOUT)

        async def run():
            fetcher = self._mgr._fetch_models if self._mgr is not None else self.fetch_models
            return await asyncio.wait_for(fetcher(cached), timeout=probe_timeout)

        try:
            snapshot = asyncio.run(run())
        except TimeoutError:
            snapshot = self.model_fallback("Model discovery timed out", cached)
        except Exception as exc:
            snapshot = self.model_fallback(str(exc), cached)
        result.set_result(snapshot)

    async def list_available_models(self, *, force: bool = False) -> dict[str, Any]:
        future = self.start_models_refresh(force=force)
        probe_timeout = float(_MODEL_PROBE_TIMEOUT)
        try:
            snapshot = await asyncio.wait_for(
                asyncio.shield(asyncio.wrap_future(future)), timeout=probe_timeout + 1.0,
            )
        except TimeoutError:
            # A deadline must not wait on the worker's cache write or retry disk I/O.
            cached = self._models_cache[1] if self._models_cache is not None else {}
            return self.model_fallback("Model discovery timed out", cached)
        return dict(snapshot)

    async def fetch_models(self, prev_disk: dict[str, Any]) -> dict[str, Any]:
        fetch_agy_models = self._fetch_agy_models

        async def _read_codex_models() -> dict[str, Any]:
            try:
                items = await self._invoke_codex_probe(lambda c: c.list_models())
                return {"ok": True, "models": items, "error": ""}
            except Exception as exc:
                return {"ok": False, "models": [], "error": str(exc)}

        codex_res, agy_res = await asyncio.gather(_read_codex_models(), fetch_agy_models())
        if not (codex_res.get("ok") or agy_res.get("ok")):
            return {
                **self.model_fallback("Model discovery failed", prev_disk),
                "codexError": str(codex_res.get("error") or ""),
                "agyError": str(agy_res.get("error") or ""),
            }
        codex_models = (codex_res.get("models") if codex_res.get("ok") else prev_disk.get("codexModels")) or []
        agy_models = (agy_res.get("models") if agy_res.get("ok") else prev_disk.get("agyModels")) or []

        # Diff against previous baseline to detect genuinely new models (skip on very first fetch)
        new_models: list[dict[str, str]] = []
        added_any = False
        if isinstance(prev_disk, dict):
            prev_new = prev_disk.get("newModels") if isinstance(prev_disk.get("newModels"), list) else []
            new_models = [x for x in prev_new if isinstance(x, dict)]
            prev_c_ids = {
                str(m.get("id")) for m in (prev_disk.get("codexModels") or [])
                if isinstance(m, dict) and m.get("id")
            }
            prev_a_ids = {
                str(m.get("id")) for m in (prev_disk.get("agyModels") or [])
                if isinstance(m, dict) and m.get("id")
            }
            existing_new_keys = {(str(x.get("engine")), str(x.get("id"))) for x in new_models}
            if prev_c_ids and codex_res.get("ok"):
                for m in codex_models:
                    mid = str(m.get("id") or "")
                    if mid and mid not in prev_c_ids and ("codex", mid) not in existing_new_keys:
                        new_models.append({
                            "engine": "Codex",
                            "id": mid,
                            "displayName": str(m.get("displayName") or mid),
                        })
                        existing_new_keys.add(("codex", mid))
                        added_any = True
            if prev_a_ids and agy_res.get("ok"):
                for m in agy_models:
                    mid = str(m.get("id") or "")
                    if mid and mid not in prev_a_ids and ("agy", mid) not in existing_new_keys:
                        new_models.append({
                            "engine": "AGY",
                            "id": mid,
                            "displayName": str(m.get("displayName") or mid),
                        })
                        existing_new_keys.add(("agy", mid))
                        added_any = True

        snap = {
            "fetchedAt": _now_iso(),
            "fetchedTs": time.time(),
            "codexOk": bool(codex_res.get("ok")),
            "codexError": str(codex_res.get("error") or ""),
            "codexModels": codex_models,
            "agyOk": bool(agy_res.get("ok")),
            "agyError": str(agy_res.get("error") or ""),
            "agyModels": agy_models,
            "newModels": new_models,
            "newModelsSeenAt": None,
        }
        with self._models_guard:
            try:
                if not added_any:
                    latest = self.load_models_disk_cache() or prev_disk
                    snap["newModels"] = latest.get("newModels") or []
                    snap["newModelsSeenAt"] = latest.get("newModelsSeenAt")
                self.models_cache_path().parent.mkdir(parents=True, exist_ok=True)
                write_json(self.models_cache_path(), snap)
            except Exception:
                pass
            self._models_cache = (time.monotonic(), dict(snap))
        return dict(snap)

    def _persist_test_quota(self, engine: str, res: dict[str, Any]) -> None:
        if engine not in ("codex", "agy") or not isinstance(res, dict) or not res.get("ok"):
            return
        cfg = get_multi_engine_config(self._state, include_env=False)
        base = self.load_quota_disk_cache() or (
            dict(self._quota_cache[1]) if self._quota_cache is not None else None
        )
        snap = self.merge_quota_snapshot(
            base,
            cfg=cfg,
            codex_res=res if engine == "codex" else None,
            agy_res=res if engine == "agy" else None,
        )
        self.save_quota_cache(snap)

    async def test_engine(self, engine: str) -> dict[str, Any]:
        """Diagnostic connectivity test for Codex or AGY (works even when plugin is disabled)."""
        eng = str(engine or "").strip().lower()
        t0 = time.monotonic()
        web_status = get_gemini_web_status

        if eng == "codex":
            bin_path = _resolve_cli_binary("codex")
            if not bin_path:
                return _engine_test_result(False, "codex", "", "未找到本机 codex CLI（请安装 Codex Desktop 或 npm i -g @openai/codex 并登录）")
            try:
                payload = await self._invoke_codex_probe(lambda c: c.read_rate_limits())
                parsed = _parse_codex_quota_payload(payload)
                ms = int((time.monotonic() - t0) * 1000)
                if parsed.get("ok"):
                    self._persist_test_quota("codex", parsed)
                    rem_str = _format_quota_remaining(parsed, (("gpt5h", "5h 剩余"), ("gpt7d", "周额度剩余")))
                    return _engine_test_result(True, "codex", bin_path, f"Codex 连接正常（{ms}ms{rem_str}）", ms)
                return _engine_test_result(False, "codex", bin_path, f"Codex 已安装但读取额度失败：{parsed.get('error') or '请确认已登录 Codex 账号'}", ms)
            except Exception as exc:
                return _engine_test_result(False, "codex", bin_path, f"Codex 连接失败：{exc}")

        if eng == "agy":
            bin_path = _resolve_cli_binary("agy")
            if not bin_path:
                return _engine_test_result(False, "agy", "", "未找到本机 agy CLI（请安装官方 Antigravity CLI 并在终端执行 agy 完成登录）")
            res = await self._fetch_agy_quota()
            ms = int((time.monotonic() - t0) * 1000)
            if res.get("ok"):
                self._persist_test_quota("agy", res)
                extra = _format_quota_remaining(res, (("agy5h", "Gemini 5h 剩余"), ("agy7d", "7d 剩余")))
                return _engine_test_result(True, "agy", bin_path, f"AGY 连接正常（{ms}ms{extra}）", ms)
            return _engine_test_result(False, "agy", bin_path, f"AGY 已安装但连通测试失败：{res.get('error') or '请确认已在终端登录 agy 账号'}", ms)

        if eng in ("gemini_web", "gemini_web_2"):
            cfg = get_multi_engine_config(self._state, include_env=False)
            port = cfg["geminiWeb2Port"] if eng == "gemini_web_2" else cfg["geminiWebPort"]
            return await web_status(
                port=port,
                chrome_path=cfg.get("geminiWebChromePath") or "",
                engine=eng,
            )

        if eng == "copilot_web":
            return await _test_copilot_web(self._state)

        return {"ok": False, "engine": eng, "binary": "", "message": f"未知引擎：{eng}"}

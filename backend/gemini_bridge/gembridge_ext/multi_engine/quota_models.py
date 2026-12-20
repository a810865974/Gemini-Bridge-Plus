"""Quota probe caching, model discovery caching, and engine connectivity checks."""
from __future__ import annotations

import asyncio
from concurrent.futures import Future
from pathlib import Path
import sys
import threading
import time
from typing import Any

from ...settings import read_json, write_json
from .agy_runner import _fetch_agy_models_official
from .codex_rpc import CodexRpcClient
from .common import (
    MODELS_CACHE_FILENAME,
    MODELS_CACHE_TTL_SEC,
    NEW_MODELS_SEEN_TTL_SEC,
    QUOTA_CACHE_FILENAME,
    VALID_ENGINES,
    _now_iso,
)
from .config import get_multi_engine_config
from .delegate_guard import format_pilot_guard_watermark
from ..copilot_web.driver import get_copilot_web_status
from .gemini_web_runner import get_gemini_web_status
from .prompt_hygiene import _resolve_cli_binary
from .quota import _fetch_agy_quota_official, _parse_codex_quota_payload

_MODEL_PROBE_TIMEOUT = 25.0


def _mgr_attr(name: str, default: Any) -> Any:
    """Resolve symbol through manager module so monkeypatches on manager.* remain effective."""
    mod = sys.modules.get("gemini_bridge.gembridge_ext.multi_engine.manager")
    return getattr(mod, name, default) if mod is not None else default


async def _test_copilot_web(state: Any) -> dict[str, Any]:
    cfg = get_multi_engine_config(state)
    port = int(cfg.get("geminiWebPort") or 9222)
    probe = _mgr_attr("get_copilot_web_status", get_copilot_web_status)
    return await probe(port=port)


class QuotaModelsManager:
    """Handles dual-engine quota caching, model discovery refresh, and engine diagnostics."""

    def __init__(self, mgr: Any) -> None:
        self._mgr = mgr

    async def run_codex_probe(self, fn: Any) -> Any:
        """Run a short Codex RPC probe without touching/closing a live client owned by another event loop."""
        if self._mgr.codex._is_alive():
            return await fn(self._mgr.codex)
        probe = CodexRpcClient()
        try:
            return await fn(probe)
        finally:
            await probe.close()

    def quota_cache_path(self) -> Path:
        return self._mgr.state / QUOTA_CACHE_FILENAME

    def load_quota_disk_cache(self) -> dict[str, Any] | None:
        raw = read_json(self._mgr._quota_cache_path(), None)
        return dict(raw) if isinstance(raw, dict) else None

    def save_quota_cache(self, snap: dict[str, Any]) -> None:
        with self._mgr._quota_file_lock:
            self._mgr._quota_cache = (time.monotonic(), dict(snap))
            for eng_k, slot_k in (
                ("codex", "gpt5h"),
                ("agy", "agy5h"),
                ("gemini_web", "web5h"),
                ("gemini_web_2", "web2_5h"),
            ):
                rem = (snap.get(slot_k) or {}).get("remaining") if isinstance(snap.get(slot_k), dict) else None
                if isinstance(rem, (int, float)) and not isinstance(rem, bool):
                    self._mgr._latest_5h_quota[eng_k] = int(rem)
            try:
                self._mgr._quota_cache_path().parent.mkdir(parents=True, exist_ok=True)
                write_json(self._mgr._quota_cache_path(), snap)
            except Exception:
                pass

    def get_latest_5h_quotas(self) -> dict[str, int | None]:
        out: dict[str, int | None] = {
            "codex": self._mgr._latest_5h_quota.get("codex"),
            "agy": self._mgr._latest_5h_quota.get("agy"),
            "gemini_web": self._mgr._latest_5h_quota.get("gemini_web"),
            "gemini_web_2": self._mgr._latest_5h_quota.get("gemini_web_2"),
        }
        need_load = self._mgr._quota_cache is None and not getattr(self, "_disk_quota_loaded", False)
        if need_load or any(out[k] is None for k in ("codex", "agy")):
            if self._mgr._quota_cache is not None:
                snap = self._mgr._quota_cache[1]
            else:
                snap = self._mgr._load_quota_disk_cache()
                self._disk_quota_loaded = True
            if isinstance(snap, dict):
                for eng_k, slot_k in (
                    ("codex", "gpt5h"),
                    ("agy", "agy5h"),
                    ("gemini_web", "web5h"),
                    ("gemini_web_2", "web2_5h"),
                ):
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
        with self._mgr._quota_file_lock:
            p = self._mgr._quota_cache_path()
            disk = None
            if p.is_file():
                data = read_json(p, None)
                if isinstance(data, dict):
                    disk = data
            base = disk or fallback_base
            snap = self._mgr._merge_quota_snapshot(
                base,
                cfg=cfg,
                codex_res=codex_res,
                agy_res=agy_res,
                web_res=web_res,
                web2_res=web2_res,
            )
            self._mgr._quota_cache = (time.monotonic(), dict(snap))
            self._disk_quota_loaded = True
            for eng_k, slot_k in (
                ("codex", "gpt5h"),
                ("agy", "agy5h"),
                ("gemini_web", "web5h"),
                ("gemini_web_2", "web2_5h"),
            ):
                rem = (snap.get(slot_k) or {}).get("remaining") if isinstance(snap.get(slot_k), dict) else None
                if isinstance(rem, (int, float)) and not isinstance(rem, bool):
                    self._mgr._latest_5h_quota[eng_k] = int(rem)
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                write_json(p, snap)
            except Exception:
                pass
            return dict(snap)

    def sync_quota_cache_config(self, cfg: dict[str, Any]) -> bool:
        """Refresh enabled flags in existing quota cache without creating a blank cache on cold start."""
        with self._mgr._quota_file_lock:
            p = self._mgr._quota_cache_path()
            disk = read_json(p, None) if p.is_file() else None
            base = (
                disk
                if isinstance(disk, dict)
                else (dict(self._mgr._quota_cache[1]) if self._mgr._quota_cache is not None else None)
            )
            if not isinstance(base, dict):
                return False
            snap = self._mgr._merge_quota_snapshot(base, cfg=cfg)
            self._mgr._quota_cache = (time.monotonic(), dict(snap))
            self._disk_quota_loaded = True
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                write_json(p, snap)
                return True
            except Exception:
                return False

    def get_pilot_guard_watermark(self, cfg: dict[str, Any] | None = None) -> str:
        active_cfg = cfg if isinstance(cfg, dict) else get_multi_engine_config(self._mgr.state)
        quotas = self._mgr._get_latest_5h_quotas()
        web_any_on = bool(active_cfg.get("geminiWebEnabled", True) or active_cfg.get("geminiWeb2Enabled", False))
        return format_pilot_guard_watermark(
            codex_5h=quotas.get("codex"),
            agy_5h=quotas.get("agy"),
            codex_enabled=bool(active_cfg.get("codexEnabled", True)),
            agy_enabled=bool(active_cfg.get("agyEnabled", True)),
            gemini_web_enabled=web_any_on,
            copilot_web_enabled=bool(active_cfg.get("copilotWebEnabled", True)),
            closed_loop_review=active_cfg.get("geminiWebClosedLoopReview", "smart"),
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
            "agy5h": None,
            "agy7d": None,
            "gpt7d": None,
            "gpt5h": None,
            "web5h": None,
            "web7d": None,
            "web2_5h": None,
            "web2_7d": None,
            "codexOk": False,
            "codexError": "",
            "agyOk": False,
            "agyError": "",
            "webOk": False,
            "webError": "",
            "web2Ok": False,
            "web2Error": "",
            "codexFetchedTs": 0.0,
            "agyFetchedTs": 0.0,
            "webFetchedTs": 0.0,
            "web2FetchedTs": 0.0,
        }
        if isinstance(base, dict):
            snap.update(base)
        now_ts = time.time()
        snap["fetchedAt"] = _now_iso()
        snap["mode"] = cfg.get("mode", "auto")
        snap["codexEnabled"] = bool(cfg.get("codexEnabled", True))
        snap["agyEnabled"] = bool(cfg.get("agyEnabled", True))
        snap["geminiWebEnabled"] = bool(cfg.get("geminiWebEnabled", True))
        snap["geminiWeb2Enabled"] = bool(cfg.get("geminiWeb2Enabled", False))
        if codex_res is not None:
            snap["gpt7d"] = codex_res.get("gpt7d")
            snap["gpt5h"] = codex_res.get("gpt5h")
            snap["codexOk"] = bool(codex_res.get("ok"))
            snap["codexError"] = str(codex_res.get("error") or "")
            snap["codexFetchedTs"] = now_ts
        if agy_res is not None:
            snap["agy5h"] = agy_res.get("agy5h")
            snap["agy7d"] = agy_res.get("agy7d")
            snap["agyOk"] = bool(agy_res.get("ok"))
            snap["agyError"] = str(agy_res.get("error") or "")
            snap["agyFetchedTs"] = now_ts
        if web_res is not None:
            if web_res.get("ok"):
                snap["web5h"] = web_res.get("web5h")
                snap["web7d"] = web_res.get("web7d")
            snap["webOk"] = bool(web_res.get("ok"))
            snap["webError"] = str(web_res.get("error") or "")
            snap["webFetchedTs"] = now_ts
        if web2_res is not None:
            if web2_res.get("ok"):
                snap["web2_5h"] = web2_res.get("web5h")
                snap["web2_7d"] = web2_res.get("web7d")
            snap["web2Ok"] = bool(web2_res.get("ok"))
            snap["web2Error"] = str(web2_res.get("error") or "")
            snap["web2FetchedTs"] = now_ts
        return snap

    async def _read_gemini_web_quota(
        self,
        cfg: dict[str, Any],
        *,
        force_reload: bool = True,
        engine: str = "gemini_web",
    ) -> dict[str, Any]:
        from ..gemini_web.usage_quota import fetch_gemini_web_quota

        port = int(cfg.get("geminiWeb2Port") or 9223) if engine == "gemini_web_2" else int(cfg.get("geminiWebPort") or 9222)
        try:
            return await fetch_gemini_web_quota(port=port, force_reload=force_reload, timeout_s=12.0)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    async def get_dual_quota(self, *, force: bool = False, engine: str | None = None) -> dict[str, Any]:
        cfg = get_multi_engine_config(self._mgr.state)
        target_eng = str(engine or "").strip().lower()
        if target_eng not in ("codex", "agy", "gemini_web", "gemini_web_2"):
            target_eng = ""

        disk = self._mgr._load_quota_disk_cache()
        mem = dict(self._mgr._quota_cache[1]) if self._mgr._quota_cache is not None else None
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
        web2_enabled = bool(cfg.get("geminiWeb2Enabled", False))
        web_last_ts = float((base or {}).get("webFetchedTs") or 0.0)
        web2_last_ts = float((base or {}).get("web2FetchedTs") or 0.0)
        web_cooldown_ok = (now_ts - web_last_ts) >= 120.0
        web2_cooldown_ok = (now_ts - web2_last_ts) >= 120.0

        if not force and base is not None:
            if not target_eng:
                missing_web2 = web2_enabled and web2_last_ts <= 0.0
                if not missing_web2:
                    snap = self._mgr._merge_quota_snapshot(base, cfg=cfg)
                    self._mgr._quota_cache = (time.monotonic(), dict(snap))
                    return snap
                web2_res = await self._read_gemini_web_quota(cfg, force_reload=False, engine="gemini_web_2")
                return self._update_quota_cache_atomic(cfg=cfg, fallback_base=base, web2_res=web2_res)
            ts_key = (
                "codexFetchedTs" if target_eng == "codex"
                else ("agyFetchedTs" if target_eng == "agy"
                      else ("web2FetchedTs" if target_eng == "gemini_web_2" else "webFetchedTs"))
            )
            min_ttl = 120.0 if target_eng in ("gemini_web", "gemini_web_2") else 15.0
            if (now_ts - float(base.get(ts_key) or 0.0)) < min_ttl:
                snap = self._mgr._merge_quota_snapshot(base, cfg=cfg)
                self._mgr._quota_cache = (time.monotonic(), dict(snap))
                return snap

        if target_eng == "gemini_web":
            if not web_enabled or (base is not None and not web_cooldown_ok and base.get("webOk")):
                snap = self._mgr._merge_quota_snapshot(base, cfg=cfg)
                self._mgr._quota_cache = (time.monotonic(), dict(snap))
                return dict(snap)
            web_res = await self._read_gemini_web_quota(cfg, force_reload=True, engine="gemini_web")
            return self._update_quota_cache_atomic(cfg=cfg, fallback_base=base, web_res=web_res)

        if target_eng == "gemini_web_2":
            if not web2_enabled or (base is not None and not web2_cooldown_ok and base.get("web2Ok")):
                snap = self._mgr._merge_quota_snapshot(base, cfg=cfg)
                self._mgr._quota_cache = (time.monotonic(), dict(snap))
                return dict(snap)
            web2_res = await self._read_gemini_web_quota(cfg, force_reload=True, engine="gemini_web_2")
            return self._update_quota_cache_atomic(cfg=cfg, fallback_base=base, web2_res=web2_res)

        parse_codex = _mgr_attr("_parse_codex_quota_payload", _parse_codex_quota_payload)
        fetch_agy = _mgr_attr("_fetch_agy_quota_official", _fetch_agy_quota_official)

        async def _read_codex() -> dict[str, Any]:
            try:
                payload = await self._mgr._run_codex_probe(lambda c: c.read_rate_limits())
                return parse_codex(payload)
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

        codex_res: dict[str, Any] | None = None
        agy_res: dict[str, Any] | None = None
        web_res: dict[str, Any] | None = None
        web2_res: dict[str, Any] | None = None
        need_web = web_enabled and (web_cooldown_ok or not (base and base.get("webOk")))
        need_web2 = web2_enabled and (web2_cooldown_ok or not (base and base.get("web2Ok")))
        if target_eng == "codex":
            codex_res = await _read_codex()
        elif target_eng == "agy":
            agy_res = await fetch_agy()
        else:
            tasks: list[tuple[str, Any]] = [("codex", _read_codex()), ("agy", fetch_agy())]
            if need_web:
                tasks.append(("web", self._read_gemini_web_quota(cfg, force_reload=bool(force), engine="gemini_web")))
            if need_web2:
                tasks.append(("web2", self._read_gemini_web_quota(cfg, force_reload=bool(force), engine="gemini_web_2")))
            results = await asyncio.gather(*(coro for _, coro in tasks))
            for (k, _), r in zip(tasks, results):
                if k == "codex":
                    codex_res = r
                elif k == "agy":
                    agy_res = r
                elif k == "web":
                    web_res = r
                elif k == "web2":
                    web2_res = r

        return self._update_quota_cache_atomic(
            cfg=cfg, fallback_base=base, codex_res=codex_res, agy_res=agy_res, web_res=web_res, web2_res=web2_res,
        )

    async def capture_post_run_quota(self, engine: str) -> dict[str, Any] | None:
        """Best-effort post-run remaining quota snapshot for the active engine only (never blocks or fails a job)."""
        out: dict[str, Any] = {}
        cfg = get_multi_engine_config(self._mgr.state)
        parsed: dict[str, Any] | None = None
        parse_codex = _mgr_attr("_parse_codex_quota_payload", _parse_codex_quota_payload)
        fetch_agy = _mgr_attr("_fetch_agy_quota_official", _fetch_agy_quota_official)
        try:
            if engine == "codex":
                payload = await asyncio.wait_for(
                    self._mgr._run_codex_probe(lambda c: c.read_rate_limits()),
                    timeout=10.0,
                )
                parsed = parse_codex(payload)
                if parsed.get("ok"):
                    for slot_key, out_key in (("gpt5h", "codex5h"), ("gpt7d", "codex7d")):
                        info = parsed.get(slot_key) or {}
                        rem = info.get("remaining")
                        if isinstance(rem, int):
                            out[out_key] = int(rem)
                            if rem <= 0 and isinstance(info.get("resetsAt"), (int, float)):
                                self._mgr._record_cooldown("codex", float(info["resetsAt"]), f"{slot_key}_exhausted")
            elif engine == "agy":
                parsed = await asyncio.wait_for(fetch_agy(), timeout=22.0)
                if parsed.get("ok"):
                    for slot_key, out_key in (("agy5h", "agy5h"), ("agy7d", "agy7d")):
                        info = parsed.get(slot_key) or {}
                        rem = info.get("remaining")
                        if isinstance(rem, int):
                            out[out_key] = int(rem)
                            if rem <= 0 and isinstance(info.get("resetsAt"), (int, float)):
                                self._mgr._record_cooldown("agy", float(info["resetsAt"]), f"{slot_key}_exhausted")
            elif engine == "gemini_web" and cfg.get("geminiWebEnabled", True):
                base_cache = self._mgr._load_quota_disk_cache() or (
                    dict(self._mgr._quota_cache[1]) if self._mgr._quota_cache is not None else None
                )
                last_web_ts = float((base_cache or {}).get("webFetchedTs") or 0.0)
                if (time.time() - last_web_ts) >= 120.0 or not (base_cache and base_cache.get("webOk")):
                    parsed = await asyncio.wait_for(
                        self._read_gemini_web_quota(cfg, force_reload=True, engine="gemini_web"),
                        timeout=14.0,
                    )
                    if parsed.get("ok"):
                        for slot_key, out_key in (("web5h", "web5h"), ("web7d", "web7d")):
                            info = parsed.get(slot_key) or {}
                            rem = info.get("remaining")
                            if isinstance(rem, int):
                                out[out_key] = int(rem)
            elif engine == "gemini_web_2" and cfg.get("geminiWeb2Enabled", False):
                base_cache = self._mgr._load_quota_disk_cache() or (
                    dict(self._mgr._quota_cache[1]) if self._mgr._quota_cache is not None else None
                )
                last_web2_ts = float((base_cache or {}).get("web2FetchedTs") or 0.0)
                if (time.time() - last_web2_ts) >= 120.0 or not (base_cache and base_cache.get("web2Ok")):
                    parsed = await asyncio.wait_for(
                        self._read_gemini_web_quota(cfg, force_reload=True, engine="gemini_web_2"),
                        timeout=14.0,
                    )
                    if parsed.get("ok"):
                        for slot_key, out_key in (("web5h", "web2_5h"), ("web7d", "web2_7d")):
                            info = parsed.get(slot_key) or {}
                            rem = info.get("remaining")
                            if isinstance(rem, int):
                                out[out_key] = int(rem)
        except Exception as exc:
            parsed = {"ok": False, "error": str(exc)}

        if parsed is not None and engine in VALID_ENGINES:
            fallback = dict(self._mgr._quota_cache[1]) if self._mgr._quota_cache is not None else None
            self._update_quota_cache_atomic(
                cfg=cfg,
                fallback_base=fallback,
                codex_res=parsed if engine == "codex" else None,
                agy_res=parsed if engine == "agy" else None,
                web_res=parsed if engine == "gemini_web" else None,
                web2_res=parsed if engine == "gemini_web_2" else None,
            )
        return out or None

    def models_cache_path(self) -> Path:
        return self._mgr.state / MODELS_CACHE_FILENAME

    def load_models_disk_cache(self) -> dict[str, Any] | None:
        raw = read_json(self._mgr._models_cache_path(), None)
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
                        write_json(self._mgr._models_cache_path(), raw)
                    except Exception:
                        pass
        return raw

    def get_new_models_status(self) -> dict[str, Any]:
        with self._mgr._models_guard:
            cached = self._mgr._load_models_disk_cache() or {}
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
        with self._mgr._models_guard:
            cached = self._mgr._load_models_disk_cache() or {}
            new_models = cached.get("newModels") if isinstance(cached.get("newModels"), list) else []
            if new_models and not cached.get("newModelsSeenAt"):
                cached["newModelsSeenAt"] = time.time()
                try:
                    write_json(self._mgr._models_cache_path(), cached)
                except Exception:
                    pass
                if self._mgr._models_cache is not None:
                    self._mgr._models_cache = (self._mgr._models_cache[0], dict(cached))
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
        with self._mgr._models_guard:
            if self._mgr._models_inflight is not None and not self._mgr._models_inflight.done():
                return self._mgr._models_inflight
            cached = self._mgr._load_models_disk_cache() or {}
            fetched = cached.get("fetchedTs")
            result: Future = Future()
            if cached:
                self._mgr._models_cache = (time.monotonic(), dict(cached))
            if not force and isinstance(fetched, (int, float)) and time.time() - fetched < MODELS_CACHE_TTL_SEC:
                result.set_result(cached)
                return result
            worker = threading.Thread(
                target=self._mgr._run_models_refresh, args=(result, cached),
                name="gb-models-refresh", daemon=True,
            )
            self._mgr._models_inflight = result
            try:
                worker.start()
            except RuntimeError:
                self._mgr._models_inflight = None
                raise
            return result

    def run_models_refresh(self, result: Future, cached: dict[str, Any]) -> None:
        probe_timeout = float(_mgr_attr("_MODEL_PROBE_TIMEOUT", _MODEL_PROBE_TIMEOUT))

        async def run():
            return await asyncio.wait_for(self._mgr._fetch_models(cached), timeout=probe_timeout)

        try:
            snapshot = asyncio.run(run())
        except TimeoutError:
            snapshot = self._mgr._model_fallback("Model discovery timed out", cached)
        except Exception as exc:
            snapshot = self._mgr._model_fallback(str(exc), cached)
        result.set_result(snapshot)

    async def list_available_models(self, *, force: bool = False) -> dict[str, Any]:
        future = self._mgr.start_models_refresh(force=force)
        probe_timeout = float(_mgr_attr("_MODEL_PROBE_TIMEOUT", _MODEL_PROBE_TIMEOUT))
        try:
            snapshot = await asyncio.wait_for(
                asyncio.shield(asyncio.wrap_future(future)), timeout=probe_timeout + 1.0,
            )
        except TimeoutError:
            # A deadline must not wait on the worker's cache write or retry disk I/O.
            cached = self._mgr._models_cache[1] if self._mgr._models_cache is not None else {}
            return self._mgr._model_fallback("Model discovery timed out", cached)
        return dict(snapshot)

    async def fetch_models(self, prev_disk: dict[str, Any]) -> dict[str, Any]:
        fetch_agy_models = _mgr_attr("_fetch_agy_models_official", _fetch_agy_models_official)

        async def _read_codex_models() -> dict[str, Any]:
            try:
                items = await self._mgr._run_codex_probe(lambda c: c.list_models())
                return {"ok": True, "models": items, "error": ""}
            except Exception as exc:
                return {"ok": False, "models": [], "error": str(exc)}

        codex_res, agy_res = await asyncio.gather(_read_codex_models(), fetch_agy_models())
        if not (codex_res.get("ok") or agy_res.get("ok")):
            return {
                **self._mgr._model_fallback("Model discovery failed", prev_disk),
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
        with self._mgr._models_guard:
            try:
                if not added_any:
                    latest = self._mgr._load_models_disk_cache() or prev_disk
                    snap["newModels"] = latest.get("newModels") or []
                    snap["newModelsSeenAt"] = latest.get("newModelsSeenAt")
                self._mgr._models_cache_path().parent.mkdir(parents=True, exist_ok=True)
                write_json(self._mgr._models_cache_path(), snap)
            except Exception:
                pass
            self._mgr._models_cache = (time.monotonic(), dict(snap))
        return dict(snap)

    def _persist_test_quota(self, engine: str, res: dict[str, Any]) -> None:
        if engine not in ("codex", "agy") or not isinstance(res, dict) or not res.get("ok"):
            return
        cfg = get_multi_engine_config(self._mgr.state)
        base = self._mgr._load_quota_disk_cache() or (
            dict(self._mgr._quota_cache[1]) if self._mgr._quota_cache is not None else None
        )
        snap = self._mgr._merge_quota_snapshot(
            base,
            cfg=cfg,
            codex_res=res if engine == "codex" else None,
            agy_res=res if engine == "agy" else None,
        )
        self._mgr._save_quota_cache(snap)

    async def test_engine(self, engine: str) -> dict[str, Any]:
        """Diagnostic connectivity test for Codex or AGY (works even when plugin is disabled)."""
        eng = str(engine or "").strip().lower()
        t0 = time.monotonic()
        resolve_cli = _mgr_attr("_resolve_cli_binary", _resolve_cli_binary)
        parse_codex = _mgr_attr("_parse_codex_quota_payload", _parse_codex_quota_payload)
        fetch_agy = _mgr_attr("_fetch_agy_quota_official", _fetch_agy_quota_official)
        web_status = _mgr_attr("get_gemini_web_status", get_gemini_web_status)

        if eng == "codex":
            bin_path = resolve_cli("codex")
            if not bin_path:
                return {
                    "ok": False,
                    "engine": "codex",
                    "binary": "",
                    "message": "未找到本机 codex CLI（请安装 Codex Desktop 或 npm i -g @openai/codex 并登录）",
                }
            try:
                payload = await self._mgr._run_codex_probe(lambda c: c.read_rate_limits())
                parsed = parse_codex(payload)
                ms = int((time.monotonic() - t0) * 1000)
                if parsed.get("ok"):
                    self._persist_test_quota("codex", parsed)
                    r5 = (parsed.get("gpt5h") or {}).get("remaining")
                    r7 = (parsed.get("gpt7d") or {}).get("remaining")
                    parts = []
                    if isinstance(r5, int):
                        parts.append(f"5h 剩余 {r5}%")
                    if isinstance(r7, int):
                        parts.append(f"周额度剩余 {r7}%")
                    rem_str = f"，{' · '.join(parts)}" if parts else ""
                    return {
                        "ok": True,
                        "engine": "codex",
                        "binary": bin_path,
                        "latencyMs": ms,
                        "message": f"Codex 连接正常（{ms}ms{rem_str}）",
                    }
                return {
                    "ok": False,
                    "engine": "codex",
                    "binary": bin_path,
                    "latencyMs": ms,
                    "message": f"Codex 已安装但读取额度失败：{parsed.get('error') or '请确认已登录 Codex 账号'}",
                }
            except Exception as exc:
                return {
                    "ok": False,
                    "engine": "codex",
                    "binary": bin_path,
                    "message": f"Codex 连接失败：{exc}",
                }

        if eng == "agy":
            bin_path = resolve_cli("agy")
            if not bin_path:
                return {
                    "ok": False,
                    "engine": "agy",
                    "binary": "",
                    "message": "未找到本机 agy CLI（请安装官方 Antigravity CLI 并在终端执行 agy 完成登录）",
                }
            res = await fetch_agy()
            ms = int((time.monotonic() - t0) * 1000)
            if res.get("ok"):
                self._persist_test_quota("agy", res)
                r5 = (res.get("agy5h") or {}).get("remaining")
                r7 = (res.get("agy7d") or {}).get("remaining")
                parts = []
                if isinstance(r5, int):
                    parts.append(f"Gemini 5h 剩余 {r5}%")
                if isinstance(r7, int):
                    parts.append(f"7d 剩余 {r7}%")
                extra = f"，{' · '.join(parts)}" if parts else ""
                return {
                    "ok": True,
                    "engine": "agy",
                    "binary": bin_path,
                    "latencyMs": ms,
                    "message": f"AGY 连接正常（{ms}ms{extra}）",
                }
            return {
                "ok": False,
                "engine": "agy",
                "binary": bin_path,
                "latencyMs": ms,
                "message": f"AGY 已安装但连通测试失败：{res.get('error') or '请确认已在终端登录 agy 账号'}",
            }

        if eng in ("gemini_web", "gemini_web_2"):
            cfg = get_multi_engine_config(self._mgr.state)
            port = cfg["geminiWeb2Port"] if eng == "gemini_web_2" else cfg["geminiWebPort"]
            return await web_status(
                port=port,
                chrome_path=cfg.get("geminiWebChromePath") or "",
                engine=eng,
            )

        if eng == "copilot_web":
            return await _test_copilot_web(self._mgr.state)

        return {"ok": False, "engine": eng, "binary": "", "message": f"未知引擎：{eng}"}

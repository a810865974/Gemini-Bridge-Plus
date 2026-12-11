from __future__ import annotations
import hashlib
from ..raw_log import RawLog, current_log, read_tail
from .common import *  # noqa
from .common import (_ANSI_RE,_CFG_LOCK,_CODEX_DISABLE_NON_CODE_PLUGINS,_EFFORT_SCALE,_FINDING_LINE_RE,_POWERSHELL_SYNTAX_RE,_facade_attr,_get_write_lock,_now_iso,_utf8_env)
from .agy_runner import (
    _AGY_EFFORT_SUFFIX_RE,
    _fetch_agy_models_official,
    _is_orchestrator_model,
    _terminate_subprocess_tree,
    run_agy_headless,
)
from .codex_rpc import CodexRpcClient
from .config import get_multi_engine_config,save_multi_engine_config
from .git_baseline import (
    _capture_git_baseline,
    _capture_git_ignored_paths,
    _compute_git_diff_since_baseline,
    _git_created_paths,
)
from .prompt_hygiene import (_compact_raw_log,_compute_agy_usage_delta,_distill_readonly_text,_inline_anchor_slices,_normalize_token_usage,_resolve_cli_binary,_resolve_supported_effort,build_hygiene_prefix,probe_local_env)
from .quota import _fetch_agy_quota_official, _parse_codex_quota_payload
# ---------------------------------------------------------------------------
# Unified Multi-Engine Orchestrator & Job Manager
# ---------------------------------------------------------------------------

def _compute_codex_usage_delta(
    current_total: dict[str, Any] | None,
    previous_total: dict[str, Any] | None,
    *,
    is_new_thread: bool,
) -> dict[str, Any] | None:
    """Compute single-turn Codex usage from thread-cumulative totals (None => fall back to `last`)."""
    if not isinstance(current_total, dict):
        return None
    if not isinstance(previous_total, dict):
        return dict(current_total) if is_new_thread else None
    c_in = int(current_total.get("inputTokens") or 0)
    p_in = int(previous_total.get("inputTokens") or 0)
    c_cache = int(current_total.get("cachedInputTokens") or 0)
    p_cache = int(previous_total.get("cachedInputTokens") or 0)
    c_out = int(current_total.get("outputTokens") or 0)
    p_out = int(previous_total.get("outputTokens") or 0)
    c_reason = int(current_total.get("reasoningTokens") or 0)
    p_reason = int(previous_total.get("reasoningTokens") or 0)
    if c_in < p_in or c_out < p_out or c_cache < p_cache:
        return None
    d_in = c_in - p_in
    d_cache = c_cache - p_cache
    d_out = c_out - p_out
    d_reason = max(0, c_reason - p_reason)
    d_total = d_in + d_out
    if d_total <= 0:
        return None
    pct = round((d_cache / d_in) * 100.0, 1) if d_in > 0 and d_cache > 0 else 0.0
    out: dict[str, Any] = {
        "inputTokens": d_in,
        "cachedInputTokens": d_cache,
        "outputTokens": d_out,
        "totalTokens": d_total,
        "cacheHitPct": pct,
    }
    if d_reason > 0:
        out["reasoningTokens"] = d_reason
    return out


def preview_delta(item, previous):
    """Empty version opts in. Only omit fields whose job-specific digest matches."""
    if previous is None or item.get("status") != "running" or item.get("error") or "logTail" in item:
        return item
    out = dict(item)
    old = previous.split(".")
    versions, unchanged = [], []
    for i, key in enumerate(("promptPreview", "liveText")):
        value = item.get(key)
        token = hashlib.sha256(f"{item['jobId']}:{key}:{value}".encode()).hexdigest()[:24]
        versions.append(token)
        if isinstance(value, str) and len(value) > 64 and len(old) == 2 and old[i] == token:
            unchanged.append(key)
            del out[key]
    out["preview_version"] = ".".join(versions)
    if unchanged:
        out["unchanged"] = unchanged
    return out


def _digest_header(job):
    parts = [f"[{job['badge']}] status={job['status']}"]
    if job.get("threadId"):
        parts.append(f"session={job['threadId']}")
    if job.get("checkpointId"):
        parts.append(f"checkpoint={job['checkpointId']}")
    return " | ".join(parts)


def _log_footer(job, distilled):
    if distilled:
        return (f"Full log (distilled above): {job['fullLogPath']} — call "
                f'agent_job_status(job_id="{job["jobId"]}", include_log_tail=True) for full output.')
    return f"Full log: {job['fullLogPath']}"


def compact_digest(job):
    text = job["digest"]
    header = _digest_header(job)
    if not text.startswith(header) or job.get("error"):
        return job
    body = text[len(header):]
    layout = {"header": True}
    if job.get("fullLogPath"):
        for distilled in (True, False):
            footer = "\n\n" + _log_footer(job, distilled)
            if body.endswith(footer):
                body = body[:-len(footer)]
                layout["log"] = "distilled" if distilled else "full"
                break
    if job.get("changedFiles"):
        marker = "\n\nChanged files: " + ", ".join(job["changedFiles"][:20])
        if body.count(marker) == 1:
            layout["changedAt"] = body.index(marker)
            body = body.replace(marker, "", 1)
    return {**job, "digest": body, "digestLayout": layout}


def expand_digest(job):
    layout = job.get("digestLayout")
    if not layout:
        return job["digest"]
    body = job["digest"]
    if "changedAt" in layout:
        i = layout["changedAt"]
        body = body[:i] + "\n\nChanged files: " + ", ".join(job["changedFiles"][:20]) + body[i:]
    if layout.get("log"):
        body += "\n\n" + _log_footer(job, layout["log"] == "distilled")
    return _digest_header(job) + body


class MultiEngineManager:
    """Manages Codex RPC client, AGY headless jobs, quota cache, and L0 digests."""

    def __init__(self, state: Path) -> None:
        self.state = state.resolve()
        self.codex = CodexRpcClient()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._done_events: dict[str, asyncio.Event] = {}
        self._quota_cache: tuple[float, dict[str, Any]] | None = None
        self._quota_lock = asyncio.Lock()
        self._models_cache: tuple[float, dict[str, Any]] | None = None
        self._models_lock = asyncio.Lock()
        self._sessions_lock = threading.Lock()
        self._sessions_index: dict[str, dict[str, Any]] = self._load_sessions_index()
        self._cooldowns: dict[str, dict[str, Any]] = self._load_cooldowns()

    def _sessions_path(self) -> Path:
        return self.state / SESSIONS_INDEX_FILENAME

    def _load_sessions_index(self) -> dict[str, dict[str, Any]]:
        raw = read_json(self._sessions_path(), {})
        if not isinstance(raw, dict):
            return {}
        out: dict[str, dict[str, Any]] = {}
        for k, v in raw.items():
            if isinstance(k, str) and isinstance(v, dict):
                out[k] = v
        return out

    def _save_session_entry(self, conv_id: str, entry: dict[str, Any]) -> None:
        cid = str(conv_id or "").strip()
        if not cid:
            return
        with self._sessions_lock:
            self._sessions_index[cid] = entry
            if len(self._sessions_index) > MAX_PERSISTED_SESSIONS:
                ordered = sorted(
                    self._sessions_index.items(),
                    key=lambda kv: float(kv[1].get("updatedTs") or 0.0),
                )
                for old_k, _ in ordered[:-MAX_PERSISTED_SESSIONS]:
                    self._sessions_index.pop(old_k, None)
            try:
                write_json(self._sessions_path(), self._sessions_index)
            except Exception:
                pass

    def _get_session_entry(self, conv_id: str) -> dict[str, Any] | None:
        cid = str(conv_id or "").strip()
        if not cid:
            return None
        with self._sessions_lock:
            item = self._sessions_index.get(cid)
            return dict(item) if isinstance(item, dict) else None

    def _cooldown_path(self) -> Path:
        return self.state / COOLDOWN_FILENAME

    def _load_cooldowns(self) -> dict[str, dict[str, Any]]:
        raw = read_json(self._cooldown_path(), {})
        return raw if isinstance(raw, dict) else {}

    def _record_cooldown(self, engine: str, resets_at_ts: float, reason: str) -> None:
        if resets_at_ts <= time.time():
            return
        with self._sessions_lock:
            self._cooldowns[engine] = {"resetsAtTs": float(resets_at_ts), "reason": reason}
            try:
                write_json(self._cooldown_path(), self._cooldowns)
            except Exception:
                pass

    def _check_cooldown(self, engine: str) -> str | None:
        with self._sessions_lock:
            entry = self._cooldowns.get(engine)
            if not isinstance(entry, dict):
                return None
            until = float(entry.get("resetsAtTs") or 0.0)
            now = time.time()
            if until <= now:
                self._cooldowns.pop(engine, None)
                try:
                    write_json(self._cooldown_path(), self._cooldowns)
                except Exception:
                    pass
                return None
            rem_min = max(1, int((until - now + 59) // 60))
            reason = str(entry.get("reason") or "quota_exhausted")
            return f"{engine} 当前处于限流冷却期（{reason}），预计约 {rem_min} 分钟后重置。如需强制尝试请显式设置 explicit_override=True。"

    def _prune_jobs(self) -> None:
        if len(self._jobs) <= MAX_JOBS:
            return
        ordered = sorted(self._jobs.values(), key=lambda j: j.get("createdTs", 0.0))
        for old in ordered[:-MAX_JOBS]:
            jid = str(old.get("jobId") or "")
            if old.get("status") != "running":
                self._jobs.pop(jid, None)
                self._cancel_events.pop(jid, None)
                self._done_events.pop(jid, None)

    def get_job_project_id(self, job_id: str) -> str | None:
        j = self._jobs.get(str(job_id or "").strip())
        if not j:
            return None
        pid = str(j.get("projectId") or "").strip()
        return pid or None

    def list_jobs(
        self, *, limit: int = 20, project_id: str | None = None, include_running: bool = False,
    ) -> list[dict[str, Any]]:
        items = sorted(self._jobs.values(), key=lambda j: j.get("createdTs", 0.0), reverse=True)
        if project_id:
            items = [j for j in items if str(j.get("projectId") or "") == project_id]
        visible = items[:limit]
        if include_running:
            visible.extend(j for j in items[limit:] if j["status"] == "running")
        return [
            {
                "jobId": j["jobId"],
                "engine": j["engine"],
                "model": j.get("model") or "",
                "effort": j.get("effort") or "",
                "readonly": bool(j.get("readonly")),
                "status": j["status"],
                "badge": j.get("badge") or "",
                "progress": j.get("progress") or "",
                "projectId": j.get("projectId") or "",
                "createdAt": j.get("createdAt") or "",
                "finishedAt": j.get("finishedAt") or "",
                "createdTs": j.get("createdTs") or 0.0,
                "startedTs": j.get("createdTs") or 0.0,
                "finishedTs": j.get("finishedTs") or 0.0,
                "changedFiles": j.get("changedFiles") or [],
                "checkpointId": j.get("checkpointId") or "",
                "tokenUsage": j.get("tokenUsage"),
                "quotaAfter": j.get("quotaAfter"),
                "promptPreview": str(j.get("promptPreview") or ""),
                "summaryPreview": (
                    str(j.get("digest") or "")[:LIVE_PREVIEW_CHARS]
                    or j.get("liveText")
                    or (j.get("progress") if j["status"] == "running" else "")
                    or ""
                ),
                "fullLogPath": str(j.get("fullLogPath") or ""),
            }
            for j in visible
        ]

    async def wait_for_job(
        self,
        job_id: str,
        *,
        wait_sec: int = 0,
        include_log_tail: bool = False,
        tail_chars: int = 4000,
        project_id: str | None = None,
    ) -> dict[str, Any] | None:
        jid = str(job_id or "").strip()
        j = self._jobs.get(jid)
        if j is None:
            return None
        if project_id and str(j.get("projectId") or "") != project_id:
            return None
        w = max(0, min(120, int(wait_sec or 0)))
        ev = self._done_events.get(jid)
        if w > 0 and ev is not None and not ev.is_set():
            try:
                await asyncio.wait_for(ev.wait(), timeout=float(w))
            except asyncio.TimeoutError:
                pass
        return self.get_job(
            jid,
            include_log_tail=include_log_tail,
            tail_chars=tail_chars,
            project_id=project_id,
        )

    def get_job(
        self,
        job_id: str,
        *,
        include_log_tail: bool = False,
        tail_chars: int = 4000,
        project_id: str | None = None,
    ) -> dict[str, Any] | None:
        j = self._jobs.get(str(job_id or "").strip())
        if not j:
            return None
        if project_id and str(j.get("projectId") or "") != project_id:
            return None
        out = dict(j)
        last_ev = out.get("lastEventTs")
        if isinstance(last_ev, (int, float)) and last_ev > 0:
            out["lastEventAgeSec"] = round(max(0.0, time.time() - float(last_ev)), 1)
        if out.get("engine") == "codex" and out.get("status") == "running":
            live_stderr = list(self.codex._stderr_tail[-10:])
            if live_stderr:
                out["stderrTail"] = live_stderr
        if include_log_tail:
            lp = str(out.get("fullLogPath") or "").strip()
            cap = max(200, min(16000, int(tail_chars or 4000)))
            if lp and Path(lp).is_file():
                try:
                    out["logTail"], out["logTruncated"] = read_tail(lp, cap)
                except Exception as exc:
                    out["logTail"] = f"[Failed to read log: {exc}]"
            else:
                out["logTail"] = ""
        return out

    def cancel_job(self, job_id: str, *, project_id: str | None = None) -> dict[str, Any]:
        jid = str(job_id or "").strip()
        j = self._jobs.get(jid)
        if not j:
            return {"ok": False, "error": f"未找到任务: {jid}"}
        if project_id and str(j.get("projectId") or "") != project_id:
            return {"ok": False, "error": f"无权操作其他项目的任务: {jid}"}
        ev = self._cancel_events.get(jid)
        if ev is not None:
            ev.set()
        if j.get("status") == "running":
            j["progress"] = "正在中止..."
        return {"ok": True, "jobId": jid, "status": j.get("status")}

    async def _run_codex_probe(self, fn: Any) -> Any:
        """Run a short Codex RPC probe without touching/closing a live client owned by another event loop."""
        if self.codex._is_alive():
            return await fn(self.codex)
        probe = CodexRpcClient()
        try:
            return await fn(probe)
        finally:
            await probe.close()

    async def get_dual_quota(self, *, force: bool = False) -> dict[str, Any]:
        cfg = get_multi_engine_config(self.state)
        ttl = float(cfg.get("quotaCacheTtlSec") or 150)
        now = time.monotonic()
        if not force and self._quota_cache is not None and (now - self._quota_cache[0]) < ttl:
            return dict(self._quota_cache[1])

        async with self._quota_lock:
            now2 = time.monotonic()
            if not force and self._quota_cache is not None and (now2 - self._quota_cache[0]) < ttl:
                return dict(self._quota_cache[1])

            async def _read_codex() -> dict[str, Any]:
                try:
                    payload = await self._run_codex_probe(lambda c: c.read_rate_limits())
                    return _parse_codex_quota_payload(payload)
                except Exception as exc:
                    return {"ok": False, "error": str(exc)}

            codex_res, agy_res = await asyncio.gather(_read_codex(), _fetch_agy_quota_official())
            snap = {
                "fetchedAt": _now_iso(),
                "agy5h": agy_res.get("agy5h"),
                "agy7d": agy_res.get("agy7d"),
                "gpt7d": codex_res.get("gpt7d"),
                "gpt5h": codex_res.get("gpt5h"),
                "codexOk": bool(codex_res.get("ok")),
                "codexError": str(codex_res.get("error") or ""),
                "agyOk": bool(agy_res.get("ok")),
                "agyError": str(agy_res.get("error") or ""),
                "mode": cfg.get("mode", "auto"),
                "allowAgyInAuto": bool(cfg.get("allowAgyInAuto", True)),
            }
            self._quota_cache = (time.monotonic(), snap)
            return dict(snap)

    def _models_cache_path(self) -> Path:
        return self.state / MODELS_CACHE_FILENAME

    def _load_models_disk_cache(self) -> dict[str, Any] | None:
        raw = read_json(self._models_cache_path(), None)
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
                        write_json(self._models_cache_path(), raw)
                    except Exception:
                        pass
        return raw

    def get_new_models_status(self) -> dict[str, Any]:
        cached = self._load_models_disk_cache() or {}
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
        cached = self._load_models_disk_cache()
        if not isinstance(cached, dict):
            return {"ok": True, "newModels": [], "newModelsSeenAt": None}
        new_models = cached.get("newModels") if isinstance(cached.get("newModels"), list) else []
        if new_models and not cached.get("newModelsSeenAt"):
            cached["newModelsSeenAt"] = time.time()
            try:
                self._models_cache_path().parent.mkdir(parents=True, exist_ok=True)
                write_json(self._models_cache_path(), cached)
            except Exception:
                pass
            if self._models_cache is not None:
                self._models_cache = (self._models_cache[0], dict(cached))
        return {
            "ok": True,
            "newModels": new_models,
            "newModelsSeenAt": cached.get("newModelsSeenAt"),
        }

    async def list_available_models(self, *, force: bool = False) -> dict[str, Any]:
        now_wall = time.time()
        if not force:
            disk = self._load_models_disk_cache()
            if disk and isinstance(disk.get("fetchedTs"), (int, float)):
                if (now_wall - float(disk["fetchedTs"])) < MODELS_CACHE_TTL_SEC:
                    self._models_cache = (time.monotonic(), dict(disk))
                    return dict(disk)

        async with self._models_lock:
            now_wall2 = time.time()
            prev_disk = self._load_models_disk_cache()
            if not force and prev_disk and isinstance(prev_disk.get("fetchedTs"), (int, float)):
                if (now_wall2 - float(prev_disk["fetchedTs"])) < MODELS_CACHE_TTL_SEC:
                    self._models_cache = (time.monotonic(), dict(prev_disk))
                    return dict(prev_disk)

            async def _read_codex_models() -> dict[str, Any]:
                try:
                    items = await self._run_codex_probe(lambda c: c.list_models())
                    return {"ok": True, "models": items, "error": ""}
                except Exception as exc:
                    return {"ok": False, "models": [], "error": str(exc)}

            codex_res, agy_res = await asyncio.gather(_read_codex_models(), _fetch_agy_models_official())
            codex_models = codex_res.get("models") or []
            agy_models = agy_res.get("models") or []

            # Diff against previous baseline to detect genuinely new models (skip on very first fetch)
            new_models: list[dict[str, str]] = []
            seen_at = prev_disk.get("newModelsSeenAt") if isinstance(prev_disk, dict) else None
            if isinstance(prev_disk, dict):
                prev_new = prev_disk.get("newModels") if isinstance(prev_disk.get("newModels"), list) else []
                new_models = [x for x in prev_new if isinstance(x, dict)]
                prev_c_ids = {str(m.get("id")) for m in (prev_disk.get("codexModels") or []) if isinstance(m, dict) and m.get("id")}
                prev_a_ids = {str(m.get("id")) for m in (prev_disk.get("agyModels") or []) if isinstance(m, dict) and m.get("id")}
                existing_new_keys = {(str(x.get("engine")), str(x.get("id"))) for x in new_models}
                added_any = False
                if prev_c_ids and codex_res.get("ok"):
                    for m in codex_models:
                        mid = str(m.get("id") or "")
                        if mid and mid not in prev_c_ids and ("codex", mid) not in existing_new_keys:
                            new_models.append({"engine": "Codex", "id": mid, "displayName": str(m.get("displayName") or mid)})
                            existing_new_keys.add(("codex", mid))
                            added_any = True
                if prev_a_ids and agy_res.get("ok"):
                    for m in agy_models:
                        mid = str(m.get("id") or "")
                        if mid and mid not in prev_a_ids and ("agy", mid) not in existing_new_keys:
                            new_models.append({"engine": "AGY", "id": mid, "displayName": str(m.get("displayName") or mid)})
                            existing_new_keys.add(("agy", mid))
                            added_any = True
                if added_any:
                    seen_at = None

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
                "newModelsSeenAt": seen_at,
            }
            if snap["codexOk"] or snap["agyOk"]:
                try:
                    self._models_cache_path().parent.mkdir(parents=True, exist_ok=True)
                    write_json(self._models_cache_path(), snap)
                except Exception:
                    pass
            self._models_cache = (time.monotonic(), dict(snap))
            return dict(snap)

    async def test_engine(self, engine: str) -> dict[str, Any]:
        """Diagnostic connectivity test for Codex or AGY (works even when plugin is disabled)."""
        eng = str(engine or "").strip().lower()
        t0 = time.monotonic()
        if eng == "codex":
            bin_path = _resolve_cli_binary("codex")
            if not bin_path:
                return {
                    "ok": False,
                    "engine": "codex",
                    "binary": "",
                    "message": "未找到本机 codex CLI（请安装 Codex Desktop 或 npm i -g @openai/codex 并登录）",
                }
            try:
                payload = await self._run_codex_probe(lambda c: c.read_rate_limits())
                parsed = _parse_codex_quota_payload(payload)
                ms = int((time.monotonic() - t0) * 1000)
                if parsed.get("ok"):
                    rem = (parsed.get("gpt7d") or {}).get("remaining")
                    rem_str = f"，周额度剩余 {rem}%" if isinstance(rem, int) else ""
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
            bin_path = _resolve_cli_binary("agy")
            if not bin_path:
                return {
                    "ok": False,
                    "engine": "agy",
                    "binary": "",
                    "message": "未找到本机 agy CLI（请安装官方 Antigravity CLI 并在终端执行 agy 完成登录）",
                }
            res = await _fetch_agy_quota_official()
            ms = int((time.monotonic() - t0) * 1000)
            if res.get("ok"):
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

        return {"ok": False, "engine": eng, "binary": "", "message": f"未知引擎：{eng}"}

    def _resolve_params(
        self,
        *,
        engine: str,
        readonly: bool,
        effort: str,
        model: str,
        explicit_override: bool,
    ) -> tuple[str, str, str, dict[str, Any]]:
        cfg = get_multi_engine_config(self.state)
        if cfg["mode"] == "off" and not explicit_override:
            raise RuntimeError("双引擎协同当前处于「关闭」档位。如需本次强制调用，请在调用时标明用户显式要求（explicit_override=True）或在控制台切换为「自动」。")

        codex_on = bool(cfg.get("codexEnabled", True))
        agy_on = bool(cfg.get("agyEnabled", cfg.get("allowAgyInAuto", True)))

        eng = str(engine or "codex").strip().lower()
        if eng not in VALID_ENGINES:
            eng = "codex"
        if not explicit_override:
            if not codex_on and not agy_on:
                raise RuntimeError("Codex 与 AGY 开关均已关闭，请在控制台启用至少一个引擎，或在对话中显式点名调用。")
            if eng == "agy" and not agy_on:
                eng = "codex"
            elif eng == "codex" and not codex_on:
                eng = "agy"

        eff = str(effort or "").strip().lower()
        if eng == "codex":
            pol = cfg["codexEffortPolicy"]
            if pol != "auto" and not explicit_override:
                eff = pol
            elif eff not in VALID_EFFORTS:
                eff = "low" if readonly else "medium"
            mdl = str(model or cfg["codexModel"] or "").strip()
        else:
            agy_pol = str(cfg.get("agyEffortPolicy") or "auto").strip().lower()
            if agy_pol != "auto" and not explicit_override:
                eff = agy_pol
            elif eff not in VALID_EFFORTS:
                eff = "medium"
            mdl = str(model or cfg.get("agyModel") or "").strip()
            if mdl and not _is_orchestrator_model(mdl) and not _AGY_EFFORT_SUFFIX_RE.search(mdl):
                if eff in AGY_EFFORT_ORDER:
                    mdl = f"{mdl}-{eff}"
        return eng, mdl, eff, cfg

    def _format_badge(self, engine: str, model: str, effort: str) -> str:
        if engine == "codex":
            return f"Codex · {effort}"
        short_model = model or "AGY"
        for prefix in ("gemini-4-", "gemini-3.8-", "gemini-3."):
            if short_model.lower().startswith(prefix):
                short_model = short_model[len(prefix):]
                break
        if _is_orchestrator_model(model):
            return f"AGY · {short_model}"
        return f"AGY · {short_model} ({effort})"

    async def start_job(
        self,
        *,
        project_id: str,
        project_root: Path,
        prompt: str,
        engine: str = "codex",
        readonly: bool = True,
        effort: str = "",
        model: str = "",
        conversation_id: str = "",
        target_files: list[str] | None = None,
        anchors: list[dict[str, Any]] | None = None,
        verify_cmd: str = "",
        verify_cmds: list[str] | None = None,
        timeout_sec: int | None = None,
        wait_sec: int | None = None,
        explicit_override: bool = False,
        cp_store: CheckpointStore | None = None,
        connection_id: str = "",
        _resolved_params: tuple[str, str, str, dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        eng, mdl, eff, cfg = _resolved_params or self._resolve_params(
            engine=engine,
            readonly=readonly,
            effort=effort,
            model=model,
            explicit_override=explicit_override,
        )
        if not explicit_override:
            cd_msg = self._check_cooldown(eng)
            if cd_msg:
                raise RuntimeError(cd_msg)

        if eng == "codex":
            cached_codex_models: list[dict[str, Any]] = []
            if self._models_cache is not None and isinstance(self._models_cache[1], dict):
                cached_codex_models = list(self._models_cache[1].get("codexModels") or [])
            eff = _resolve_supported_effort(eff, mdl, cached_codex_models)

        # Bind session resumption strictly to (connection_id, project_root, engine) + AGY model guard
        effective_conv_id = str(conversation_id or "").strip()
        project_root_key = str(Path(project_root).resolve())
        norm_cid = str(connection_id or "").strip()
        prev_agy_usage: dict[str, Any] | None = None
        prev_agy_usage_gap = False
        prev_codex_cum_usage: dict[str, Any] | None = None
        prompt_notes: list[str] = []
        if effective_conv_id:
            prev_sess = self._get_session_entry(effective_conv_id)
            if not isinstance(prev_sess, dict):
                effective_conv_id = ""
                prompt_notes.append("传入的会话 ID 无归属记录，已自动新开会话。")
            else:
                prev_eng = str(prev_sess.get("engine") or "").strip().lower()
                prev_root = str(prev_sess.get("projectRoot") or "").strip()
                prev_cid = str(prev_sess.get("connectionId") or "").strip()
                cid_mismatch = bool((norm_cid or prev_cid) and prev_cid != norm_cid)
                if prev_eng != eng or not prev_root or prev_root != project_root_key or cid_mismatch:
                    effective_conv_id = ""
                    prompt_notes.append("传入的会话 ID 与当前连接/项目/引擎归属不匹配，已自动新开会话。")
                elif eng == "agy":
                    prev_model = str(prev_sess.get("model") or "").strip()
                    if prev_model and mdl and prev_model != mdl:
                        effective_conv_id = ""
                        prompt_notes.append(f"模型已从 {prev_model} 切换为 {mdl}，已自动新开 AGY 会话以避免全量缓存失效重算。")
                    else:
                        raw_prev_u = prev_sess.get("lastUsage")
                        if isinstance(raw_prev_u, dict):
                            prev_agy_usage = raw_prev_u
                        prev_agy_usage_gap = bool(prev_sess.get("usageGap"))
                elif eng == "codex":
                    raw_prev_cum = prev_sess.get("lastCumulativeUsage")
                    if isinstance(raw_prev_cum, dict):
                        prev_codex_cum_usage = raw_prev_cum

        norm_verify_cmds: list[str] = []
        if verify_cmds:
            norm_verify_cmds = [str(c).strip() for c in verify_cmds if str(c).strip()]
        elif verify_cmd and str(verify_cmd).strip():
            norm_verify_cmds = [str(verify_cmd).strip()]

        if eng == "codex":
            t_sec = DEFAULT_CODEX_TIMEOUT_SEC if timeout_sec is None else int(timeout_sec)
        else:
            agy_timeout = int(timeout_sec or 0)
            t_sec = max(30, min(600, agy_timeout if agy_timeout > 0 else int(cfg["defaultTimeoutSec"])))
        grace = max(5, min(45, int(wait_sec if wait_sec is not None else cfg["syncGraceSec"])))
        badge = self._format_badge(eng, mdl, eff)
        job_id = f"me_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        cancel_ev = asyncio.Event()
        done_ev = asyncio.Event()

        def _build_prompt() -> str:
            full_prompt = build_hygiene_prefix(
                readonly=readonly,
                has_verify_cmd=bool(norm_verify_cmds and not readonly),
                target_files=target_files,
                anchors=anchors,
                verify_cmds=norm_verify_cmds if not readonly else None,
                engine=eng,
                is_followup=bool(effective_conv_id),
                project_root=project_root,
            ) + str(prompt or "").strip()
            if readonly and anchors and len(full_prompt) < PROMPT_MAX_CHARS:
                full_prompt = _inline_anchor_slices(full_prompt, anchors, project_root)
            return full_prompt

        full_prompt = await asyncio.to_thread(_build_prompt)
        if len(full_prompt) > PROMPT_MAX_CHARS:
            raise ValueError(
                f"Prompt 长度（{len(full_prompt)} 字符）超过上限 {PROMPT_MAX_CHARS} 字符，已本地拦截；请精简描述并改传 anchors 文件行号。"
            )
        if len(full_prompt) > PROMPT_WARN_CHARS:
            prompt_notes.append(f"本次 Prompt 较长（{len(full_prompt)} 字符），建议下次改传 anchors 以减少输入 Token。")

        job: dict[str, Any] = {
            "jobId": job_id,
            "engine": eng,
            "model": mdl,
            "effort": eff,
            "readonly": readonly,
            "badge": badge,
            "projectId": project_id,
            "status": "running",
            "progress": f"[{badge}] 启动中...",
            "createdAt": _now_iso(),
            "createdTs": time.time(),
            "finishedAt": "",
            "finishedTs": 0.0,
            "threadId": effective_conv_id,
            "changedFiles": [],
            "checkpointId": "",
            "promptPreview": str(prompt or "").strip()[:1200],
            "digest": "",
            "fullLogPath": "",
            "verifyExitCode": None,
            "tokenUsage": None,
            "quotaAfter": None,
            "error": "",
            "notes": prompt_notes,
            "lastEventTs": time.time(),
            "stderrTail": [],
            "idleRetried": False,
        }
        self._jobs[job_id] = job
        self._cancel_events[job_id] = cancel_ev
        self._done_events[job_id] = done_ev
        self._prune_jobs()

        def _on_progress(msg: str) -> None:
            job["progress"] = f"[{badge}] {msg}"
            job["lastEventTs"] = time.time()

        def _on_token_usage(raw_usage: Any) -> None:
            norm_u = _normalize_token_usage(raw_usage)
            if norm_u:
                job["tokenUsage"] = norm_u
            job["lastEventTs"] = time.time()

        def _on_event(_mono_ts: float) -> None:
            job["lastEventTs"] = time.time()

        def _on_text(preview: str) -> None:
            job["liveText"] = preview[-LIVE_PREVIEW_CHARS:]
            job["progress"] = ""

        async def _worker() -> None:
            final_status = "interrupted"
            final_digest = ""
            capture = RawLog(self.state / "cmd_logs")
            log_token = current_log.set(capture)
            write_lock = _get_write_lock(project_root) if not readonly else None
            acquired = False
            baseline_tree: str | None = None
            ignored_before: set[Path] | None = None
            cp_id: str | None = None
            try:
                if write_lock is not None:
                    acquired = write_lock.acquire(blocking=False)
                    if not acquired:
                        raise RuntimeError("当前工作区已有另一个写盘引擎正在执行，已拦截并发写盘以防文件互相覆盖。请等待上一任务完成或改用只读协同。")
                    # Capture pre-edit checkpoint for focus files & baseline git tree
                    baseline_tree = await asyncio.to_thread(_capture_git_baseline, project_root)
                    if cp_store is not None and target_files:
                        proj_root_resolved = project_root.resolve()
                        resolved_targets: list[Path] = []
                        for f in target_files:
                            raw_f = str(f or "").strip()
                            if not raw_f:
                                continue
                            cand = (proj_root_resolved / raw_f).resolve()
                            if not cand.is_relative_to(proj_root_resolved):
                                raise PermissionError(
                                    f"拒绝越界 target_files 路径 {raw_f!r}：目标文件必须位于当前项目目录内。"
                                )
                            resolved_targets.append(cand)
                        if resolved_targets:
                            cp_id = cp_store.capture(
                                resolved_targets,
                                action=f"{eng}_delegate",
                                project=project_id,
                            )
                            if cp_id:
                                job["checkpointId"] = cp_id
                                if baseline_tree:
                                    ignored_before = await asyncio.to_thread(_capture_git_ignored_paths, project_root)

                _on_progress("执行中...")
                if eng == "codex":
                    res = await self.codex.run_turn(
                        cwd=project_root,
                        prompt=full_prompt,
                        readonly=readonly,
                        effort=eff,
                        model=mdl,
                        thread_id=effective_conv_id,
                        timeout_sec=t_sec,
                        idle_timeout_sec=90.0,
                        cancel_event=cancel_ev,
                        on_progress=_on_progress,
                        on_token_usage=_on_token_usage,
                        on_event=_on_event,
                        on_text=_on_text,
                    )
                    if res.get("idleTimedOut") and not cancel_ev.is_set():
                        if readonly:
                            job["idleRetried"] = True
                            _on_progress("上游连接静默超时，正在重建连接自动续跑 (1/1)...")
                            stalled_tid = str(res.get("threadId") or effective_conv_id).strip()
                            resume_prompt = (
                                "The previous upstream connection stalled after tool execution. "
                                "Continue from the latest tool output and provide your concise final response."
                            )
                            try:
                                if stalled_tid:
                                    res = await self.codex.run_turn(
                                        cwd=project_root,
                                        prompt=resume_prompt,
                                        readonly=True,
                                        effort=eff,
                                        model=mdl,
                                        thread_id=stalled_tid,
                                        timeout_sec=t_sec,
                                        idle_timeout_sec=90.0,
                                        cancel_event=cancel_ev,
                                        on_progress=_on_progress,
                                        on_token_usage=_on_token_usage,
                                        on_event=_on_event,
                                        on_text=_on_text,
                                    )
                                else:
                                    raise RuntimeError("no threadId to resume")
                            except Exception:
                                res = await self.codex.run_turn(
                                    cwd=project_root,
                                    prompt=full_prompt,
                                    readonly=True,
                                    effort=eff,
                                    model=mdl,
                                    thread_id="",
                                    timeout_sec=t_sec,
                                    idle_timeout_sec=90.0,
                                    cancel_event=cancel_ev,
                                    on_progress=_on_progress,
                                    on_token_usage=_on_token_usage,
                                    on_event=_on_event,
                                    on_text=_on_text,
                                )
                        else:
                            res["error"] = (
                                f"{res.get('error') or 'Codex 上游连接静默超时'}；"
                                "写盘任务未自动重跑，请检查 git diff 后决定继续或回滚。"
                            )
                else:
                    res = await run_agy_headless(
                        cwd=project_root,
                        prompt=full_prompt,
                        readonly=readonly,
                        model=mdl,
                        effort=eff,
                        conversation_id=effective_conv_id,
                        timeout_sec=t_sec,
                        cancel_event=cancel_ev,
                        on_progress=_on_progress,
                    )

                final_tid = str(res.get("threadId") or effective_conv_id)
                job["threadId"] = final_tid
                final_status = str(res.get("status") or "completed")
                job["error"] = str(res.get("error") or "")
                if isinstance(res.get("stderrTail"), list):
                    job["stderrTail"] = res["stderrTail"][-10:]
                raw_norm_usage = _normalize_token_usage(res.get("tokenUsage")) or job.get("tokenUsage")
                cum_norm_usage = _normalize_token_usage(res.get("cumulativeTokenUsage"))
                if cum_norm_usage:
                    job["cumulativeTokenUsage"] = cum_norm_usage
                if eng == "agy" and raw_norm_usage:
                    delta_usage = _compute_agy_usage_delta(raw_norm_usage, prev_agy_usage)
                    if prev_agy_usage_gap and isinstance(delta_usage, dict):
                        delta_usage = {**delta_usage, "includesPriorMissingTurn": True}
                    job["tokenUsage"] = delta_usage
                elif eng == "codex":
                    codex_delta = _compute_codex_usage_delta(
                        cum_norm_usage,
                        prev_codex_cum_usage,
                        is_new_thread=not effective_conv_id,
                    )
                    job["tokenUsage"] = codex_delta or raw_norm_usage
                else:
                    job["tokenUsage"] = raw_norm_usage

                if final_tid:
                    persisted_last_usage = raw_norm_usage
                    usage_gap_flag = False
                    if eng == "agy" and raw_norm_usage is None:
                        persisted_last_usage = prev_agy_usage
                        usage_gap_flag = True
                    sess_entry: dict[str, Any] = {
                        "engine": eng,
                        "model": mdl,
                        "readonly": readonly,
                        "projectId": project_id,
                        "projectRoot": project_root_key,
                        "connectionId": norm_cid,
                        "lastUsage": persisted_last_usage,
                        "usageGap": usage_gap_flag,
                        "updatedTs": time.time(),
                    }
                    if eng == "codex":
                        persisted_cum = cum_norm_usage or prev_codex_cum_usage
                        if isinstance(persisted_cum, dict):
                            sess_entry["lastCumulativeUsage"] = persisted_cum
                    self._save_session_entry(final_tid, sess_entry)

                diff_info = {"changedFiles": [], "diffSummary": "", "diffTruncated": False}
                if not readonly and baseline_tree:
                    diff_info = await asyncio.to_thread(_compute_git_diff_since_baseline, project_root, baseline_tree)
                    job["changedFiles"] = diff_info["changedFiles"]

                # Optional local verification command(s) (sequential, short-circuit on failure)
                verify_summary = ""
                if norm_verify_cmds and not readonly and final_status == "completed":
                    _on_progress(f"本地验证: {norm_verify_cmds[0][:60]}")
                    v_rc, v_out = await self._run_verify_cmds(project_root, norm_verify_cmds, cancel_event=cancel_ev)
                    if cancel_ev.is_set():
                        final_status = "interrupted"
                    job["verifyExitCode"] = v_rc
                    compacted = compact_command_output(v_out, "", exit_code=v_rc, max_chars=1200)
                    verify_summary = str(compacted.get("summary") or "") if isinstance(compacted, dict) else str(compacted or "")

                if res.get("rawLog"):
                    capture.write(res["rawLog"])
                job["fullLogPath"] = await asyncio.to_thread(capture.finish, 1) or ""

                # Build L0 concise digest
                final_digest = self._build_l0_digest(
                    job={**job, "status": final_status},
                    assistant_text=str(res.get("assistantText") or ""),
                    diff_info=diff_info,
                    verify_summary=verify_summary,
                )
                job["progress"] = f"[{badge}] finalizing"
                job["quotaAfter"] = await self._capture_post_run_quota(eng)
                # Invalidate quota cache after a completed run so HUD picks up fresh usage lazily
                self._quota_cache = None
            except Exception as exc:
                final_status = "failed"
                job["error"] = str(exc)
                job["progress"] = f"[{badge}] 失败: {str(exc)[:100]}"
                final_digest = f"[{badge}] 执行失败: {exc}"
            finally:
                # Finalize the checkpoint after all writes, including verify commands.
                try:
                    current_log.reset(log_token)
                    if not capture.closed:
                        job["fullLogPath"] = capture.finish(1) or ""
                    if capture.failed:
                        job["notes"].append("Raw log capture failed")
                    if cp_store is not None and cp_id:
                        new_paths = []
                        if baseline_tree and ignored_before is not None:
                            try:
                                created_paths = await asyncio.to_thread(
                                    _git_created_paths, project_root.resolve(), baseline_tree, ignored_before
                                )
                                new_paths = [
                                    p for p in created_paths
                                    if not p.is_relative_to(cp_store.root)
                                    and cp_store._path_within_root(str(p), project_root)
                                ]
                            except Exception as exc:
                                job.setdefault("notes", []).append(f"检测新建文件失败: {exc}")
                        cp_store.record_after_edit(
                            cp_id, extra_new_paths=new_paths, prune_unchanged=True
                        )
                except Exception as exc:
                    job.setdefault("notes", []).append(f"记录改后快照哈希失败: {exc}")
                finally:
                    if acquired and write_lock is not None:
                        write_lock.release()
                    terminal = dict(job, status=final_status, digest=final_digest,
                                    finishedAt=_now_iso(), finishedTs=time.time())
                    if final_status != "failed":
                        terminal["progress"] = f"[{badge}] {final_status}"
                    try:
                        self._persist_usage_record(terminal)
                    finally:
                        job.update(terminal)
                        done_ev.set()

        asyncio.create_task(_worker())

        try:
            await asyncio.wait_for(done_ev.wait(), timeout=float(grace))
        except asyncio.TimeoutError:
            return {
                "jobId": job_id,
                "status": "running",
                "badge": badge,
                "engine": eng,
                "model": mdl,
                "effort": eff,
                "progress": job["progress"],
                "message": f"[{badge}] 任务仍在后台运行（已等待 {grace}s），请稍后调用 agent_job_status 查询结果或 agent_job_cancel 中止。",
            }

        return {
            "jobId": job_id,
            "status": job["status"],
            "badge": badge,
            "engine": eng,
            "model": mdl,
            "effort": eff,
            "threadId": job["threadId"],
            "changedFiles": job["changedFiles"],
            "checkpointId": job["checkpointId"],
            "verifyExitCode": job["verifyExitCode"],
            "fullLogPath": job["fullLogPath"],
            "tokenUsage": job["tokenUsage"],
            "quotaAfter": job["quotaAfter"],
            "error": job["error"],
            "digest": job["digest"],
        }

    async def _capture_post_run_quota(self, engine: str) -> dict[str, Any] | None:
        """Best-effort post-run remaining quota snapshot (never blocks or fails a job)."""
        out: dict[str, Any] = {}
        try:
            if engine == "codex" and self.codex._is_alive():
                payload = await asyncio.wait_for(self.codex.read_rate_limits(), timeout=6.0)
                parsed = _parse_codex_quota_payload(payload)
                if parsed.get("ok"):
                    for slot_key, out_key in (("gpt5h", "codex5h"), ("gpt7d", "codex7d")):
                        info = parsed.get(slot_key) or {}
                        rem = info.get("remaining")
                        if isinstance(rem, int):
                            out[out_key] = int(rem)
                            if rem <= 0 and isinstance(info.get("resetsAt"), (int, float)):
                                self._record_cooldown("codex", float(info["resetsAt"]), f"{slot_key}_exhausted")
            elif engine == "agy":
                parsed = await asyncio.wait_for(_fetch_agy_quota_official(), timeout=12.0)
                if parsed.get("ok"):
                    for slot_key, out_key in (("agy5h", "agy5h"), ("agy7d", "agy7d")):
                        info = parsed.get(slot_key) or {}
                        rem = info.get("remaining")
                        if isinstance(rem, int):
                            out[out_key] = int(rem)
                            if rem <= 0 and isinstance(info.get("resetsAt"), (int, float)):
                                self._record_cooldown("agy", float(info["resetsAt"]), f"{slot_key}_exhausted")
        except Exception:
            pass
        if not out and self._quota_cache is not None:
            cached = self._quota_cache[1]
            if engine == "codex":
                if isinstance((cached.get("gpt5h") or {}).get("remaining"), int):
                    out["codex5h"] = int(cached["gpt5h"]["remaining"])
                if isinstance((cached.get("gpt7d") or {}).get("remaining"), int):
                    out["codex7d"] = int(cached["gpt7d"]["remaining"])
            elif engine == "agy":
                if isinstance((cached.get("agy5h") or {}).get("remaining"), int):
                    out["agy5h"] = int(cached["agy5h"]["remaining"])
                if isinstance((cached.get("agy7d") or {}).get("remaining"), int):
                    out["agy7d"] = int(cached["agy7d"]["remaining"])
        return out or None

    def _persist_usage_record(self, job: dict[str, Any]) -> None:
        """Best-effort persistence of per-job token usage and remaining quota into control.sqlite3."""
        try:
            ctrl_path = self.state / "control.sqlite3"
            if not ctrl_path.parent.is_dir():
                return
            from ...control_store import Store

            Store(ctrl_path).record_engine_usage(
                {
                    "jobId": job.get("jobId"),
                    "startedTs": job.get("createdTs") or time.time(),
                    "finishedTs": job.get("finishedTs") or time.time(),
                    "projectId": job.get("projectId") or "",
                    "engine": job.get("engine") or "",
                    "model": job.get("model") or "",
                    "effort": job.get("effort") or "",
                    "readonly": bool(job.get("readonly", True)),
                    "status": job.get("status") or "completed",
                    "tokenUsage": job.get("tokenUsage"),
                    "quotaAfter": job.get("quotaAfter"),
                    "threadId": job.get("threadId") or "",
                    "summaryPreview": str(job.get("digest") or "")[:2400],
                    "promptPreview": str(job.get("promptPreview") or "")[:1200],
                    "fullLogPath": str(job.get("fullLogPath") or "")[:500],
                }
            )
        except Exception:
            pass

    async def _run_verify_cmd(
        self,
        cwd: Path,
        cmd: str,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> tuple[int, str]:
        if cancel_event is not None and cancel_event.is_set():
            return 130, "verify_cmd cancelled before start"
        kwargs: dict[str, Any] = {
            "cwd": str(cwd.resolve()),
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.STDOUT,
            "env": _utf8_env(),
        }
        if os.name == "nt":
            kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
        proc: asyncio.subprocess.Process | None = None
        try:
            if os.name == "nt" and _POWERSHELL_SYNTAX_RE.search(cmd):
                ps_bin = shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"
                proc = await asyncio.create_subprocess_exec(
                    ps_bin, "-NoProfile", "-Command", cmd, **kwargs
                )
            else:
                proc = await asyncio.create_subprocess_shell(cmd, **kwargs)
            comm_task = asyncio.create_task(proc.communicate())
            wait_tasks: list[asyncio.Task[Any]] = [comm_task]
            cancel_task: asyncio.Task[Any] | None = None
            if cancel_event is not None:
                cancel_task = asyncio.create_task(cancel_event.wait())
                wait_tasks.append(cancel_task)
            try:
                done, _ = await asyncio.wait(wait_tasks, timeout=60.0, return_when=asyncio.FIRST_COMPLETED)
                if comm_task in done:
                    out_b, _ = comm_task.result()
                    return int(proc.returncode or 0), out_b.decode("utf-8", errors="replace")
                await _terminate_subprocess_tree(proc)
                if not comm_task.done():
                    comm_task.cancel()
                    try:
                        await comm_task
                    except (asyncio.CancelledError, Exception):
                        pass
                if cancel_task is not None and cancel_task in done:
                    return 130, "verify_cmd cancelled by user"
                return 124, "verify_cmd timed out after 60s"
            finally:
                if cancel_task is not None and not cancel_task.done():
                    cancel_task.cancel()
        except Exception as exc:
            await _terminate_subprocess_tree(proc)
            return 1, str(exc)

    async def _run_verify_cmds(
        self,
        cwd: Path,
        cmds: list[str],
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> tuple[int, str]:
        if len(cmds) == 1:
            return await self._run_verify_cmd(cwd, cmds[0], cancel_event=cancel_event)
        chunks: list[str] = []
        for idx, c in enumerate(cmds, 1):
            rc, out = await self._run_verify_cmd(cwd, c, cancel_event=cancel_event)
            chunks.append(f"[{idx}/{len(cmds)}] $ {c}\n{out.strip()}")
            if rc != 0:
                return rc, "\n\n".join(chunks)
        return 0, "\n\n".join(chunks)

    def _build_l0_digest(
        self,
        *,
        job: dict[str, Any],
        assistant_text: str,
        diff_info: dict[str, Any],
        verify_summary: str,
    ) -> str:
        header = _digest_header(job)
        if job.get("error"):
            header += f"\n\nError: {job['error']}"
        sections = []
        for note in (job.get("notes") or []):
            if note:
                sections.append(f"[note] {note}")
        was_distilled = False
        if assistant_text:
            if job.get("readonly"):
                distilled, was_distilled = _distill_readonly_text(assistant_text, max_chars=MAX_READONLY_SUMMARY_CHARS)
                sections.append(distilled)
            else:
                write_cap = 500 if (job.get("status") == "completed" and job.get("verifyExitCode") == 0) else 1600
                sections.append(assistant_text[:write_cap])
        changed = diff_info.get("changedFiles") or []
        insert_at = len("\n\n".join(sections))
        if diff_info.get("diffSummary"):
            sections.append("Diff:\n" + diff_info["diffSummary"][:900])
        if verify_summary:
            sections.append(f"Verify (exit={job.get('verifyExitCode')}):\n{verify_summary[:600]}")
        joined = "\n\n".join(sections)
        if len(joined) > MAX_L0_CHARS:
            joined = joined[: MAX_L0_CHARS - 24] + "\n... [L0 digest capped]"
        if changed:
            joined = "\n\n".join(filter(None, (joined[:insert_at], "Changed files: " + ", ".join(changed[:20]),
                                               joined[insert_at:].removeprefix("\n\n"))))
        footer = _log_footer(job, was_distilled) if job.get("fullLogPath") else ""
        return "\n\n".join(filter(None, (header, joined, footer)))

    async def close(self) -> None:
        for ev in list(self._cancel_events.values()):
            ev.set()
        await self.codex.close()


_MANAGER_CACHE: dict[str, MultiEngineManager] = {}


def get_multi_engine_manager(directory: Path | None = None) -> MultiEngineManager:
    base = (directory if directory is not None else state_dir()).resolve()
    key = str(base)
    mgr = _MANAGER_CACHE.get(key)
    if mgr is None:
        mgr = MultiEngineManager(base)
        _MANAGER_CACHE[key] = mgr
    return mgr

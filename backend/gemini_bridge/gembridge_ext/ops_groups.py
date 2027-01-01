"""Backend-unified automatic execution-activity grouping (Scheme A, MIT, clean-room).

Combines:
1. Hard conversation isolation via ``chatId`` (auto-captured from Gemini.exe UIA
   or browser ``sessionPath``) and ``projectId`` / ``connectionId``.
2. Within-chat execution identity via cardId, with native RID and idle-gap fallback for old rows.
3. Checkpoint association so the standalone Task Detail window can render both
   chronological execution steps/logs and side-by-side file diffs + rollback.
"""
from __future__ import annotations

import re
import time
from functools import lru_cache
from datetime import datetime
from typing import Any

from .gemini_chat_probe import (
    clean_gemini_chat_title,
    clean_turn_prompt,
    parse_gemini_chat_url,
    permission_choice,
    summarize_turn_prompt,
)

from .host_chat_grouping import load_card_id_map
from .multi_engine.common import HUD_SUMMARY_FIELDS as _UI_SUMMARY_FIELDS
from .multi_engine.common import HUD_SUMMARY_GROUPS as _UI_SUMMARY_GROUPS
from .multi_engine.common import is_gemini_web_engine as _is_gemini_web_engine

OPS_IDLE_GAP_SECONDS = 600.0
HIDDEN_OPS_ACTIONS = {"policy.save", "policy.update", "policy.reset"}
_ERR_RE = re.compile(r"err|fail|deny|denied|cancel|expired|interrupted|timed_out|timeout", re.IGNORECASE)
_JOB_ID_RE = re.compile(r"\b(me_\d+_[0-9a-f]{4,12})\b", re.IGNORECASE)
_ENGINE_ROOT_ACTIONS = {"agent_consult", "agent_delegate"}
_HIDDEN_STEP_ACTIONS = {"agent_job_status", "ctl_report", "ctl_todo"}


def _is_engine_root(step: dict[str, Any]) -> bool:
    return str(step.get("action") or "") in _ENGINE_ROOT_ACTIONS


def _is_engine_followup(step: dict[str, Any]) -> bool:
    return str(step.get("action") or "") in ("agent_job_status", "agent_job_cancel")

ACTION_ZH: dict[str, str] = {
    "file_access_scope": "查看项目范围",
    "list_directory": "列出项目目录",
    "search_files": "搜索项目文件",
    "read_file": "读取本地文件",
    "read_lines": "按行读取代码",
    "read_project_files": "批量读取代码",
    "apply_patch": "精准修改文件",
    "patch_project_files": "批量修改文件",
    "write_file": "写入本地文件",
    "write_project_files": "批量写入文件",
    "delete_file": "删除文件到回收站",
    "move_file": "移动/重命名文件",
    "git_read": "查看 Git 状态",
    "git_exec": "执行 Git 操作",
    "git_ship": "发布 Git 提交",
    "run_command": "运行本地命令",
    "run_checks": "并发验证",
    "run_task": "运行项目任务",
    "project_inspect": "复合项目探针",
    "project_scout": "小模型项目侦察",
    "permission_confirm": "权限确认",
    "parse_doc": "解析本地文档",
    "inspect_visual": "视觉精读图片/图纸",
    "browser_list_tabs": "列出浏览器标签页",
    "browser_read_tab": "读取浏览器网页",
    "chat_log_search": "搜索对话记录",
    "mcp_hub_search": "检索本地 MCP",
    "mcp_hub_call": "调用本地 MCP",
    "workspace_memory_read": "读取工作区记忆",
    "project_memory": "读取项目记忆",
    "workspace_memory_update": "更新工作区记忆",
    "ctl_todo": "更新任务清单",
    "ctl_report": "上报任务进度",
    "checkpoints_list": "查看时光机快照",
    "checkpoints_restore": "回滚时光机快照",
    "list_windows": "列出桌面窗口",
    "window_screenshot": "截取窗口画面",
    "read_image": "查看本地图片",
    "create_directory": "创建本地目录",
    "create_download_url": "生成下载链接",
    "create_download_urls": "批量生成下载链接",
    "create_upload_url": "生成上传链接",
    "approval_status": "查询审批状态",
    "cancel_approval": "取消审批请求",
    "command_status": "查看命令状态",
    "stop_command": "停止本地命令",
    "task_status": "查看任务状态",
    "cancel_task": "取消项目任务",
    "agent_consult": "多模型只读协同",
    "agent_delegate": "多模型代码执行",
    "agent_job_status": "查询协同任务",
    "agent_job_cancel": "中止协同任务",
}


def _parse_iso_ts(raw: str | None) -> float:
    s = str(raw or "").strip()
    if not s:
        return 0.0
    try:
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        return datetime.fromisoformat(s).timestamp()
    except ValueError:
        return 0.0


def format_action_label(action: str, *, lang: str = "zh-CN") -> str:
    key = str(action or "").strip()
    if lang == "en":
        return key or "tool"
    return ACTION_ZH.get(key) or key or "本地操作"


def derive_ops_title(steps: list[dict[str, Any]], *, lang: str = "zh-CN") -> str:
    uniq: list[str] = []
    for st in steps:
        lbl = format_action_label(str(st.get("action") or ""), lang=lang)
        if lbl and lbl not in uniq:
            uniq.append(lbl)
    if not uniq:
        return "Local Task" if lang == "en" else "本地操作任务"
    if len(uniq) == 1:
        return uniq[0]
    if len(uniq) == 2:
        return f"{uniq[0]} · {uniq[1]}"
    suffix = f" +{len(uniq) - 2}" if lang == "en" else f" 等 {len(uniq)} 项"
    return f"{uniq[0]} · {uniq[1]}{suffix}"


@lru_cache(maxsize=2048)
def _normalized_history(fields):
    # Only immutable, scalar activity rows are cached. Every grouping owns its steps.
    return _normalize_step(dict(fields), running=False)


def _history_step(raw):
    if all(type(v) in (str, int, float, bool, type(None)) for v in raw.values()):
        return _normalized_history(tuple(raw.items())).copy()
    return _normalize_step(raw, running=False)


def _normalize_step(raw: dict[str, Any], *, running: bool) -> dict[str, Any]:
    created_at = str(raw.get("startedAt") or raw.get("createdAt") or "")
    ts = _parse_iso_ts(created_at) or (time.time() if running else 0.0)
    chat_id = str(raw.get("chatId") or "").strip()
    if not chat_id:
        chat_id = parse_gemini_chat_url(raw.get("sessionPath"))
    chat_title = clean_gemini_chat_title(raw.get("chatTitle"), max_len=16)
    chat_title_full = clean_gemini_chat_title(raw.get("chatTitle"), max_len=80)
    turn_prompt = clean_turn_prompt(raw.get("turnPrompt"))
    turn_id = str(raw.get("turnId") or "").strip()
    raw_id = str(raw.get("id") or "")
    step = {
        "id": f"live_{raw_id}" if running else raw_id,
        "callId": str(raw.get("callId") or (raw_id if running else "")),
        "action": str(raw.get("action") or raw.get("type") or ""),
        "projectId": str(raw.get("projectId") or ""),
        "connectionId": str(raw.get("connectionId") or ""),
        "source": str(raw.get("source") or ""),
        "status": "running" if running else str(raw.get("status") or raw.get("decision") or "ok"),
        "createdAt": created_at,
        "ts": ts,
        "summary": str(raw.get("summary") or ""),
        "log": "" if running else str(raw.get("log") or ""),
        "running": running,
        "stoppable": bool(raw.get("stoppable")) if running else False,
        "chatId": chat_id,
        "chatTitle": chat_title,
        "chatTitleFull": chat_title_full,
        "turnId": turn_id,
        "cardId": str(raw.get("cardId") or raw.get("card_id") or "").strip(),
        "turnPrompt": turn_prompt,
    }
    if raw.get("jobId"):
        step["jobId"] = str(raw["jobId"])
    if raw.get("jobIds"):
        raw_jids = raw["jobIds"]
        jids_list = (
            [str(x).strip() for x in raw_jids if str(x or "").strip()]
            if isinstance(raw_jids, (list, tuple))
            else [part.strip() for part in str(raw_jids).split(",") if part.strip()]
        )
        if jids_list:
            step["jobIds"] = jids_list
    parent_jid = str(raw.get("parentJobId") or raw.get("parent_job_id") or "").strip()
    if parent_jid:
        step["parentJobId"] = parent_jid
    if isinstance(raw.get("jobRef"), dict):
        step["jobRef"] = raw["jobRef"]
    if step["action"] in _ENGINE_ROOT_ACTIONS and not step.get("engine"):
        s_low = step["summary"].lstrip().lower()
        if s_low.startswith("[agy]"):
            step["engine"] = "agy"
        elif s_low.startswith("[codex]"):
            step["engine"] = "codex"
        elif s_low.startswith("[gemini web]"):
            step["engine"] = "gemini_web"
    if step["action"] in _HIDDEN_STEP_ACTIONS and not _ERR_RE.search(step["status"]):
        step["hiddenInSteps"] = True
    return step


def _match_engine_usage(
    steps: list[dict[str, Any]],
    engine_usage: list[dict[str, Any]] | None,
) -> dict[int, dict[str, Any]]:
    """Resolve engine records before grouping so a late poll can find its originating call."""
    records = [r for r in (engine_usage or []) if isinstance(r, dict) and r.get("jobId")]
    if not records:
        return {}
    by_id: dict[str, dict[str, Any]] = {}
    status_rank: dict[str, tuple[bool, float]] = {}
    summary_rank = {"": 0, "pending": 1, "failed": 2, "skipped_short": 3, "ready": 4}
    for rec in records:
        jid = str(rec["jobId"])
        merged = by_id.setdefault(jid, {})
        finished_ts = float(rec.get("finishedTs") or 0.0)
        merged["finishedTs"] = max(merged.get("finishedTs", 0.0), finished_ts)
        for fields in _UI_SUMMARY_GROUPS:
            status_key = fields[-1]
            inc_status = str(rec.get(status_key) or "")
            cur_status = str(merged.get(status_key) or "")
            if inc_status and summary_rank.get(inc_status, 0) > summary_rank.get(cur_status, 0):
                merged.update({key: rec.get(key) or "" for key in fields})
                if status_key == "uiSummaryStatus":
                    merged["uiReview"] = rec.get("uiReview")
        for key, value in rec.items():
            if key in ("status", "finishedTs", "uiReview") or key in _UI_SUMMARY_FIELDS:
                continue
            previous = merged.get(key)
            if key not in merged or (value and not previous and previous is not False):
                merged[key] = list(value) if isinstance(value, list) else value
        status = str(rec.get("status") or "")
        if status:
            rank = (status.lower() not in {"running", "queued", "pending"}, finished_ts)
            if jid not in status_rank or rank > status_rank[jid]:
                merged["status"] = status
                status_rank[jid] = rank
                if rank[0]:
                    for key in ("summaryPreview", "tokenUsage"):
                        if rec.get(key):
                            merged[key] = rec[key]

    candidates = {}
    for rec in by_id.values():
        ro = bool(rec.get("readonly", True))
        project = str(rec.get("projectId") or "")
        engine = str(rec.get("engine") or "").lower()
        for proj in {None, project}:
            for eng in {None, engine}:
                candidates.setdefault((ro, proj, eng), []).append(rec)
    claimed_ids = {jid for step in steps if _is_engine_root(step) for jid in _extract_step_job_ids(step)}
    merged_pools: dict[tuple[bool, str, str | None], list[dict[str, Any]]] = {}

    def _find_rec_for_step(step: dict[str, Any]) -> dict[str, Any] | None:
        action = step["action"]
        jid = _extract_step_job_id(step)
        if jid:
            return by_id.get(jid)
        if action not in _ENGINE_ROOT_ACTIONS:
            return None
        want_ro = action == "agent_consult"
        proj = str(step.get("projectId") or "")
        ts = float(step.get("ts") or 0.0)
        summary_low = str(step.get("summary") or "").lower()
        step_eng = str(step.get("engine") or "").strip().lower()
        want_eng = (
            step_eng
            if (_is_gemini_web_engine(step_eng) or step_eng == "copilot_web")
            else (
                "codex"
                if "codex" in summary_low
                else (
                    "agy"
                    if "agy" in summary_low
                    else (
                        "gemini_web"
                        if "gemini web" in summary_low
                        else ("copilot_web" if "copilot web" in summary_low else "")
                    )
                )
            )
        )

        best: tuple[float, dict[str, Any]] | None = None
        eng_key = want_eng or None
        pool = candidates.get((want_ro, proj or None, eng_key), ())
        if proj and (want_ro, "", eng_key) in candidates:
            mkey = (want_ro, proj, eng_key)
            merged_pool = merged_pools.get(mkey)
            if merged_pool is None:
                merged_pool = sorted(
                    (*pool, *candidates.get((want_ro, "", eng_key), ())),
                    key=lambda r: order[str(r["jobId"])],
                )
                merged_pools[mkey] = merged_pool
            pool = merged_pool
        possible = 0
        for rec in pool:
            jid = str(rec["jobId"])
            s_ts = float(rec.get("startedTs") or rec.get("createdTs") or 0.0)
            f_ts = float(rec.get("finishedTs") or 0.0)
            if s_ts <= 0.0:
                continue
            dist = min(abs(ts - s_ts), abs(ts - f_ts) if f_ts > 0.0 else abs(ts - s_ts))
            if f_ts > 0.0 and (s_ts - 15.0) <= ts <= (f_ts + 25.0):
                dist = min(dist, abs(ts - s_ts) * 0.25)
            if dist <= 90.0:
                possible += 1
            if jid not in claimed_ids and dist <= 90.0 and (best is None or dist < best[0]):
                best = (dist, rec)
        if best is not None:
            if possible > 1:
                step["_ambiguousJob"] = True
            claimed_ids.add(str(best[1]["jobId"]))
            return best[1]
        return None

    order = {jid: i for i, jid in enumerate(by_id)}
    return {
        id(step): rec
        for step in steps
        if _is_engine_root(step) or _is_engine_followup(step)
        if (rec := _find_rec_for_step(step)) is not None
    }


_FILE_EDIT_ACTIONS = frozenset({
    "apply_patch", "patch_project_files", "write_file",
    "write_project_files", "agent_delegate",
})
_GEMINI_WEB_FILE_MUTATING_ACTIONS = frozenset({
    "apply_patch",
    "patch_project_files",
    "write_file",
    "write_project_files",
    "delete_file",
    "move_file",
})
_ABS_PATH_RE = re.compile(r"^(?:[A-Za-z]:[\\/]|/|\\\\[^\\]+\\[^\\]+)")
_REL_PATH_RE = re.compile(
    r"^[A-Za-z0-9_.\-\\/\u4e00-\u9fff]+(?:[\\/][A-Za-z0-9_.\-\u4e00-\u9fff]+|\.[A-Za-z0-9_]{1,12})$"
)
_INVALID_PATH_CHARS_RE = re.compile(r"[\r\n\"'<>|…]")
_STEP_TARGET_RE = re.compile(r"([A-Za-z0-9_.\-]+(?:\.[A-Za-z0-9_]+)+)")


def _looks_like_file_path(text: str) -> bool:
    s = text.strip()
    if not s or _INVALID_PATH_CHARS_RE.search(s):
        return False
    if _ABS_PATH_RE.match(s):
        return True
    return bool(_REL_PATH_RE.match(s))


def _extract_step_changed_files(step: dict[str, Any]) -> list[str]:
    action = str(step.get("action") or "").strip()
    if action not in _GEMINI_WEB_FILE_MUTATING_ACTIONS:
        return []
    status = str(step.get("status") or "")
    if step.get("running") or status.lower() == "blocked" or _ERR_RE.search(status):
        return []
    summary = str(step.get("summary") or "").strip()
    if action == "delete_file" and ("预览" in summary or "preview" in summary.lower()):
        return []
    out: list[str] = []
    seen: set[str] = set()

    def _add(raw_path: str) -> None:
        p = str(raw_path or "").strip()
        if not p:
            return
        key = p.replace("\\", "/")
        if key not in seen:
            seen.add(key)
            out.append(p)

    if isinstance(step.get("changedFiles"), list):
        for item in step["changedFiles"]:
            _add(str(item or ""))
    if not summary:
        return out
    parts = [p.strip() for p in summary.split(" · ") if p.strip()]
    segments = parts[1:] if len(parts) >= 2 else parts
    for seg in segments:
        candidates = [c.strip() for c in re.split(r",\s+", seg) if c.strip()]
        if candidates and all(_looks_like_file_path(c) for c in candidates):
            for c in candidates:
                _add(c)
    return out


def _step_file_targets(step: dict[str, Any]) -> set[str]:
    summary = str(step.get("summary") or "")
    if not summary:
        return set()
    return {m.group(1).lower() for m in _STEP_TARGET_RE.finditer(summary)}


def _step_recovers_failure(failed_step: dict[str, Any], later_step: dict[str, Any]) -> bool:
    f_act = str(failed_step.get("action") or "")
    l_act = str(later_step.get("action") or "")
    if f_act in ("agent_job_status", "agent_job_cancel"):
        return l_act == f_act and bool(_extract_step_job_id(failed_step)) and (
            _extract_step_job_id(failed_step) == _extract_step_job_id(later_step)
        )
    if f_act in _FILE_EDIT_ACTIONS and l_act in _FILE_EDIT_ACTIONS:
        if "agent_delegate" in (l_act, f_act):
            return True
        f_targets = _step_file_targets(failed_step)
        l_targets = _step_file_targets(later_step)
        if f_targets and l_targets:
            return bool(f_targets & l_targets)
        return True
    return l_act == f_act


_READ_ONLY_PROBE_ACTIONS = frozenset({
    "read_file", "read_lines", "read_project_files", "search_files",
    "list_directory", "project_inspect", "project_scout", "git_read", "file_access_scope",
})
_SOFT_MISS_RE = re.compile(r"not found|no such file|not exist|不存在|未找到|no matches|无匹配", re.IGNORECASE)
_HARD_ERR_STATUS_RE = re.compile(r"deny|denied|cancel|expired|interrupted|timed_out|timeout", re.IGNORECASE)
_HARD_ERR_TEXT_RE = re.compile(
    r"timed?\s*out|timeout|permission\s+denied|access\s+denied|forbidden|unauthorized|cancelled|canceled|interrupted|已取消|超时|拒绝|无权限",
    re.IGNORECASE,
)


def _is_soft_miss_step(st: dict[str, Any], act: str, eff: str) -> bool:
    if act not in _READ_ONLY_PROBE_ACTIONS or _HARD_ERR_STATUS_RE.search(eff):
        return False
    all_text = "\n".join(
        str(st.get(k) or "").strip() for k in ("error", "errorMessage", "message", "summary", "log") if st.get(k)
    )
    if not all_text or _HARD_ERR_TEXT_RE.search(all_text):
        return False
    explicit_err = "\n".join(str(st.get(k) or "").strip() for k in ("error", "errorMessage", "message") if st.get(k))
    err_text = explicit_err or str(st.get("summary") or "").strip() or str(st.get("log") or "").strip()
    return bool(err_text and _SOFT_MISS_RE.search(err_text))


def _resolve_card_error_state(group: dict[str, Any]) -> None:
    unresolved: list[dict[str, Any]] = []
    pending_running: list[dict[str, Any]] = []
    had_error = False
    for st in group.get("steps") or []:
        if st.get("running"):
            st["outcome"] = "running"
            continue
        act = str(st.get("action") or "")
        eff = str(st.get("jobStatus") or st.get("status") or "") if _is_engine_root(st) else str(st.get("status") or "")
        if _ERR_RE.search(eff):
            if _is_soft_miss_step(st, act, eff):
                st["outcome"] = "soft_miss"
                continue
            st["outcome"] = "real_error"
            had_error = True
            unresolved.append(st)
            if pending_running and act:
                remaining_err: list[dict[str, Any]] = []
                for prev in pending_running:
                    if str(prev.get("action") or "") == act:
                        prev["outcome"] = "real_error"
                    else:
                        remaining_err.append(prev)
                pending_running = remaining_err
        elif eff and eff.lower() in {"running", "queued", "pending"}:
            st["outcome"] = "running"
            if not _is_engine_root(st):
                pending_running.append(st)
        elif eff and eff.lower() == "blocked":
            st["outcome"] = "blocked"
        else:
            st["outcome"] = "ok"
            if pending_running and act:
                remaining: list[dict[str, Any]] = []
                for prev in pending_running:
                    if str(prev.get("action") or "") == act:
                        prev["outcome"] = "ok"
                    else:
                        remaining.append(prev)
                pending_running = remaining
            if eff and unresolved:
                unresolved = [f for f in unresolved if not _step_recovers_failure(f, st)]
    if pending_running and not group.get("isActive") and not unresolved:
        for prev in pending_running:
            prev["outcome"] = "ok"
    group["hasError"] = bool(unresolved)
    if had_error and not unresolved:
        group["recoveredError"] = True
    group["status"] = "in_progress" if group["isActive"] else ("failed" if group["hasError"] else "completed")


def _build_followup_job_ref(
    rec: dict[str, Any],
    summary_fields: dict[str, str],
    *,
    include_heavy_previews: bool,
) -> dict[str, Any]:
    job_ref: dict[str, Any] = {
        "jobId": rec["jobId"],
        "engine": rec.get("engine") or "",
        "model": rec.get("model") or "",
        "effort": rec.get("effort") or "",
        "status": rec.get("status") or "",
        "tokenUsage": rec.get("tokenUsage"),
        "quotaAfter": rec.get("quotaAfter"),
        "progress": rec.get("progress") if rec.get("status") == "running" else "",
        "fullLogPath": rec.get("fullLogPath") or "",
        "durationMs": int(rec.get("durationMs") or 0),
        **summary_fields,
    }
    if rec.get("uiReview"):
        job_ref["uiReview"] = rec["uiReview"]
    if rec.get("subSteps"):
        job_ref["subSteps"] = rec["subSteps"]
    if rec.get("changedFiles"):
        job_ref["changedFiles"] = list(rec["changedFiles"])
    if rec.get("liveChangedFiles"):
        job_ref["liveChangedFiles"] = list(rec["liveChangedFiles"])
    if rec.get("checkpointId"):
        job_ref["checkpointId"] = str(rec["checkpointId"])
    if include_heavy_previews:
        job_ref["promptPreview"] = rec.get("promptPreview") or ""
        job_ref["summaryPreview"] = rec.get("summaryPreview") or ""
    return job_ref


def _attach_engine_usage(
    groups: list[dict[str, Any]],
    matches: dict[int, dict[str, Any]],
    *,
    include_heavy_previews: bool = True,
) -> None:
    """Attach per-step job information and aggregate each group's usage."""
    for g in groups:
        turn_recs: dict[str, dict[str, Any]] = {}
        for st in g.get("steps") or []:
            act = str(st.get("action") or "")
            if act in _ENGINE_ROOT_ACTIONS:
                rec = matches.get(id(st))
                if rec is not None:
                    st["jobId"] = rec["jobId"]
                    st["jobStatus"] = rec.get("status") or ""
                    st["engine"] = rec.get("engine") or ""
                    st["model"] = rec.get("model") or ""
                    st["effort"] = rec.get("effort") or ""
                    if rec.get("tokenUsage"):
                        st["tokenUsage"] = rec["tokenUsage"]
                    if rec.get("quotaAfter"):
                        st["quotaAfter"] = rec["quotaAfter"]
                    if include_heavy_previews:
                        if rec.get("promptPreview"):
                            st["promptPreview"] = rec["promptPreview"]
                        if rec.get("summaryPreview"):
                            st["responsePreview"] = rec["summaryPreview"]
                    st.update({key: rec.get(key) or "" for key in _UI_SUMMARY_FIELDS})
                    if rec.get("uiReview"):
                        st["uiReview"] = rec["uiReview"]
                    if st["jobStatus"] == "running" and rec.get("progress"):
                        st["progress"] = rec["progress"]
                    if rec.get("fullLogPath"):
                        st["fullLogPath"] = rec["fullLogPath"]
                    if rec.get("durationMs"):
                        st["durationMs"] = int(rec["durationMs"])
                    if rec.get("subSteps"):
                        st["subSteps"] = rec["subSteps"]
                    if rec.get("changedFiles"):
                        st["changedFiles"] = list(rec["changedFiles"])
                    if rec.get("liveChangedFiles"):
                        st["liveChangedFiles"] = list(rec["liveChangedFiles"])
                    if rec.get("checkpointId"):
                        st["checkpointId"] = str(rec["checkpointId"])
                    turn_recs[str(rec["jobId"])] = rec
            elif _is_engine_followup(st):
                rec = matches.get(id(st))
                if rec is not None:
                    summary_fields = {key: rec.get(key) or "" for key in _UI_SUMMARY_FIELDS}
                    st.update(summary_fields)
                    if rec.get("uiReview"):
                        st["uiReview"] = rec["uiReview"]
                    st["jobRef"] = _build_followup_job_ref(
                        rec, summary_fields, include_heavy_previews=include_heavy_previews,
                    )
                    turn_recs[str(rec["jobId"])] = rec

        if not turn_recs:
            continue

        # Aggregate per-turn usageSummary (unique jobIds only, no double-counting from status polls)
        total_in = total_cached = total_out = total_reason = total_tok = total_cache_denom = 0
        by_engine: dict[str, dict[str, Any]] = {}
        latest_quota: dict[str, int] = {}
        ordered_recs = sorted(
            turn_recs.values(),
            key=lambda r: float(r.get("finishedTs") or r.get("startedTs") or r.get("createdTs") or 0.0),
        )
        for rec in ordered_recs:
            if rec.get("uiTitleStatus") == "ready" and rec.get("uiTitle"):
                g["autoTitle"] = g["title"] = rec["uiTitle"]
                break
        for rec in ordered_recs:
            s_ts = float(rec.get("startedTs") or rec.get("createdTs") or 0.0)
            if s_ts > 0.0:
                prev_start = g.get("_earliestEngineStartTs")
                g["_earliestEngineStartTs"] = s_ts if prev_start is None else min(prev_start, s_ts)
            eng = str(rec.get("engine") or "unknown").lower()
            eb = by_engine.setdefault(
                eng,
                {
                    "runs": 0,
                    "models": [],
                    "efforts": [],
                    "inputTokens": 0,
                    "cachedInputTokens": 0,
                    "outputTokens": 0,
                    "reasoningTokens": 0,
                    "totalTokens": 0,
                    "cacheHitPct": None,
                    "quotaAfter": None,
                    "_cacheDenom": 0,
                },
            )
            eb["runs"] += 1
            tu = rec.get("tokenUsage") if isinstance(rec.get("tokenUsage"), dict) else None
            if tu:
                inp = int(tu.get("inputTokens") or 0)
                cac = int(tu.get("cachedInputTokens") or 0)
                out = int(tu.get("outputTokens") or 0)
                rea = int(tu.get("reasoningTokens") or 0)
                tot = int(tu.get("totalTokens") or 0)
                # AGY reports cachedInputTokens disjoint from inputTokens; Codex includes cached inside inputTokens.
                disjoint_cache = (eng == "agy") or (cac > inp)
                eff_denom = (inp + cac) if disjoint_cache else inp
                total_in += inp
                total_cached += cac
                total_out += out
                total_reason += rea
                total_tok += tot
                total_cache_denom += eff_denom
                eb["inputTokens"] += inp
                eb["cachedInputTokens"] += cac
                eb["outputTokens"] += out
                eb["reasoningTokens"] += rea
                eb["totalTokens"] += tot
                eb["_cacheDenom"] += eff_denom
            qa = rec.get("quotaAfter") if isinstance(rec.get("quotaAfter"), dict) else None
            if qa:
                eb["quotaAfter"] = dict(qa)
                for k, v in qa.items():
                    if isinstance(v, int):
                        latest_quota[k] = v

        for rec in sorted(ordered_recs, key=lambda r: float(r.get("startedTs") or r.get("createdTs") or r.get("finishedTs") or 0.0)):
            eb = by_engine[str(rec.get("engine") or "unknown").lower()]
            for field, key in (("model", "models"), ("effort", "efforts")):
                value = str(rec.get(field) or "").strip()
                if value and value not in eb[key]:
                    eb[key].append(value)

        for eb in by_engine.values():
            denom = int(eb.pop("_cacheDenom", 0) or 0)
            if denom > 0:
                eb["cacheHitPct"] = min(100.0, round((eb["cachedInputTokens"] / denom) * 100.0, 1))

        g["usageSummary"] = {
            "runs": len(ordered_recs),
            "inputTokens": total_in,
            "cachedInputTokens": total_cached,
            "outputTokens": total_out,
            "reasoningTokens": total_reason,
            "totalTokens": total_tok,
            "cacheHitPct": min(100.0, round((total_cached / total_cache_denom) * 100.0, 1)) if total_cache_denom > 0 else None,
            "byEngine": by_engine,
            "quotaAfter": latest_quota or None,
        }


def _extract_step_job_ids(step: dict[str, Any]) -> list[str]:
    if step.get("_fanoutJobId"):
        return [str(step["_fanoutJobId"])]
    raw_jids = step.get("jobIds")
    if isinstance(raw_jids, (list, tuple)) and raw_jids:
        seen_struct: dict[str, str] = {}
        for val in raw_jids:
            text = str(val or "").strip()
            if text:
                seen_struct.setdefault(text.lower(), text)
        if seen_struct:
            return list(seen_struct.values())
    ref = step.get("jobRef")
    raw: list[Any] = []
    raw_jid = str(step.get("jobId") or "").strip()
    if raw_jid:
        if "," in raw_jid:
            raw.extend(part.strip() for part in raw_jid.split(",") if part.strip())
        else:
            raw.append(raw_jid)
    if isinstance(ref, dict) and ref.get("jobId"):
        raw.append(ref.get("jobId"))
    raw.extend(m.lower() for m in _JOB_ID_RE.findall(f"{step.get('summary') or ''} {step.get('log') or ''}"))
    seen: dict[str, str] = {}
    for val in raw:
        text = str(val or "").strip()
        if text:
            seen.setdefault(text.lower(), text)
    return list(seen.values())


def _extract_step_job_id(step: dict[str, Any]) -> str:
    ids = _extract_step_job_ids(step)
    return ids[0] if ids else ""


def _recover_fanout_job_ids_from_polls(
    step: dict[str, Any],
    jids: list[str],
    steps: list[dict[str, Any]],
    all_root_jids: set[str],
) -> list[str]:
    if len(jids) != 1:
        return jids
    seed = jids[0].lower()
    chat_id = str(step.get("chatId") or "").strip()
    turn_id = str(step.get("turnId") or "").strip()
    proj_id = str(step.get("projectId") or "").strip()
    step_ts = float(step.get("ts") or 0.0)
    for other in steps:
        if not _is_engine_followup(other):
            continue
        if chat_id and str(other.get("chatId") or "").strip() not in ("", chat_id):
            continue
        if turn_id and str(other.get("turnId") or "").strip() not in ("", turn_id):
            continue
        if proj_id and str(other.get("projectId") or "").strip() not in ("", proj_id):
            continue
        if float(other.get("ts") or 0.0) < step_ts - 1.0:
            continue
        poll_jids = _extract_step_job_ids(other)
        if len(poll_jids) < 2 or seed not in {p.lower() for p in poll_jids}:
            continue
        recovered = [p for p in poll_jids if p.lower() == seed or p.lower() not in all_root_jids]
        if len(recovered) >= 2:
            for p in recovered:
                all_root_jids.add(p.lower())
            return recovered
    return jids


def _expand_fanout_engine_steps(steps: list[dict[str, Any]], source: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
    """Split a single agent_consult activity with multiple jobIds into one step per engine."""
    all_root_jids: set[str] = {
        jid.lower()
        for s in steps
        if _is_engine_root(s)
        for jid in _extract_step_job_ids(s)
    }
    expanded: list[dict[str, Any]] = []
    for step in steps:
        is_consult = str(step.get("action") or "") == "agent_consult"
        jids = _extract_step_job_ids(step) if is_consult else []
        if len(jids) == 1:
            jids = _recover_fanout_job_ids_from_polls(step, jids, steps, all_root_jids)
        if len(jids) < 2:
            expanded.append(step)
            continue
        raw, base_id = source.get(id(step)), str(step.get("id") or "")
        orig_ref = step.get("jobRef") if isinstance(step.get("jobRef"), dict) else None
        orig_ref_jid = str((orig_ref or {}).get("jobId") or "").strip().lower()
        for idx, jid in enumerate(jids):
            clone = dict(step, jobId=jid, _fanoutJobId=jid)
            if orig_ref is not None and orig_ref_jid != jid.lower():
                clone.pop("jobRef", None)
            if idx > 0:
                clone.pop("engine", None)
                clone.pop("model", None)
            if base_id and idx > 0:
                clone["id"] = f"{base_id}#{jid}"
                clone["aliases"] = [*step.get("aliases", ()), base_id]
            if raw is not None:
                source[id(clone)] = raw
            expanded.append(clone)
    return expanded


def _index_engine_followups(
    steps: list[dict[str, Any]], matches: dict[int, dict[str, Any]],
) -> dict[int, list[dict[str, Any]]]:
    roots: dict[str, list[dict[str, Any]]] = {}
    for step in steps:
        if _is_engine_root(step):
            job_ids = _extract_step_job_ids(step)
            if not job_ids and (m_jid := str(matches.get(id(step), {}).get("jobId") or "")):
                job_ids = [m_jid]
            for job_id in job_ids:
                roots.setdefault(job_id, []).append(step)

    followups: dict[int, list[dict[str, Any]]] = {}
    for step in steps:
        if not _is_engine_followup(step):
            continue
        poll_jids = _extract_step_job_ids(step)
        if not poll_jids and (m_jid := str(matches.get(id(step), {}).get("jobId") or "")):
            poll_jids = [m_jid]
        for poll_jid in poll_jids:
            for root in roots.get(poll_jid, ()):
                if all(not step[key] or not root[key] or step[key] == root[key]
                       for key in ("projectId", "connectionId", "chatId")):
                    followups.setdefault(id(root), []).append(step)
                    break
    return followups


def _merge_step_context(cur, item):
    """Called only after identity checks. Never borrow a label without its owner."""
    if cur["chatId"] and item["chatId"] and cur["chatId"] != item["chatId"]:
        return
    if item["turnId"] and cur["turnId"] in ("", item["turnId"]):
        cur["turnId"] = item["turnId"]
        cur["turnPrompt"] = cur["turnPrompt"] or item["turnPrompt"]
    if not item["chatId"]:
        return
    if not cur["chatId"]:
        cur["chatId"] = item["chatId"]
        cur["chatTitle"] = cur["chatTitleFull"] = ""
    if not cur["chatTitle"] or len(item["chatTitleFull"]) > len(cur["chatTitleFull"]):
        cur["chatTitle"], cur["chatTitleFull"] = item["chatTitle"], item["chatTitleFull"]


def _restore_root_context(steps, followups, source) -> bool:
    grouping_changed = False
    if not followups:
        return False
    for root in steps:
        related = followups.get(id(root))
        if not related or root.get("_ambiguousJob") or root.get("cardId"):
            continue
        # A receipt can arrive 45 seconds after launch. Measure from the receipt,
        # not from a later poll, and never propagate across an unbounded chain.
        raw = source[id(root)]
        end = _parse_iso_ts(raw.get("createdAt")) or root["ts"]
        early = []
        expected = root["turnId"]
        # The index follows start-time order. A later turn may query this job
        # without changing the origin established by its first polling burst.
        for poll in related:
            if poll["ts"] > end + OPS_IDLE_GAP_SECONDS:
                break
            if (poll["ts"] < root["ts"] or poll["action"] != "agent_job_status"
                    or not poll["chatId"] or _ERR_RE.search(poll["status"])
                    or permission_choice(poll["turnPrompt"])):
                continue
            if root["chatId"] and root["chatId"] != poll["chatId"]:
                continue
            if not expected and root["turnPrompt"] and poll["turnPrompt"] != root["turnPrompt"]:
                continue
            if expected and poll["turnId"] and expected != poll["turnId"]:
                break
            if early and early[0]["chatId"] != poll["chatId"]:
                # Conflicting chats without a turn boundary remain ambiguous.
                early.clear()
                break
            if expected and not poll["turnId"]:
                continue
            expected = expected or poll["turnId"]
            early.append(poll)
        if not early:
            continue
        before_group_key = (root.get("chatId"), root.get("projectId"), root.get("connectionId"))
        root["turnId"] = expected
        for candidate in early:
            _merge_step_context(root, candidate)
        if (root.get("chatId"), root.get("projectId"), root.get("connectionId")) != before_group_key:
            grouping_changed = True
            if root.get("_fanoutJobId"):
                for sib in steps:
                    if sib is not root and sib.get("_fanoutJobId") and source.get(id(sib)) is raw:
                        _merge_step_context(sib, root)
    return grouping_changed


def _fold_job_status_polls(groups: list[dict[str, Any]]) -> None:
    """Collapse consecutive non-running agent_job_status polls for the same jobId into one step."""
    for g in groups:
        raw_steps = g.get("steps") or []
        if len(raw_steps) < 2:
            continue
        folded: list[dict[str, Any]] = []
        changed = False
        for st in raw_steps:
            st_is_poll = st.get("action") == "agent_job_status"
            prev_is_poll = bool(folded) and folded[-1].get("action") == "agent_job_status"
            if (
                folded
                and st_is_poll
                and prev_is_poll
                and not st.get("running")
                and not folded[-1].get("running")
            ):
                cur_jid = _extract_step_job_id(st)
                prev_jid = _extract_step_job_id(folded[-1])
                cur_err = bool(_ERR_RE.search(str(st.get("status") or "")))
                prev_err = bool(_ERR_RE.search(str(folded[-1].get("status") or "")))
                if cur_jid and cur_jid == prev_jid and cur_err == prev_err:
                    prev = folded[-1]
                    first_ts = float(prev.get("_firstPollTs") or prev.get("ts") or 0.0)
                    first_created = str(prev.get("firstCreatedAt") or prev.get("createdAt") or "")
                    count = int(prev.get("pollCount") or 1) + 1
                    merged = dict(st)
                    aliases = (*prev.get("aliases", ()), prev.get("id"), prev.get("callId"))
                    merged["aliases"] = list(dict.fromkeys(alias for alias in aliases if alias))
                    merged["pollCount"] = count
                    merged["firstCreatedAt"] = first_created
                    merged["_firstPollTs"] = first_ts
                    last_ts = float(st.get("ts") or 0.0)
                    if first_ts > 0.0 and last_ts >= first_ts:
                        merged["pollSpanSec"] = int(round(last_ts - first_ts))
                    if prev_ref := prev.get("jobRef"):
                        job_ref = dict(merged.get("jobRef") or prev_ref)
                        for key in ("promptPreview", "summaryPreview", "fullLogPath", "tokenUsage", "quotaAfter", "subSteps", "changedFiles", "liveChangedFiles", "checkpointId", "uiReview", *_UI_SUMMARY_FIELDS):
                            if not job_ref.get(key) and prev_ref.get(key):
                                job_ref[key] = prev_ref[key]
                        merged["jobRef"] = job_ref
                    folded[-1] = merged
                    changed = True
                    continue
            folded.append(st)
        if changed:
            for item in folded:
                item.pop("_firstPollTs", None)
            g["steps"] = folded
            g["stepCount"] = len(folded)


_MERGE_DISPLAY_ACTIONS = {
    "project_inspect", "project_scout", "git_exec", "read_file", "read_lines", "read_project_files",
    "search_files", "list_directory", "git_read", "apply_patch", "patch_project_files",
    "write_file", "write_project_files", "run_command", "run_task",
    "file_access_scope", "delete_file", "move_file", "create_directory", "parse_doc", "inspect_visual", "browser_list_tabs", "browser_read_tab",
    "window_screenshot", "read_image", "checkpoints_list", "checkpoints_restore",
}


def _display_step_count(steps: list[dict[str, Any]]) -> int:
    root_jobs = {jid for step in steps if _is_engine_root(step) for jid in _extract_step_job_ids(step)}
    count = 0
    previous = None
    for step in steps:
        action = step["action"]
        poll_jids = _extract_step_job_ids(step) if _is_engine_followup(step) else []
        if poll_jids and all(jid in root_jobs for jid in poll_jids):
            continue
        if action == "agent_job_status":
            if not _ERR_RE.search(step["status"]):
                continue
        elif not _is_engine_root(step) and step.get("hiddenInSteps"):
            continue
        merge_key = None
        if action in _MERGE_DISPLAY_ACTIONS and not step["running"] and step["status"].lower() in {
            "ok", "success", "succeeded", "completed",
        }:
            merge_key = (action, step["projectId"])
        if merge_key is None or merge_key != previous:
            count += 1
        previous = merge_key
    return count


def _attach_grouped_followups(
    grouped_followups: list[tuple[dict[str, Any], list[dict[str, Any]]]],
    sort_key: Any,
) -> None:
    seen_followups: dict[int, set[int]] = {}
    for group, followups in grouped_followups:
        seen = seen_followups.setdefault(id(group), set())
        fresh = [s for s in followups if id(s) not in seen and not seen.add(id(s))]
        if not fresh:
            continue
        group["steps"].extend(fresh)
        group["steps"].sort(key=sort_key)
        for step in fresh:
            if step["action"] == "agent_job_cancel":
                group["isActive"] |= step["running"]
                group["_newestTs"] = max(group["_newestTs"], step["ts"])
            elif step["action"] == "agent_job_status":
                if step["running"] or (step["ts"] - group["_newestTs"]) <= 1800.0:
                    group["_newestTs"] = max(group["_newestTs"], step["ts"])


_CLONE_SUBSTEP_ACTIONS = frozenset({
    "read_lines", "read_file", "read_project_files", "project_inspect", "project_scout",
    "search_files", "list_directory", "git_read", "parse_doc",
    "inspect_visual", "browser_list_tabs", "browser_read_tab", "file_access_scope",
})
_NON_SUBSTEP_ACTIONS = frozenset({
    "mcp_hub_call", "agent_consult", "agent_delegate", "agent_job_status", "agent_job_cancel",
})


def _step_sort_key(step: dict[str, Any]) -> tuple[float, bool, str]:
    return step["ts"], step["running"], step["id"]


def _prepare_ops_steps(
    active_calls: list[dict[str, Any]] | None,
    recent_activity: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]]]:
    """Stage 1: Normalize, deduplicate, chronologically sort, and expand fanout engine steps."""
    steps: list[dict[str, Any]] = []
    completed_call_ids: set[str] = set()
    source: dict[int, dict[str, Any]] = {}
    for a in recent_activity or []:
        if isinstance(a, dict):
            act = str(a.get("action") or a.get("type") or "").strip()
            if act in HIDDEN_OPS_ACTIONS:
                continue
            step = _history_step(a)
            if _is_engine_root(step):
                source[id(step)] = a
            if step["callId"]:
                if step["callId"] in completed_call_ids:
                    continue
                completed_call_ids.add(step["callId"])
            steps.append(step)
    for c in active_calls or []:
        if isinstance(c, dict):
            act = str(c.get("action") or c.get("type") or "").strip()
            if act in HIDDEN_OPS_ACTIONS:
                continue
            step = _normalize_step(c, running=True)
            if _is_engine_root(step):
                source[id(step)] = c
            if step["callId"] not in completed_call_ids:
                steps.append(step)
    steps.sort(key=_step_sort_key)
    steps = _expand_fanout_engine_steps(steps, source)
    return steps, source


def _pick_alt_rec(recs: list[dict[str, Any]], step_ts: float) -> dict[str, Any]:
    if len(recs) == 1:
        return recs[0]
    best_win: tuple[float, dict[str, Any]] | None = None
    for r in recs:
        s_ts = float(r.get("startedTs") or r.get("createdTs") or 0.0)
        f_ts = float(r.get("finishedTs") or 0.0)
        in_win = (s_ts <= 0.0 or step_ts >= s_ts - 5.0) and (f_ts <= 0.0 or step_ts <= f_ts + 15.0)
        if in_win:
            dist = abs(step_ts - s_ts) if s_ts > 0.0 else 0.0
            if best_win is None or dist < best_win[0]:
                best_win = (dist, r)
    if best_win is not None:
        return best_win[1]
    prior = [r for r in recs if float(r.get("startedTs") or r.get("createdTs") or 0.0) <= step_ts]
    return prior[-1] if prior else recs[0]


def _pick_active_gw_rec(
    gw_recs: list[dict[str, Any]], step_ts: float, step_proj: str, *, require_writable: bool = False,
) -> dict[str, Any] | None:
    if step_ts <= 0.0 or not gw_recs:
        return None
    best: tuple[float, dict[str, Any]] | None = None
    for r in gw_recs:
        if require_writable and bool(r.get("readonly")):
            continue
        r_proj = str(r.get("projectId") or "").strip()
        if step_proj and r_proj and step_proj != r_proj:
            continue
        s_ts = float(r.get("startedTs") or r.get("createdTs") or 0.0)
        if s_ts <= 0.0 or step_ts < s_ts + 1.2:
            continue
        f_ts = float(r.get("finishedTs") or 0.0)
        is_running_rec = str(r.get("status") or "").lower() in ("running", "queued", "pending")
        in_window = (
            (is_running_rec and step_ts <= s_ts + 900.0)
            or (f_ts > 0.0 and step_ts <= f_ts + 1.0)
        )
        if in_window:
            dist = step_ts - s_ts
            if best is None or dist < best[0]:
                best = (dist, r)
    return best[1] if best is not None else None


def _match_and_attribute_engine_steps(
    steps: list[dict[str, Any]],
    source: dict[int, dict[str, Any]],
    engine_usage: list[dict[str, Any]] | None,
) -> tuple[dict[int, dict[str, Any]], dict[int, list[dict[str, Any]]], set[int]]:
    """Stage 2: Match engine_usage, index followups, and attribute gemini_web substeps."""
    engine_matches = _match_engine_usage(steps, engine_usage)
    followups_by_root = _index_engine_followups(steps, engine_matches)
    if followups_by_root and _restore_root_context(steps, followups_by_root, source):
        followups_by_root = _index_engine_followups(steps, engine_matches)
    for step in steps:
        step.pop("_ambiguousJob", None)
    attached_ids = {id(step) for entries in followups_by_root.values() for step in entries}

    recs_by_job_id: dict[str, dict[str, Any]] = {}
    gw_by_job_id: dict[str, dict[str, Any]] = {}
    alt_chat_recs: dict[str, list[dict[str, Any]]] = {}
    gw_recs: list[dict[str, Any]] = []
    seen_alt_jobs: set[tuple[str, str]] = set()
    for rec in engine_matches.values():
        jid = str(rec.get("jobId") or "").strip()
        if jid:
            recs_by_job_id.setdefault(jid.lower(), rec)
        if _is_gemini_web_engine(rec.get("engine")):
            tid = str(rec.get("threadId") or "")
            if jid:
                gw_by_job_id.setdefault(jid.lower(), rec)
            if (tid, jid) not in seen_alt_jobs:
                seen_alt_jobs.add((tid, jid))
                gw_recs.append(rec)
                if tid:
                    alt_chat_recs.setdefault(tid, []).append(rec)
    for recs in alt_chat_recs.values():
        recs.sort(key=lambda r: float(r.get("startedTs") or r.get("createdTs") or 0.0))
    gw_recs.sort(key=lambda r: float(r.get("startedTs") or r.get("createdTs") or 0.0))

    if recs_by_job_id or alt_chat_recs or gw_recs:
        changed_seen_by_rec: dict[int, set[str]] = {}
        for step in steps:
            if id(step) in attached_ids or step.get("action") in _NON_SUBSTEP_ACTIONS:
                continue
            rec = None
            parent_jid = str(step.get("parentJobId") or "").strip().lower()
            if parent_jid:
                rec = recs_by_job_id.get(parent_jid)
            else:
                if gw_by_job_id:
                    raw_jids = step.get("jobIds")
                    if isinstance(raw_jids, (list, tuple)):
                        for val in raw_jids:
                            if (hit := gw_by_job_id.get(str(val or "").strip().lower())) is not None:
                                rec = hit
                                break
                    elif step.get("jobId"):
                        rec = gw_by_job_id.get(str(step["jobId"]).strip().lower())
                if rec is None:
                    cid = str(step.get("chatId") or "").strip()
                    step_ts = float(step.get("ts") or 0.0)
                    step_proj = str(step.get("projectId") or "").strip()
                    if cid and cid in alt_chat_recs:
                        rec = _pick_alt_rec(alt_chat_recs[cid], step_ts)
                    elif step.get("action") in _CLONE_SUBSTEP_ACTIONS:
                        rec = _pick_active_gw_rec(gw_recs, step_ts, step_proj)
                    elif step.get("action") in _GEMINI_WEB_FILE_MUTATING_ACTIONS or step.get("action") == "create_directory":
                        rec = _pick_active_gw_rec(gw_recs, step_ts, step_proj, require_writable=True)
            if rec is not None:
                if not step.get("hiddenInSteps"):
                    rec.setdefault("subSteps", []).append({
                        **{k: step.get(k) or "" for k in ("id", "callId", "action", "summary", "log", "createdAt", "projectId", "source", "clientName", "connectionId")},
                        "status": step.get("status") or "ok",
                        "running": bool(step.get("running")),
                    })
                step_changed = _extract_step_changed_files(step)
                if step_changed:
                    changed = rec.setdefault("changedFiles", [])
                    rec_key = id(rec)
                    seen_norm = changed_seen_by_rec.get(rec_key)
                    if seen_norm is None:
                        seen_norm = {str(existing).replace("\\", "/") for existing in changed}
                        changed_seen_by_rec[rec_key] = seen_norm
                    for fp in step_changed:
                        norm_fp = fp.replace("\\", "/")
                        if norm_fp not in seen_norm:
                            seen_norm.add(norm_fp)
                            changed.append(fp)
                attached_ids.add(id(step))
    return engine_matches, followups_by_root, attached_ids


def _can_join_turn_group(cur: dict[str, Any], item: dict[str, Any]) -> bool:
    if cur["chatId"] != item["chatId"]:
        return False
    if cur.get("cardId") or item.get("cardId"):
        return bool(cur.get("cardId") and cur["cardId"] == item.get("cardId"))
    if cur["chatId"] and bool(cur["turnId"]) != bool(item["turnId"]):
        return False
    if cur["turnId"] and item["turnId"]:
        return cur["turnId"] == item["turnId"]
    for key in ("projectId", "connectionId"):
        if cur[key] and item[key] and cur[key] != item[key]:
            return False
    return item["ts"] - cur["_newestTs"] <= OPS_IDLE_GAP_SECONDS


ChatSnapshots = dict[str, Any] | list[dict[str, Any]] | tuple[dict[str, Any], ...] | None


def _apply_active_chat_generating(groups: list[dict[str, Any]], active_chat: ChatSnapshots) -> None:
    """Keep generating turns active between tool calls, independently of focus."""
    if not groups or not active_chat:
        return
    if isinstance(active_chat, dict):
        if "isGenerating" in active_chat:
            _mark_generating_turn(groups, active_chat)
            return
        snapshots = active_chat.values()
    else:
        snapshots = active_chat
    for snap in snapshots:
        if isinstance(snap, dict) and snap.get("chatId"):
            _mark_generating_turn(groups, snap, strict=True)


def _mark_generating_turn(groups: list[dict[str, Any]], active_chat: dict[str, Any], *, strict: bool = False) -> None:
    if not active_chat.get("isGenerating"):
        return
    live_tid = str(active_chat.get("turnId") or "").strip()
    live_cid = str(active_chat.get("chatId") or "").strip()
    owner = active_chat.get("cardId")
    if not live_tid and not owner:
        return
    for group in reversed(groups):
        if owner and group.get("cardId"):
            if owner != group["cardId"]:
                continue
        elif not live_tid or group.get("turnId") != live_tid:
            continue
        if group.get("chatId") == live_cid or (not strict and (not live_cid or not group.get("chatId"))):
            group["isActive"] = True
            return


def _group_steps_into_turns(
    steps: list[dict[str, Any]],
    followups_by_root: dict[int, list[dict[str, Any]]],
    attached_ids: set[int],
    *,
    lang: str,
    active_chat: ChatSnapshots,
    card_mappings: dict[tuple[str, str], str] | None = None,
) -> list[dict[str, Any]]:
    """Group by immutable owner. Only untagged history needs RID or idle-gap matching."""
    grouped_followups: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    groups: list[dict[str, Any]] = []
    by_card: dict[tuple[str, str], dict[str, Any]] = {}
    by_turn: dict[tuple[str, str], dict[str, Any]] = {}
    owners = dict(card_mappings or {})
    for step in steps:
        if step.get("cardId") and step["turnId"]:
            owners[(step["chatId"], step["turnId"])] = step["cardId"]
    latest_chat_group: dict[tuple[str, str], dict[str, Any]] = {}
    last_choice: dict[tuple[str, str], str] = {}
    for item in steps:
        if id(item) in attached_ids:
            continue
        cur = groups[-1] if groups else None
        chat_key = (item["connectionId"], item["chatId"])
        choice = permission_choice(item["turnPrompt"]) if item["chatId"] else ""
        owner = item.get("cardId") or owners.get((item["chatId"], item["turnId"]), "")
        item["cardId"] = owner
        if owner:
            cur = by_card.get((item["chatId"], owner))
        target = (cur if owner else latest_chat_group.get(chat_key)) if choice else None
        if not choice:
            last_choice.pop(chat_key, None)
        if target is not None:
            cur = target
            if not owner:
                item["turnId"] = cur["turnId"]
                item["cardId"] = owner = cur.get("cardId", "")
            item["turnPrompt"] = cur["turnPrompt"]
            if last_choice.get(chat_key) != choice.casefold():
                marker = {
                    **item, "id": f'permission_{item["id"]}', "callId": "",
                    "action": "permission_confirm", "summary": choice, "log": "",
                    "status": "ok", "running": False, "stoppable": False, "hiddenInSteps": False,
                }
                if item["action"] != "permission_confirm":
                    cur["steps"].append(marker)
                else:
                    item["summary"] = choice
                last_choice[chat_key] = choice.casefold()
            elif item["action"] == "permission_confirm":
                continue
        elif choice and not owner:
            item["turnId"] = ""
            item["turnPrompt"] = ""
            if item["action"] == "permission_confirm":
                item["summary"] = choice
        elif not owner and item["turnId"]:
            cur = by_turn.get((item["chatId"], item["turnId"]), None if item["chatId"] else cur)

        can_join = target is not None or (cur is not None and _can_join_turn_group(cur, item))
        if can_join and cur is not None:
            cur["steps"].append(item)
            cur["_newestTs"] = max(cur["_newestTs"], item["ts"])
            if item["projectId"] and not cur["projectId"]:
                cur["projectId"] = item["projectId"]
            if item["running"]:
                cur["isActive"] = True
            _merge_step_context(cur, item)
        else:
            cur = {
                "cardId": owner,
                "id": owner or f"ops_{item['id'] or int(item['ts'] * 1000)}",
                "kind": "ops",
                "projectId": item["projectId"],
                "connectionId": item["connectionId"],
                "chatId": item["chatId"],
                "chatTitle": item["chatTitle"] if item["chatId"] else "",
                "chatTitleFull": item["chatTitleFull"] if item["chatId"] else "",
                "turnId": item["turnId"],
                "turnPrompt": item["turnPrompt"],
                "isActive": bool(item["running"]),
                "steps": [item],
                "checkpoints": [],
                "_oldestTs": item["ts"],
                "_newestTs": item["ts"],
            }
            groups.append(cur)
        if owner:
            by_card[(item["chatId"], owner)] = cur
        elif cur["turnId"]:
            by_turn[(cur["chatId"], cur["turnId"])] = cur
        if cur["chatId"]:
            latest_chat_group[(cur["connectionId"], cur["chatId"])] = cur
        if followups := followups_by_root.get(id(item)):
            grouped_followups.append((cur, followups))

    # Follow-ups belong to the job and can arrive in later Gemini turns.
    _attach_grouped_followups(grouped_followups, _step_sort_key)
    for g in groups:
        visible_steps = [step for step in g["steps"] if not step.get("hiddenInSteps")] or g["steps"]
        g["createdAt"] = visible_steps[0]["createdAt"]
        g["updatedAt"] = visible_steps[-1]["createdAt"]
        g["stepCount"] = len(g["steps"])
        turn_title = summarize_turn_prompt(g.get("turnPrompt") or "", max_len=80, max_width=80)
        g["title"] = turn_title or derive_ops_title(visible_steps, lang=lang)
        g["stoppableCall"] = next((s for s in visible_steps if s["running"] and s["stoppable"]), None)
    _apply_active_chat_generating(groups, active_chat)
    return groups


def _norm_file_key(raw: Any) -> str:
    s = str(raw or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.lower()


def _is_abs_file_key(k: str) -> bool:
    return k.startswith("/") or (len(k) >= 3 and k[0].isalpha() and k[1] == ":" and k[2] == "/")


def _is_step_running(st: dict[str, Any]) -> bool:
    job_ref = st.get("jobRef") if isinstance(st.get("jobRef"), dict) else None
    return bool(
        st.get("running")
        or st.get("jobStatus") == "running"
        or (job_ref is not None and job_ref.get("status") == "running")
    )


def _collect_group_files(g: dict[str, Any]) -> list[str]:
    seen_files: list[str] = []
    exact_set: set[str] = set()
    rel_set: set[str] = set()
    abs_suffix_set: set[str] = set()

    def _add(raw: Any) -> None:
        p = str(raw or "").strip()
        if not p:
            return
        k = _norm_file_key(p)
        if not k or k in exact_set:
            return
        if _is_abs_file_key(k):
            suffixes: list[str] = []
            pos = k.find("/")
            while pos != -1:
                suf = k[pos + 1 :]
                if suf:
                    if suf in rel_set:
                        return
                    suffixes.append(suf)
                pos = k.find("/", pos + 1)
            exact_set.add(k)
            abs_suffix_set.update(suffixes)
        else:
            if k in abs_suffix_set:
                return
            exact_set.add(k)
            rel_set.add(k)
        seen_files.append(p)

    running_cp_ids: set[str] = set()
    has_running_delegate = False
    for st in g.get("steps") or []:
        if not isinstance(st, dict) or not _is_step_running(st):
            continue
        job_ref = st.get("jobRef") if isinstance(st.get("jobRef"), dict) else None
        if st.get("action") == "agent_delegate":
            has_running_delegate = True
        for cp_id in (st.get("checkpointId"), job_ref.get("checkpointId") if job_ref else None):
            clean_cp = str(cp_id or "").strip()
            if clean_cp:
                running_cp_ids.add(clean_cp)

    for cp in g.get("checkpoints") or []:
        if not isinstance(cp, dict):
            continue
        cp_id = str(cp.get("id") or "").strip()
        if cp_id and cp_id in running_cp_ids:
            continue
        if has_running_delegate and str(cp.get("action") or "").endswith("_delegate") and cp.get("finalized") is False:
            continue
        for f in cp.get("files") or []:
            _add(f.get("path") if isinstance(f, dict) else f)
    for st in g.get("steps") or []:
        if not isinstance(st, dict):
            continue
        for item in st.get("changedFiles") or []:
            _add(item)
        job_ref = st.get("jobRef") if isinstance(st.get("jobRef"), dict) else None
        if job_ref is not None:
            for item in job_ref.get("changedFiles") or []:
                _add(item)
        if _is_step_running(st):
            for item in st.get("liveChangedFiles") or []:
                _add(item.get("path") if isinstance(item, dict) else item)
            if job_ref is not None:
                for item in job_ref.get("liveChangedFiles") or []:
                    _add(item.get("path") if isinstance(item, dict) else item)
        for item in _extract_step_changed_files(st):
            _add(item)
    return seen_files


def _finalize_ops_groups(
    groups: list[dict[str, Any]],
    engine_matches: dict[int, dict[str, Any]],
    checkpoints: list[dict[str, Any]] | None,
    *,
    limit: int,
    include_heavy_previews: bool,
) -> dict[str, Any]:
    """Stage 4: Attach usage & checkpoints, fold polls, sort, and finalize cards."""
    _attach_engine_usage(groups, engine_matches, include_heavy_previews=include_heavy_previews)
    for g in groups:
        _resolve_card_error_state(g)

    # Attach matching checkpoints (non-undo) to ops groups by project + time window.
    # Account for older activity rows that only recorded completion time.
    cp_list = [cp for cp in (checkpoints or []) if isinstance(cp, dict) and str(cp.get("action") or "") != "pre-restore"]
    now_ts = time.time()
    exact_index: dict[tuple[str, str], list[dict[str, Any]]] = {}
    group_bounds: list[tuple[dict[str, Any], float, float]] = []
    for g in reversed(groups):
        if g.get("chatId"):
            for rid in {s.get("turnId") for s in g["steps"] if s.get("chatId") == g["chatId"] and s.get("turnId")}:
                exact_index.setdefault((g["chatId"], rid), []).append(g)
        has_long_write = any(s.get("action") == "agent_delegate" for s in g["steps"])
        start_bound = g["_oldestTs"] - (60.0 if has_long_write else 5.0)
        eng_start = g.get("_earliestEngineStartTs")
        if isinstance(eng_start, (int, float)) and eng_start > 0.0:
            start_bound = min(start_bound, float(eng_start) - 10.0)
        end_bound = (now_ts + 60.0) if g["isActive"] else (g["_newestTs"] + 15.0)
        group_bounds.append((g, start_bound, end_bound))
    for cp in cp_list:
        cp_ts = _parse_iso_ts(cp.get("createdAt"))
        cp_proj = str(cp.get("project") or "")
        if cp.get("chatId") and cp.get("turnId"):
            exact = next((g for g in exact_index.get((cp["chatId"], cp["turnId"]), ())
                          if not cp_proj or not g["projectId"] or cp_proj == g["projectId"]), None)
            if exact is not None:
                exact["checkpoints"].append(cp)
                continue
        for g, start_bound, end_bound in group_bounds:
            if (cp.get("chatId") and g.get("chatId") and cp["chatId"] != g["chatId"]
                    or cp.get("turnId") and g.get("turnId") and cp["turnId"] != g["turnId"]):
                continue
            if cp_proj and g["projectId"] and cp_proj != g["projectId"]:
                continue
            if start_bound <= cp_ts <= end_bound:
                g["checkpoints"].append(cp)
                break

    for g in groups:
        seen_files = _collect_group_files(g)
        g["files"] = seen_files
        g["fileCount"] = len(seen_files)
        g["checkpointIds"] = [str(cp["id"]) for cp in g["checkpoints"] if cp.get("id")]
        g["canRollback"] = bool(g["checkpointIds"])

    _fold_job_status_polls(groups)
    for group in groups:
        group["displayStepCount"] = _display_step_count(group["steps"])
        for step in group["steps"]:
            step.pop("_fanoutJobId", None)

    # Active groups pinned on top, then newest first
    groups.sort(key=lambda g: (1 if g["isActive"] else 0, g["_newestTs"]), reverse=True)
    for g in groups:
        for key in ("_oldestTs", "_newestTs", "_earliestEngineStartTs"):
            g.pop(key, None)

    lim = 40 if limit is None else int(limit)
    capped = groups if lim <= 0 else groups[: max(1, lim)]
    return {"items": capped, "count": len(capped), "activeCount": sum(1 for g in capped if g["isActive"])}


def build_ops_groups(
    active_calls: list[dict[str, Any]] | None,
    recent_activity: list[dict[str, Any]] | None,
    *,
    checkpoints: list[dict[str, Any]] | None = None,
    engine_usage: list[dict[str, Any]] | None = None,
    limit: int = 40,
    lang: str = "zh-CN",
    include_heavy_previews: bool = True,
    active_chat: ChatSnapshots = None,
    control_db: Any = None,
    card_mappings: dict[Any, Any] | None = None,
) -> dict[str, Any]:
    """Group active calls & completed activity into task cards (Scheme A)."""
    steps, source = _prepare_ops_steps(active_calls, recent_activity)
    engine_matches, followups_by_root, attached_ids = _match_and_attribute_engine_steps(steps, source, engine_usage)
    resolved_cards = load_card_id_map(steps, control_db=control_db, card_mappings=card_mappings)
    groups = _group_steps_into_turns(
        steps, followups_by_root, attached_ids, lang=lang, active_chat=active_chat, card_mappings=resolved_cards,
    )
    return _finalize_ops_groups(
        groups, engine_matches, checkpoints, limit=limit, include_heavy_previews=include_heavy_previews,
    )

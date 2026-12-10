"""Backend-unified automatic execution-activity grouping (Scheme A, MIT, clean-room).

Combines:
1. Hard conversation isolation via ``chatId`` (auto-captured from Gemini.exe UIA
   or browser ``sessionPath``) and ``projectId`` / ``connectionId``.
2. Within-chat single-task segmentation:
   - 10-minute (600s) chained idle gap between adjacent steps;
   - Soft-seal closure signals (``git_exec`` commit/push/merge/rebase,
     ``workspace_memory_update``, or 100% ``ctl_report``) that shorten the
     post-seal idle threshold to 90s and split immediately when a fresh
     entry-point probe (``file_access_scope`` / ``workspace_memory_read``)
     starts after substantive work.
3. Checkpoint association so the standalone Task Detail window can render both
   chronological execution steps/logs and side-by-side file diffs + rollback.
"""
from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any

from .gemini_chat_probe import (
    clean_gemini_chat_title,
    clean_turn_prompt,
    compute_turn_id,
    parse_gemini_chat_url,
    summarize_turn_prompt,
)

OPS_IDLE_GAP_SECONDS = 600.0
SEALED_IDLE_GAP_SECONDS = 90.0
CHAT_PROPAGATE_BURST_SECONDS = 60.0

CLOSURE_KEYWORDS = ("commit", "push", "merge", "rebase", "提交", "推送")
HIDDEN_OPS_ACTIONS = {"policy.save", "policy.update", "policy.reset"}
RESTART_ACTIONS = {"file_access_scope", "workspace_memory_read"}
MUTATING_OR_EXEC_ACTIONS = {
    "apply_patch",
    "patch_project_files",
    "write_file",
    "write_project_files",
    "delete_file",
    "move_file",
    "git_exec",
    "run_command",
    "run_task",
    "project_pipeline",
    "agent_delegate",
}
_ERR_RE = re.compile(r"err|fail|deny|denied|cancel|expired|interrupted", re.IGNORECASE)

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
    "run_command": "运行本地命令",
    "run_task": "运行项目任务",
    "project_inspect": "复合项目探针",
    "project_pipeline": "原子编辑流水线",
    "parse_doc": "解析本地文档",
    "web_audit": "本地前端自检",
    "mcp_hub_search": "检索本地 MCP",
    "mcp_hub_call": "调用本地 MCP",
    "workspace_memory_read": "读取工作区记忆",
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
    "agent_consult": "双引擎只读协同",
    "agent_delegate": "双引擎代码执行",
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


def _is_soft_seal_step(step: dict[str, Any]) -> bool:
    action = str(step.get("action") or "").strip()
    status = str(step.get("status") or "").strip().lower()
    if _ERR_RE.search(status):
        return False
    if action == "workspace_memory_update":
        return True
    if action == "git_exec":
        blob = f"{step.get('summary') or ''} {step.get('log') or ''}".lower()
        return any(kw in blob for kw in CLOSURE_KEYWORDS)
    if action == "ctl_report":
        blob = f"{step.get('summary') or ''} {step.get('log') or ''}"
        return "100%" in blob
    return False


def _normalize_step(raw: dict[str, Any], *, running: bool) -> dict[str, Any]:
    created_at = str(
        (raw.get("startedAt") if running else raw.get("createdAt")) or ""
    )
    ts = _parse_iso_ts(created_at) or (time.time() if running else 0.0)
    chat_id = str(raw.get("chatId") or "").strip()
    if not chat_id:
        chat_id = parse_gemini_chat_url(raw.get("sessionPath"))
    chat_title = clean_gemini_chat_title(raw.get("chatTitle"), max_len=16)
    chat_title_full = clean_gemini_chat_title(raw.get("chatTitle"), max_len=80)
    turn_prompt = clean_turn_prompt(raw.get("turnPrompt"))
    turn_id = str(raw.get("turnId") or "").strip() or compute_turn_id(chat_id, turn_prompt)
    raw_id = str(raw.get("id") or "")
    return {
        "id": f"live_{raw_id}" if running else raw_id,
        "callId": raw_id if running else "",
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
        "turnPrompt": turn_prompt,
    }


def build_ops_groups(
    active_calls: list[dict[str, Any]] | None,
    recent_activity: list[dict[str, Any]] | None,
    *,
    checkpoints: list[dict[str, Any]] | None = None,
    limit: int = 40,
    lang: str = "zh-CN",
) -> dict[str, Any]:
    """Group active calls & completed activity into task cards (Scheme A)."""
    steps: list[dict[str, Any]] = []
    for a in recent_activity or []:
        if isinstance(a, dict):
            act = str(a.get("action") or a.get("type") or "").strip()
            if act in HIDDEN_OPS_ACTIONS:
                continue
            steps.append(_normalize_step(a, running=False))
    for c in active_calls or []:
        if isinstance(c, dict):
            act = str(c.get("action") or c.get("type") or "").strip()
            if act in HIDDEN_OPS_ACTIONS:
                continue
            steps.append(_normalize_step(c, running=True))

    # Chronological oldest -> newest for forward state-machine grouping
    steps.sort(key=lambda s: (s["ts"], 1 if s["running"] else 0, s["id"]))

    groups: list[dict[str, Any]] = []
    for item in steps:
        cur = groups[-1] if groups else None
        can_join = False
        if cur is not None:
            same_proj = (
                not cur["projectId"]
                or not item["projectId"]
                or cur["projectId"] == item["projectId"]
            )
            same_conn = (
                not cur["connectionId"]
                or not item["connectionId"]
                or cur["connectionId"] == item["connectionId"]
            )
            cur_cid = cur["chatId"]
            item_cid = item["chatId"]
            cur_tid = cur["turnId"]
            item_tid = item["turnId"]
            same_turn = bool(
                cur_tid
                and item_tid
                and cur_tid == item_tid
                and (not cur_cid or not item_cid or cur_cid == item_cid)
            )
            if same_turn and same_conn:
                # Same conversation reply always stays in one card even if a step had no project (e.g. scope-denied)
                can_join = True
            elif same_proj and same_conn:
                if cur_cid and item_cid and cur_cid != item_cid:
                    # Hard boundary 1: different Gemini conversations never merge
                    can_join = False
                elif cur_tid and item_tid:
                    # Hard boundary 2: different turns (replies) never merge; same turn handled above
                    can_join = False
                else:
                    gap = max(0.0, item["ts"] - cur["_newestTs"])
                    if cur["isActive"] or item["running"]:
                        can_join = True
                    elif cur["_softSealed"]:
                        if item["action"] in RESTART_ACTIONS and cur["_hasSubstantive"]:
                            can_join = False
                        elif gap <= SEALED_IDLE_GAP_SECONDS:
                            can_join = True
                        else:
                            can_join = False
                    else:
                        can_join = gap <= OPS_IDLE_GAP_SECONDS

        if can_join and cur is not None:
            cur["steps"].append(item)
            cur["_newestTs"] = max(cur["_newestTs"], item["ts"])
            if item["projectId"] and not cur["projectId"]:
                cur["projectId"] = item["projectId"]
            if item["running"]:
                cur["isActive"] = True
            if item["chatId"] and not cur["chatId"] and (item["ts"] - cur["_oldestTs"]) <= CHAT_PROPAGATE_BURST_SECONDS:
                cur["chatId"] = item["chatId"]
            if item["chatTitle"] and not cur["chatTitle"]:
                cur["chatTitle"] = item["chatTitle"]
            if item["chatTitleFull"] and not cur["chatTitleFull"]:
                cur["chatTitleFull"] = item["chatTitleFull"]
            if item["turnId"] and not cur["turnId"] and (item["ts"] - cur["_oldestTs"]) <= CHAT_PROPAGATE_BURST_SECONDS:
                cur["turnId"] = item["turnId"]
            if item["turnPrompt"] and not cur["turnPrompt"]:
                cur["turnPrompt"] = item["turnPrompt"]
            if item["action"] in MUTATING_OR_EXEC_ACTIONS:
                cur["_hasSubstantive"] = True
                cur["_softSealed"] = False
            if _is_soft_seal_step(item):
                cur["_softSealed"] = True
        else:
            first_key = item["id"] or str(int(item["ts"] * 1000))
            groups.append({
                "id": f"ops_{first_key}",
                "kind": "ops",
                "projectId": item["projectId"],
                "connectionId": item["connectionId"],
                "chatId": item["chatId"],
                "chatTitle": item["chatTitle"],
                "chatTitleFull": item["chatTitleFull"],
                "turnId": item["turnId"],
                "turnPrompt": item["turnPrompt"],
                "isActive": bool(item["running"]),
                "steps": [item],
                "checkpoints": [],
                "_oldestTs": item["ts"],
                "_newestTs": item["ts"],
                "_hasSubstantive": item["action"] in MUTATING_OR_EXEC_ACTIONS,
                "_softSealed": _is_soft_seal_step(item),
            })

    # Attach matching checkpoints (non-undo) to ops groups by project + time window
    cp_list = [cp for cp in (checkpoints or []) if isinstance(cp, dict) and str(cp.get("action") or "") != "pre-restore"]
    for cp in cp_list:
        cp_ts = _parse_iso_ts(cp.get("createdAt"))
        cp_proj = str(cp.get("project") or "")
        for g in reversed(groups):
            if cp_proj and g["projectId"] and cp_proj != g["projectId"]:
                continue
            end_bound = (time.time() + 60.0) if g["isActive"] else (g["_newestTs"] + 15.0)
            if (g["_oldestTs"] - 5.0) <= cp_ts <= end_bound:
                g["checkpoints"].append(cp)
                break

    # Finalize presentation fields
    for g in groups:
        g["createdAt"] = g["steps"][0]["createdAt"]
        g["updatedAt"] = g["steps"][-1]["createdAt"]
        g["stepCount"] = len(g["steps"])
        turn_title = summarize_turn_prompt(g.get("turnPrompt") or "", max_len=12)
        g["title"] = turn_title or derive_ops_title(g["steps"], lang=lang)
        g["hasError"] = any(_ERR_RE.search(str(s.get("status") or "")) for s in g["steps"])
        g["status"] = "in_progress" if g["isActive"] else ("failed" if g["hasError"] else "completed")
        g["softSealed"] = bool(g["_softSealed"])
        g["stoppableCall"] = next((s for s in g["steps"] if s["running"] and s["stoppable"]), None)
        seen_files: list[str] = []
        for cp in g["checkpoints"]:
            for f in cp.get("files") or []:
                p = str(f.get("path") if isinstance(f, dict) else f)
                if p and p not in seen_files:
                    seen_files.append(p)
        g["files"] = seen_files
        g["fileCount"] = len(seen_files)
        g["checkpointIds"] = [str(cp["id"]) for cp in g["checkpoints"] if cp.get("id")]
        g["canRollback"] = bool(g["checkpointIds"])

    # Active groups pinned on top, then newest first
    groups.sort(key=lambda g: (1 if g["isActive"] else 0, g["_newestTs"]), reverse=True)
    for g in groups:
        g.pop("_oldestTs", None)
        g.pop("_newestTs", None)
        g.pop("_hasSubstantive", None)
        g.pop("_softSealed", None)

    capped = groups[: max(1, int(limit or 40))]
    return {
        "items": capped,
        "count": len(capped),
        "activeCount": sum(1 for g in capped if g["isActive"]),
    }

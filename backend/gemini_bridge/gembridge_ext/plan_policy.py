"""Pure policy and validation rules for Plan lifecycle (no DB or UI dependencies)."""
from __future__ import annotations

import re
from typing import Any

VALID_STATUSES = frozenset({"draft", "pending_approval", "active", "paused", "done"})
VALID_DIFFICULTIES = frozenset({"low", "medium", "high"})
VALID_COMMIT_MODES = frozenset({"manual", "auto_end", "auto_step"})
VALID_REVIEW_TIMINGS = frozenset({"end", "per_step"})
VALID_STEP_STATUSES = frozenset({"pending", "in_progress", "done", "skipped"})
VALID_AUTHOR_ENGINES = frozenset({"", "agy", "codex", "gemini_web", "host"})
EXT_ENGINES = ("gemini", "copilot")
REVIEWER_ORDER = ("self", "scout", "gemini", "copilot")

_SELF_REVIEW_TOKENS = ("self", "自审", "自检", "自审自检")
_SCOUT_REVIEW_TOKENS = ("scout", "小模型", "flash", "verify")
_REVIEWER_NONE = frozenset({"", "none", "off", "无", "无审核", "自核"})
_REVIEWER_SPLIT_RE = re.compile(r"[+,，、;/|]+")
_FORBIDDEN_OVERRIDE_KEYS = frozenset({"status", "note", "job_id", "jobId"})


def norm_path(raw: str) -> str:
    s = str(raw or "").strip().replace("\\", "/")
    while s.startswith("./"):
        s = s[2:]
    return s.rstrip("/")


def norm_target_files(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        p = norm_path(str(item or ""))
        if p and p.lower() not in seen:
            seen.add(p.lower())
            out.append(p)
    return out


def norm_author_engine(raw: Any, field: str = "author_engine") -> str:
    s = str(raw or "").strip().lower()
    if s not in VALID_AUTHOR_ENGINES:
        raise ValueError(f"无效的 {field}: {s!r}，仅允许: agy, codex, gemini_web, host 或空串")
    return s


def norm_commit_mode(raw: Any, default: str = "manual") -> str:
    s = str(raw or "").strip().lower()
    return "auto_end" if s == "auto" else (s if s in VALID_COMMIT_MODES else default)


def clean_choice(val: Any, valid: frozenset[str], default: str) -> str:
    s = str(val or "").strip().lower()
    return s if s in valid else default


def norm_reviewer_engines(raw: Any) -> list[str]:
    if raw is None:
        return []
    parts = [str(x or "") for x in raw] if isinstance(raw, (list, tuple, set)) else _REVIEWER_SPLIT_RE.split(str(raw))
    found: set[str] = set()
    for part in parts:
        tok = part.strip().lower()
        if tok in _REVIEWER_NONE:
            continue
        if any(k in tok for k in _SELF_REVIEW_TOKENS):
            found.add("self")
        if any(k in tok for k in _SCOUT_REVIEW_TOKENS):
            found.add("scout")
        if "gemini" in tok:
            found.add("gemini")
        if "copilot" in tok:
            found.add("copilot")
    return [k for k in REVIEWER_ORDER if k in found]


def format_reviewer_engines(items: list[str]) -> str:
    return "+".join(norm_reviewer_engines(items))


def _norm_step_reviewer_field(item: dict[str, Any], prev: dict[str, Any] | None = None) -> list[str] | None:
    if "reviewer_engines" in item:
        return None if item["reviewer_engines"] is None else norm_reviewer_engines(item["reviewer_engines"])
    if "reviewerEngines" in item:
        return None if item["reviewerEngines"] is None else norm_reviewer_engines(item["reviewerEngines"])
    if "reviewer_engine" in item:
        return None if item["reviewer_engine"] is None else norm_reviewer_engines(item["reviewer_engine"])
    if "reviewerEngine" in item:
        return None if item["reviewerEngine"] is None else norm_reviewer_engines(item["reviewerEngine"])
    if prev is not None and "reviewer_engines" in prev:
        return None if prev["reviewer_engines"] is None else norm_reviewer_engines(prev["reviewer_engines"])
    return None


def _norm_steps(raw: Any, *, existing_steps: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    if not isinstance(raw, (list, tuple)):
        return []
    prev_by_id = {str(s["id"]): s for s in (existing_steps or []) if isinstance(s, dict) and s.get("id")}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw[:80]):
        if isinstance(item, str):
            item = {"title": item}
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or item.get("content") or "").strip()[:240]
        if not title:
            continue
        sid = str(item.get("id") or f"s{idx + 1}").strip()[:48] or f"s{idx + 1}"
        sid = f"{sid}_{idx + 1}" if sid in seen else sid
        seen.add(sid)
        prev = prev_by_id.get(sid) or {}
        raw_st = item.get("status") if item.get("status") is not None else prev.get("status", "pending")
        st = str(raw_st or "pending").strip().lower()
        st = st if st in VALID_STEP_STATUSES else "pending"
        raw_note = item.get("note") if item.get("note") is not None else prev.get("note", "")
        raw_job = item.get("job_id") if item.get("job_id") is not None else prev.get("job_id", "")
        raw_diff = str(item.get("difficulty") or "").strip().lower()
        raw_author = item["author_engine"] if "author_engine" in item else item.get("authorEngine")
        out.append({
            "id": sid,
            "title": title,
            "status": st,
            "note": str(raw_note or "").strip()[:400],
            "job_id": str(raw_job or "").strip()[:64],
            "what": str(item.get("what") or "").strip()[:1200],
            "why": str(item.get("why") or "").strip()[:1200],
            "check": str(item.get("check") or "").strip()[:400],
            "difficulty": raw_diff if raw_diff in VALID_DIFFICULTIES else "",
            "author_engine": norm_author_engine(raw_author, f"steps[{idx}].author_engine"),
            "reviewer_engines": _norm_step_reviewer_field(item, prev if sid in prev_by_id else None),
        })
    return out


def _apply_step_overrides(steps: list[dict[str, Any]], overrides: Any) -> list[dict[str, Any]]:
    if not isinstance(overrides, dict):
        raise ValueError("stepOverrides 必须是按阶段 ID 索引的对象。")
    copied = [dict(s) for s in steps if isinstance(s, dict)]
    by_id = {str(s.get("id") or ""): s for s in copied}
    for raw_sid, ov in overrides.items():
        sid = str(raw_sid or "").strip()
        if sid not in by_id:
            raise ValueError(f"stepOverrides 包含不存在的阶段 ID: {sid!r}")
        if not isinstance(ov, dict):
            raise ValueError(f"stepOverrides[{sid!r}] 必须是对象。")
        forbidden = _FORBIDDEN_OVERRIDE_KEYS.intersection(ov.keys())
        if forbidden:
            raise ValueError(f"stepOverrides[{sid!r}] 禁止修改执行进度字段: {', '.join(sorted(forbidden))}")
        target = by_id[sid]
        if "author_engine" in ov or "authorEngine" in ov:
            ae = ov["author_engine"] if "author_engine" in ov else ov["authorEngine"]
            target["author_engine"] = norm_author_engine(ae, f"stepOverrides[{sid}].author_engine")
        if any(k in ov for k in ("reviewer_engines", "reviewerEngines", "reviewer_engine", "reviewerEngine")):
            target["reviewer_engines"] = _norm_step_reviewer_field(ov)
    return copied


def approval_spec(plan: dict[str, Any]) -> dict[str, Any]:
    """Return canonical approvable plan definition, strictly excluding runtime progress."""
    raw_revs = plan["reviewer_engines"] if "reviewer_engines" in plan else plan.get("reviewer_engine")
    norm_steps = []
    for s in (plan.get("steps") or []):
        if not isinstance(s, dict):
            continue
        raw_sr = s.get("reviewer_engines") if "reviewer_engines" in s else s.get("reviewer_engine")
        step_revs = None if raw_sr is None else norm_reviewer_engines(raw_sr)
        norm_steps.append({
            "id": str(s.get("id") or ""),
            "title": str(s.get("title") or "").strip()[:240],
            "what": str(s.get("what") or "").strip()[:1200],
            "why": str(s.get("why") or "").strip()[:1200],
            "check": str(s.get("check") or "").strip()[:400],
            "difficulty": clean_choice(s.get("difficulty"), VALID_DIFFICULTIES, ""),
            "author_engine": str(s.get("author_engine") or "").strip().lower(),
            "reviewer_engines": step_revs,
        })
    return {
        "title": str(plan.get("title") or "").strip()[:160],
        "goal": str(plan.get("goal") or "").strip()[:2000],
        "worktree": str(plan.get("worktree") or "").strip()[:300],
        "difficulty": clean_choice(plan.get("difficulty"), VALID_DIFFICULTIES, "medium"),
        "reuse_checked": bool(plan.get("reuse_checked")),
        "reuse_note": str(plan.get("reuse_note") or "").strip()[:600],
        "target_files": norm_target_files(plan.get("target_files") or []),
        "author_engine": str(plan.get("author_engine") or "").strip().lower(),
        "reviewer_engines": norm_reviewer_engines(raw_revs),
        "review_timing": clean_choice(plan.get("review_timing"), VALID_REVIEW_TIMINGS, "end"),
        "commit_mode": norm_commit_mode(plan.get("commit_mode")),
        "steps": norm_steps,
    }


def normalize_plan_patch(
    current: dict[str, Any],
    patch: dict[str, Any],
    *,
    is_new: bool = False,
) -> dict[str, Any]:
    """Merge and normalize plan fields; defaults top-level reviewers to ['self'] on new plans only."""
    p = patch if isinstance(patch, dict) else {}

    def _pick(camel: str, snake: str) -> Any:
        if camel in p and p[camel] is not None:
            return p[camel]
        if snake in p and p[snake] is not None:
            return p[snake]
        return None

    cur_revs = norm_reviewer_engines(
        current.get("reviewer_engines") if "reviewer_engines" in current else current.get("reviewer_engine")
    )
    revs_list_raw = _pick("reviewerEngines", "reviewer_engines")
    revs_str_raw = _pick("reviewerEngine", "reviewer_engine")
    if revs_list_raw is not None:
        next_revs = norm_reviewer_engines(revs_list_raw)
    elif revs_str_raw is not None:
        next_revs = norm_reviewer_engines(revs_str_raw)
    elif is_new:
        next_revs = ["self"]
    else:
        next_revs = cur_revs

    title_raw = p.get("title")
    goal_raw = p.get("goal")
    worktree_raw = p.get("worktree")
    diff_raw = p.get("difficulty")
    reuse_chk_raw = _pick("reuseChecked", "reuse_checked")
    reuse_note_raw = _pick("reuseNote", "reuse_note")
    author_raw = _pick("authorEngine", "author_engine")
    commit_raw = _pick("commitMode", "commit_mode")
    timing_raw = _pick("reviewTiming", "review_timing")
    targets_raw = _pick("targetFiles", "target_files")
    steps_raw = p.get("steps")
    step_ov_raw = _pick("stepOverrides", "step_overrides")
    summary_raw = p.get("summary")

    cur_steps = [dict(s) for s in (current.get("steps") or []) if isinstance(s, dict)]
    next_steps = cur_steps if steps_raw is None else _norm_steps(steps_raw, existing_steps=cur_steps)
    if step_ov_raw is not None:
        next_steps = _apply_step_overrides(next_steps, step_ov_raw)

    merged = dict(current)
    merged.update({
        "worktree": str(current.get("worktree") or "") if worktree_raw is None else str(worktree_raw).strip()[:300],
        "title": str(current.get("title") or "") if title_raw is None else str(title_raw).strip()[:160],
        "goal": str(current.get("goal") or "") if goal_raw is None else str(goal_raw).strip()[:2000],
        "difficulty": (
            clean_choice(current.get("difficulty"), VALID_DIFFICULTIES, "medium")
            if diff_raw is None
            else clean_choice(diff_raw, VALID_DIFFICULTIES, "medium")
        ),
        "reuse_checked": bool(current.get("reuse_checked")) if reuse_chk_raw is None else bool(reuse_chk_raw),
        "reuse_note": str(current.get("reuse_note") or "") if reuse_note_raw is None else str(reuse_note_raw).strip()[:600],
        "author_engine": (
            str(current.get("author_engine") or "")
            if author_raw is None
            else norm_author_engine(author_raw)
        ),
        "reviewer_engines": next_revs,
        "reviewer_engine": format_reviewer_engines(next_revs),
        "commit_mode": (
            norm_commit_mode(current.get("commit_mode"))
            if commit_raw is None
            else norm_commit_mode(commit_raw, norm_commit_mode(current.get("commit_mode")))
        ),
        "review_timing": (
            clean_choice(current.get("review_timing"), VALID_REVIEW_TIMINGS, "end")
            if timing_raw is None
            else clean_choice(timing_raw, VALID_REVIEW_TIMINGS, clean_choice(current.get("review_timing"), VALID_REVIEW_TIMINGS, "end"))
        ),
        "target_files": (
            norm_target_files(current.get("target_files") or [])
            if targets_raw is None
            else norm_target_files(targets_raw)
        ),
        "steps": next_steps,
        "summary": str(current.get("summary") or "") if summary_raw is None else str(summary_raw).strip()[:2000],
    })
    return merged


def resolve_effective_reviews(plan: dict[str, Any]) -> dict[str, Any]:
    """Compute effective per-step review policies, skipped filtering, and required engines."""
    plan_author = str(plan.get("author_engine") or "").strip().lower()
    raw_plan_revs = plan["reviewer_engines"] if "reviewer_engines" in plan else plan.get("reviewer_engine")
    plan_revs = norm_reviewer_engines(raw_plan_revs)
    raw_steps = [s for s in (plan.get("steps") or []) if isinstance(s, dict)]

    eff_steps: list[dict[str, Any]] = []
    tokens: set[str] = set()
    grouped: dict[str, list[dict[str, str]]] = {eng: [] for eng in EXT_ENGINES}

    for s in raw_steps:
        sid = str(s.get("id") or "")
        title = str(s.get("title") or "")
        st = str(s.get("status") or "pending").strip().lower()
        skipped = st == "skipped"
        step_author = str(s.get("author_engine") or "").strip().lower()
        raw_sr = s.get("reviewer_engines") if "reviewer_engines" in s else s.get("reviewer_engine")
        inherits = raw_sr is None
        eff_revs = list(plan_revs) if inherits else norm_reviewer_engines(raw_sr)
        eff_steps.append({
            "id": sid,
            "title": title,
            "status": st,
            "skipped": skipped,
            "author_engine": step_author or plan_author,
            "inherits_reviewers": inherits,
            "reviewer_engines": eff_revs,
        })
        if not skipped:
            tokens.update(eff_revs)
            entry = {"id": sid, "title": title}
            for eng in EXT_ENGINES:
                if eng in eff_revs:
                    grouped[eng].append(entry)

    if not raw_steps:
        tokens.update(plan_revs)
        ext_by_engine: dict[str, list[dict[str, str]]] = {}
        req_ext = [eng for eng in EXT_ENGINES if eng in plan_revs]
    else:
        ext_by_engine = {eng: items for eng, items in grouped.items() if items}
        req_ext = [eng for eng in EXT_ENGINES if eng in ext_by_engine]

    return {
        "plan_reviewers": plan_revs,
        "steps": eff_steps,
        "override_count": sum(1 for s in eff_steps if not s["inherits_reviewers"]),
        "required_engines": [k for k in REVIEWER_ORDER if k in tokens],
        "need_scout": "scout" in tokens,
        "need_ext": bool(req_ext),
        "required_ext_engines": req_ext,
        "external_by_engine": ext_by_engine,
    }


def evaluate_completion(plan: dict[str, Any], context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Evaluate structured completion gate blockers (non-waivable vs waivable)."""
    ctx = context if isinstance(context, dict) else {}
    running_jobs = [str(j) for j in (ctx.get("running_jobs") or []) if str(j).strip()]
    scout_available = bool(ctx.get("scout_available", True))
    enabled_ext = ctx.get("enabled_ext_engines")

    blockers: list[dict[str, Any]] = []
    pid = str(plan.get("id") or "")
    status = str(plan.get("status") or "draft")
    if status != "active":
        blockers.append({
            "code": "plan_not_active",
            "engine": "",
            "required_version": 0,
            "verified_version": 0,
            "waivable": False,
            "message": f"计划 #{pid} 当前状态为 {status}，仅 active 状态允许结单。",
        })
    if plan.get("archived_at") is not None:
        blockers.append({
            "code": "plan_archived",
            "engine": "",
            "required_version": 0,
            "verified_version": 0,
            "waivable": False,
            "message": f"计划 #{pid} 已归档，不能结单。",
        })

    incomplete = [
        str(s.get("id") or s.get("title") or "?")
        for s in (plan.get("steps") or [])
        if isinstance(s, dict) and str(s.get("status") or "pending").strip().lower() not in ("done", "skipped")
    ]
    if incomplete:
        blockers.append({
            "code": "incomplete_steps",
            "engine": "",
            "required_version": 0,
            "verified_version": 0,
            "waivable": False,
            "message": f"仍有未完成阶段：{', '.join(incomplete[:6])}（仅允许 done/skipped）",
        })

    if running_jobs:
        blockers.append({
            "code": "running_jobs",
            "engine": "",
            "required_version": 0,
            "verified_version": 0,
            "waivable": False,
            "message": f"当前仍有运行中的委派任务（{', '.join(running_jobs[:6])}），请等待结束后再结单",
        })

    cv = int(plan.get("change_version") or 0)
    if cv > 0:
        eff = resolve_effective_reviews(plan)
        if eff["need_scout"]:
            sv = int(plan.get("scout_verified_version") or 0)
            if sv != cv:
                if not scout_available:
                    blockers.append({
                        "code": "engine_unavailable",
                        "engine": "scout",
                        "required_version": cv,
                        "verified_version": sv,
                        "waivable": True,
                        "message": f"小模型复核不可用（当前变更版本 v{cv}，已核验 v{sv}），请启用或人工豁免结单",
                    })
                else:
                    blockers.append({
                        "code": "verification_missing",
                        "engine": "scout",
                        "required_version": cv,
                        "verified_version": sv,
                        "waivable": True,
                        "message": f"小模型复核（当前变更版本 v{cv}，已核验 v{sv}）",
                    })

        stamps = plan.get("ext_review_stamps") or {}
        for eng in eff["required_ext_engines"]:
            ev = int(stamps.get(eng) or 0)
            if ev == cv:
                continue
            steps_for_eng = eff["external_by_engine"].get(eng) or []
            scope_hint = f"{eng}:[{','.join(s['id'] for s in steps_for_eng)}]" if steps_for_eng else eng
            if enabled_ext is not None and eng not in enabled_ext:
                blockers.append({
                    "code": "engine_unavailable",
                    "engine": eng,
                    "required_version": cv,
                    "verified_version": ev,
                    "waivable": True,
                    "message": f"外部审查引擎 {scope_hint} 当前未启用/不可用（当前变更版本 v{cv}，已审查 v{ev}），请启用或人工豁免结单",
                })
            else:
                blockers.append({
                    "code": "verification_missing",
                    "engine": eng,
                    "required_version": cv,
                    "verified_version": ev,
                    "waivable": True,
                    "message": f"外部审查（当前变更版本 v{cv}，缺少引擎：{scope_hint}）",
                })

    return {"allowed": not blockers, "blockers": blockers}


_EXT_AUTHOR_ENGINES = frozenset({"agy", "codex", "gemini_web"})
_HIGH_TIER_AUTHOR_ENGINES = frozenset({"agy", "codex"})
_LOW_DRIFT_WARNING = "低难度任务默认由主控直做（host）；若非用户本轮显式指定外引擎，请改回 host。"
_MEDIUM_DRIFT_WARNING = "中难度且预计≤11轮默认优先分身（gemini_web），避免引擎惯性漂移；若确需高档引擎请确认授权与额度。"


def resolve_locked_author_engine(plan: dict[str, Any] | None) -> tuple[str, str]:
    """Return (locked_author_engine, source_label) for active plan (in_progress step > plan default)."""
    if not isinstance(plan, dict):
        return "", ""
    for step in (plan.get("steps") or []):
        if isinstance(step, dict) and str(step.get("status") or "").strip().lower() == "in_progress":
            step_author = str(step.get("author_engine") or "").strip().lower()
            if step_author and step_author != "auto":
                sid = str(step.get("id") or step.get("title") or "").strip()
                return step_author, f"当前步骤 {sid}" if sid else "当前进行中步骤"
            break
    plan_author = str(plan.get("author_engine") or "").strip().lower()
    if plan_author and plan_author != "auto":
        return plan_author, "当前激活计划"
    return "", ""


def routing_drift_warning(
    plan: dict[str, Any] | None = None,
    *,
    difficulty: str = "",
    author_engine: str = "",
) -> str:
    """Return routing drift warning for plan/steps or a single (difficulty, author_engine) call."""
    pairs: list[tuple[str, str]] = []
    if isinstance(plan, dict):
        plan_diff = str(plan.get("difficulty") or "").strip().lower()
        plan_eng = str(plan.get("author_engine") or "").strip().lower()
        if plan_diff and plan_eng:
            pairs.append((plan_diff, plan_eng))
        for step in (plan.get("steps") or []):
            if not isinstance(step, dict):
                continue
            if str(step.get("status") or "").strip().lower() == "skipped":
                continue
            s_diff = str(step.get("difficulty") or plan_diff).strip().lower()
            s_eng = str(step.get("author_engine") or plan_eng).strip().lower()
            if s_diff and s_eng:
                pairs.append((s_diff, s_eng))
    if difficulty or author_engine:
        d = str(difficulty or "").strip().lower()
        e = str(author_engine or "").strip().lower()
        if isinstance(plan, dict):
            d = d or str(plan.get("difficulty") or "").strip().lower()
            e = e or str(plan.get("author_engine") or "").strip().lower()
        if d and e:
            pairs.append((d, e))

    warnings: list[str] = []
    if any(d == "low" and e in _EXT_AUTHOR_ENGINES for d, e in pairs):
        warnings.append(_LOW_DRIFT_WARNING)
    if any(d == "medium" and e in _HIGH_TIER_AUTHOR_ENGINES for d, e in pairs):
        warnings.append(_MEDIUM_DRIFT_WARNING)
    return " ".join(warnings)


def format_gate_guidance(code: str, *, mode: str = "strict", plan: dict[str, Any] | None = None) -> str:
    """Return self-contained corrective guidance text attached to plan/completion gate denials."""
    key = str(code or "").strip().lower()
    if key == "no_active_plan":
        return (
            f"【纠偏规范】当前 planMode={mode}，写码前须先只读侦察必要范围，再调用 "
            "plan_upsert(..., submit=True) 明确 target_files、author_engine、reviewer_engines、"
            "review_timing 及 commit_mode，待用户在侧栏「规划」页审批激活后再执行写入。"
        )
    if key == "revision_mismatch":
        pid = str((plan or {}).get("id") or "").strip()
        label = f"计划 #{pid}" if pid else "当前规划"
        return (
            f"【纠偏规范】{label}已被修改，须等待用户在侧栏「规划」页重新审批激活"
            "（使 revision 与 approved_revision 一致）后方可继续写入。"
        )
    if key == "author_mismatch":
        locked, src = resolve_locked_author_engine(plan)
        lock_desc = f"{src}已锁定执行方为 {locked}" if locked else "当前激活规划已锁定执行方"
        return (
            f"【纠偏规范】{lock_desc}，请传 engine=\"auto\" 或与锁定一致的 engine；"
            "如需更换执行方，须先调用 plan_upsert(..., submit=True) 提交重审并激活后再派发。"
        )
    if key == "missing_target_files":
        return (
            f"【纠偏规范】planMode={mode} 模式下调用 agent_delegate 必须显式传入非空 target_files"
            "（限定本次允许修改的精确文件路径），请补齐 target_files 后重试。"
        )
    if key == "verification_missing":
        missing_items: list[str] = []
        if isinstance(plan, dict):
            cv = int(plan.get("change_version") or 0)
            eff = resolve_effective_reviews(plan)
            if cv > 0:
                if eff["need_scout"] and int(plan.get("scout_verified_version") or 0) != cv:
                    missing_items.append(f"scout(v{cv})")
                stamps = plan.get("ext_review_stamps") or {}
                for eng in eff["required_ext_engines"]:
                    if int(stamps.get(eng) or 0) != cv:
                        missing_items.append(f"{eng}(v{cv})")
        miss_txt = f"当前欠缺核验/外审章：{', '.join(missing_items)}；" if missing_items else ""
        return (
            f"【纠偏规范】{miss_txt}结单前须按计划完成对应小模型复核（project_scout mode='verify'）"
            "及外部审查（agent_consult review=True），并确保全部步骤已标记 done/skipped，或由用户人工豁免结单。"
        )
    return ""

from __future__ import annotations
from .common import *  # noqa
from .common import (_ANSI_RE,_CFG_LOCK,_CODEX_DISABLE_NON_CODE_PLUGINS,_EFFORT_SCALE,_FINDING_LINE_RE,_POWERSHELL_SYNTAX_RE,_facade_attr,_get_write_lock,_now_iso,_utf8_env)
from .agy_runner import _terminate_subprocess_tree
from .prompt_hygiene import _resolve_cli_binary
# ---------------------------------------------------------------------------
# Official Dual-Model Quota Reader (3-Ring HUD Data: AGY 5h, AGY 7d, GPT 7d)
# ---------------------------------------------------------------------------

def _parse_codex_quota_payload(payload: dict[str, Any]) -> dict[str, Any]:
    bucket = payload.get("rateLimits")
    if not isinstance(bucket, dict):
        by_id = payload.get("rateLimitsByLimitId")
        if isinstance(by_id, dict):
            bucket = by_id.get("codex")
    if not isinstance(bucket, dict):
        return {"ok": False, "error": "Missing rateLimits bucket"}

    windows: list[dict[str, Any]] = []
    for slot in ("primary", "secondary"):
        win = bucket.get(slot)
        if not isinstance(win, dict):
            continue
        used = win.get("usedPercent")
        dur = win.get("windowDurationMins")
        if not isinstance(used, (int, float)):
            continue
        rem = max(0, min(100, int(round(100 - float(used)))))
        dur_mins = int(dur) if isinstance(dur, (int, float)) else 0
        windows.append({
            "slot": slot,
            "remaining": rem,
            "used": int(round(float(used))),
            "windowMins": dur_mins,
            "resetsAt": win.get("resetsAt"),
        })

    # Prefer weekly (>= 7200m) for the 7d GPT ring; fallback to single primary window
    gpt_7d = None
    gpt_5h = None
    for w in windows:
        if w["windowMins"] >= 7200:
            gpt_7d = w
        elif 0 < w["windowMins"] <= 360:
            gpt_5h = w
    if gpt_7d is None and windows:
        gpt_7d = windows[0]

    return {
        "ok": gpt_7d is not None,
        "gpt7d": {
            "remaining": gpt_7d["remaining"],
            "resetsAt": gpt_7d.get("resetsAt"),
            "windowMins": gpt_7d.get("windowMins"),
        } if gpt_7d else None,
        "gpt5h": {
            "remaining": gpt_5h["remaining"],
            "resetsAt": gpt_5h.get("resetsAt"),
        } if gpt_5h else None,
        "planType": bucket.get("planType"),
    }


def _extract_agy_usage_buckets(data: Any) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Extract Gemini 5h and 7d remaining percentages from official `agy -p /usage --output-format json`.

    Strictly prioritizes the `Gemini Models` group (`gemini-5h`, `gemini-weekly`) so
    third-party (`Claude and GPT models` / `3p-*`) buckets never overwrite Gemini quota.
    """
    gemini_5h: dict[str, Any] | None = None
    gemini_7d: dict[str, Any] | None = None
    fallback_5h: list[dict[str, Any]] = []
    fallback_7d: list[dict[str, Any]] = []

    def _pct_from_node(node: dict[str, Any]) -> int | None:
        if isinstance(node.get("remainingPercent"), (int, float)):
            return max(0, min(100, int(round(float(node["remainingPercent"])))))
        if isinstance(node.get("remaining_percent"), (int, float)):
            return max(0, min(100, int(round(float(node["remaining_percent"])))))
        if isinstance(node.get("remainingFraction"), (int, float)):
            f = float(node["remainingFraction"])
            return max(0, min(100, int(round(f * 100 if f <= 1.0 else f))))
        if isinstance(node.get("remaining_fraction"), (int, float)):
            f = float(node["remaining_fraction"])
            return max(0, min(100, int(round(f * 100 if f <= 1.0 else f))))
        if isinstance(node.get("usedPercent"), (int, float)):
            return max(0, min(100, int(round(100 - float(node["usedPercent"])))))
        if isinstance(node.get("used_percent"), (int, float)):
            return max(0, min(100, int(round(100 - float(node["used_percent"])))))
        return None

    # 1. Exact structured parse for `command.data.groups` (official `agy -p /usage --output-format json`)
    groups = None
    if isinstance(data, dict):
        cmd = data.get("command")
        if isinstance(cmd, dict) and isinstance(cmd.get("data"), dict):
            groups = cmd["data"].get("groups")
        elif isinstance(data.get("groups"), list):
            groups = data.get("groups")
    if isinstance(groups, list):
        for grp in groups:
            if not isinstance(grp, dict):
                continue
            gname = str(grp.get("name") or "").lower()
            is_gemini_group = "gemini" in gname and "claude" not in gname and "gpt" not in gname
            for b in grp.get("buckets") or []:
                if not isinstance(b, dict):
                    continue
                bid = str(b.get("id") or "").lower()
                bwin = str(b.get("window") or b.get("name") or "").lower()
                rem = _pct_from_node(b)
                if rem is None:
                    continue
                reset_at = b.get("reset_time") or b.get("resetsAt") or b.get("resetAt") or b.get("resets_at")
                entry = {"remaining": rem, "resetsAt": reset_at, "label": bid or bwin, "group": grp.get("name") or ""}
                is_5h = "5h" in bid or "5h" in bwin or "five" in bwin or "5-hour" in bwin
                is_7d = "week" in bid or "week" in bwin or "7d" in bid or "7d" in bwin
                if bid == "gemini-5h" or (is_gemini_group and is_5h):
                    gemini_5h = entry
                elif bid == "gemini-weekly" or (is_gemini_group and is_7d):
                    gemini_7d = entry
                elif is_5h:
                    fallback_5h.append(entry)
                elif is_7d:
                    fallback_7d.append(entry)

    if gemini_5h is not None or gemini_7d is not None:
        return gemini_5h, gemini_7d

    # 2. Fallback recursive scan for older or alternative JSON formats
    def _visit(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                _visit(item)
            return
        if not isinstance(node, dict):
            return
        bid = str(node.get("id") or "").lower()
        label = str(
            node.get("window")
            or node.get("period")
            or node.get("label")
            or node.get("name")
            or bid
            or ""
        ).lower()
        rem = _pct_from_node(node)
        reset_at = node.get("resetsAt") or node.get("resetAt") or node.get("resets_at") or node.get("reset_time")
        if rem is not None:
            entry = {"remaining": rem, "resetsAt": reset_at, "label": bid or label}
            if any(k in label for k in ("5h", "5-hour", "5 hour", "five", "300")):
                fallback_5h.append(entry)
            elif any(k in label for k in ("7d", "week", "7-day", "7 day", "10080")):
                fallback_7d.append(entry)
        for v in node.values():
            if isinstance(v, (dict, list)):
                _visit(v)

    _visit(data)

    if not fallback_5h and not fallback_7d:
        blob = json.dumps(data, ensure_ascii=False) if not isinstance(data, str) else data
        m5 = re.search(r"Gemini[^\n]{0,40}(?:5h|Five Hour)[^\n%]{0,30}(\d{1,3})\s*%", blob, re.I)
        m7 = re.search(r"Gemini[^\n]{0,40}(?:7d|Weekly)[^\n%]{0,30}(\d{1,3})\s*%", blob, re.I)
        if m5:
            fallback_5h.append({"remaining": max(0, min(100, int(m5.group(1)))), "resetsAt": None})
        if m7:
            fallback_7d.append({"remaining": max(0, min(100, int(m7.group(1)))), "resetsAt": None})

    best_5h = fallback_5h[0] if fallback_5h else None
    best_7d = fallback_7d[0] if fallback_7d else None
    return best_5h, best_7d


async def _fetch_agy_quota_official() -> dict[str, Any]:
    agy_bin = _facade_attr("_resolve_cli_binary", _resolve_cli_binary)("agy")
    if not agy_bin:
        return {"ok": False, "error": "agy CLI 未安装"}
    argv = _facade_attr("resolve_launch_argv", resolve_launch_argv)(agy_bin, ["-p", "/usage", "--output-format", "json", "--print-timeout", "20s"])
    kwargs: dict[str, Any] = {
        "stdin": asyncio.subprocess.DEVNULL,
        "stdout": asyncio.subprocess.PIPE,
        "stderr": asyncio.subprocess.PIPE,
        "env": _utf8_env({"AGY_CLI_DISABLE_AUTO_UPDATE": "true"}),
    }
    if os.name == "nt":
        kwargs["creationflags"] = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
        stdout_b, stderr_b = await asyncio.wait_for(proc.communicate(), timeout=24.0)
    except Exception as exc:
        await _terminate_subprocess_tree(proc)
        return {"ok": False, "error": str(exc)}
    raw = stdout_b.decode("utf-8", errors="replace").strip()
    if not raw:
        err = stderr_b.decode("utf-8", errors="replace").strip()
        return {"ok": False, "error": err[:200] or "empty /usage output"}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        parsed = raw
    b5, b7 = _extract_agy_usage_buckets(parsed)
    return {
        "ok": bool(b5 or b7),
        "agy5h": b5,
        "agy7d": b7,
        "error": "" if (b5 or b7) else "无法从 agy /usage 解析额度桶",
    }



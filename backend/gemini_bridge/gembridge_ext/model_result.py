"""Opt-in MCP projection after authorization, recording and file card generation."""
import json

COMPACT_TOOLS = {
    "file_access_scope", "list_directory", "read_project_files", "write_project_files",
    "patch_project_files", "search_files", "project_inspect", "workspace_memory_read",
    "mcp_hub_search", "mcp_hub_call", "agent_consult", "agent_delegate", "agent_job_status",
}
DIFF_OPT_OUT_TOOLS = frozenset({"apply_patch", "patch_project_files"})


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _table(rows):
    if not rows or not all(isinstance(row, dict) and list(row) == list(rows[0]) for row in rows):
        return rows
    columns = list(rows[0])
    values = [list(row.values()) for row in rows]
    table = {"columns": columns, "rows": values}
    if "path" in columns:
        index = columns.index("path")
        if all(isinstance(row[index], str) for row in values):
            paths = list(dict.fromkeys(row[index] for row in values))
            if len(paths) < len(values):
                ids = {path: i for i, path in enumerate(paths)}
                for row in values:
                    row[index] = ids[row[index]]
                table["pathByIndex"] = paths
    return table if len(_encode(table)) < len(_encode(rows)) else rows


def expand_table(table):
    """Exact inverse of _table for round-trip verification."""
    if not isinstance(table, dict) or "columns" not in table or "rows" not in table:
        return table
    columns = table["columns"]
    paths = table.get("pathByIndex")
    path_idx = columns.index("path") if isinstance(paths, list) and "path" in columns else -1
    missing_ctx = set(table.get("missingContextRows") or ())
    out = []
    for row_i, row in enumerate(table["rows"]):
        item = dict(zip(columns, row))
        if path_idx >= 0 and type(row[path_idx]) is int and 0 <= row[path_idx] < len(paths):
            item["path"] = paths[row[path_idx]]
        if row_i in missing_ctx:
            item.pop("context", None)
        out.append(item)
    return out


def _summarize_unified_diff(diff: str) -> dict:
    added = 0
    removed = 0
    hunks: list[str] = []
    old_left = 0
    new_left = 0
    for line in diff.splitlines():
        if old_left == 0 and new_left == 0:
            if line.startswith("@@ "):
                end = line.find(" @@", 3)
                header = line[: end + 3] if end != -1 else line
                hunks.append(header)
                parts = header.strip("@ ").split()
                for part in parts:
                    if part.startswith("-"):
                        nums = part[1:].split(",")
                        old_left = int(nums[1]) if len(nums) > 1 else 1
                    elif part.startswith("+"):
                        nums = part[1:].split(",")
                        new_left = int(nums[1]) if len(nums) > 1 else 1
            continue
        if line.startswith("+"):
            added += 1
            new_left = max(0, new_left - 1)
        elif line.startswith("-"):
            removed += 1
            old_left = max(0, old_left - 1)
        elif line.startswith(" "):
            old_left = max(0, old_left - 1)
            new_left = max(0, new_left - 1)
    return {"added": added, "removed": removed, "hunks": hunks, "diffOmitted": True}


def omit_patch_diff(name, raw):
    """Explicit opt-in (include_diff=False) diff folding after delegate_guard/store/file_cards."""
    if name not in DIFF_OPT_OUT_TOOLS or not isinstance(raw, dict):
        return raw
    if raw.get("written") is not True or raw.get("diff_truncated") is True:
        return raw
    diff = raw.get("diff")
    if not isinstance(diff, str) or not diff:
        return raw
    if raw.get("notes") or raw.get("syntax"):
        return raw
    if name == "patch_project_files":
        files = raw.get("files")
        if isinstance(files, list) and any(
            isinstance(item, dict) and (item.get("notes") or item.get("syntax"))
            for item in files
        ):
            return raw
    out = dict(raw)
    out.pop("diff", None)
    out["diffSummary"] = _summarize_unified_diff(diff)
    return out if len(_encode(out)) < len(_encode(raw)) else raw


def project_result(name, raw):
    out = dict(raw)
    if name == "workspace_memory_read":
        from .workspace_memory import compact_memory
        return compact_memory(out)
    if name == "list_directory" and isinstance(out.get("entries"), list) and out["entries"]:
        out["entries"] = _table(out["entries"])
    elif name == "file_access_scope" and out.get("checkout"):
        aliases = [k for k in ("filesystem_root", "default_checkout", "file_tools_relative_to")
                   if out.get(k) == out["checkout"]]
        if aliases:
            for key in aliases:
                del out[key]
            out["sameAsCheckout"] = aliases
    elif name in ("read_project_files", "write_project_files", "patch_project_files"):
        key = "files" if name == "patch_project_files" else "results"
        prefix = out.get("checkout")
        if prefix and out.get(key):
            rows = [dict(row) for row in out[key]]
            paths = [row for row in rows if "path" in row]
            if paths and all(row["path"].startswith(prefix) for row in paths):
                for row in paths:
                    row["path"] = row["path"][len(prefix):]
                out["pathPrefix"] = "checkout"
            out[key] = _table(rows)
    elif name == "search_files" and out.get("matches"):
        out["matches"] = _table(out["matches"])
    elif name == "project_inspect" and out.get("grep"):
        def _align_grep(rows):
            if (
                isinstance(rows, list)
                and all(isinstance(r, dict) for r in rows)
                and any(r.get("context") is True for r in rows)
                and all(("context" not in r or isinstance(r["context"], bool)) for r in rows)
            ):
                missing_ctx = [i for i, r in enumerate(rows) if "context" not in r]
                if missing_ctx:
                    aligned = [({**r, "context": False} if "context" not in r else r) for r in rows]
                    tabulated = _table(aligned)
                    if isinstance(tabulated, dict):
                        tabulated["missingContextRows"] = missing_ctx
                        if len(_encode(tabulated)) < len(_encode(rows)):
                            return tabulated
                    return rows
            return _table(rows)
        out["grep"] = {k: _align_grep(v) for k, v in out["grep"].items()}
    elif name == "mcp_hub_search" and out.get("tools"):
        if all(t.get("tool") == t.get("name") for t in out["tools"]):
            out["tools"] = [{k: v for k, v in t.items() if k != "tool"} for t in out["tools"]]
            out["toolEqualsName"] = True
    elif name == "mcp_hub_call" and "structuredContent" in out:
        from .mcp_hub import same_json
        for i, block in enumerate(out.get("content", [])):
            if block.get("type") == "text" and same_json(block.get("text"), out["structuredContent"]):
                del out["structuredContent"]
                out["structuredFromTextIndex"] = i
                break
    elif name in ("agent_consult", "agent_delegate") and out.get("digest"):
        from .multi_engine.manager import compact_digest
        return compact_digest(out)
    elif name == "agent_job_status":
        job = out.get("job")
        if isinstance(job, dict) and job.get("digest"):
            from .multi_engine.manager import compact_digest
            out["job"] = compact_digest(job)
        elif (
            isinstance(out.get("jobs"), list)
            and out["jobs"]
            and all(isinstance(row, dict) for row in out["jobs"])
        ):
            out["jobs"] = _table([dict(row) for row in out["jobs"]])
    return out


def approval_payload(name, original, compact, *, omit_diff: bool = False):
    """Project only the receipt. Preserve distinct text, annotations and media."""
    from mcp import types
    from .mcp_hub import same_json

    raw = original.structuredContent
    use_compact = bool(compact) and name in COMPACT_TOOLS
    use_omit = bool(omit_diff) and name in DIFF_OPT_OUT_TOOLS
    if (not use_compact and not use_omit) or original.isError:
        return raw, original.content
    extra = []
    try:
        for block in original.content:
            if (not isinstance(block, types.TextContent)
                    or set(block.model_dump(exclude_none=True)) != {"type", "text"}):
                extra.append(block)
                continue
            # Untyped FastMCP dictionaries can arrive only as a JSON text block.
            if raw is None and len(original.content) == 1:
                value = json.loads(block.text)
                if isinstance(value, dict):
                    raw = value
            if raw is None or not same_json(block.text, raw):
                extra.append(block)
        if raw is None or raw.get("interrupted_by_owner"):
            return original.structuredContent, original.content
        projected = omit_patch_diff(name, raw) if use_omit else raw
        if use_compact:
            projected = project_result(name, projected)
        return (projected if len(_encode(projected)) < len(_encode(raw)) else raw), extra
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return original.structuredContent, original.content


def compact_response(name, result, *, compact: bool = True, omit_diff: bool = False):
    from mcp import types
    if (not compact and not omit_diff) or not isinstance(result, types.CallToolResult) or result.isError or not result.content:
        return result
    block = result.content[0]
    if not isinstance(block, types.TextContent):
        return result
    tail_blocks = list(result.content[1:])
    for extra_block in tail_blocks:
        if not isinstance(extra_block, types.TextContent):
            return result
        try:
            extra_obj = json.loads(extra_block.text)
        except (ValueError, TypeError):
            return result
        if not isinstance(extra_obj, dict) or set(extra_obj) != {"_owner_messages"}:
            return result
    try:
        raw = json.loads(block.text)
        if not isinstance(raw, dict) or raw.get("interrupted_by_owner"):
            return result
        sc = result.structuredContent
        carry_owner_msgs = None
        if sc is not None and _encode(raw) != _encode(sc):
            if (
                tail_blocks
                and isinstance(sc, dict)
                and "_owner_messages" in sc
                and "_owner_messages" not in raw
                and _encode(raw) == _encode({k: v for k, v in sc.items() if k != "_owner_messages"})
            ):
                carry_owner_msgs = sc["_owner_messages"]
            else:
                return result
        projected = omit_patch_diff(name, raw) if omit_diff else raw
        if compact and name in COMPACT_TOOLS:
            projected = project_result(name, projected)
        text = _encode(projected)
        if len(text) >= len(block.text):
            return result
        updates = {"content": [block.model_copy(update={"text": text}), *tail_blocks]}
        if sc is not None:
            updates["structuredContent"] = (
                {**projected, "_owner_messages": carry_owner_msgs}
                if carry_owner_msgs is not None
                else projected
            )
        return result.model_copy(update=updates)
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return result

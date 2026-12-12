from __future__ import annotations
from .common import *  # noqa
from .common import (_ANSI_RE,_CFG_LOCK,_CODEX_DISABLE_NON_CODE_PLUGINS,_EFFORT_SCALE,_FINDING_LINE_RE,_POWERSHELL_SYNTAX_RE,_facade_attr,_get_write_lock,_now_iso,_utf8_env)
# ---------------------------------------------------------------------------
# Local Environment Probe & Prompt Hygiene
# ---------------------------------------------------------------------------

_ENV_CACHE: tuple[float, dict[str, Any]] | None = None


def _resolve_cli_binary(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        for ext in (".exe", ".cmd", ".bat"):
            cand = shutil.which(name + ext)
            if cand:
                return cand
        # Check common user-local Antigravity / Codex Desktop / npm global paths on Windows
        local_app = os.environ.get("LOCALAPPDATA", "")
        appdata = os.environ.get("APPDATA", "")
        home = Path.home()
        candidates: list[Path] = []
        if name == "agy":
            if local_app:
                candidates.append(Path(local_app) / "agy" / "bin" / "agy.exe")
                candidates.append(Path(local_app) / "Programs" / "antigravity" / "bin" / "agy.exe")
            candidates.append(home / ".local" / "bin" / "agy.exe")
        if name == "codex":
            if local_app:
                # Official Codex Desktop unpacked binary: %LOCALAPPDATA%\OpenAI\Codex\bin\*\codex.exe (newest by mtime)
                codex_bin_root = Path(local_app) / "OpenAI" / "Codex" / "bin"
                if codex_bin_root.is_dir():
                    found_exes = sorted(
                        (p for p in codex_bin_root.glob("*/codex.exe") if p.is_file()),
                        key=lambda p: p.stat().st_mtime,
                        reverse=True,
                    )
                    candidates.extend(found_exes)
            for ext_dir_name in (".antigravity", ".vscode"):
                ext_root = home / ext_dir_name / "extensions"
                if ext_root.is_dir():
                    found_ext = sorted(
                        (p for p in ext_root.glob("openai.chatgpt-*/bin/*/codex.exe") if p.is_file()),
                        key=lambda p: p.stat().st_mtime,
                        reverse=True,
                    )
                    candidates.extend(found_ext)
            if appdata:
                candidates.append(Path(appdata) / "npm" / "codex.cmd")
                candidates.append(Path(appdata) / "npm" / "codex.exe")
        for c in candidates:
            if c.is_file():
                return str(c)
    else:
        home = Path.home()
        for c in (home / ".local" / "bin" / name, Path("/usr/local/bin") / name):
            if c.is_file():
                return str(c)
    return None


def probe_local_env(*, force: bool = False) -> dict[str, Any]:
    global _ENV_CACHE
    now = time.monotonic()
    if not force and _ENV_CACHE is not None and (now - _ENV_CACHE[0]) < 120.0:
        return dict(_ENV_CACHE[1])

    codex_bin = _resolve_cli_binary("codex")
    agy_bin = _resolve_cli_binary("agy")
    git_bin = shutil.which("git")
    rg_bin = shutil.which("rg")
    pwsh_bin = shutil.which("pwsh")
    py_bin = shutil.which("python") or shutil.which("python3")

    missing_tools = []
    if not rg_bin:
        missing_tools.append("rg")
    if not pwsh_bin and os.name == "nt":
        missing_tools.append("pwsh")

    info = {
        "codexAvailable": bool(codex_bin),
        "codexPath": codex_bin or "",
        "agyAvailable": bool(agy_bin),
        "agyPath": agy_bin or "",
        "gitAvailable": bool(git_bin),
        "rgAvailable": bool(rg_bin),
        "pwshAvailable": bool(pwsh_bin),
        "pythonAvailable": bool(py_bin),
        "missingTools": missing_tools,
        "platform": os.name,
    }
    _ENV_CACHE = (now, info)
    return dict(info)


def _normalize_token_usage(raw: Any) -> dict[str, Any] | None:
    """Normalize Codex (`inputTokens`, `cachedInputTokens`, ...) & AGY (`input_tokens`, `cache_read_tokens`, ...) usage."""
    if not isinstance(raw, dict):
        return None

    def _int_of(*keys: str) -> int:
        for k in keys:
            v = raw.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                return max(0, int(round(float(v))))
        return 0

    inp = _int_of("inputTokens", "input_tokens", "promptTokens", "prompt_tokens")
    cached = _int_of("cachedInputTokens", "cached_input_tokens", "cache_read_tokens", "cacheReadTokens")
    out = _int_of("outputTokens", "output_tokens", "completionTokens", "completion_tokens")
    reasoning = _int_of("reasoningOutputTokens", "reasoningTokens", "reasoning_tokens", "thinking_tokens", "thinkingTokens")
    total = _int_of("totalTokens", "total_tokens")
    if total == 0 and (inp or out or reasoning):
        total = inp + out + reasoning
    if not any((inp, cached, out, reasoning, total)):
        return None
    # AGY/Anthropic reports `cache_read_tokens` disjoint from `input_tokens`; Codex includes cached inside `inputTokens`.
    disjoint_cache = ("cache_read_tokens" in raw or "cacheReadTokens" in raw) or (cached > inp)
    denom = (inp + cached) if disjoint_cache else inp
    cache_hit_pct = min(100.0, round((cached / denom) * 100.0, 1)) if denom > 0 else None
    return {
        "inputTokens": inp,
        "cachedInputTokens": cached,
        "outputTokens": out,
        "reasoningTokens": reasoning,
        "totalTokens": total,
        "cacheHitPct": cache_hit_pct,
    }


def _distill_readonly_text(text: str, max_chars: int = MAX_READONLY_SUMMARY_CHARS) -> tuple[str, bool]:
    """Zero-token structural distillation for read-only reports instead of blind prefix slicing.

    1. Strips ANSI escapes and collapses consecutive duplicate lines.
    2. If over budget, collapses long fenced code blocks (>10 lines) first.
    3. If still over budget, prioritizes headings and P0/P1/finding/file:line bullets so
       critical findings near the end of a review are preserved.
    """
    clean = _ANSI_RE.sub("", str(text or "")).replace("\r\n", "\n").strip()
    if not clean:
        return "", False

    deduped: list[str] = []
    blank_run = 0
    prev_line: str | None = None
    repeat_count = 0

    def _flush_prev() -> None:
        nonlocal prev_line, repeat_count
        if prev_line is not None:
            deduped.append(prev_line if repeat_count <= 1 else f"{prev_line} (x{repeat_count})")
            prev_line = None
            repeat_count = 0

    for ln in clean.split("\n"):
        if not ln.strip():
            _flush_prev()
            blank_run += 1
            if blank_run <= 1:
                deduped.append("")
            continue
        blank_run = 0
        if ln == prev_line:
            repeat_count += 1
        else:
            _flush_prev()
            prev_line = ln
            repeat_count = 1
    _flush_prev()

    stage1 = "\n".join(deduped).strip()
    if len(stage1) <= max_chars:
        return stage1, False

    compacted_lines: list[str] = []
    in_fence = False
    fence_buf: list[str] = []
    for ln in stage1.split("\n"):
        if ln.strip().startswith("```"):
            if not in_fence:
                in_fence = True
                fence_buf = [ln]
            else:
                fence_buf.append(ln)
                if len(fence_buf) > 12:
                    omitted = len(fence_buf) - 8
                    compacted_lines.extend(fence_buf[:5])
                    compacted_lines.append(f"... ({omitted} code lines omitted)")
                    compacted_lines.extend(fence_buf[-3:])
                else:
                    compacted_lines.extend(fence_buf)
                in_fence = False
                fence_buf = []
        elif in_fence:
            fence_buf.append(ln)
        else:
            compacted_lines.append(ln)
    if fence_buf:
        compacted_lines.extend(fence_buf[:6])

    stage2 = "\n".join(compacted_lines).strip()
    if len(stage2) <= max_chars:
        return stage2, True

    lines = stage2.split("\n")
    priority_idx: set[int] = set()
    for idx, ln in enumerate(lines):
        if _FINDING_LINE_RE.search(ln):
            priority_idx.add(idx)
            if idx + 1 < len(lines) and lines[idx + 1].strip():
                priority_idx.add(idx + 1)

    selected: list[tuple[int, str]] = []
    used = 0
    budget = max_chars - 64
    for idx in sorted(priority_idx):
        ln = lines[idx]
        add_len = len(ln) + 1
        if used + add_len > budget:
            break
        selected.append((idx, ln))
        used += add_len

    if len(selected) < 4:
        head_budget = int(budget * 0.72)
        tail_budget = budget - head_budget - 30
        distilled = stage2[:head_budget].rstrip() + "\n\n... (middle omitted) ...\n\n" + stage2[-tail_budget:].lstrip()
        return distilled.strip(), True

    out_lines: list[str] = []
    last_idx = -1
    for idx, ln in selected:
        if last_idx >= 0 and idx > last_idx + 1:
            out_lines.append(f"... ({idx - last_idx - 1} lines omitted)")
        out_lines.append(ln)
        last_idx = idx
    if last_idx < len(lines) - 1:
        out_lines.append(f"... ({len(lines) - 1 - last_idx} trailing lines omitted)")
    return "\n".join(out_lines).strip(), True


def _summarize_codex_command(cmd_str: str) -> str:
    """Extract readable action/target from verbose Windows PowerShell wrapper commands."""
    s = str(cmd_str or "").strip()
    if not s:
        return ""
    m_cmd = re.search(r"\b(?:Get-Content|gc|cat|type|Select-String)\b(.*)$", s, re.IGNORECASE)
    if m_cmd:
        tail = re.split(r"[|;\r\n]", m_cmd.group(1), maxsplit=1)[0]
        tokens = re.findall(r'"[^"]+"|\'[^\']+\'|\S+', tail)
        skip_next = False
        for tok in tokens:
            if skip_next:
                skip_next = False
                continue
            low = tok.lower()
            if low in (
                "-encoding", "-totalcount", "-first", "-tail", "-head",
                "-readcount", "-pattern", "-delimiter", "-wait", "-context",
            ):
                skip_next = True
                continue
            if low in ("-path", "-literalpath"):
                continue
            if tok.startswith("-"):
                continue
            target = tok.strip("'\"").replace("\\", "/")
            short = target.rsplit("/", 1)[-1] or target
            if short:
                return f"读取 {short}"
    m_git = re.search(r"\bgit\s+(grep|diff|status|log|show)\b([^\n|;]{0,60})", s, re.IGNORECASE)
    if m_git:
        return f"git {m_git.group(1)}{m_git.group(2)}".strip()[:80]
    return s[:100]


def _parse_anchor_range(lines_spec: str) -> tuple[int, int] | None:
    s = str(lines_spec or "").strip().lstrip("L").lstrip("l")
    if not s:
        return None
    m = re.match(r"^(\d+)(?:\s*[-–]\s*L?(\d+))?$", s, re.IGNORECASE)
    if not m:
        return None
    start = int(m.group(1))
    end = int(m.group(2)) if m.group(2) else start
    if start < 1 or end < start:
        return None
    return start, end


def _inline_anchor_slices(
    prompt: str,
    anchors: list[dict[str, Any]] | None,
    cwd: Path | None,
    *,
    max_total_lines: int = INLINE_ANCHOR_MAX_LINES,
    max_chars: int = PROMPT_MAX_CHARS,
) -> str:
    """For small read-only anchors (<= 100 total lines), inline UTF-8 numbered excerpts directly into the prompt."""
    if not anchors or cwd is None:
        return prompt
    root = cwd.resolve()
    parsed = []
    covered = {}
    total_lines = 0
    for a in anchors[:16]:
        if not isinstance(a, dict):
            continue
        ap = str(a.get("path") or "").strip()
        rng = _parse_anchor_range(str(a.get("lines") or ""))
        if not ap or rng is None:
            continue
        start, end = rng
        try:
            target = (root / ap).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                continue
        except (OSError, RuntimeError, ValueError):
            continue
        if end - start + 1 > max_total_lines:
            return prompt
        seen = covered.setdefault(target, set())
        pending = sorted(set(range(start, end + 1)) - seen)
        total_lines += len(pending)
        seen.update(pending)
        # Emit each source line once, in first-anchor order. The scope keeps all notes.
        for n in pending:
            if parsed and parsed[-1][:2] == (target, ap) and parsed[-1][3] == n - 1:
                parsed[-1] = (target, ap, parsed[-1][2], n)
            else:
                parsed.append((target, ap, n, n))
    if not parsed or total_lines > max_total_lines:
        return prompt

    result = prompt
    sep = "\n\nAnchored file excerpts (source text with line numbers):\n\n"
    cache = {}
    for target, ap, start, end in parsed:
        try:
            if target not in cache:
                cache[target] = target.read_text(encoding="utf-8", errors="replace").lstrip("\ufeff").splitlines()
            raw_lines = cache[target]
            chunk = raw_lines[start - 1 : end]
            if not chunk:
                continue
            excerpt = "\n".join([f"{ap}#L{start}-{end}"] + [f"{start + i}: {ln}" for i, ln in enumerate(chunk)])
            if len(result) + len(sep) + len(excerpt) > max_chars:
                continue
            result += sep + excerpt
            sep = "\n\n"
        except Exception:
            continue
    return result


def _compact_raw_log(raw: str) -> str:
    """Fold excessive blank lines and long monotonous command echo blocks before spilling raw logs."""
    if not raw:
        return ""
    norm = raw.replace("\r\n", "\n").replace("\r", "\n")
    norm = re.sub(r"\n{3,}", "\n\n", norm)
    lines = norm.split("\n")
    out: list[str] = []
    block: list[str] = []

    def _flush() -> None:
        if not block:
            return
        if len(block) > 200:
            omitted = len(block) - 120
            out.extend(block[:80])
            out.append(f"... ({omitted} lines folded) ...")
            out.extend(block[-40:])
        else:
            out.extend(block)
        block.clear()

    for ln in lines:
        if ln.startswith("[") and (ln.startswith("[item:") or ln.startswith("[assistant]") or ln.startswith("===")):
            _flush()
            out.append(ln)
        else:
            block.append(ln)
    _flush()
    return "\n".join(out)


def _resolve_supported_effort(requested: str, model_id: str, models: list[dict[str, Any]] | None) -> str:
    """Snap a requested Codex effort to the closest effort supported by the target model."""
    req = str(requested or "medium").strip().lower()
    if req == "ultra":
        req = "xhigh"
    if not models:
        return req if req in VALID_EFFORTS else "medium"
    target = None
    for m in models:
        if not isinstance(m, dict):
            continue
        if model_id and str(m.get("id") or "") == model_id:
            target = m
            break
        if not model_id and m.get("isDefault"):
            target = m
    if not target:
        return req if req in VALID_EFFORTS else "medium"
    supported = [str(e).strip().lower() for e in (target.get("efforts") or []) if str(e).strip()]
    if not supported or req in supported:
        return req if req in VALID_EFFORTS else "medium"
    req_idx = _EFFORT_SCALE.index(req) if req in _EFFORT_SCALE else 1
    best = supported[0]
    best_dist = 999
    for cand in supported:
        c_idx = _EFFORT_SCALE.index(cand) if cand in _EFFORT_SCALE else 1
        d = abs(c_idx - req_idx)
        if d < best_dist:
            best_dist = d
            best = cand
    return best


def _compute_agy_usage_delta(
    current: dict[str, Any] | None,
    previous: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Convert AGY's conversation-cumulative usage into single-turn delta when reusing a conversation."""
    if not isinstance(current, dict):
        return current
    if not isinstance(previous, dict):
        return current
    c_in = int(current.get("inputTokens") or 0)
    p_in = int(previous.get("inputTokens") or 0)
    c_cache = int(current.get("cachedInputTokens") or 0)
    p_cache = int(previous.get("cachedInputTokens") or 0)
    c_out = int(current.get("outputTokens") or 0)
    p_out = int(previous.get("outputTokens") or 0)
    c_reason = int(current.get("reasoningOutputTokens") or 0)
    p_reason = int(previous.get("reasoningOutputTokens") or 0)
    if c_in < p_in or c_out < p_out or c_cache < p_cache:
        return current
    d_in = max(0, c_in - p_in)
    d_cache = max(0, c_cache - p_cache)
    d_out = max(0, c_out - p_out)
    d_reason = max(0, c_reason - p_reason)
    d_total = d_in + d_out
    denom = d_in + d_cache
    pct = round((d_cache / denom) * 100.0, 1) if denom > 0 and d_cache > 0 else 0.0
    out: dict[str, Any] = {
        "inputTokens": d_in,
        "cachedInputTokens": d_cache,
        "outputTokens": d_out,
        "totalTokens": d_total,
        "cacheHitPct": pct,
    }
    if d_reason > 0:
        out["reasoningOutputTokens"] = d_reason
    return out


def _build_workspace_snapshot(project_root: Path | None, *, max_chars: int = 800) -> str:
    """Build a compact zero-token local workspace snapshot for cold-start sessions."""
    if project_root is None:
        return ""
    try:
        root = project_root.resolve()
        if not root.is_dir():
            return ""
    except Exception:
        return ""
    parts: list[str] = []
    git_bin = shutil.which("git")
    if git_bin:
        kwargs: dict[str, Any] = {
            "cwd": str(root),
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "env": _utf8_env(),
            "timeout": 3.0,
        }
        if os.name == "nt":
            kwargs["creationflags"] = CREATE_NO_WINDOW
        try:
            st = subprocess.run([git_bin, "--no-optional-locks", "status", "--porcelain=v2", "--branch"], **kwargs)
            if st.returncode == 0:
                dirty: list[str] = []
                # Split only the fixed fields before the path, which can contain spaces.
                path_fields = {"1": 8, "2": 9, "u": 10}
                for line in st.stdout.decode("utf-8", errors="replace").splitlines():
                    kind, _, record = line.partition(" ")
                    if kind == "#" and record.startswith("branch.head "):
                        branch = record.removeprefix("branch.head ")
                        if branch:
                            parts.append(f"branch={'HEAD' if branch == '(detached)' else branch}")
                    elif kind == "?":
                        dirty.append(f"?? {record}")
                    elif kind in path_fields:
                        path_index = path_fields[kind]
                        fields = line.split(" ", path_index)
                        if len(fields) <= path_index:
                            continue
                        path = fields[path_index]
                        if kind == "2":
                            path, separator, original = path.partition("\t")
                            if separator:
                                path = f"{original} -> {path}"
                        status = fields[1].replace(".", " ")
                        dirty.append(f"{status} {path}")
                if dirty:
                    shown = ", ".join(dirty[:15])
                    more = f" (+{len(dirty) - 15})" if len(dirty) > 15 else ""
                    parts.append(f"dirty=[{shown}{more}]")
                else:
                    parts.append("dirty=clean")
        except Exception:
            pass
    try:
        entries: list[str] = []
        skip = {".git", "node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", "dist", "build"}
        for item in sorted(root.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if item.name in skip:
                continue
            entries.append(item.name + ("/" if item.is_dir() else ""))
            if len(entries) >= 24:
                break
        if entries:
            parts.append("top=[" + ", ".join(entries) + "]")
    except Exception:
        pass
    if not parts:
        return ""
    snap = "; ".join(parts)
    if len(snap) > max_chars:
        snap = snap[: max_chars - 3].rstrip() + "..."
    return f"- Workspace snapshot: {snap}"


def build_hygiene_prefix(
    *,
    readonly: bool,
    has_verify_cmd: bool,
    target_files: list[str] | None = None,
    anchors: list[dict[str, Any]] | None = None,
    verify_cmds: list[str] | None = None,
    engine: str = "",
    is_followup: bool = False,
    project_root: Path | None = None,
) -> str:
    if is_followup:
        lines: list[str] = []
        if target_files:
            scoped = ", ".join(str(f).strip() for f in target_files[:12] if str(f).strip())
            if scoped:
                lines.append(f"- Focus files: {scoped}")
        if anchors:
            anchor_lines: list[str] = []
            for a in anchors[:16]:
                if not isinstance(a, dict):
                    continue
                ap = str(a.get("path") or "").strip()
                if not ap:
                    continue
                al = str(a.get("lines") or "").strip()
                an = str(a.get("note") or "").strip()
                anchor_lines.append(f"  - {ap}{('#L' + al) if al else ''}{(': ' + an) if an else ''}")
            if anchor_lines:
                lines.append("- Target anchors (read these directly instead of rescanning):")
                lines.extend(anchor_lines)
        if not lines:
            return ""
        return "[Bridge Follow-Up Scope]\n" + "\n".join(lines) + "\n\n"

    env_info = probe_local_env()
    lines = ["[Bridge Execution Constraints]"]
    if env_info.get("platform") == "nt":
        lines.append(
            "- Environment: Windows. Always use UTF-8 encoding. In Windows PowerShell 5.1, avoid `&&` and `||` (use `;` with `$LASTEXITCODE` checks or separate commands), use `Get-Content -Encoding UTF8 <file> | Select-Object -Skip <N> -First <M>` for line slices, and avoid ConstrainedLanguage .NET static calls like `[Math]::Min`."
        )
    if not env_info.get("rgAvailable"):
        lines.append("- `rg` (ripgrep) is NOT installed. Do NOT run `rg`; use `git grep`, Python, or PowerShell `Select-String` instead.")
    has_scope = bool(anchors or target_files)
    if readonly:
        lines.append(
            "- Mode: READ-ONLY analysis/review. Do NOT modify any workspace files and do NOT run disk-writing build, typecheck, or test commands (avoids EPERM). Output high-density structured findings directly: group by severity (`P0` / `P1`), format each item as `file:line — root cause — concrete fix`, omit filler intros/outros and large verbatim code dumps, and keep the final report concise (~2500-3200 chars)."
        )
        if str(engine or "").strip().lower() == "agy":
            lines.append(
                "- AGY Headless Read-Only Rule: External MCP tools and Bash/PowerShell shell commands are auto-denied in headless read-only mode. Do NOT invoke any MCP tool or shell command; use ONLY AGY native read-only tools (`grep_search`, `find_by_name`, `list_dir`, `read_file`/`view_file`). Batch parallel targeted slices (<= 200 lines for pinpoint slices or 400-800 lines for contiguous sections) instead of dumping 1000+ line files whole."
            )
        elif str(engine or "").strip().lower() == "codex":
            lines.append(
                "- Codex Read-Only Batching Rule: Avoid issuing dozens of tiny sequential shell calls. Start with `git diff` / `git grep` to locate symbols, then batch 2-4 targeted file slices (<= 120 lines per slice) into a single shell/Python command per turn to keep tool-call count low and cache reuse high."
            )
        if has_scope:
            lines.append(
                "- Scoped read budget: Focus directly on the provided anchors/files; read only matched slices (<= 200 lines each) and keep total read-only tool calls within 8-10."
            )
        else:
            lines.append(
                "- Full-repo hygiene: Search symbols first and read only matched slices; do NOT sequentially dump entire 1000+ line files."
            )
    else:
        lines.append(
            "- Mode: Workspace edit. Read enough context before editing, keep changes minimal and strictly within scope, and report changed files plus any unverified gaps."
        )
        if has_verify_cmd or verify_cmds:
            lines.append(
                "- Verification will be executed locally by the Bridge at zero token cost right after your turn. Do NOT run the full test/build suite yourself; only run a targeted single-file check if strictly necessary."
            )
    if project_root is not None and not anchors:
        snap_line = _build_workspace_snapshot(project_root)
        if snap_line:
            lines.append(snap_line)
    if target_files:
        scoped = ", ".join(str(f).strip() for f in target_files[:12] if str(f).strip())
        if scoped:
            lines.append(f"- Focus files: {scoped}")
    if anchors:
        anchor_lines = []
        for a in anchors[:16]:
            if not isinstance(a, dict):
                continue
            ap = str(a.get("path") or "").strip()
            if not ap:
                continue
            al = str(a.get("lines") or "").strip()
            an = str(a.get("note") or "").strip()
            anchor_lines.append(f"  - {ap}{('#L' + al) if al else ''}{(': ' + an) if an else ''}")
        if anchor_lines:
            lines.append("- Target anchors (read these directly instead of rescanning):")
            lines.extend(anchor_lines)
    return "\n".join(lines) + "\n\n"



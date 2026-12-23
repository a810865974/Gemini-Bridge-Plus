from __future__ import annotations
import ast
from .usage import _compute_agy_usage_delta, _normalize_token_usage  # noqa: F401
from .common import *  # noqa
from .common import (_ANSI_RE,_EFFORT_SCALE,_FINDING_LINE_RE,_fresh_system_path,_utf8_env)
# ---------------------------------------------------------------------------
# Local Environment Probe & Prompt Hygiene
# ---------------------------------------------------------------------------

_ENV_CACHE: tuple[float, dict[str, Any]] | None = None


def _resolve_cli_binary(name: str) -> str | None:
    search_path = _fresh_system_path() or None
    found = shutil.which(name, path=search_path)
    if found:
        return found
    if os.name == "nt":
        for ext in (".exe", ".cmd", ".bat"):
            cand = shutil.which(name + ext, path=search_path)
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

    search_path = _fresh_system_path(force=force) or None
    codex_bin = _resolve_cli_binary("codex")
    agy_bin = _resolve_cli_binary("agy")
    try:
        from ..gemini_web import find_chrome_executable
        gemini_web_available = bool(find_chrome_executable())
    except (ImportError, OSError):
        gemini_web_available = False
    git_bin = shutil.which("git", path=search_path)
    rg_bin = shutil.which("rg", path=search_path)
    pwsh_bin = shutil.which("pwsh", path=search_path)
    py_bin = shutil.which("python", path=search_path) or shutil.which("python3", path=search_path)

    missing_tools = []
    if not rg_bin:
        missing_tools.append("rg")
    if not pwsh_bin and os.name == "nt":
        missing_tools.append("pwsh")

    info = {
        "codexAvailable": bool(codex_bin),
        "codexPath": codex_bin or "",
        "agyAvailable": bool(agy_bin),
        "geminiWebAvailable": gemini_web_available,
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


_SHELL_WRAPPER_RE = re.compile(
    r'^\s*(?:"[^"]*(?:pwsh|powershell|cmd|bash|sh)(?:\.exe)?"|\S*(?:pwsh|powershell|cmd|bash|sh)(?:\.exe)?)'
    r'(?:\s+(?:-(?:NoLogo|NoProfile|NonInteractive|WindowStyle\s+\S+|ExecutionPolicy\s+\S+|InputFormat\s+\S+|OutputFormat\s+\S+|l|i)|/[qsk]))*'
    r'\s+(?:-(?:Command|EncodedCommand|c|lc)|/c)\s+',
    re.IGNORECASE,
)


def _strip_shell_wrapper(cmd_str: str) -> str:
    """Strip verbose Windows/POSIX shell wrapper prefixes (e.g. Microsoft Store pwsh.exe)."""
    s = str(cmd_str or "").strip()
    m = _SHELL_WRAPPER_RE.match(s)
    if not m:
        return s
    inner = s[m.end():].strip()
    if len(inner) >= 2 and inner[0] == inner[-1] and inner[0] in ("'", '"'):
        inner = inner[1:-1].strip()
    return inner or s


def _summarize_command(cmd_str: str) -> str:
    """Extract readable action/target from verbose Windows PowerShell wrapper commands."""
    raw = str(cmd_str or "").strip()
    if not raw:
        return ""
    s = _strip_shell_wrapper(raw)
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
    collapsed = " ".join(s.split())
    if len(collapsed) <= 100:
        return collapsed
    digest = hashlib.sha1(collapsed.encode("utf-8", errors="ignore")).hexdigest()[:6]
    return f"{collapsed[:86]}… [{digest}]"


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


_HYGIENE_ANCHOR_MAX_BYTES = 4 * 1024 * 1024
_HYGIENE_MAP_MAX_BYTES = 262_144


def _read_hygiene_text(path: Path, limit: int) -> tuple[str, str]:
    from ..power_pack import _read_inspect_text

    text, digest = _read_inspect_text(path, limit, hash_content=True)
    return text, digest or ""


def _extract_repo_map_outline(text: str, ext_key: str, max_syms: int) -> tuple[list[str], bool, str | None]:
    ext = ext_key.removeprefix("repo_map:")
    syms = _extract_python_symbols(text, max_syms=max_syms) if ext == ".py" else _extract_regex_symbols(text, ext, max_syms=max_syms)
    return syms, False, None


def _inline_anchor_slices(
    prompt: str,
    anchors: list[dict[str, Any]] | None,
    cwd: Path | None,
    *,
    max_total_lines: int = INLINE_ANCHOR_MAX_LINES,
    max_chars: int = PROMPT_MAX_CHARS,
) -> str:
    """Inline UTF-8 numbered excerpts for anchors within the total line budget (skipping oversized items)."""
    if not anchors or cwd is None:
        return prompt
    root = cwd.resolve()
    parsed = []
    covered: dict[Path, set[int]] = {}
    remaining = max(0, int(max_total_lines))
    for a in anchors[:32]:
        if remaining <= 0:
            break
        if not isinstance(a, dict):
            continue
        ap = str(a.get("path") or "").strip()
        raw_lines = str(a.get("lines") or "").strip()
        if not raw_lines and a.get("start_line") is not None:
            sl = str(a.get("start_line") or "").strip()
            el = str(a.get("end_line") or "").strip()
            raw_lines = f"{sl}-{el}" if sl and el else sl
        rng = _parse_anchor_range(raw_lines)
        if not ap or rng is None:
            continue
        start, end = rng
        try:
            target = (root / ap).resolve()
            if not target.is_relative_to(root) or not target.is_file():
                continue
        except (OSError, RuntimeError, ValueError):
            continue
        seen = covered.setdefault(target, set())
        if end - start + 1 > remaining + len(seen):
            continue
        pending = sorted(set(range(start, end + 1)) - seen)
        if not pending or len(pending) > remaining:
            continue
        remaining -= len(pending)
        seen.update(pending)
        # Emit each source line once, in first-anchor order. The scope keeps all notes.
        for n in pending:
            if parsed and parsed[-1][:2] == (target, ap) and parsed[-1][3] == n - 1:
                parsed[-1] = (target, ap, parsed[-1][2], n)
            else:
                parsed.append((target, ap, n, n))
    if not parsed:
        return prompt

    result = prompt
    sep = "\n\nAnchored file excerpts (source text with line numbers):\n\n"
    from ..workspace_index import get_shared_workspace_index

    shared_index = get_shared_workspace_index()
    cache: dict[Path, list[str]] = {}
    for target, ap, start, end in parsed:
        try:
            if target not in cache:
                _text, _digest, lines = shared_index.get_or_read(target, _HYGIENE_ANCHOR_MAX_BYTES, _read_hygiene_text)
                cache[target] = lines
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


_REPO_MAP_SKIP_DIRS = frozenset({
    ".git",
    ".hg",
    ".svn",
    "node_modules",
    ".venv",
    "venv",
    "env",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "dist",
    "build",
    "out",
    "target",
    ".next",
    ".nuxt",
    ".cache",
    "coverage",
    ".idea",
    ".vscode",
    "reference_projects",
    "vendor",
    "third_party",
    "Pods",
})

_REPO_MAP_CODE_EXTS = frozenset({
    ".py",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".jsx",
    ".go",
    ".rs",
    ".java",
    ".kt",
    ".cs",
    ".sql",
    ".prisma",
    ".proto",
})

_JS_TYPE_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?"
    r"(class|interface|type|enum)\s+([A-Za-z_$][\w$]*)"
)
_JS_FUNC_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s+([A-Za-z_$][\w$]*)\s*\("
)
_JS_ARROW_RE = re.compile(
    r"^\s*export\s+(?:const|let)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s+)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>"
)
_JS_OUTLINE_FUNC_RE = re.compile(
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s+"
    r"([A-Za-z_$][\w$]*)(?:\s*<[^;{}]+>)?\s*\("
)
_JS_OUTLINE_ARROW_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let)\s+([A-Za-z_$][\w$]*)"
    r"(?:\s*:[^=]+)?\s*=\s*(?:async\s+)?(?:<[^;{}]+>\s*)?"
    r"(?:\([^)]*\)|[A-Za-z_$][\w$]*)(?:\s*:[^=;]+)?\s*=>"
)
_JS_OUTLINE_METHOD_RE = re.compile(
    r"^\s+(?:(?:public|private|protected|static|override|async|get|set)\s+)*"
    r"(?!if\b|for\b|while\b|switch\b|catch\b|with\b)"
    r"([A-Za-z_$][\w$]*)(?:\s*<[^;{}]+>)?\s*\([^)]*\)"
    r"(?:\s*:[^;{]+)?\s*\{"
)
_GO_TYPE_RE = re.compile(r"^\s*type\s+([A-Za-z_]\w*)\s+(struct|interface)\b")
_GO_FUNC_RE = re.compile(r"^\s*func\s+(?:\([^)]+\)\s*)?([A-Za-z_]\w*)\s*\(")
_RS_SYM_RE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(struct|enum|trait|type|fn)\s+([A-Za-z_]\w*)")
_JVM_TYPE_RE = re.compile(
    r"^\s*(?:(?:public|internal|private|protected|static|final|abstract|sealed|data|open)\s+)*"
    r"(class|interface|enum|record|struct)\s+([A-Za-z_]\w*)"
)
_SQL_TABLE_RE = re.compile(
    r"^\s*CREATE\s+(?:OR\s+REPLACE\s+)?(?:TEMP(?:ORARY)?\s+)?(?:TABLE|VIEW|TYPE)\s+(?:IF\s+NOT\s+EXISTS\s+)?([`\"'\[]?[\w.]+[`\"'\]]?)",
    re.IGNORECASE,
)
_PRISMA_MODEL_RE = re.compile(r"^\s*(model|enum|type)\s+([A-Za-z_]\w*)")
_PROTO_MSG_RE = re.compile(r"^\s*(message|enum|service)\s+([A-Za-z_]\w*)")


def _format_py_class_bases(node: ast.ClassDef) -> str:
    bases = [
        getattr(b, "id", None) or getattr(b, "attr", None) or ""
        for b in node.bases[:2]
    ]
    return f"({','.join(b for b in bases if b)})" if any(bases) else ""


def _extract_python_symbols(text: str, *, max_syms: int = 8) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    classes: list[str] = []
    funcs: list[str] = []
    consts: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            classes.append(f"class {node.name}{_format_py_class_bases(node)}:L{node.lineno}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.name.startswith("__"):
                funcs.append(f"def {node.name}:L{node.lineno}")
        elif isinstance(node, ast.Assign) and len(consts) < 3:
            for tgt in node.targets:
                if isinstance(tgt, ast.Name) and tgt.id.isupper() and len(tgt.id) >= 3:
                    consts.append(f"{tgt.id}:L{node.lineno}")
                    break
        elif isinstance(node, ast.AnnAssign) and len(consts) < 3:
            if isinstance(node.target, ast.Name) and node.target.id.isupper() and len(node.target.id) >= 3:
                consts.append(f"{node.target.id}:L{node.lineno}")
    # Prioritize classes (data structures) first, then public functions, then private helpers / constants
    pub_funcs = [f for f in funcs if not f.startswith("def _")]
    priv_funcs = [f for f in funcs if f.startswith("def _")]
    ordered = classes + pub_funcs + (priv_funcs if len(classes) + len(pub_funcs) < max_syms else [])
    if len(ordered) < max_syms:
        ordered.extend(consts)
    return ordered[:max_syms]


def _extract_regex_symbols(
    text: str, ext: str, *, max_syms: int = 8, preserve_order: bool = False,
) -> list[str]:
    types_out: list[str] = []
    funcs_out: list[str] = types_out if preserve_order else []
    limit = max_syms if preserve_order else max_syms * 2
    for idx, line in enumerate(text.splitlines(), start=1):
        if len(types_out) + (0 if preserve_order else len(funcs_out)) >= limit:
            break
        if ext in (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"):
            m = _JS_TYPE_RE.match(line)
            if m:
                types_out.append(f"{m.group(1)} {m.group(2)}:L{idx}")
                continue
            m = (_JS_OUTLINE_FUNC_RE if preserve_order else _JS_FUNC_RE).match(line)
            if m:
                funcs_out.append(f"fn {m.group(1)}:L{idx}")
                continue
            m = (_JS_OUTLINE_ARROW_RE if preserve_order else _JS_ARROW_RE).match(line)
            if not m and preserve_order:
                m = _JS_OUTLINE_METHOD_RE.match(line)
            if m:
                funcs_out.append(f"fn {m.group(1)}:L{idx}")
        elif ext == ".go":
            m = _GO_TYPE_RE.match(line)
            if m:
                types_out.append(f"{m.group(2)} {m.group(1)}:L{idx}")
                continue
            m = _GO_FUNC_RE.match(line)
            if m:
                funcs_out.append(f"fn {m.group(1)}:L{idx}")
        elif ext == ".rs":
            m = _RS_SYM_RE.match(line)
            if m:
                kind, name = m.group(1), m.group(2)
                if kind == "fn":
                    funcs_out.append(f"fn {name}:L{idx}")
                else:
                    types_out.append(f"{kind} {name}:L{idx}")
        elif ext in (".java", ".kt", ".cs"):
            m = _JVM_TYPE_RE.match(line)
            if m:
                types_out.append(f"{m.group(1)} {m.group(2)}:L{idx}")
        elif ext == ".sql":
            m = _SQL_TABLE_RE.match(line)
            if m:
                types_out.append(f"table {m.group(1)}:L{idx}")
        elif ext == ".prisma":
            m = _PRISMA_MODEL_RE.match(line)
            if m:
                types_out.append(f"{m.group(1)} {m.group(2)}:L{idx}")
        elif ext == ".proto":
            m = _PROTO_MSG_RE.match(line)
            if m:
                types_out.append(f"{m.group(1)} {m.group(2)}:L{idx}")
    return types_out if preserve_order else (types_out + funcs_out)[:max_syms]


_QUERY_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")
_QUERY_STOP_WORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "into", "only", "true", "false",
    "none", "return", "def", "class", "import", "please", "check", "file", "files", "code",
})


def _extract_repo_map_query_tokens(query_text: str) -> list[str]:
    if not query_text:
        return []
    seen: list[str] = []
    for m in _QUERY_TOKEN_RE.finditer(query_text[:2000]):
        tok = m.group(0).lower()
        if tok in _QUERY_STOP_WORDS or tok in seen:
            continue
        seen.append(tok)
        if len(seen) >= 12:
            break
    return seen


def _git_dirty_rel_paths(root: Path) -> set[str]:
    """Best-effort fast lookup of modified/untracked relative POSIX paths (<= 150ms)."""
    try:
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            ["git", "--no-optional-locks", "-c", "core.quotepath=false", "status", "--porcelain"],
            cwd=str(root),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=0.15,
            **kwargs,
        )
        if proc.returncode != 0:
            return set()
        dirty: set[str] = set()
        for raw in (proc.stdout or "").splitlines():
            if len(raw) < 4:
                continue
            path_part = raw[3:].strip()
            if " -> " in path_part:
                path_part = path_part.split(" -> ", 1)[1].strip()
            path_part = path_part.strip('"').replace("\\", "/").lstrip("./")
            if path_part:
                dirty.add(path_part.lower())
        return dirty
    except Exception:
        return set()


def _build_repo_symbol_map(
    project_root: Path | None,
    *,
    max_chars: int = 3400,
    max_files: int = 80,
    budget_sec: float = 0.4,
    focus_files: list[str] | None = None,
    query_text: str = "",
) -> str:
    """Build a compact on-the-fly directory & top-level symbol outline (0 tokens, no disk writes).

    Provides structure and data-model/function line anchors without blocking any directory,
    so downstream engines (Codex / AGY) can decide for themselves which files to skip or read.
    """
    if project_root is None:
        return ""
    try:
        root = Path(project_root).resolve()
        if not root.is_dir():
            return ""
    except OSError:
        return ""

    deadline = time.monotonic() + max(0.05, float(budget_sec))
    dir_counts: dict[str, int] = {}
    code_files: list[tuple[int, str, Path]] = []

    focus_exact: set[str] = set()
    focus_dirs: set[str] = set()
    for raw_f in (focus_files or []):
        norm = str(raw_f or "").strip().replace("\\", "/").lstrip("./").lower()
        if not norm:
            continue
        focus_exact.add(norm)
        if "/" in norm:
            focus_dirs.add(norm.rsplit("/", 1)[0])
    query_tokens = _extract_repo_map_query_tokens(query_text)
    dirty_paths = _git_dirty_rel_paths(root) if (focus_exact or query_tokens) else set()

    try:
        for cur_dir, dirs, files in os.walk(root, topdown=True):
            if time.monotonic() > deadline:
                break
            cur_path = Path(cur_dir)
            try:
                rel_dir = cur_path.relative_to(root)
            except ValueError:
                continue
            depth = len(rel_dir.parts)
            dirs[:] = sorted(
                d
                for d in dirs
                if d not in _REPO_MAP_SKIP_DIRS
                and not d.startswith((".tmp", "tmp_"))
                and depth < 5
            )
            top_bucket = rel_dir.parts[0] + "/" if rel_dir.parts else "./"
            for fn in sorted(files):
                if fn.startswith(".") and fn not in (".env.example",):
                    continue
                if fn.endswith((".min.js", ".min.css", ".map")):
                    continue
                dir_counts[top_bucket] = dir_counts.get(top_bucket, 0) + 1
                ext = Path(fn).suffix.lower()
                if ext not in _REPO_MAP_CODE_EXTS:
                    continue
                fp = cur_path / fn
                rel_posix = (rel_dir / fn).as_posix() if rel_dir.parts else fn
                low = rel_posix.lower()
                stem = Path(fn).stem.lower()
                is_test = (
                    "/tests/" in f"/{low}"
                    or "/test/" in f"/{low}"
                    or fn.lower().startswith("test_")
                    or ".test." in fn.lower()
                    or ".spec." in fn.lower()
                )
                is_schema = any(k in low for k in ("schema", "model", "types", "config", "common", "state", "db"))
                score = -50 if is_test else (20 if is_schema else 10)
                if low in focus_exact or fn.lower() in focus_exact:
                    score += 1000
                elif "/" in low and low.rsplit("/", 1)[0] in focus_dirs:
                    score += 250
                if low in dirty_paths:
                    score += 150
                for tok in query_tokens:
                    if tok in stem:
                        score += 140
                    elif tok in low:
                        score += 80
                code_files.append((-score, rel_posix, fp))
    except OSError:
        return ""

    if not dir_counts and not code_files:
        return ""

    code_files.sort(key=lambda item: (item[0], item[1]))
    out_lines: list[str] = [
        "- Project structure & symbol outline (auto-generated on-the-fly; map only — read any file you judge relevant):"
    ]
    if dir_counts:
        top_dirs = sorted(dir_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:14]
        out_lines.append("  - Layout: " + ", ".join(f"{k} ({v})" for k, v in top_dirs))

    used_chars = sum(len(l) + 1 for l in out_lines)
    included = 0
    total_candidates = len(code_files)

    from ..workspace_index import get_shared_workspace_index

    shared_index = get_shared_workspace_index()
    for _prio, rel_posix, fp in code_files[:max_files]:
        if time.monotonic() > deadline:
            break
        try:
            st = fp.stat()
            if st.st_size <= 0 or st.st_size > _HYGIENE_MAP_MAX_BYTES:
                continue
            text, _digest, _lines = shared_index.get_or_read(fp, _HYGIENE_MAP_MAX_BYTES, _read_hygiene_text)
        except (OSError, ValueError):
            continue
        ext = fp.suffix.lower()
        syms, _trunc, _err = shared_index.get_or_outline(
            fp, text, f"repo_map:{ext}", 8, _extract_repo_map_outline,
        )
        if not syms:
            continue
        entry = f"  - {rel_posix}: {', '.join(syms)}"
        if used_chars + len(entry) + 1 > max_chars - 40:
            break
        out_lines.append(entry)
        used_chars += len(entry) + 1
        included += 1

    omitted = max(0, total_candidates - included)
    if omitted > 0 and included > 0:
        out_lines.append(f"  - ... (+{omitted} more source files not listed)")
    if len(out_lines) <= 1:
        return ""
    return "\n".join(out_lines)


_MAX_PROMPT_FOCUS_FILES = 24
_MAX_PROMPT_ANCHORS = 32
_GW_READ_ITEMS_LIMIT = 24


def _format_focus_files(target_files: list[str] | None, *, limit: int = _MAX_PROMPT_FOCUS_FILES) -> str:
    cleaned = [s for f in (target_files or []) if (s := str(f or "").strip())]
    if not cleaned:
        return ""
    if len(cleaned) > limit:
        return ", ".join(cleaned[:limit]) + f" (+{len(cleaned) - limit} more)"
    return ", ".join(cleaned)


def _format_anchor_lines(anchors: list[dict[str, Any]] | None, *, limit: int = _MAX_PROMPT_ANCHORS) -> list[str]:
    if not anchors:
        return []
    out: list[str] = []
    for a in anchors:
        if not isinstance(a, dict):
            continue
        ap = str(a.get("path") or "").strip()
        if not ap:
            continue
        al = re.sub(r"^#?L", "", str(a.get("lines") or "").strip(), flags=re.IGNORECASE)
        if not al:
            sl = a.get("start_line")
            el = a.get("end_line")
            if isinstance(sl, int) and not isinstance(sl, bool) and sl > 0:
                valid_el = isinstance(el, int) and not isinstance(el, bool) and el >= sl
                al = f"{sl}-{el}" if valid_el else str(sl)
        an = str(a.get("note") or "").strip()
        out.append(f"  - {ap}{('#L' + al) if al else ''}{(': ' + an) if an else ''}")
    if len(out) > limit:
        omitted = len(out) - limit
        return out[:limit] + [f"  - ... (+{omitted} more anchors)"]
    return out


def _build_gw_read_items(
    anchors: list[dict[str, Any]] | None,
    target_files: list[str] | None,
    *,
    limit: int = _GW_READ_ITEMS_LIMIT,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    seen: set[tuple[str, int, int]] = set()
    anchor_paths: set[str] = set()
    for a in (anchors or []):
        if len(items) >= limit:
            break
        if not isinstance(a, dict):
            continue
        ap = str(a.get("path") or "").strip()
        if not ap:
            continue
        anchor_paths.add(ap.lower())
        start_line, max_lines = 1, 120
        al = re.sub(r"^#?L", "", str(a.get("lines") or "").strip(), flags=re.IGNORECASE)
        if al:
            m = re.fullmatch(r"(\d+)(?:\s*[-–:]\s*#?L?(\d+))?", al)
            if m:
                s = int(m.group(1))
                if s > 0:
                    e = int(m.group(2)) if m.group(2) else (s + 39)
                    start_line = s
                    max_lines = max(1, min(200, (e - s + 1) if e >= s else 40))
        else:
            sl = a.get("start_line")
            el = a.get("end_line")
            if isinstance(sl, int) and not isinstance(sl, bool) and sl > 0:
                start_line = sl
                if isinstance(el, int) and not isinstance(el, bool) and el >= sl:
                    max_lines = max(1, min(200, el - sl + 1))
                else:
                    max_lines = 40
        key = (ap, start_line, max_lines)
        if key not in seen:
            seen.add(key)
            items.append({"path": ap, "start_line": start_line, "max_lines": max_lines})
    for raw in (target_files or []):
        if len(items) >= limit:
            break
        ap = str(raw or "").strip()
        if not ap or ap.lower() in anchor_paths:
            continue
        key = (ap, 1, 120)
        if key not in seen:
            seen.add(key)
            items.append({"path": ap, "start_line": 1, "max_lines": 120})
    return items


def _build_gemini_web_prefix(
    *,
    target_files: list[str] | None,
    anchors: list[dict[str, Any]] | None,
    is_followup: bool,
    project_root: Path | None,
    project_name: str,
) -> str:
    scoped = _format_focus_files(target_files)
    anchor_lines = _format_anchor_lines(anchors)
    proj_label = str(project_name or (project_root.name if project_root is not None else "")).strip()
    if not scoped and not anchor_lines and not proj_label:
        return ""
    gw_lines = ["@Gemini Bridge"]
    if proj_label:
        gw_lines.append(f"项目：{proj_label}")
    if scoped:
        gw_lines.append(f"关注文件：{scoped}")
    if anchor_lines:
        gw_lines.append("目标文件与行号：")
        gw_lines.extend(anchor_lines)
    read_items = _build_gw_read_items(anchors, target_files)
    read_items_json = json.dumps(read_items, ensure_ascii=False, separators=(",", ":")) if read_items else ""
    proj_arg = f"project={json.dumps(proj_label, ensure_ascii=False)}, " if proj_label else ""
    if not is_followup and (scoped or anchor_lines):
        repo_hint = str(project_root) if project_root is not None else "."
        inspect_call = (
            f"project_inspect({proj_arg}read_items={read_items_json})"
            if read_items_json
            else f"project_inspect({proj_arg}read_items=... / read_symbols=...)"
        )
        gw_lines.append(
            f'工具快路径（一次探完，禁止先调 file_access_scope）：首轮同一轮并行调用 '
            f'git_read(action="diff", repo_path="{repo_hint}") 与 {inspect_call} '
            "一次性拿齐改动与全部锚点代码，禁止按文件拆分多次零散读取；仅当发现锚点外缺少关键调用方时再补 1 次 project_inspect。"
        )
    elif is_followup:
        repo_hint = str(project_root) if project_root is not None else "."
        inspect_call = (
            f"project_inspect({proj_arg}read_items={read_items_json})"
            if read_items_json
            else (f"project_inspect({proj_arg.rstrip(', ')})" if proj_arg else "project_inspect")
        )
        gw_lines.append(
            f'续聊复核（禁止调 file_access_scope）：请同一轮并行调用 '
            f'git_read(action="diff", repo_path="{repo_hint}") 与 {inspect_call} 查看最新代码，勿凭记忆拒答。'
        )
    return "\n".join(gw_lines) + "\n\n"


def _build_followup_prefix(
    *,
    readonly: bool,
    has_verify_cmd: bool,
    verify_cmds: list[str] | None,
    target_files: list[str] | None,
    anchors: list[dict[str, Any]] | None,
) -> str:
    lines: list[str] = []
    if not readonly:
        if has_verify_cmd or verify_cmds:
            lines.append(
                "- Verification reminder: Host will re-run `verify_cmds` automatically at zero token cost after this turn. Do NOT run `unittest`, `pytest`, full test/build suites, or disk-writing typecheckers yourself; keep fixes minimal on failing anchors, prefer no-disk-write syntax checks and targeted `git diff --check`, and report any sandbox `EPERM`/missing-venv blocker under `Unverified Gaps`."
            )
        else:
            lines.append(
                "- Verification reminder: Host verification is not configured. Run targeted syntax checks, relevant tests, and `git diff --check` as needed, and report any sandbox `EPERM`/missing-venv blocker under `Unverified Gaps`."
            )
    scoped = _format_focus_files(target_files)
    if scoped:
        lines.append(f"- Focus files: {scoped}")
    anchor_lines = _format_anchor_lines(anchors)
    if anchor_lines:
        lines.append("- Target anchors (read these directly instead of rescanning):")
        lines.extend(anchor_lines)
    if not lines:
        return ""
    return "[Bridge Follow-Up Scope]\n" + "\n".join(lines) + "\n\n"


def build_hygiene_prefix(
    *,
    readonly: bool,
    has_verify_cmd: bool = False,
    target_files: list[str] | None = None,
    anchors: list[dict[str, Any]] | None = None,
    verify_cmds: list[str] | None = None,
    engine: str = "",
    is_followup: bool = False,
    project_root: Path | None = None,
    compact_prompt: bool = True,
    inject_repo_map: bool = False,
    project_name: str = "",
    query_text: str = "",
) -> str:
    eng_norm = str(engine or "").strip().lower()
    if eng_norm == "copilot_web":
        return ""
    if eng_norm in ("gemini_web", "gemini_web_2"):
        return _build_gemini_web_prefix(
            target_files=target_files,
            anchors=anchors,
            is_followup=is_followup,
            project_root=project_root,
            project_name=project_name,
        )

    if is_followup:
        return _build_followup_prefix(
            readonly=readonly,
            has_verify_cmd=has_verify_cmd,
            verify_cmds=verify_cmds,
            target_files=target_files,
            anchors=anchors,
        )

    env_info = probe_local_env()
    lines = ["[Bridge Execution Constraints]"]
    if env_info.get("platform") == "nt":
        if env_info.get("pwshAvailable"):
            lines.append(
                "- Environment: Windows. Always use UTF-8 encoding. PowerShell 7 (`pwsh`) is installed and supports `&&` and `||` via `pwsh -NoProfile -Command ...`; if the active default shell is still Windows PowerShell 5.1, avoid `&&` and `||` (use `;` with `$LASTEXITCODE` checks or separate commands), use `Get-Content -Encoding UTF8 <file> | Select-Object -Skip <N> -First <M>` for line slices, and avoid ConstrainedLanguage .NET static calls like `[Math]::Min`."
            )
        else:
            lines.append(
                "- Environment: Windows. Always use UTF-8 encoding. In Windows PowerShell 5.1, avoid `&&` and `||` (use `;` with `$LASTEXITCODE` checks or separate commands), use `Get-Content -Encoding UTF8 <file> | Select-Object -Skip <N> -First <M>` for line slices, and avoid ConstrainedLanguage .NET static calls like `[Math]::Min`."
            )
    if not env_info.get("rgAvailable"):
        lines.append("- `rg` (ripgrep) is NOT installed. Do NOT run `rg`; use `git grep`, Python, or PowerShell `Select-String` instead.")
    elif env_info.get("platform") == "nt":
        lines.append("- If a shell command (such as `rg`) fails with CommandNotFoundException inside the Windows sandbox, switch immediately to `Select-String`, `git grep`, or Python instead of retrying the missing command.")
    lines.append(
        "- Sandbox browser restriction: Do NOT launch Chrome, Edge, Playwright, Puppeteer, or other GUI browser processes inside this CLI sandbox (nested GPU/sandbox processes fail with STATUS_ACCESS_DENIED); leave live browser/WebView2 verification to the host side."
    )
    has_scope = bool(anchors or target_files)
    if readonly:
        if compact_prompt:
            lines.append(
                "- Mode: READ-ONLY analysis/review. Do NOT modify any workspace files and do NOT run disk-writing build, typecheck, or test commands (avoids EPERM). Output high-density structured findings directly: group by severity (`P0` / `P1`), format each item as `file:line — root cause — concrete fix`, omit filler intros/outros and large verbatim code dumps, and keep the final report concise (~2500-3200 chars)."
            )
        else:
            lines.append(
                "- Mode: READ-ONLY analysis/review. Do NOT modify any workspace files and do NOT run disk-writing build, typecheck, or test commands (avoids EPERM). Output thorough, well-grounded structured findings with exact `file:line` references, root causes, and concrete fixes."
            )
        if eng_norm == "agy":
            agy_rule = (
                "- AGY Headless Read-Only Rule: External MCP tools and Bash/PowerShell shell commands are auto-denied in headless read-only mode. "
                "Do NOT invoke any MCP tool or shell command, do NOT read any path outside the workspace root, and ignore any user-level plugin rule recommending external MCP tools; "
                "use ONLY AGY native read-only file/search tools."
            )
            if compact_prompt:
                agy_rule += " Batch parallel targeted slices (<= 200 lines for pinpoint slices or 400-800 lines for contiguous sections) instead of dumping 1000+ line files whole."
            lines.append(agy_rule)
        elif eng_norm == "codex" and compact_prompt:
            lines.append(
                "- Codex Read-Only Batching Rule: Avoid issuing dozens of tiny sequential shell calls. Start with `git diff` / `git grep` to locate symbols, then batch 2-4 targeted file slices (<= 120 lines per slice) into a single shell/Python command per turn to keep tool-call count low and cache reuse high."
            )
        if compact_prompt:
            if has_scope:
                lines.append(
                    "- Scoped read budget: Focus directly on the provided anchors/files and read matched slices (<= 200 lines each) before widening scope."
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
            cmd_preview = "; ".join(str(c).strip()[:100] for c in (verify_cmds or [])[:3] if str(c).strip())
            plan_hint = f" ({cmd_preview})" if cmd_preview else ""
            lines.append(
                f"- Host verification plan: Bridge will run `verify_cmds` locally at zero token cost with the host venv right after your turn{plan_hint}. Do NOT run `unittest`, `pytest`, full test/build suites, or disk-writing typecheckers yourself."
            )
            lines.append(
                "- Optional self-check: After edits, prefer no-disk-write syntax validation (e.g. Python in-memory `ast.parse`/`compile` instead of `py_compile` to avoid `.pyc` EPERM, or `node --check`) and targeted `git diff --check -- <files>`."
            )
        else:
            lines.append(
                "- Host verification plan: Not configured for this turn. Run no-disk-write syntax validation, targeted `git diff --check -- <files>`, and targeted relevant tests (avoid unbounded full-repo suites), and note 'host verification not configured' in your summary."
            )
        lines.append(
            "- Sandbox blocker circuit-breaker: If any edit or self-check hits `EPERM`, `Access Denied`, missing venv/interpreter, or tool restriction, do NOT run `pip`/`npm install`, retry alternative paths, or mutate upstream contracts to work around it; stop immediately and report the exact blocker under `Unverified Gaps`."
        )
        if eng_norm == "codex":
            lines.append(
                "- Codex edit discipline: Verify exit-code propagation, Windows quoting/paths, and avoid implicit disk writes."
            )
        elif eng_norm == "agy":
            lines.append(
                "- AGY edit discipline: Double-check cross-file imports and symbol definitions before finishing."
            )
    if project_root is not None:
        injected_map = False
        if inject_repo_map:
            focus_list = [str(f).strip() for f in (target_files or []) if str(f or "").strip()]
            for a in (anchors or []):
                if isinstance(a, dict) and str(a.get("path") or "").strip():
                    focus_list.append(str(a["path"]).strip())
            repo_map = _build_repo_symbol_map(
                project_root,
                focus_files=focus_list or None,
                query_text=query_text,
            )
            if repo_map:
                lines.append(repo_map)
                injected_map = True
        if not injected_map and not anchors:
            snap_line = _build_workspace_snapshot(project_root)
            if snap_line:
                lines.append(snap_line)
    scoped = _format_focus_files(target_files)
    if scoped:
        lines.append(f"- Focus files: {scoped}")
    anchor_lines = _format_anchor_lines(anchors)
    if anchor_lines:
        lines.append("- Target anchors (read these directly instead of rescanning):")
        lines.extend(anchor_lines)
    return "\n".join(lines) + "\n\n"



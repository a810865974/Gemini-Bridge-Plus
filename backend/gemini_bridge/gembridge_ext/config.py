"""Minimal config shim for verbatim GemBridge mcp_hub.py & mcp_discovery.py."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import threading

from ..settings import read_json, state_dir, write_json
from . import ai_reviewer

TOKEN_POLICY_FILENAME = "token_policy.json"
DEFAULT_TOKEN_POLICY: dict[str, bool] = {
    "enabled": False,
    "engineL0Distill": True,
    "commandAutoCompact": True,
    "inspectCompactLimits": True,
    "flashLogDistill": True,
    "hudChatSummary": True,
    "hudCardTitle": True,
    "diffSemanticDigest": True,
}
FLASH_DEPENDENT_FEATURES = frozenset({"flashLogDistill", "hudChatSummary", "hudCardTitle", "diffSemanticDigest"})
_TOKEN_POLICY_LOCK = threading.RLock()
_TOKEN_POLICY_CACHE: dict[str, tuple[tuple[int, int] | None, dict[str, bool]]] = {}


def get_token_policy(directory: Path | None = None) -> dict[str, bool]:
    """Load persisted token-saving / compression policy (defaults to precision-first: enabled=False)."""
    base = (directory if directory is not None else state_dir()).resolve()
    p = base / TOKEN_POLICY_FILENAME
    key = str(p)
    with _TOKEN_POLICY_LOCK:
        sig_ok = True
        try:
            st = p.stat()
            sig: tuple[int, int] | None = (st.st_mtime_ns, st.st_size)
        except FileNotFoundError:
            sig = None
        except OSError:
            sig = None
            sig_ok = False
        cached = _TOKEN_POLICY_CACHE.get(key) if sig_ok else None
        if cached is not None and cached[0] == sig:
            return copy.deepcopy(cached[1])
        parse_ok = True
        if sig is None and sig_ok:
            raw: object = {}
        else:
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = {}
                parse_ok = False
        out = dict(DEFAULT_TOKEN_POLICY)
        if isinstance(raw, dict):
            for k in DEFAULT_TOKEN_POLICY:
                if k in raw:
                    out[k] = bool(raw[k])
        if sig_ok and parse_ok:
            _TOKEN_POLICY_CACHE[key] = (sig, out)
        return copy.deepcopy(out)


def save_token_policy(directory: Path | None, patch: dict[str, object]) -> dict[str, bool | list[str]]:
    """Persist partial or full updates to the token-saving policy."""
    base = (directory if directory is not None else state_dir()).resolve()
    with _TOKEN_POLICY_LOCK:
        cur = get_token_policy(base)
        blocked = []
        if isinstance(patch, dict):
            requested = [k for k in DEFAULT_TOKEN_POLICY if k in FLASH_DEPENDENT_FEATURES and patch.get(k)]
            if requested and not ai_reviewer.is_config_verified(ai_reviewer.load_review_config(base))[0]:
                blocked = requested
            for k in DEFAULT_TOKEN_POLICY:
                if k in patch and k not in blocked:
                    cur[k] = bool(patch[k])
        p = base / TOKEN_POLICY_FILENAME
        p.parent.mkdir(parents=True, exist_ok=True)
        write_json(p, cur)
        key = str(p)
        try:
            st = p.stat()
            _TOKEN_POLICY_CACHE[key] = ((st.st_mtime_ns, st.st_size), dict(cur))
        except OSError:
            _TOKEN_POLICY_CACHE.pop(key, None)
        if blocked:
            return {**cur, "blockedByModelGate": blocked}
        return cur


def is_token_saving_enabled(feature: str, directory: Path | None = None) -> bool:
    """Check the effective policy for the named feature."""
    if feature in FLASH_DEPENDENT_FEATURES:
        return is_flash_feature_enabled(feature, directory)
    pol = get_token_policy(directory)
    return bool(pol.get("enabled", False) and pol.get(feature, False))


def is_flash_feature_enabled(feature: str, directory: Path | None = None) -> bool:
    if not ai_reviewer.is_flash_model_ready(directory)[0] or feature not in FLASH_DEPENDENT_FEATURES:
        return False
    policy = get_token_policy(directory)
    if feature in ("hudChatSummary", "hudCardTitle"):
        return policy.get(feature, True)
    return policy["enabled"] and policy.get(feature, True)

_SECRET_ANCHORS = (
    "bearer",
    "/mcp/",
    "sk-",
    "ghp_",
    "gho_",
    "ghu_",
    "ghs_",
    "ghr_",
    "github_pat_",
    "aiza",
    "akia",
    "xox",
    "gsk_",
    "eyj",
    "private key",
    "password",
    "passwd",
    "api_key",
    "api-key",
    "apikey",
    "secret",
    "token",
)

_QUOTED_KV_PREFIX_RE = re.compile(
    r'(?ai)(?<![A-Za-z0-9])'
    r'(?P<key>password|passwd|api[_-]?key|secret(?:[_-]?key)?|access[_-]?token|auth[_-]?token|token)'
    r'(?:\\*["\'])?\s*[:=]\s*(?P<slashes>\\*)(?P<quote>["\'])'
)


def _redact_quoted_kv_secrets(text: str) -> str:
    """Deterministically redact quoted credential values across normal, escaped JSON, and truncated inputs."""
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        m = _QUOTED_KV_PREFIX_RE.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        key_low = m.group("key").lower()
        k = len(m.group("slashes"))
        quote = m.group("quote")
        val_start = m.end()
        i = val_start
        val_end = n
        while i < n:
            ch = text[i]
            if ch in ("\r", "\n"):
                val_end = i
                break
            if ch == quote:
                bs = 0
                j = i - 1
                while j >= val_start and text[j] == "\\":
                    bs += 1
                    j -= 1
                if k == 0:
                    if bs % 2 == 0:
                        val_end = i
                        break
                elif k == 1:
                    if bs % 4 == 1:
                        # Escaped-JSON closing \" preceded by 4m literal backslashes
                        val_end = i - 1
                        break
                    if bs % 2 == 0:
                        # Unescaped outer quote terminates enclosing string
                        val_end = i
                        break
                else:
                    if bs == k:
                        val_end = i - k
                        break
                    if bs < k:
                        val_end = i - bs
                        break
            i += 1
        val = text[val_start:val_end]
        min_len = 1 if key_low in ("password", "passwd") else 8
        if len(val) >= min_len and val != "[REDACTED]":
            out.append(text[pos:val_start])
            out.append("[REDACTED]")
            pos = val_end
        else:
            out.append(text[pos:val_start])
            pos = val_start
    return "".join(out)


_SECRET_PATTERNS = (
    # PEM private keys: redact through END when present, or conservatively to end-of-text when truncated.
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----(?:[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----|[\s\S]*)"),
    # Unquoted structured/key-value credentials first so values containing inner token prefixes or special chars are redacted whole.
    # 1) Explicit password/passwd with unquoted values (any non-empty non-delimiter value, allows special chars like !@#$%).
    re.compile(
        r"(?ai)(?<![A-Za-z0-9])(?P<prefix>(?:password|passwd)\s*[:=]\s*)"
        r"(?!\[REDACTED\])[^\s&;,'\"<>`)\]}]+"
    ),
    # 2) Other credential keys with unquoted values (>= 12 non-delimiter chars, allows special chars like !@#$%).
    re.compile(
        r"(?ai)(?<![A-Za-z0-9])(?P<prefix>(?:api[_-]?key|secret(?:[_-]?key)?|access[_-]?token|auth[_-]?token|token)\s*[:=]\s*)"
        r"(?!\[REDACTED\])[^\s&;,'\"<>`)\]}]{12,}"
    ),
    # Bearer & URL /mcp/ tokens.
    re.compile(r"(?ai)(?<![A-Za-z0-9])(?P<prefix>Bearer\s+)[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(r"(?P<prefix>/mcp/)[A-Za-z0-9._~-]{8,}"),
    # Standalone high-confidence token prefixes (allow '-' and '_' separators while blocking mid-word false positives).
    re.compile(r"(?<![a-z0-9])sk-(?:ant-|proj-)[A-Za-z0-9_-]{16,}(?![A-Za-z0-9_-])"),
    re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}(?![A-Za-z0-9_-])"),
    re.compile(r"(?<![a-z0-9])gh[pousr]_[A-Za-z0-9]{20,}(?![A-Za-z0-9])"),
    re.compile(r"(?<![a-z0-9])github_pat_[A-Za-z0-9_]{20,}(?![A-Za-z0-9_])"),
    re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{20,}(?![A-Za-z0-9_-])"),
    re.compile(r"(?<![A-Za-z0-9])AKIA[0-9A-Z]{16}(?![A-Za-z0-9])"),
    re.compile(r"(?<![a-z0-9])xox[baprs]-[A-Za-z0-9-]{10,}(?![A-Za-z0-9-])"),
    re.compile(r"(?<![a-z0-9])gsk_[A-Za-z0-9_-]{20,}(?![A-Za-z0-9_-])"),
    re.compile(r"(?<![A-Za-z0-9])eyJ[A-Za-z0-9_-]{10,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}(?![A-Za-z0-9_-])"),
)


def resolve_home() -> Path:
    """Store GemBridge Hub config (mcp_hub.json) inside Gemini-Bridge state_dir."""
    d = state_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def is_hardlinked_file(path: Path) -> bool:
    """Return True if path is a regular file with multiple hard links (real NTFS st_nlink on Windows)."""
    try:
        st = os.stat(path, follow_symlinks=False)
        return bool(stat.S_ISREG(st.st_mode) and st.st_nlink > 1)
    except OSError:
        return False


_WIN_REPARSE_NAME_SURROGATE_BIT = 0x20000000


def is_name_surrogate_reparse_stat(st: os.stat_result) -> bool:
    """Return True if a Windows stat_result is a name-surrogate reparse point (symlink/junction/WSL link).

    Allows benign non-surrogate reparse points such as OneDrive Files On-Demand (0x9000xxxx)
    and CompactOS WOF (0x80000017), while failing closed when FILE_ATTRIBUTE_REPARSE_POINT is set
    but st_reparse_tag is 0/unavailable.
    """
    reparse_attr = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    attrs = getattr(st, "st_file_attributes", 0)
    tag = getattr(st, "st_reparse_tag", 0)
    if tag:
        return bool(tag & _WIN_REPARSE_NAME_SURROGATE_BIT)
    if attrs & reparse_attr:
        return True
    return False


def is_link_or_junction(path: Path, *, check_hardlink: bool = False) -> bool:
    """Detect POSIX symlinks, Windows symlinks / NTFS junctions, and optionally hardlinked regular files."""
    try:
        if path.is_symlink():
            return True
        if os.name == "nt":
            st = os.lstat(path)
            if is_name_surrogate_reparse_stat(st):
                return True
        if check_hardlink and is_hardlinked_file(path):
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return False


_OWNER_ONLY_DIRS: set[str] = set()


def get(key: str, default=None):
    """Compatibility config getter for upstream GemBridge modules."""
    return default


def is_owner_only_dir_cached(path: Path) -> bool:
    """Return True if path was already tightened in this process."""
    try:
        return str(path.resolve()) in _OWNER_ONLY_DIRS
    except OSError:
        return False


def tighten_file_acl(
    path: Path,
    *,
    is_dir: bool = False,
    skip_if_parent_inherited: bool = False,
) -> tuple[bool, str]:
    """Restrict file/dir permissions to the current user (best-effort)."""
    try:
        if os.name != "nt":
            os.chmod(path, 0o700 if is_dir else 0o600)
            return True, ""
        if skip_if_parent_inherited and not is_dir and is_owner_only_dir_cached(path.parent):
            return True, ""
        user = os.environ.get("USERNAME") or ""
        if not user:
            return True, ""
        perm = f"{user}:(OI)(CI)F" if is_dir else f"{user}:F"
        res = subprocess.run(
            ["icacls", str(path), "/inheritance:r", "/grant:r", perm],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0:
            return False, (res.stderr or "").strip()
        if is_dir:
            try:
                _OWNER_ONLY_DIRS.add(str(path.resolve()))
            except OSError:
                pass
        return True, ""
    except Exception as exc:
        return False, str(exc)


def _replace_secret(match: re.Match[str]) -> str:
    prefix = match.groupdict().get("prefix")
    return f"{prefix}[REDACTED]" if prefix else "[REDACTED]"


def redact_secrets(text: str) -> str:
    """Mask common bearer tokens, API keys, credentials, JWTs, Secret URLs, and PEM blocks."""
    if not text:
        return text
    low = text.lower()
    if not any(anchor in low for anchor in _SECRET_ANCHORS):
        return text
    out = _redact_quoted_kv_secrets(text)
    for pat in _SECRET_PATTERNS:
        out = pat.sub(_replace_secret, out)
    return out

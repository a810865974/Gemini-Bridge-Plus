"""Per-workspace cross-session progress memory stored outside project repositories.

Zero external dependencies (Python 3.11+ stdlib only).
"""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import re
import threading
import time
from typing import Any

from ..settings import state_dir

MAX_MEMORY_BYTES = 32 * 1024  # 32 KiB per workspace
_LOCK = threading.Lock()

SECTIONS: tuple[str, ...] = (
    "目标",
    "已定决策",
    "已改文件",
    "下一步",
    "未决问题",
)

_SECTION_ALIASES: dict[str, str] = {
    "目标": "目标",
    "goal": "目标",
    "goals": "目标",
    "objective": "目标",
    "已定决策": "已定决策",
    "决策": "已定决策",
    "decision": "已定决策",
    "decisions": "已定决策",
    "已改文件": "已改文件",
    "文件": "已改文件",
    "file": "已改文件",
    "files": "已改文件",
    "changed_files": "已改文件",
    "下一步": "下一步",
    "next": "下一步",
    "next_step": "下一步",
    "next_steps": "下一步",
    "todo": "下一步",
    "未决问题": "未决问题",
    "问题": "未决问题",
    "open_question": "未决问题",
    "open_questions": "未决问题",
    "questions": "未决问题",
    "blockers": "未决问题",
}

_SECRET_REJECT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{16,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:password|passwd|api[_-]?key|secret[_-]?key|access[_-]?token)\s*[:=]\s*['\"]?[A-Za-z0-9._~+/=-]{12,}"),
)


def normalize_section(name: str) -> str:
    key = str(name or "").strip().lower()
    if key in _SECTION_ALIASES:
        return _SECTION_ALIASES[key]
    raise ValueError(f"不支持的分节名 '{name}'。可选分节：{', '.join(SECTIONS)}")


def _contains_secret(text: str) -> bool:
    for pat in _SECRET_REJECT_PATTERNS:
        if pat.search(text):
            return True
    return False


def _workspace_key(workspace_root: Path | str) -> str:
    norm = str(Path(workspace_root).resolve()).lower()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]


def _parse_sections(raw: str) -> dict[str, str]:
    data: dict[str, str] = {s: "" for s in SECTIONS}
    current: str | None = None
    buf: list[str] = []

    def flush() -> None:
        if current is not None:
            data[current] = "\n".join(buf).strip()

    for line in raw.replace("\r\n", "\n").split("\n"):
        if line.startswith("## "):
            flush()
            heading = line[3:].strip()
            current = _SECTION_ALIASES.get(heading.lower())
            buf = []
        elif current is not None:
            buf.append(line)
    flush()
    return data


def compact_memory(result):
    """Keep Markdown verbatim. Slice indices are half-open Unicode code points."""
    raw = result.get("markdown")
    if not raw or result.get("sections") != _parse_sections(raw):
        return result
    spans = {}
    for key, body in result["sections"].items():
        heading = f"## {key}\n"
        start = raw.find(heading)
        offset = raw.find(body, start + len(heading))
        if start < 0 or offset < 0:
            return result
        spans[key] = [offset, offset + len(body)]
    return {**{k: v for k, v in result.items() if k != "sections"}, "sectionSlices": spans}


def _render_markdown(workspace_root: Path | str, sections: dict[str, str]) -> str:
    ts = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    lines = [
        "# Workspace Memory",
        f"- Workspace: `{Path(workspace_root).resolve()}`",
        f"- Updated: `{ts}`",
        "",
    ]
    for sec in SECTIONS:
        lines.append(f"## {sec}")
        body = (sections.get(sec) or "").strip()
        lines.append(body if body else "（暂无）")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def _append_markdown(raw: str, section: str, text: str) -> str:
    if not text:
        return raw
    newline = "\r\n" if "\r\n" in raw else "\n"
    text = text.replace("\r\n", "\n").replace("\n", newline)
    headings = list(re.finditer(r"(?m)^## ([^\r\n]+)", raw))
    for i in range(len(headings) - 1, -1, -1):
        heading = headings[i]
        if _SECTION_ALIASES.get(heading[1].strip().lower()) != section:
            continue
        end = headings[i + 1].start() if i + 1 < len(headings) else len(raw)
        if raw[heading.end():end].strip() == "（暂无）":
            return raw[:heading.end()] + newline + text + newline * 2 + raw[end:]
        separator = newline if raw[:end].endswith(newline) else newline * 2
        return raw[:end] + separator + text + newline * 2 + raw[end:]
    return raw + newline * 2 + f"## {section}" + newline + text + newline


@contextmanager
def _memory_write_lock(path: Path):
    # Desktop native operations and the MCP service can update the same file.
    path.parent.mkdir(parents=True, exist_ok=True)
    with _LOCK, path.with_suffix(".lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


class WorkspaceMemoryStore:
    """Stores per-workspace structured progress Markdown under <state_dir>/workspace_memory/."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = (root if root is not None else state_dir() / "workspace_memory").resolve()

    def _memory_path(self, workspace_root: Path | str) -> Path:
        return self.root / _workspace_key(workspace_root) / "memory.md"

    def read(self, workspace_root: Path | str) -> dict[str, Any]:
        path = self._memory_path(workspace_root)
        if not path.is_file():
            return {
                "exists": False,
                "workspace": str(Path(workspace_root).resolve()),
                "sections": {s: "" for s in SECTIONS},
                "markdown": "",
            }
        raw = path.read_text(encoding="utf-8", errors="replace")
        return {
            "exists": True,
            "workspace": str(Path(workspace_root).resolve()),
            "path": str(path),
            "bytes": len(raw.encode("utf-8")),
            "sections": _parse_sections(raw),
            "markdown": raw,
        }

    def update(
        self,
        workspace_root: Path | str,
        section: str,
        content: str,
        *,
        mode: str = "replace",
    ) -> dict[str, Any]:
        sec = normalize_section(section)
        text = str(content or "").strip()
        if _contains_secret(text):
            raise ValueError("检测到疑似密码、Token、API Key 或私钥内容，已拒绝写入项目进度记忆。")
        op_mode = str(mode or "replace").strip().lower()
        if op_mode not in ("replace", "append"):
            raise ValueError("mode 必须为 'replace' 或 'append'。")

        path = self._memory_path(workspace_root)
        with _memory_write_lock(path):
            raw = path.read_bytes().decode("utf-8", errors="replace") if path.is_file() else ""
            if op_mode == "append" and raw:
                rendered = _append_markdown(raw, sec, text)
            else:
                sections = _parse_sections(raw)
                sections[sec] = text
                rendered = _render_markdown(workspace_root, sections)
            encoded = rendered.encode("utf-8")
            if len(encoded) > MAX_MEMORY_BYTES:
                raise ValueError(f"工作区进度记忆超过 {MAX_MEMORY_BYTES // 1024} KiB 上限，请先精简后再写入。")

            if path.is_file():
                try:
                    bak = path.with_suffix(".md.bak")
                    bak.write_bytes(path.read_bytes())
                except OSError:
                    pass
            tmp = path.parent / f".memory.{os.getpid()}.tmp"
            tmp.write_bytes(encoded)
            os.replace(tmp, path)

        return {
            "ok": True,
            "workspace": str(Path(workspace_root).resolve()),
            "section": sec,
            "mode": op_mode,
            "bytes": len(encoded),
            "path": str(path),
        }

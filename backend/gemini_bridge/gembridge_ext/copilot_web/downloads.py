"""Read-only CDP blob attachment extractor for Microsoft Copilot Web replies."""
from __future__ import annotations

import base64
import logging
import re
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_MAX_FILES = 5
DEFAULT_MAX_BYTES_PER_FILE = 10 * 1024 * 1024
DEFAULT_MAX_TOTAL_BYTES = 20 * 1024 * 1024
DEFAULT_INLINE_TEXT_LIMIT = 32 * 1024

_INLINE_TEXT_EXTS = frozenset({
    ".patch", ".diff", ".txt", ".md", ".json", ".py", ".js", ".ts", ".mjs", ".cjs",
    ".css", ".html", ".csv", ".yml", ".yaml", ".toml", ".xml", ".log", ".sh", ".ps1",
})
_WIN_RESERVED_STEMS = frozenset({
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
})
_DOWNLOAD_PREFIX_RE = re.compile(r"^(?:下载|download)\s+", re.IGNORECASE)
_UNSAFE_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')

_EXTRACT_BLOB_DOWNLOADS_FN_JS = r"""
async (maxFiles, maxPerFile, maxTotal) => {
  const vis = el => {
    if (!el || !el.getBoundingClientRect) return false;
    const r = el.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false;
    const s = getComputedStyle(el);
    return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0';
  };
  const msgs = [...document.querySelectorAll('[data-testid="copilot-message-div"], .fai-CopilotMessage[role="article"]')].filter(vis);
  const last = msgs.length ? msgs[msgs.length - 1] : null;
  if (!last) return [];
  const anchors = [...last.querySelectorAll('a[download][href^="blob:"]')];
  const seen = new Set();
  const out = [];
  let total = 0;
  for (const a of anchors) {
    if (out.length >= maxFiles) break;
    if (a.getAttribute('data-testid') === 'fl-link' || a.classList.contains('sef-entity-link')) continue;
    const href = String(a.getAttribute('href') || '').trim();
    if (!href || !href.startsWith('blob:') || seen.has(href)) continue;
    seen.add(href);
    const rawName = String(a.getAttribute('download') || a.innerText || a.textContent || '').trim();
    try {
      const resp = await fetch(href);
      if (!resp.ok) {
        out.push({ ok: false, name: rawName, skipped: 'fetch_status_' + resp.status, size: 0 });
        continue;
      }
      const buf = await resp.arrayBuffer();
      const size = buf.byteLength;
      if (size > maxPerFile || (total + size) > maxTotal) {
        out.push({ ok: false, name: rawName, skipped: 'too_large', size });
        continue;
      }
      total += size;
      const bytes = new Uint8Array(buf);
      let bin = '';
      const chunk = 32768;
      for (let i = 0; i < bytes.length; i += chunk) {
        bin += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
      }
      out.push({
        ok: true,
        name: rawName,
        contentType: String(resp.headers.get('content-type') || ''),
        size,
        b64: btoa(bin),
      });
    } catch (err) {
      out.push({ ok: false, name: rawName, skipped: 'fetch_error', size: 0 });
    }
  }
  return out;
}
"""


def sanitize_download_filename(raw_name: str, fallback: str = "attachment.bin") -> str:
    """Normalize a Copilot download label into a safe single-component filename."""
    text = _DOWNLOAD_PREFIX_RE.sub("", str(raw_name or "").strip()).strip()
    text = text.replace("\\", "/").rsplit("/", 1)[-1]
    text = _UNSAFE_FILENAME_RE.sub("_", text).strip(" .")
    while ".." in text:
        text = text.replace("..", "_")
    text = text.strip(" .")
    if not text:
        return fallback
    p = Path(text)
    stem = p.stem or "attachment"
    suffix = p.suffix[:24] if p.suffix else ""
    if stem.upper() in _WIN_RESERVED_STEMS:
        stem = f"_{stem}"
    max_stem = max(1, 120 - len(suffix))
    return f"{stem[:max_stem]}{suffix}"


def _unique_path(dest_dir: Path, filename: str) -> Path:
    candidate = dest_dir / filename
    if not candidate.exists():
        return candidate
    p = Path(filename)
    for idx in range(1, 100):
        alt = dest_dir / f"{p.stem}_{idx}{p.suffix}"
        if not alt.exists():
            return alt
    return dest_dir / f"{p.stem}_extra{p.suffix}"


async def extract_copilot_blob_downloads(
    cdp: Any,
    *,
    dest_dir: Path | None = None,
    max_files: int = DEFAULT_MAX_FILES,
    max_bytes_per_file: int = DEFAULT_MAX_BYTES_PER_FILE,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    inline_text_limit: int = DEFAULT_INLINE_TEXT_LIMIT,
    timeout_s: float = 15.0,
) -> list[dict[str, Any]]:
    """Fetch same-origin `blob:` download links from the last Copilot reply without clicking."""
    expr = (
        f"({_EXTRACT_BLOB_DOWNLOADS_FN_JS})"
        f"({int(max_files)}, {int(max_bytes_per_file)}, {int(max_total_bytes)})"
    )
    raw_items = await cdp.eval(expr, timeout=max(3.0, float(timeout_s)))
    if not isinstance(raw_items, list) or not raw_items:
        return []

    target_dir: Path | None = None
    results: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            continue
        clean_name = sanitize_download_filename(str(item.get("name") or ""), fallback=f"attachment_{idx + 1}.bin")
        if not item.get("ok"):
            results.append({
                "name": clean_name,
                "path": "",
                "size": int(item.get("size") or 0),
                "contentType": str(item.get("contentType") or ""),
                "skipped": str(item.get("skipped") or "failed"),
            })
            continue
        b64_data = item.get("b64")
        if not isinstance(b64_data, str):
            continue
        try:
            raw_bytes = base64.b64decode(b64_data, validate=True)
        except Exception:
            logger.debug("copilot_blob_decode_failed name=%s", clean_name, exc_info=True)
            continue
        if len(raw_bytes) > max_bytes_per_file:
            results.append({
                "name": clean_name,
                "path": "",
                "size": len(raw_bytes),
                "contentType": str(item.get("contentType") or ""),
                "skipped": "too_large",
            })
            continue
        if target_dir is None:
            if dest_dir is not None:
                target_dir = Path(dest_dir)
                target_dir.mkdir(parents=True, exist_ok=True)
            else:
                target_dir = Path(tempfile.mkdtemp(prefix="copilot-web-dl-"))
        out_path = _unique_path(target_dir, clean_name)
        out_path.write_bytes(raw_bytes)
        entry: dict[str, Any] = {
            "name": out_path.name,
            "path": str(out_path),
            "size": len(raw_bytes),
            "contentType": str(item.get("contentType") or ""),
        }
        ext = out_path.suffix.lower()
        if ext in _INLINE_TEXT_EXTS and 0 < len(raw_bytes) <= inline_text_limit:
            try:
                entry["inlineText"] = raw_bytes.decode("utf-8")
            except UnicodeDecodeError:
                pass
        logger.info("copilot_blob_downloaded name=%s size=%s path=%s", out_path.name, len(raw_bytes), out_path)
        results.append(entry)
    return results


def format_downloaded_files_note(items: list[dict[str, Any]]) -> str:
    """Format downloaded Copilot attachment paths and small inline text previews."""
    if not items:
        return ""
    lines = ["[Copilot 下载附件]"]
    for item in items:
        name = str(item.get("name") or "attachment")
        size = int(item.get("size") or 0)
        skipped = str(item.get("skipped") or "")
        path = str(item.get("path") or "")
        if skipped:
            lines.append(f"- {name}（已跳过：{skipped}，{size} bytes）")
            continue
        lines.append(f"- {name}（{size} bytes）: `{path}`")
        inline = item.get("inlineText")
        if isinstance(inline, str) and inline:
            ext = Path(name).suffix.lstrip(".").lower()
            lang = ext if ext in ("diff", "patch", "json", "py", "js", "ts", "md", "html", "css", "yaml", "yml") else ""
            if lang == "patch":
                lang = "diff"
            fence = "````" if "```" in inline else "```"
            lines.append(f"{fence}{lang}\n{inline.rstrip()}\n{fence}")
    return "\n".join(lines)


def summarize_downloaded_files(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return compact metadata list (without inlineText) for copilotWebMeta."""
    out: list[dict[str, Any]] = []
    for item in items:
        rec = {
            "name": str(item.get("name") or ""),
            "path": str(item.get("path") or ""),
            "size": int(item.get("size") or 0),
            "contentType": str(item.get("contentType") or ""),
        }
        if item.get("skipped"):
            rec["skipped"] = str(item["skipped"])
        out.append(rec)
    return out


__all__ = [
    "DEFAULT_INLINE_TEXT_LIMIT",
    "DEFAULT_MAX_BYTES_PER_FILE",
    "DEFAULT_MAX_FILES",
    "DEFAULT_MAX_TOTAL_BYTES",
    "extract_copilot_blob_downloads",
    "format_downloaded_files_note",
    "sanitize_download_filename",
    "summarize_downloaded_files",
]

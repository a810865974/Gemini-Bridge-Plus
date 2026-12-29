"""Shared temporary visual preview persistence and download ticket issuance helpers."""
from __future__ import annotations

from pathlib import Path
from typing import Callable

DEFAULT_VISUAL_DOWNLOAD_TTL = 900
DEFAULT_VISUAL_MAX_USES = 3


def prepare_visual_cache(
    cache_dir: Path,
    cleanup_fn: Callable[[Path], None] | None = None,
) -> None:
    """Run optional cache cleanup once and ensure the private visual cache directory exists."""
    if callable(cleanup_fn):
        cleanup_fn(cache_dir)
    cache_dir.mkdir(mode=0o700, parents=True, exist_ok=True)


def persist_visual_download(
    cache_dir: Path,
    filename: str,
    data: bytes,
    *,
    create_download_ticket: Callable[..., str],
    ttl: int = DEFAULT_VISUAL_DOWNLOAD_TTL,
    max_uses: int = DEFAULT_VISUAL_MAX_USES,
    write_bytes_fn: Callable[[Path, bytes, bool], None] | None = None,
) -> tuple[Path, str, int]:
    """Write a temporary visual file and issue a download ticket with TypeError fallback."""
    out_file = cache_dir / filename
    if callable(write_bytes_fn):
        write_bytes_fn(out_file, data, False)
    else:
        out_file.write_bytes(data)
    try:
        ticket = create_download_ticket(str(out_file), ttl, max_uses=max_uses)
        actual_uses = max_uses
    except TypeError:
        ticket = create_download_ticket(str(out_file), ttl)
        actual_uses = 1
    return out_file, ticket, actual_uses

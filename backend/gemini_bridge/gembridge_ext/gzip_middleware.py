"""Pure ASGI GZip compression middleware that strictly passes through SSE streams."""

from __future__ import annotations

import asyncio
import gzip
from typing import Any

COMPRESSIBLE_TYPES = frozenset({
    "application/json",
    "text/html",
    "text/plain",
    "text/css",
    "application/javascript",
    "text/javascript",
})
ASYNC_COMPRESS_THRESHOLD = 100_000
DEFAULT_MAX_BUFFER_BYTES = 4 * 1024 * 1024


def _accepts_gzip(headers: list[tuple[bytes, bytes]]) -> bool:
    values = [v.decode("latin1") for k, v in headers if k.lower() == b"accept-encoding"]
    if not values:
        return False
    combined = ",".join(values)
    for raw_part in combined.split(","):
        part = raw_part.strip()
        if not part:
            continue
        segments = [seg.strip() for seg in part.split(";")]
        coding = segments[0].lower()
        if coding != "gzip":
            continue
        q_val = 1.0
        for param in segments[1:]:
            if "=" not in param:
                continue
            key, val = param.split("=", 1)
            if key.strip().lower() == "q":
                try:
                    q_val = float(val.strip())
                except ValueError:
                    q_val = 0.0
                break
        if q_val > 0.0:
            return True
    return False


def _extract_media_type(headers: list[tuple[bytes, bytes]]) -> str:
    for k, v in headers:
        if k.lower() == b"content-type":
            return v.decode("latin1").split(";", 1)[0].strip().lower()
    return ""


def _has_header(headers: list[tuple[bytes, bytes]], name: bytes) -> bool:
    return any(k.lower() == name for k, _ in headers)


def _is_attachment(headers: list[tuple[bytes, bytes]]) -> bool:
    for k, v in headers:
        if k.lower() == b"content-disposition":
            if "attachment" in v.decode("latin1").lower():
                return True
    return False


def _content_length(headers: list[tuple[bytes, bytes]]) -> int | None:
    for k, v in headers:
        if k.lower() == b"content-length":
            try:
                return int(v.decode("ascii").strip())
            except ValueError:
                return None
    return None


def _weaken_etag(value: bytes) -> bytes:
    stripped = value.strip()
    if not stripped or stripped.startswith((b"W/", b"w/")):
        return value
    return b"W/" + stripped


def _merge_vary(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    out: list[tuple[bytes, bytes]] = []
    vary_values: list[str] = []
    seen_lower: set[str] = set()
    for k, v in headers:
        if k.lower() == b"vary":
            for item in v.decode("latin1").split(","):
                token = item.strip()
                if token and token.lower() not in seen_lower:
                    seen_lower.add(token.lower())
                    vary_values.append(token)
        else:
            out.append((k, v))
    if "*" in seen_lower:
        out.append((b"vary", b"*"))
        return out
    if "accept-encoding" not in seen_lower:
        vary_values.append("Accept-Encoding")
    out.append((b"vary", ", ".join(vary_values).encode("latin1")))
    return out


class NonSseGZipMiddleware:
    """Compress eligible non-SSE HTTP responses with bounded buffering and SSE/download passthrough."""

    def __init__(
        self,
        app: Any,
        *,
        min_bytes: int = 1024,
        max_bytes: int = DEFAULT_MAX_BUFFER_BYTES,
        compresslevel: int = 6,
    ):
        self.app = app
        self.min_bytes = min_bytes
        self.max_bytes = max_bytes
        self.compresslevel = compresslevel

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        if str(scope.get("method", "")).upper() == "HEAD":
            await self.app(scope, receive, send)
            return

        accepts_gzip = _accepts_gzip(scope.get("headers") or [])
        state: dict[str, Any] = {
            "passthrough": False,
            "start_message": None,
            "chunks": [],
            "buffered_bytes": 0,
        }

        async def send_wrapper(message: dict[str, Any]) -> None:
            msg_type = message.get("type")
            if msg_type == "http.response.start":
                status = int(message.get("status", 200))
                headers = list(message.get("headers") or [])
                media_type = _extract_media_type(headers)
                compressible = (
                    status >= 200
                    and status not in (204, 206, 304)
                    and not _has_header(headers, b"content-encoding")
                    and not _has_header(headers, b"content-range")
                    and not _is_attachment(headers)
                    and media_type != "text/event-stream"
                    and media_type in COMPRESSIBLE_TYPES
                )
                if not compressible:
                    state["passthrough"] = True
                    await send(message)
                    return
                varied_start = {**message, "headers": _merge_vary(headers)}
                declared_len = _content_length(headers)
                if not accepts_gzip or (
                    declared_len is not None
                    and (declared_len < self.min_bytes or declared_len > self.max_bytes)
                ):
                    state["passthrough"] = True
                    await send(varied_start)
                    return
                state["start_message"] = varied_start
                return

            if msg_type == "http.response.body":
                if state["passthrough"] or state["start_message"] is None:
                    await send(message)
                    return
                body_chunk = message.get("body", b"")
                more_body = bool(message.get("more_body", False))
                if state["buffered_bytes"] + len(body_chunk) > self.max_bytes:
                    start_msg = state["start_message"]
                    prior_chunks = state["chunks"]
                    state["chunks"] = []
                    state["start_message"] = None
                    state["passthrough"] = True
                    await send(start_msg)
                    if prior_chunks:
                        await send({
                            "type": "http.response.body",
                            "body": b"".join(prior_chunks),
                            "more_body": True,
                        })
                    await send(message)
                    return
                if body_chunk:
                    state["chunks"].append(body_chunk)
                    state["buffered_bytes"] += len(body_chunk)
                if more_body:
                    return
                raw = b"".join(state["chunks"])
                start_msg = state["start_message"]
                state["chunks"] = []
                state["start_message"] = None
                if len(raw) < self.min_bytes:
                    await send(start_msg)
                    await send({"type": "http.response.body", "body": raw, "more_body": False})
                    return
                if len(raw) > ASYNC_COMPRESS_THRESHOLD:
                    compressed = await asyncio.to_thread(gzip.compress, raw, self.compresslevel)
                else:
                    compressed = gzip.compress(raw, self.compresslevel)
                headers: list[tuple[bytes, bytes]] = []
                for k, v in start_msg.get("headers") or []:
                    kl = k.lower()
                    if kl in (b"content-length", b"accept-ranges"):
                        continue
                    if kl == b"etag":
                        headers.append((k, _weaken_etag(v)))
                    else:
                        headers.append((k, v))
                headers.append((b"content-encoding", b"gzip"))
                headers.append((b"content-length", str(len(compressed)).encode("ascii")))
                await send({**start_msg, "headers": headers})
                await send({"type": "http.response.body", "body": compressed, "more_body": False})
                return

            await send(message)

        await self.app(scope, receive, send_wrapper)

"""Small helpers shared by the Gemini and Copilot CDP drivers."""
from __future__ import annotations

import asyncio
from typing import Any


def _safe_int(value: Any, default: int = 0, *, coerce: bool = False) -> int:
    if coerce:
        # Copilot accepts numeric strings and propagates conversion errors.
        return int(value or default)
    return value if isinstance(value, int) and not isinstance(value, bool) else default


async def _sleep_or_cancel(
    delay: float, cancel_event: asyncio.Event | None, *, check_event: bool = True,
) -> bool:
    """Gemini relies solely on the wait result. Copilot also checks the event at both boundaries."""
    if cancel_event is None:
        await asyncio.sleep(delay)
        return False
    if check_event and cancel_event.is_set():
        return True
    try:
        await asyncio.wait_for(cancel_event.wait(), timeout=delay)
    except TimeoutError:
        return check_event and cancel_event.is_set()
    return True

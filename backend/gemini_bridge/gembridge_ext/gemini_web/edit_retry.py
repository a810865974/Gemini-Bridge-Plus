"""Edit-prompt retry and pre-send trailing punctuation trim helpers for Gemini Web."""
from __future__ import annotations

import asyncio
import uuid
from typing import Any

from . import dom_scripts as dom
from .chrome_pool import CdpError

_TRAILING_PUNCT_CHARS = "。！？.!?;；,，…"


async def trim_trailing_punctuation_before_send(
    cdp: Any,
    written_text: str,
    *,
    press_key_fn: Any,
    focus_end_fn: Any = None,
    read_body_fn: Any = None,
) -> bool:
    """Press Backspace to drop trailing punctuation (after any trailing whitespace) and verify."""
    raw = written_text or ""
    stripped = raw.rstrip()
    if not stripped or stripped[-1] not in _TRAILING_PUNCT_CHARS or not stripped[:-1].strip():
        return False
    trailing_ws = len(raw) - len(stripped)
    max_steps = 1 + min(trailing_ws, 3)

    before_norm: str | None = None
    if read_body_fn is not None:
        body_before = await read_body_fn()
        if not isinstance(body_before, str):
            return False
        before_norm = body_before.rstrip()
        if not before_norm or before_norm[-1] not in _TRAILING_PUNCT_CHARS or not before_norm[:-1].strip():
            return False
        trailing_ws = max(trailing_ws, len(body_before) - len(before_norm))
        max_steps = 1 + min(trailing_ws, 3)

    if focus_end_fn is not None and not await focus_end_fn(cdp):
        return False

    if before_norm is None:
        for _ in range(max_steps):
            await press_key_fn(cdp, "Backspace", 8, jitter=True)
        return True

    expected_norm = before_norm[:-1].rstrip()
    for _ in range(max_steps):
        await press_key_fn(cdp, "Backspace", 8, jitter=True)
        await asyncio.sleep(0.05)
        body_after = await read_body_fn()
        if not isinstance(body_after, str):
            return False
        after_norm = body_after.rstrip()
        if after_norm == expected_norm:
            return True
        if after_norm != before_norm:
            return False

    # Fallback when background-tab CDP Backspace is swallowed by Quill/contenteditable.
    for _ in range(max_steps):
        deleted = bool(await cdp.eval(dom.DELETE_BACKWARD_IN_EDITOR))
        if not deleted:
            return False
        await asyncio.sleep(0.05)
        body_after = await read_body_fn()
        if not isinstance(body_after, str):
            return False
        after_norm = body_after.rstrip()
        if after_norm == expected_norm:
            return True
        if after_norm != before_norm:
            return False
    return False


async def _cancel_edit_prompt_if_open(cdp: Any, *, click_fn: Any) -> None:
    try:
        cancel_pt = await cdp.eval(dom.CANCEL_EDIT_PROMPT_POINT)
        if isinstance(cancel_pt, dict):
            await click_fn(cdp, cancel_pt, profile="button")
    except Exception:
        pass


def _mark_retry_flag(result: Any, retry_reason: str) -> None:
    if retry_reason == "zero_signal_stall":
        result.zero_signal_retried = True
    elif retry_reason == "empty_response":
        result.empty_retried = True
    else:
        result.refusal_retried = True


async def try_edit_prompt_retry(
    cdp: Any,
    pool: Any,
    result: Any,
    *,
    cur_task_id: str,
    submit_state: dict[str, bool],
    retry_reason: str,
    prev_rid: str | None = None,
    prev_rcid: str | None = None,
    append_text: str = "。",
    click_fn: Any,
    press_key_fn: Any = None,
    human_sleep_fn: Any,
    check_fn: Any,
    reset_retry_result_fn: Any,
    clear_turn_fn: Any,
    begin_turn_fn: Any,
) -> tuple[bool, str]:
    """Retry in-place via Edit Prompt -> append '。' -> click Update."""
    try:
        edit_pt = await cdp.eval(dom.EDIT_PROMPT_POINT)
    except Exception:
        return False, cur_task_id
    if not isinstance(edit_pt, dict):
        return False, cur_task_id

    try:
        await cdp.send("Emulation.setFocusEmulationEnabled", {"enabled": True}, timeout=1.5)
    except Exception:
        pass
    try:
        await click_fn(cdp, edit_pt, profile="button")
        await human_sleep_fn(0.20, 0.40)

        focused = False
        for _ in range(10):
            try:
                focused = bool(await cdp.eval(dom.FOCUS_EDIT_PROMPT_END))
            except Exception:
                focused = False
            if focused:
                break
            await asyncio.sleep(0.15)
        if not focused:
            await _cancel_edit_prompt_if_open(cdp, click_fn=click_fn)
            return False, cur_task_id

        await human_sleep_fn(0.08, 0.18)
        try:
            await cdp.send("Input.insertText", {"text": append_text})
        except Exception:
            await _cancel_edit_prompt_if_open(cdp, click_fn=click_fn)
            return False, cur_task_id
        await human_sleep_fn(0.15, 0.30)

        update_pt = None
        for _ in range(10):
            try:
                cand = await cdp.eval(dom.UPDATE_PROMPT_POINT)
            except Exception:
                cand = None
            if isinstance(cand, dict):
                update_pt = cand
                break
            await asyncio.sleep(0.15)
        if not update_pt:
            await _cancel_edit_prompt_if_open(cdp, click_fn=click_fn)
            return False, cur_task_id
    except asyncio.CancelledError:
        await _cancel_edit_prompt_if_open(cdp, click_fn=click_fn)
        raise

    submit_state["in_progress"] = True
    await clear_turn_fn(cdp, cur_task_id)
    new_task_id = uuid.uuid4().hex
    try:
        retry_turn = await begin_turn_fn(
            cdp, new_task_id, allow_rid=prev_rid, ignore_rcid=prev_rcid,
        )
        check_fn(retry_turn)
        if not retry_turn.get("ok"):
            raise CdpError(f"Cannot start network tap turn for {retry_reason} edit-prompt retry")
        reset_retry_result_fn(result)
        if retry_reason == "zero_signal_stall":
            result.zero_signal_fresh = True
        pool.check_cooldown()
        submitted_by_enter = False
        if press_key_fn is not None:
            await press_key_fn(cdp, "Enter", 13, jitter=True)
            for _ in range(3):
                await asyncio.sleep(0.15)
                try:
                    still_open = await cdp.eval(dom.UPDATE_PROMPT_POINT)
                except Exception:
                    continue
                if isinstance(still_open, dict):
                    update_pt = still_open
                else:
                    submitted_by_enter = True
                    break
        if not submitted_by_enter:
            await click_fn(cdp, update_pt, profile="button")
    except BaseException:
        try:
            await clear_turn_fn(cdp, new_task_id)
        except Exception:
            pass
        await _cancel_edit_prompt_if_open(cdp, click_fn=click_fn)
        raise
    submit_state["in_progress"] = False
    _mark_retry_flag(result, retry_reason)
    pool.mark_sent()
    return True, new_task_id


async def click_redo_button_retry(
    cdp: Any,
    pool: Any,
    result: Any,
    *,
    retry_pt: dict[str, Any],
    cur_task_id: str,
    submit_state: dict[str, bool],
    retry_reason: str,
    click_fn: Any,
    human_sleep_fn: Any,
    check_fn: Any,
    reset_retry_result_fn: Any,
    clear_turn_fn: Any,
    begin_turn_fn: Any,
) -> str:
    """Fallback retry via Redo icon button (+ secondary menu item when present)."""
    prev_rid = result.rid or None
    prev_rcid = result.rcid or None
    submit_state["in_progress"] = True
    await clear_turn_fn(cdp, cur_task_id)
    new_task_id = uuid.uuid4().hex
    try:
        retry_turn = await begin_turn_fn(
            cdp, new_task_id, allow_rid=prev_rid, ignore_rcid=prev_rcid,
        )
        check_fn(retry_turn)
        if not retry_turn.get("ok"):
            raise CdpError(f"Cannot start network tap turn for {retry_reason} retry")
        reset_retry_result_fn(result)
        pool.check_cooldown()
        await click_fn(cdp, retry_pt, profile="button")
        await human_sleep_fn(0.25, 0.45)
        confirm_pt = None
        for _ in range(6):
            confirm_pt = await cdp.eval(dom.CONFIRM_RETRY_POINT)
            if confirm_pt:
                break
            await asyncio.sleep(0.12)
        if confirm_pt:
            await click_fn(cdp, confirm_pt, profile="menu")
    except BaseException:
        try:
            await clear_turn_fn(cdp, new_task_id)
        except Exception:
            pass
        raise
    submit_state["in_progress"] = False
    _mark_retry_flag(result, retry_reason)
    pool.mark_sent()
    return new_task_id

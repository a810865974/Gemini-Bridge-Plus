"""Multi-engine runner adapter for Microsoft Copilot Web (read-only consult)."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Callable

from ..copilot_web.driver import CopilotWebDriver, CopilotWebResult
from ..gemini_web.cdp_client import DEFAULT_CDP_PORT, CdpError


async def run_copilot_web_consult(
    *,
    prompt: str,
    model: str = "deep",
    project_root: Path | None = None,
    target_files: list[str] | None = None,
    timeout_sec: int = 0,
    config: dict[str, Any] | None = None,
    cancel_event: asyncio.Event | None = None,
    on_progress: Callable[[str], None] | None = None,
    on_text: Callable[[str], None] | None = None,
    on_model_applied: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    """Run a single read-only consultation turn on Microsoft Copilot Web via CDP."""
    cfg = config if isinstance(config, dict) else {}
    port = int(cfg.get("geminiWebPort") or DEFAULT_CDP_PORT)
    stall_s = float(cfg.get("geminiWebStallTimeoutSec") or 90)
    eff_timeout = float(timeout_sec) if timeout_sec and timeout_sec > 0 else 600.0
    raw_targets = {str(f or "").strip() for f in (target_files or [])}
    attach_repo = bool(project_root is not None and "__NO_REPO_PDF__" not in raw_targets)

    driver = CopilotWebDriver(port=port, stall_timeout_s=stall_s)

    if cancel_event is not None and cancel_event.is_set():
        return {
            "status": "interrupted",
            "threadId": "",
            "assistantText": "",
            "error": "任务已取消",
            "errorKind": "cancelled",
            "rawLog": "[copilot_web] cancelled before start\n",
        }

    last_streamed_text = ""

    def _emit_stream_text(chunk: str) -> None:
        nonlocal last_streamed_text
        if not on_text or not chunk or chunk == last_streamed_text:
            return
        last_streamed_text = chunk
        on_text(chunk)

    ask_task = asyncio.create_task(
        driver.ask(
            prompt,
            model=str(model or "").strip() or "deep",
            attach_repo_root=project_root if attach_repo else None,
            timeout_s=eff_timeout,
            cancel_event=cancel_event,
            on_progress=on_progress,
            on_text=_emit_stream_text if on_text else None,
        )
    )
    cancel_waiter: asyncio.Task[bool] | None = None
    try:
        if cancel_event is not None:
            cancel_waiter = asyncio.create_task(cancel_event.wait())
            done, _ = await asyncio.wait(
                {ask_task, cancel_waiter},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_waiter in done and not ask_task.done():
                graceful_res: CopilotWebResult | None = None
                try:
                    graceful_res = await asyncio.wait_for(asyncio.shield(ask_task), timeout=2.0)
                except asyncio.TimeoutError:
                    ask_task.cancel()
                    try:
                        await ask_task
                    except asyncio.CancelledError:
                        pass
                except Exception:
                    pass
                return {
                    "status": "interrupted",
                    "threadId": (graceful_res.tab_id or "") if graceful_res is not None else "",
                    "assistantText": (graceful_res.text or "") if graceful_res is not None else "",
                    "error": "任务已取消",
                    "errorKind": "cancelled",
                    "rawLog": "[copilot_web] cancelled by user\n",
                }
        res: CopilotWebResult = await ask_task
    except asyncio.CancelledError:
        if not ask_task.done():
            ask_task.cancel()
            await asyncio.gather(ask_task, return_exceptions=True)
        raise
    except CdpError as exc:
        err = f"Copilot Web CDP 连接失败（端口 {port}）：{exc}"
        return {
            "status": "failed",
            "threadId": "",
            "assistantText": "",
            "error": err,
            "errorKind": "cdp_error",
            "rawLog": f"[copilot_web] error={err}\n",
        }
    except Exception as exc:
        err = f"Copilot Web 执行失败：{exc}"
        return {
            "status": "failed",
            "threadId": "",
            "assistantText": "",
            "error": err,
            "errorKind": "error",
            "rawLog": f"[copilot_web] error={err}\n",
        }
    finally:
        if cancel_waiter is not None and not cancel_waiter.done():
            cancel_waiter.cancel()

    if res.status == "cancelled":
        return {
            "status": "interrupted",
            "threadId": res.tab_id or "",
            "assistantText": res.text or "",
            "error": "任务已取消",
            "errorKind": "cancelled",
            "rawLog": "[copilot_web] cancelled by user\n",
        }

    if on_model_applied and res.model_label:
        try:
            on_model_applied(res.model_label, "")
        except Exception:
            pass
    if on_text and res.text and res.text != last_streamed_text:
        try:
            on_text(res.text)
        except Exception:
            pass

    return _format_result(res, port, prompt)


def _format_result(res: CopilotWebResult, port: int, prompt: str) -> dict[str, Any]:
    if res.ok:
        status = "completed"
        error_kind = ""
    elif res.status == "login_required":
        status = "failed"
        error_kind = "login_required"
    elif res.status in ("timeout", "stalled"):
        status = "failed"
        error_kind = "timeout"
    else:
        status = "failed"
        error_kind = res.status or "error"

    raw_parts = [
        f"[copilot_web] status={res.status} port={port} tab={res.tab_id or '-'} "
        f"model={res.model_label or '-'} retried={res.retried} "
        f"elapsedMs={res.elapsed_ms} promptChars={len(prompt)}",
    ]
    if res.text:
        raw_parts.append(f"\n[assistant]\n{res.text}")
    if res.error:
        raw_parts.append(f"\n[error] {res.error}")

    return {
        "status": status,
        "threadId": res.tab_id or "",
        "assistantText": res.text or "",
        "error": res.error or ("" if res.ok else f"Copilot Web {res.status}"),
        "errorKind": error_kind,
        "rawLog": "\n".join(raw_parts) + "\n",
        "copilotWebMeta": {
            "url": res.url,
            "modelLabel": res.model_label,
            "retried": res.retried,
            "elapsedMs": res.elapsed_ms,
            "promptChars": len(prompt),
        },
    }

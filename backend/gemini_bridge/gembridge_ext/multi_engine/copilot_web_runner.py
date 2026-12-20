"""Multi-engine runner adapter for Microsoft Copilot Web (read-only consult)."""
from __future__ import annotations

import asyncio
from pathlib import Path
import time
from typing import Any, Callable

from ..copilot_web.downloads import format_downloaded_files_note, summarize_downloaded_files
from ..copilot_web.driver import COPILOT_HOME_URL, CopilotWebDriver, CopilotWebResult
from ..gemini_web.cdp_client import DEFAULT_CDP_PORT, CdpError
from ..gemini_web.chrome_pool import ChromePoolConfig, ensure_chrome_running


def _build_copilot_pool_config(cfg: dict[str, Any], port: int) -> ChromePoolConfig:
    pool_cfg = ChromePoolConfig(
        port=port,
        window_mode=str(cfg.get("geminiWebWindowMode") or "minimized"),
        startup_url=COPILOT_HOME_URL,
    )
    chrome_path = str(cfg.get("geminiWebChromePath") or "").strip()
    if chrome_path:
        pool_cfg.chrome_path = chrome_path
    profile_dir = str(cfg.get("geminiWebProfileDir") or "").strip()
    if profile_dir:
        pool_cfg.profile_dir = Path(profile_dir)
    return pool_cfg


async def _ensure_copilot_chrome(
    cfg: dict[str, Any],
    port: int,
    *,
    cancel_event: asyncio.Event | None = None,
    timeout_s: float = 600.0,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[bool, float]:
    """Ensure Chrome CDP is running; returns (cancelled, remaining_timeout_s)."""
    t0 = time.monotonic()
    pool_cfg = _build_copilot_pool_config(cfg, port)
    ensure_task = asyncio.create_task(ensure_chrome_running(pool_cfg))
    cancel_waiter: asyncio.Task[bool] | None = None
    try:
        if cancel_event is not None:
            cancel_waiter = asyncio.create_task(cancel_event.wait())
            done, _ = await asyncio.wait(
                {ensure_task, cancel_waiter},
                timeout=max(0.5, timeout_s),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if cancel_waiter in done or cancel_event.is_set():
                ensure_task.cancel()
                try:
                    await ensure_task
                except (asyncio.CancelledError, Exception):
                    pass
                return True, max(0.0, timeout_s - (time.monotonic() - t0))
            if ensure_task not in done:
                ensure_task.cancel()
                try:
                    await ensure_task
                except (asyncio.CancelledError, Exception):
                    pass
                raise TimeoutError("Chrome 冷启动超时")
            started = ensure_task.result()
        else:
            started = await asyncio.wait_for(ensure_task, timeout=max(0.5, timeout_s))
    finally:
        if cancel_waiter is not None and not cancel_waiter.done():
            cancel_waiter.cancel()
            try:
                await cancel_waiter
            except (asyncio.CancelledError, Exception):
                pass
    if started and on_progress:
        on_progress(f"已后台启动 Chrome（端口 {port}），正在打开 Copilot...")
    elapsed = time.monotonic() - t0
    rem = max(1.0, timeout_s - elapsed) if elapsed >= 0.05 else timeout_s
    return False, rem


def _cancelled_result(note: str) -> dict[str, Any]:
    return {
        "status": "interrupted",
        "threadId": "",
        "assistantText": "",
        "error": "任务已取消",
        "errorKind": "cancelled",
        "rawLog": f"[copilot_web] {note}\n",
    }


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
        return _cancelled_result("cancelled before start")

    try:
        cancelled_boot, eff_timeout = await _ensure_copilot_chrome(
            cfg, port, cancel_event=cancel_event, timeout_s=eff_timeout, on_progress=on_progress
        )
    except Exception as exc:
        err = f"Copilot Web Chrome 启动失败（端口 {port}）：{exc}"
        return {
            "status": "failed",
            "threadId": "",
            "assistantText": "",
            "error": err,
            "errorKind": "cdp_error",
            "rawLog": f"[copilot_web] error={err}\n",
        }

    if cancelled_boot or (cancel_event is not None and cancel_event.is_set()):
        return _cancelled_result("cancelled after chrome start")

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

    dl_note = format_downloaded_files_note(res.downloaded_files)
    assistant_text = res.text or ""
    if dl_note:
        assistant_text = f"{assistant_text}\n\n{dl_note}" if assistant_text else dl_note

    raw_parts = [
        f"[copilot_web] status={res.status} port={port} tab={res.tab_id or '-'} "
        f"model={res.model_label or '-'} retried={res.retried} "
        f"elapsedMs={res.elapsed_ms} promptChars={len(prompt)}",
    ]
    if assistant_text:
        raw_parts.append(f"\n[assistant]\n{assistant_text}")
    if res.error:
        raw_parts.append(f"\n[error] {res.error}")

    meta: dict[str, Any] = {
        "url": res.url,
        "modelLabel": res.model_label,
        "retried": res.retried,
        "elapsedMs": res.elapsed_ms,
        "promptChars": len(prompt),
    }
    if res.downloaded_files:
        meta["downloadedFiles"] = summarize_downloaded_files(res.downloaded_files)

    return {
        "status": status,
        "threadId": res.tab_id or "",
        "assistantText": assistant_text,
        "error": res.error or ("" if res.ok else f"Copilot Web {res.status}"),
        "errorKind": error_kind,
        "rawLog": "\n".join(raw_parts) + "\n",
        "copilotWebMeta": meta,
    }

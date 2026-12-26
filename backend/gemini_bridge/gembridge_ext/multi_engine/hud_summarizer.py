"""HUD summary and card title generation with async deduplication and LRU cache."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
import hashlib
import json
from pathlib import Path
import re
import threading
from typing import Any

from .. import ai_reviewer
from .. import config as token_config
from .common import _ANSI_RE

_HUD_TEXT_CACHE_SIZE = 32
_MANUAL_RETRY_LOCK = threading.Lock()
_MANUAL_RETRY_INFLIGHT: set[tuple[str, str]] = set()
_GEMINI_TAKE_BLOCK = re.compile(r"\[\[GEMINI_TAKE\]\].*?\[\[/GEMINI_TAKE\]\]", re.DOTALL)
_HUD_TITLE_QUOTES = str.maketrans("", "", "\"'‘’“”「」『』《》〈〉\x60")


def _clean_hud_text(text: str, *, is_prompt: bool = False) -> str:
    clean = _ANSI_RE.sub("", text).replace("\x00", "")
    if is_prompt:
        clean = _GEMINI_TAKE_BLOCK.sub("", clean)
    return clean.strip()


class HudSummarizer:
    """Async HUD prompt/reply/take summarizer and card title generator."""

    def __init__(self, state: Path, mgr: Any = None) -> None:
        self.state = state
        self._mgr = mgr
        self.workers: set[asyncio.Task] = set()
        self.summary_keys: dict[str, set[tuple[Any, str]]] = {}
        self.prompt_cache: OrderedDict[tuple[str, str], str] = OrderedDict()
        self.prompt_inflight: dict[tuple[str, str], asyncio.Future[str | None]] = {}
        self.title_cache: OrderedDict[tuple[str, str], str] = OrderedDict()
        self.title_inflight: dict[tuple[str, str], asyncio.Future[str | None]] = {}

    def start_worker(self, work: Any) -> None:
        task = asyncio.create_task(work)
        self.workers.add(task)
        task.add_done_callback(self.workers.discard)

    def clear_job(self, job_id: str) -> None:
        self.summary_keys.pop(job_id, None)

    async def cancel_workers(self) -> None:
        summaries = [
            task for task in self.workers
            if task.get_loop() is asyncio.get_running_loop()
        ]
        for task in summaries:
            task.cancel()
        if summaries:
            await asyncio.gather(*summaries, return_exceptions=True)

    async def summarize_text(
        self,
        job: dict[str, Any],
        text: str,
        *,
        is_prompt: bool = False,
        is_take: bool = False,
    ) -> None:
        from ...control_store import Store

        try:
            if not token_config.is_flash_feature_enabled("hudChatSummary", self.state):
                return
            clean_text = _clean_hud_text(text, is_prompt=(is_prompt and not is_take))
            digest = hashlib.sha256(clean_text.encode("utf-8")).hexdigest()
            job_id = job["jobId"]
            seen = self.summary_keys.setdefault(job_id, set())
            mode = "take" if is_take else ("prompt" if is_prompt else "reply")
            job_key = (mode, digest)
            if job_key in seen:
                return
            seen.add(job_key)
            store = await asyncio.to_thread(Store, self.state / "control.sqlite3")
            is_live = is_prompt or is_take
            if is_live:
                from ...permission_engine import executing_job

                call = executing_job.get()
                call_id = call[0] if call else ""
                runtime_key = store.engine_live_runtime_key()
                fields = (
                    ("takeUiSummary", "takeUiSummaryModel", "takeUiSummaryStatus")
                    if is_take
                    else ("promptUiSummary", "promptUiSummaryModel", "promptUiSummaryStatus")
                )
            else:
                fields = ("uiSummary", "uiSummaryModel", "uiSummaryStatus")

            async def set_summary(
                status: str, summary: str = "", model: str = "", review: dict[str, Any] | None = None,
            ) -> bool:
                values = dict(zip(fields, (summary, model, status)))
                if is_live:
                    job.update(values)
                    projection = {key: job.get(key) for key in (
                        "jobId", "engine", "model", "effort", "readonly", "projectId", "createdAt", "promptPreview",
                    )}
                    projection.update(status="running", startedTs=job.get("createdTs") or 0.0, **values)
                    await asyncio.to_thread(store.publish_engine_prompt_summary, projection, runtime_key, call_id)
                    return True
                written = await asyncio.to_thread(
                    store.update_engine_usage_summary, job_id, summary, model, status, review,
                )
                if written:
                    job.update(values)
                    job["uiReview"] = review
                return written

            if len(clean_text) < 50:
                await set_summary("skipped_short")
                return
            if not await set_summary("pending"):
                return

            try:
                review: dict[str, Any] | None = None
                if is_take:
                    summary, model = await self.get_cached_text(
                        clean_text,
                        f"take:{digest}",
                        "精简提炼 Gemini 的独立观点与核心判断，保留关键结论和分歧点，仅使用原文内容。",
                        feature="hudChatSummary",
                    )
                elif is_prompt:
                    summary, model = await self.get_prompt_summary(clean_text, digest)
                elif "generate_text" not in self.__dict__:
                    summary, model, review = await self.generate_reply_summary(
                        clean_text,
                        "概括助手回复，保留关键结论，仅使用回复中的内容。",
                        feature="hudChatSummary",
                    )
                else:
                    summary, model = await self.generate_text(
                        clean_text, "概括助手回复，保留关键结论，仅使用回复中的内容。",
                        feature="hudChatSummary",
                    )
                await set_summary("ready", summary, model, review)
            except (Exception, asyncio.CancelledError):
                await set_summary("failed")
        except Exception:
            pass

    async def get_prompt_summary(self, text: str, digest: str) -> tuple[str, str]:
        return await self.get_cached_text(
            text, digest, "概括 Gemini 派发或讨论的任务及关键要求，省略客套，仅使用提问正文中的内容。",
            feature="hudChatSummary",
        )

    def title_turn_id(self) -> str:
        """Capture the bridge call's turn before the call is closed."""
        try:
            from ...permission_engine import executing_job
            call = executing_job.get()
            if not call or not token_config.is_flash_feature_enabled("hudCardTitle", self.state):
                return ""
            from ...control_store import Store
            with Store(self.state / "control.sqlite3").read_snapshot() as db:
                row = db.execute(
                    "SELECT turn_id FROM active_tool_calls WHERE id=? AND connection_id=?",
                    (call[0], call[2]),
                ).fetchone()
                return str(row["turn_id"] or "") if row else ""
        except Exception:
            return ""

    async def generate_title(
        self,
        job: dict[str, Any],
        prompt: str,
        assistant_text: str,
        turn_id: str,
        *,
        scope: tuple[str, str],
    ) -> None:
        from ...control_store import Store

        try:
            if not token_config.is_flash_feature_enabled("hudCardTitle", self.state):
                return
            prompt = _clean_hud_text(prompt, is_prompt=True)
            reply = _clean_hud_text(job.get("uiSummary") or assistant_text)
            changed = job.get("changedFiles") or []
            evidence = {
                "提问": prompt[:2000], "助手回复": reply[:2000],
                "变更文件": "\n".join(changed)[:1800], "任务状态": job["status"],
            }
            # Engine-specific replies and files are evidence. They can differ within one turn.
            identity = ("turn", turn_id) if turn_id else ("prompt", prompt) if prompt else ("result", evidence)
            fingerprint = hashlib.sha256(json.dumps([scope, identity], ensure_ascii=False).encode("utf-8")).hexdigest()
            store = await asyncio.to_thread(Store, self.state / "control.sqlite3")
            job_id = job["jobId"]

            async def set_title(status: str, title: str = "", model: str = "") -> bool:
                written = await asyncio.to_thread(store.update_engine_usage_title, job_id, title, model, status)
                if written:
                    job.update(uiTitle=title, uiTitleModel=model, uiTitleStatus=status)
                return written

            if not await set_title("pending"):
                return
            try:
                title, model = await self.get_cached_text(
                    json.dumps(evidence, ensure_ascii=False), fingerprint,
                    "根据提问、助手回复和变更文件，为本轮任务拟一个语义标题。"
                    "优先概括已完成的工作，证据不足时只写任务主题。",
                    feature="hudCardTitle",
                )
                await set_title("ready", title, model)
            except (Exception, asyncio.CancelledError):
                await set_title("failed")
        except Exception:
            pass

    async def get_cached_text(
        self, text: str, digest: str, instruction: str, *, feature: str,
    ) -> tuple[str, str]:
        ready, cfg, _reason = ai_reviewer.is_flash_model_ready(self.state)
        if not ready or cfg is None or not token_config.get_token_policy(self.state)[feature]:
            raise ValueError("HUD model feature is no longer enabled")
        if feature == "hudCardTitle":
            cache, inflight = self.title_cache, self.title_inflight
        else:
            cache, inflight = self.prompt_cache, self.prompt_inflight
        model = cfg["model"]
        key = (digest, model)
        if key in cache:
            cache.move_to_end(key)
            return cache[key], model
        if pending := inflight.get(key):
            result = await asyncio.shield(pending)
            if result is None:
                raise ValueError("Shared HUD model request failed")
            return result, model

        pending = asyncio.get_running_loop().create_future()
        inflight[key] = pending
        result = None
        try:
            result, model = await self.generate_text(text, instruction, feature=feature, expected_model=model)
            cache[key] = result
            if len(cache) > _HUD_TEXT_CACHE_SIZE:
                cache.popitem(last=False)
            return result, model
        finally:
            inflight.pop(key)
            pending.set_result(result)

    @staticmethod
    def _normalize_review(parsed: dict[str, Any]) -> dict[str, Any] | None:
        verdict = str(parsed.get("verdict") or "").strip().lower()
        if verdict not in ("pass", "issues"):
            return None

        def _nonneg_int(key: str) -> int:
            raw = parsed.get(key)
            if isinstance(raw, bool):
                return 0
            try:
                val = int(raw or 0)
            except (TypeError, ValueError):
                return 0
            return val if val > 0 else 0

        p0, p1, p2 = _nonneg_int("p0"), _nonneg_int("p1"), _nonneg_int("p2")
        if p0 + p1 + p2 > 0:
            verdict = "issues"
        return {"verdict": verdict, "p0": p0, "p1": p1, "p2": p2}

    async def summarize_chat_turn(self, turn_id: int, *, automatic: bool = False, min_chars: int = 0) -> dict[str, Any]:
        """Use the stored, redacted reply for both automatic and manual summaries."""
        from .. import chat_transcripts

        if turn_id <= 0:
            return {"ok": False, "error": "无效的对话记录 ID"}
        inflight_key = (f"chat_turn:{self.state.resolve()}:{turn_id}", "reply")
        with _MANUAL_RETRY_LOCK:
            if inflight_key in _MANUAL_RETRY_INFLIGHT:
                return {"ok": False, "error": "该气泡正在总结中，请稍候"}
            _MANUAL_RETRY_INFLIGHT.add(inflight_key)
        try:
            row = await asyncio.to_thread(chat_transcripts.get_turn, self.state, turn_id)
            if not row:
                return {"ok": False, "error": "未找到对应的对话记录"}
            clean_text = _clean_hud_text(row["assistant_text"])
            if len(clean_text) <= min_chars or (automatic and row["ai_summary"]):
                return {"ok": False, "error": "无待总结的正文"}
            if not automatic and not ai_reviewer.is_flash_model_ready(self.state)[0]:
                return {"ok": False, "error": "请先配置并测通轻量 AI 模型"}
            summary, model = await self.generate_text(
                clean_text,
                "概括 Gemini 回复的核心结论与关键要点，省略客套，仅使用原文内容。",
                feature="hudChatSummary",
                force=not automatic,
            )
            written = await asyncio.to_thread(
                chat_transcripts.update_turn_summary, self.state, turn_id, summary, only_empty=automatic,
            )
            if not written:
                return {"ok": False, "error": "未找到对应的对话记录"}
            return {"ok": True, "summary": summary, "model": model}
        except Exception:
            return {"ok": False, "error": "AI 总结失败", "attempted": True}
        finally:
            with _MANUAL_RETRY_LOCK:
                _MANUAL_RETRY_INFLIGHT.discard(inflight_key)

    async def retry_summary(self, job_id: str, target: str, text: str) -> dict[str, Any]:
        """Manually trigger AI summary for a single bubble (bypasses 50-char threshold)."""
        from ...control_store import Store

        jid = str(job_id or "").strip()
        if jid.startswith("chat_turn:"):
            try:
                turn_id = int(jid.split(":", 1)[1])
            except ValueError:
                return {"ok": False, "error": "无效的对话记录 ID"}
            if str(target).strip().lower() != "reply":
                return {"ok": False, "error": "仅支持总结回复"}
            return await self.summarize_chat_turn(turn_id)
        mode = str(target or "").strip().lower()
        if not jid or mode not in ("reply", "prompt", "take"):
            return {"ok": False, "error": "无效的气泡摘要目标"}
        clean_text = _clean_hud_text(str(text or ""), is_prompt=(mode == "prompt"))
        if not clean_text:
            return {"ok": False, "error": "无可总结的正文"}
        ready, _cfg, _reason = ai_reviewer.is_flash_model_ready(self.state)
        if not ready:
            return {"ok": False, "error": "请先配置并测通轻量 AI 模型"}
        inflight_key = (jid, mode)
        with _MANUAL_RETRY_LOCK:
            if inflight_key in _MANUAL_RETRY_INFLIGHT:
                return {"ok": False, "error": "该气泡正在总结中，请稍候"}
            _MANUAL_RETRY_INFLIGHT.add(inflight_key)
        try:
            store = await asyncio.to_thread(Store, self.state / "control.sqlite3")

            async def write_status(
                status: str, summary: str = "", model: str = "", review: dict[str, Any] | None = None,
            ) -> bool:
                if mode == "prompt":
                    return await asyncio.to_thread(
                        store.update_engine_usage_prompt_summary, jid, summary, model, status, allow_retry=True,
                    )
                if mode == "take":
                    return await asyncio.to_thread(
                        store.update_engine_usage_take_summary, jid, summary, model, status, allow_retry=True,
                    )
                return await asyncio.to_thread(
                    store.update_engine_usage_summary, jid, summary, model, status, review, allow_retry=True,
                )

            if not await write_status("pending"):
                return {"ok": False, "error": "未找到对应的任务记录或已完成总结"}
            try:
                review: dict[str, Any] | None = None
                if mode == "prompt":
                    summary, model = await self.generate_text(
                        clean_text,
                        "概括 Gemini 派发或讨论的任务及关键要求，省略客套，仅使用提问正文中的内容。",
                        feature="hudChatSummary",
                        force=True,
                    )
                elif mode == "take":
                    summary, model = await self.generate_text(
                        clean_text,
                        "精简提炼 Gemini 的独立观点与核心判断，保留关键结论和分歧点，仅使用原文内容。",
                        feature="hudChatSummary",
                        force=True,
                    )
                else:
                    summary, model, review = await self.generate_reply_summary(
                        clean_text,
                        "概括助手回复，保留关键结论，仅使用回复中的内容。",
                        feature="hudChatSummary",
                        force=True,
                    )
                await write_status("ready", summary, model, review)
                return {"ok": True, "summary": summary, "model": model, "review": review}
            except Exception as exc:
                await write_status("failed")
                return {"ok": False, "error": str(exc) or "AI 总结失败"}
        finally:
            with _MANUAL_RETRY_LOCK:
                _MANUAL_RETRY_INFLIGHT.discard(inflight_key)

    async def _call_hud_json(
        self,
        text: str,
        instruction: str,
        *,
        feature: str,
        output_instruction: str,
        expected_model: str | None = None,
        force: bool = False,
    ) -> tuple[dict[str, Any], str]:
        ready, cfg, _reason = ai_reviewer.is_flash_model_ready(self.state)
        if not ready or cfg is None or (not force and not token_config.get_token_policy(self.state)[feature]):
            raise ValueError("HUD model feature is no longer enabled")
        if expected_model is not None and cfg["model"] != expected_model:
            raise ValueError("HUD model changed")
        call_cfg = ai_reviewer.with_min_timeout(cfg, 30.0)
        is_title = feature == "hudCardTitle"
        target_key = "title" if is_title else "summary"
        last_exc: Exception | None = None
        for attempt in range(2):
            if attempt > 0:
                await asyncio.sleep(1.0)
                ready, cfg, _reason = ai_reviewer.is_flash_model_ready(self.state)
                if not ready or cfg is None or (not force and not token_config.get_token_policy(self.state)[feature]):
                    raise ValueError("HUD model feature is no longer enabled")
                if expected_model is not None and cfg["model"] != expected_model:
                    raise ValueError("HUD model changed")
                call_cfg = ai_reviewer.with_min_timeout(cfg, 30.0)
            try:
                raw = await asyncio.to_thread(
                    ai_reviewer._call_llm,
                    call_cfg,
                    instruction + output_instruction,
                    text,
                    max_tokens=None,
                )
                parsed = ai_reviewer._extract_json_object(raw)
                result = parsed.get(target_key) if isinstance(parsed, dict) else None
                if isinstance(result, str) and result.strip():
                    return parsed, cfg["model"]
                last_exc = ValueError("Missing HUD model response")
            except Exception as exc:
                last_exc = exc
                http_code = getattr(exc, "code", None)
                if isinstance(http_code, int) and 400 <= http_code < 500 and http_code not in (408, 429):
                    break
        raise last_exc if last_exc is not None else ValueError("Missing HUD model response")

    async def generate_reply_summary(
        self, text: str, instruction: str, *, feature: str = "hudChatSummary", force: bool = False,
    ) -> tuple[str, str, dict[str, Any] | None]:
        output_instruction = (
            '使用 1 至 2 句简体中文，目标 50 至 100 字。输出 JSON 对象 '
            '{"summary":"…","verdict":"none","p0":0,"p1":0,"p2":0}；'
            '仅当回复属于代码审查/盲审/复审结论时，将 verdict 设为 "pass"（通过且无未闭环问题）'
            '或 "issues"（存在未闭环问题，准确填写未闭环的 p0/p1/p2 整数个数）；'
            '非审查类普通对话/调查分析/实现汇报一律设 verdict 为 "none" 且数量为 0。'
        )
        parsed, model = await self._call_hud_json(
            text, instruction, feature=feature, output_instruction=output_instruction, force=force,
        )
        summary = str(parsed.get("summary") or "").strip()
        return summary, model, self._normalize_review(parsed)

    async def generate_text(
        self, text: str, instruction: str, *, feature: str, expected_model: str | None = None, force: bool = False,
    ) -> tuple[str, str]:
        is_title = feature == "hudCardTitle"
        output_instruction = (
            '使用简洁中文，目标 10 至 18 字，最多 24 字，不加引号、书名号或句号。输出 JSON 对象 {"title":"…"}。'
            if is_title else '使用 1 至 2 句简体中文，目标 50 至 100 字。输出 JSON 对象 {"summary":"…"}。'
        )
        parsed, model = await self._call_hud_json(
            text, instruction, feature=feature, output_instruction=output_instruction,
            expected_model=expected_model, force=force,
        )
        result = str(parsed.get("title" if is_title else "summary") or "").strip()
        if is_title:
            result = " ".join(result.translate(_HUD_TITLE_QUOTES).split())[:24].rstrip("。. ")
        if not result:
            raise ValueError("Missing HUD model response")
        return result, model

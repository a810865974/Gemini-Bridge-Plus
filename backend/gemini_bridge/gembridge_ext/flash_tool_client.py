"""Streaming OpenAI-compatible tool loop for the verified flash model."""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import httpx

from . import ai_reviewer

DEFAULT_IDLE_TIMEOUT_SEC = 180.0
DEFAULT_MAX_CONTEXT_TOKENS = 900_000


def _stream(client: httpx.Client, cfg: dict, body: dict, deadline: float | None,
            idle_timeout_sec: float = DEFAULT_IDLE_TIMEOUT_SEC) -> tuple[str, str, list, str, int]:
    url = cfg["baseUrl"].rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    headers = {"Accept": "text/event-stream"}
    if cfg.get("apiKey"):
        headers["Authorization"] = f"Bearer {cfg['apiKey']}"
    reasoning, content, calls = [], [], {}
    finish = ""
    prompt_tokens = 0
    has_idle = idle_timeout_sec is not None and float(idle_timeout_sec) > 0.0
    rem = None if deadline is None else max(0.01, deadline - time.monotonic())
    if has_idle:
        eff_read = float(idle_timeout_sec) if rem is None else min(float(idle_timeout_sec), rem)
        eff_conn = min(10.0, eff_read)
    else:
        eff_read = rem
        eff_conn = 10.0 if rem is None else min(10.0, rem)
    eff_bound = 30.0 if eff_read is None else min(30.0, eff_read)
    timeout = httpx.Timeout(connect=eff_conn, read=eff_read, write=eff_bound, pool=eff_bound)
    with client.stream("POST", url, headers=headers, json=body, timeout=timeout) as response:
        response.raise_for_status()
        last_rx = time.monotonic()
        for line in response.iter_lines():
            now = time.monotonic()
            if (has_idle and now - last_rx >= float(idle_timeout_sec)) or (deadline is not None and now >= deadline):
                raise TimeoutError
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if not data:
                continue
            last_rx = now
            if data == "[DONE]":
                break
            event = json.loads(data)
            if event.get("error"):
                raise RuntimeError("gateway_error")
            usage = event.get("usage")
            if isinstance(usage, dict) and isinstance(usage.get("prompt_tokens"), int):
                prompt_tokens = usage["prompt_tokens"]
            if not event.get("choices"):
                continue
            choice = event["choices"][0]
            finish = choice.get("finish_reason") or finish
            delta = choice.get("delta") or {}
            reasoning.append(delta.get("reasoning_content") or "")
            content.append(delta.get("content") or "")
            for part in delta.get("tool_calls") or []:
                call = calls.setdefault(part.get("index", 0), {
                    "id": "", "type": "function", "function": {"name": "", "arguments": ""},
                })
                fn = part.get("function") or {}
                if part.get("id") and part["id"] != call["id"]:
                    call["id"] += part["id"]
                if fn.get("name") and fn["name"] != call["function"]["name"]:
                    call["function"]["name"] += fn["name"]
                call["function"]["arguments"] += fn.get("arguments") or ""
    return "".join(content).strip(), "".join(reasoning), [calls[i] for i in sorted(calls)], finish, prompt_tokens


def _stream_with_retry(
    client: httpx.Client,
    cfg: dict,
    body: dict[str, Any],
    deadline: float | None,
    idle_timeout_sec: float,
    include_usage: bool,
) -> tuple[tuple[str, str, list, str, int], bool]:
    rate_retries = 0
    transport_retries = 0
    downgraded = False
    response: tuple[str, str, list, str, int] | None = None
    while True:
        try:
            response = _stream(client, cfg, body, deadline, idle_timeout_sec)
            break
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            if code == 400 and include_usage and not downgraded:
                include_usage = False
                downgraded = True
                body.pop("stream_options", None)
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError from exc
                continue
            if code == 429 and rate_retries < 2:
                raw_ra = exc.response.headers.get("Retry-After", "")
                try:
                    delay = max(0.5, min(5.0, float(raw_ra)))
                except ValueError:
                    delay = float(rate_retries + 1)
                if deadline is not None:
                    rem_wait = deadline - time.monotonic()
                    if rem_wait <= 0:
                        raise TimeoutError from exc
                    delay = min(delay, rem_wait)
                rate_retries += 1
                time.sleep(delay)
                continue
            raise
        except (httpx.RemoteProtocolError, httpx.ReadError) as exc:
            if transport_retries < 2:
                delay = float(transport_retries + 1)
                if deadline is not None:
                    rem_wait = deadline - time.monotonic()
                    if rem_wait <= 0:
                        raise TimeoutError from exc
                    delay = min(delay, rem_wait)
                transport_retries += 1
                time.sleep(delay)
                continue
            raise
    if response is None:
        raise RuntimeError("stream_retry_exhausted")
    return response, include_usage


def _execute(call: dict, executor: Callable[[str, dict], str]) -> str:
    function = call["function"]
    try:
        args = json.loads(function["arguments"] or "{}")
        if not isinstance(args, dict):
            return "ERROR: expected object"
        return executor(function["name"], args)
    except Exception as exc:
        return f"ERROR: {type(exc).__name__}"


class _LoopGuard:
    """Detect degenerate identical-repeat or strict A->B->A->B ping-pong tool call loops."""

    def __init__(self, repeat_threshold: int = 3) -> None:
        self._repeat_threshold = max(2, int(repeat_threshold))
        self._history: list[str] = []
        self.triggered = False
        self.reason = ""

    @staticmethod
    def signature(call: dict[str, Any]) -> str:
        fn = call.get("function") or {}
        name = str(fn.get("name") or "")
        raw_args = fn.get("arguments")
        if isinstance(raw_args, dict):
            norm = json.dumps(raw_args, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        else:
            raw_str = "" if raw_args is None else str(raw_args)
            try:
                parsed = json.loads(raw_str or "{}")
                norm = json.dumps(parsed, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            except (TypeError, ValueError):
                norm = raw_str.strip()
        return f"{name}:{norm}"

    def record(self, call: dict[str, Any]) -> bool:
        self._history.append(self.signature(call))
        if not self.triggered:
            self._evaluate()
        return self.triggered

    def record_calls(self, calls: list[dict[str, Any]]) -> bool:
        for call in calls:
            self.record(call)
        return self.triggered

    def _evaluate(self) -> None:
        n = len(self._history)
        k = self._repeat_threshold
        if n >= k and len(set(self._history[-k:])) == 1:
            self.triggered = True
            self.reason = f"consecutive_repeat:{k}"
            return
        if n >= 4:
            a1, b1, a2, b2 = self._history[-4:]
            if a1 == a2 and b1 == b2 and a1 != b1:
                self.triggered = True
                self.reason = "ping_pong:ABAB"


def run_tool_loop(
    state_dir: Path, system_prompt: str, user_prompt: str, tools: list[dict],
    tool_executor: Callable[[str, dict], str], max_rounds: int = 0, max_calls: int = 0,
    timeout_sec: float = 0.0, final_max_tokens: int | None = None, tool_max_tokens: int | None = None,
    on_progress: Callable[[dict], None] | None = None, http_client: httpx.Client | None = None,
    idle_timeout_sec: float = DEFAULT_IDLE_TIMEOUT_SEC, max_context_tokens: int = DEFAULT_MAX_CONTEXT_TOKENS,
) -> dict[str, Any]:
    start = time.monotonic()
    deadline = (start + timeout_sec) if (timeout_sec and timeout_sec > 0) else None
    ready, cfg, reason = ai_reviewer.is_flash_model_ready(state_dir)
    if not ready:
        return dict(ok=False, error="flash_model_not_ready", reason=reason)
    cfg = cfg or ai_reviewer.load_review_config(state_dir)
    if cfg.get("provider") == "gemini":
        return dict(ok=False, error="provider_not_supported", reason="project_scout 仅支持 OpenAI 兼容流式端点")
    include_usage = True
    messages: list[dict] = [
        dict(role="system", content=system_prompt), dict(role="user", content=user_prompt),
    ]
    messages_chars = sum(len(json.dumps(m, ensure_ascii=False)) + 2 for m in messages)
    trace, evidence, previews = [], [], []
    count = 0
    prompt_tokens = next_prompt_tokens = 0
    loop_guard = _LoopGuard()
    answer = finish = error = ""
    forced = False
    round_limit = int(max_rounds) if (max_rounds and int(max_rounds) > 0) else None
    call_limit = int(max_calls) if (max_calls and int(max_calls) > 0) else None
    context_limit = int(max_context_tokens) if (max_context_tokens and int(max_context_tokens) > 0) else None
    try:
        with (nullcontext(http_client) if http_client is not None else httpx.Client()) as client:
            number = 0
            while round_limit is None or number < round_limit:
                number += 1
                remaining = (deadline - time.monotonic()) if deadline is not None else None
                if remaining is not None and remaining <= 0:
                    raise TimeoutError
                low_time = remaining is not None and remaining <= min(10.0, timeout_sec * 0.1)
                forced = (
                    (round_limit is not None and number == round_limit)
                    or (call_limit is not None and count >= call_limit)
                    or (context_limit is not None and next_prompt_tokens >= context_limit)
                    or low_time or loop_guard.triggered
                )
                body: dict[str, Any] = dict(
                    model=cfg["model"],
                    messages=list(messages),
                    stream=True,
                )
                if include_usage:
                    body["stream_options"] = {"include_usage": True}
                tok_limit = final_max_tokens if forced else tool_max_tokens
                if tok_limit is not None and int(tok_limit) > 0:
                    body["max_tokens"] = int(tok_limit)
                if forced:
                    body["messages"].append(dict(
                        role="user",
                        content="停止调用工具，立即严格按固定极简格式（结论/锚点/缺口，禁止表格与废话）输出最终简报。",
                    ))
                else:
                    body["tools"] = tools
                response, include_usage = _stream_with_retry(
                    client, cfg, body, deadline, idle_timeout_sec, include_usage,
                )
                answer, reasoning, calls, finish, round_prompt_tokens = response
                if round_prompt_tokens > 0:
                    prompt_tokens = round_prompt_tokens
                else:
                    forced_extra = (len(json.dumps(body["messages"][-1], ensure_ascii=False)) + 2) if forced else 0
                    prompt_tokens = (messages_chars + forced_extra) // 3
                next_prompt_tokens = prompt_tokens
                if forced:
                    calls = []
                elif call_limit is not None:
                    calls = calls[:max(0, call_limit - count)]
                if reasoning:
                    previews.append(reasoning[:160])
                step = dict(round=number, elapsed=round(time.monotonic() - start, 3),
                            tools=[c["function"]["name"] for c in calls], reasoning_preview=reasoning[:160],
                            prompt_tokens=prompt_tokens)
                trace.append(step)
                if on_progress:
                    on_progress(step.copy())
                if not calls or finish == "length":
                    break
                message = dict(role="assistant", content=answer or None, tool_calls=calls)
                if reasoning:
                    message["reasoning_content"] = reasoning
                messages.append(message)
                added_chars = len(json.dumps(message, ensure_ascii=False)) + 2
                answer = ""
                for call in calls:
                    if deadline is not None and time.monotonic() >= deadline:
                        raise TimeoutError
                    result = _execute(call, tool_executor)
                    count += 1
                    if result and not result.startswith(("ERROR:", "EMPTY_", "NO_MATCH")):
                        evidence.append(result[:320])
                    tool_msg = dict(role="tool", tool_call_id=call["id"], content=result)
                    messages.append(tool_msg)
                    added_chars += len(json.dumps(tool_msg, ensure_ascii=False)) + 2
                messages_chars += added_chars
                next_prompt_tokens = prompt_tokens + (added_chars // 3)
                loop_guard.record_calls(calls)
    except (TimeoutError, httpx.TimeoutException):
        error = finish = "timeout"
    except Exception as exc:
        error, finish = type(exc).__name__, "error"
    fallback = bool(error or finish == "length" or not answer)
    if fallback:
        if answer:
            answer = f"{answer}\n\n[已截断：以上为已生成简报，完整证据见 evidence 字段]"
        else:
            answer = "简报未完成，已收集的证据如下\n" + "\n".join(evidence[:5]) if evidence else "简报未完成，暂无可用证据。"
    return dict(ok=not error, model=cfg["model"], answer=answer, reasoning_summary="\n".join(previews),
                rounds=len(trace), tool_calls=count, prompt_tokens=prompt_tokens,
                elapsed_sec=round(time.monotonic() - start, 3),
                finish_reason=finish, forced_wrapup=forced, fallback_used=fallback, fallback=fallback,
                truncated=fallback, loop_guard_triggered=loop_guard.triggered,
                loop_guard_reason=loop_guard.reason, trace=trace, error=error)


_llm_usage = threading.local()


def reset_last_llm_usage() -> None:
    _llm_usage.value = {}


def get_last_llm_usage() -> dict[str, int]:
    return getattr(_llm_usage, "value", {})


def extract_response_usage(payload: Any, provider: str) -> dict[str, int]:
    if not isinstance(payload, dict):
        return {}
    if provider == "gemini":
        data = payload.get("usageMetadata")
        keys = ("promptTokenCount", "candidatesTokenCount", "totalTokenCount")
    else:
        data = payload.get("usage")
        keys = ("prompt_tokens", "completion_tokens", "total_tokens")
    if not isinstance(data, dict):
        return {}
    usage: dict[str, int] = {}
    for name, key in zip(("prompt_tokens", "completion_tokens", "total_tokens"), keys):
        value = data.get(key)
        if type(value) is int and value >= 0:
            usage[name] = value
    subtotal = usage.get("prompt_tokens", 0) + usage.get("completion_tokens", 0)
    if subtotal:
        usage.setdefault("total_tokens", subtotal)
    return usage


def post_llm_completion(
    cfg: dict[str, Any],
    system_prompt: str,
    user_prompt: str = "",
    *,
    user_content: list[dict[str, Any]] | None = None,
    extra_body: dict[str, Any] | None = None,
    fallback_reasoning: bool = False,
    max_tokens: int | None = 400,
    timeout: float | None = 120.0,
    error_cls: type[Exception] = RuntimeError,
    read_error: Callable[[urllib.error.HTTPError], str] | None = None,
    state_dir: Path | None = None,
) -> str:
    from . import redactor

    _llm_usage.value = {}
    provider = cfg["provider"]
    base_url = cfg["baseUrl"].rstrip("/")
    model = cfg["model"]
    api_key = cfg["apiKey"]

    if provider == "gemini":
        redacted_prompt = redactor.redact_text(user_prompt, state_dir=state_dir)
        url = f"{base_url}/models/{urllib.parse.quote(model, safe='')}:generateContent"
        if api_key:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}key={urllib.parse.quote(api_key, safe='')}"
        body: dict[str, Any] = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": redacted_prompt}]}],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
                **({"maxOutputTokens": int(max_tokens)} if max_tokens is not None and int(max_tokens) > 0 else {}),
            },
        }
        headers = {"Content-Type": "application/json", "User-Agent": "Gemini-Bridge-Plus-Reviewer/1.0"}
    else:
        if user_content is not None:
            user_msg_content: Any = [
                {**item, "text": redactor.redact_text(str(item.get("text") or ""), state_dir=state_dir)}
                if isinstance(item, dict) and item.get("type") == "text"
                else item
                for item in user_content
            ]
        else:
            user_msg_content = redactor.redact_text(user_prompt, state_dir=state_dir)
        url = f"{base_url}/chat/completions" if not base_url.endswith("/chat/completions") else base_url
        body = {
            "model": model,
            "temperature": 0.1,
            **({"max_tokens": int(max_tokens)} if max_tokens is not None and int(max_tokens) > 0 else {}),
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_msg_content},
            ],
        }
        if extra_body:
            body.update(extra_body)
        headers = {"Content-Type": "application/json", "User-Agent": "Gemini-Bridge-Plus-Reviewer/1.0"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST", headers=headers)
    urlopen_kwargs: dict[str, Any] = {"timeout": timeout} if timeout is not None else {}
    payload: dict[str, Any] = {}
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, **urlopen_kwargs) as resp:
                payload = json.loads(resp.read(4 * 1024 * 1024).decode("utf-8", errors="replace"))
            break
        except urllib.error.HTTPError as exc:
            if exc.code == 429 and attempt < 2:
                raw_ra = exc.headers.get("Retry-After", "") if getattr(exc, "headers", None) else ""
                try:
                    delay = max(0.5, min(5.0, float(raw_ra)))
                except (TypeError, ValueError):
                    delay = float(attempt + 1)
                try:
                    exc.close()
                except Exception:
                    pass
                time.sleep(delay)
                continue
            try:
                detail = read_error(exc) if read_error else str(exc)
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
            raise error_cls(exc.code, detail) from exc

    _llm_usage.value = extract_response_usage(payload, provider)
    if provider == "gemini":
        candidates = payload.get("candidates") or []
        parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
        return "".join(str(p.get("text") or "") for p in parts).strip()

    choices = payload.get("choices") or []
    msg = (choices[0].get("message") or {}) if choices and isinstance(choices[0], dict) else {}
    content = msg.get("content")
    if isinstance(content, list):
        answer = "".join(str(item.get("text") or "") for item in content if isinstance(item, dict)).strip()
    else:
        answer = str(content or "").strip()
    if not answer and fallback_reasoning and msg.get("reasoning_content"):
        answer = str(msg.get("reasoning_content") or "").strip()
    return answer

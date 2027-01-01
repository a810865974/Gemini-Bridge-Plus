"""Scene prompt constants and bounded full-text phrase matcher for host turn intent."""
from __future__ import annotations

import re

ROUNDTABLE_SCENE_PROMPT = (
    "[ROUNDTABLE] 宿主必须作为独立一方先提出自己的判断、理由和质疑，逐项回应其他参与方。"
    "存在分歧必须继续多轮讨论，直至全员明确确认一致。"
    "禁止只做主持、投票代替共识或虚构同意；无法收敛时如实说明未决项。"
)

REVIEW_SOP_SCENE_PROMPT = (
    "[REVIEW_SOP] ①按批准方案选择审核方，分身按任务难度与影响面选档（不按字数）。"
    "②首轮独立新开（禁带旧 conversation_id），提供实际变更与验收范围。"
    "③同范围R2+续接各引擎R1原会话逐项核实。"
    "④修改后按最新版本补审，缺章不得结单或提交。"
    "⑤审核终态异常立即停手询问用户，禁止自行降级或跳过。"
)

REVIEW_STOP_GATE_TEXT = (
    "[REVIEW_STOP_GATE] 外部审核发生终态异常（failed/error/timeout/cancelled），"
    "必须立即停手向用户说明原因并等待决策，严禁自行降级模型、重试绕过或单方放行。"
)

SCENE_PROMPTS: dict[str, str] = {
    "roundtable": ROUNDTABLE_SCENE_PROMPT,
    "review": REVIEW_SOP_SCENE_PROMPT,
}

_MAX_SCAN_CHARS = 8000

_QUOTED_SPAN_RE = re.compile(
    r'"[^"\n]{1,200}"|“[^”\n]{1,200}”|「[^」\n]{1,200}」|『[^』\n]{1,200}』'
    r"|(?<![A-Za-z0-9])'[^'\n]{1,120}'(?![A-Za-z0-9])"
)
_CLAUSE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_META_TAG_RE = re.compile(r"\[(?:ROUNDTABLE|REVIEW_SOP|REVIEW_STOP_GATE)\]")

_RT_STRONG_RE = re.compile(r"圆桌|三方讨论|多方讨论|达成共识|统一意见")
_RT_CONT_RE = re.compile(
    r"再讨论一轮|继续讨论|继续收敛|看看你们的分歧|问问它同不同意|问问他们同不同意|另外两家"
)
_RT_COMPOUND_RE = re.compile(
    r"(?:和|跟|找|让|拉上|叫上|问问|联合)[^。！？!?；;\n]{0,12}"
    r"(?:(?<![a-z0-9_])(?:codex|agy|gpt|gemini|copilot)(?![a-z0-9_])|分身|多方|三方|两方|各引擎)"
    r"[^。！？!?；;\n]{0,24}"
    r"(?:讨论|聊聊|商量|碰一下|对齐|辩论|说说看法|怎么看|意见|一起看)",
    re.IGNORECASE,
)
_RT_NEG_RE = re.compile(
    r"(?:不要|不用|别|无需|不必|不需要|停止|结束|取消|跳过)[^，,。；;\n]{0,14}"
    r"(?:讨论|圆桌|商量|聊聊|辩论|对齐|达成共识|统一意见|继续收敛|问问|再讨论|一起看|说说看法|怎么看)"
)
_RT_META_RE = re.compile(
    r"(?:整理|归档|导出|查看|检查|测试|修改|改|写|更新|重构|实现|优化|调试)[^，,。；;\n]{0,8}"
    r"(?:圆桌|提示词|规则|正则|逻辑|记录|纪要)"
    r"|(?:圆桌|三方讨论|多方讨论)的?(?:记录|纪要|日志|总结|提示词|规则|正则|逻辑|模板|测试|场景|意图|匹配)"
)
_RT_BIZ_OBJ_RE = re.compile(
    r"看额度|查额度|还有多少额度|多少额度|剩余额度|把按钮改|改按钮|改正则|改逻辑"
)

_REV_HIT_RE = re.compile(
    r"代码审查|双审|外审|(?<![a-z0-9_])code\s+review(?![a-z0-9_])"
    r"|帮我(?:审|复审)一下|复审一下|让\s*(?:分身|copilot)\s*审",
    re.IGNORECASE,
)
_REV_NEG_RE = re.compile(
    r"(?:不要|不用|别|无需|不必|不需要|跳过|免去|取消|先不)[^，,。；;\n]{0,12}"
    r"(?:代码审查|审查|外审|双审|复审|审一下|code\s+review|让\s*(?:分身|copilot)\s*审)",
    re.IGNORECASE,
)
_REV_META_RE = re.compile(
    r"(?:修改|改|查看|看|检查|调试|测试|重构|优化|实现|更新|写)[^，,。；;\n]{0,8}"
    r"(?:代码审查|审查|外审|双审)(?:逻辑|状态|规则|流程|提示词|代码|正则|测试|记录|结果)"
)


def _strip_fences_and_quotes(text: str) -> str:
    """Drop fenced code blocks and quoted examples in O(n) time."""
    if "```" in text:
        parts = text.split("```")
        text = "\n".join(part for idx, part in enumerate(parts) if idx % 2 == 0)
    return _QUOTED_SPAN_RE.sub(" ", text)


def match_turn_scenes(raw_prompt: str | None) -> tuple[str, ...]:
    """Match scene intents on bounded full prompt text without cross-clause stitching."""
    if not raw_prompt:
        return ()
    text = _strip_fences_and_quotes(str(raw_prompt)[:_MAX_SCAN_CHARS])
    matched: set[str] = set()
    for raw_clause in _CLAUSE_SPLIT_RE.split(text):
        clause = raw_clause.strip()
        if not clause or _META_TAG_RE.search(clause):
            continue
        if (
            "roundtable" not in matched
            and not _RT_NEG_RE.search(clause)
            and not _RT_META_RE.search(clause)
            and not _RT_BIZ_OBJ_RE.search(clause)
            and (
                _RT_STRONG_RE.search(clause)
                or _RT_CONT_RE.search(clause)
                or _RT_COMPOUND_RE.search(clause)
            )
        ):
            matched.add("roundtable")
        if (
            "review" not in matched
            and not _REV_NEG_RE.search(clause)
            and not _REV_META_RE.search(clause)
            and _REV_HIT_RE.search(clause)
        ):
            matched.add("review")
        if len(matched) == len(SCENE_PROMPTS):
            break
    return tuple(sorted(matched))


REVIEW_TERMINAL_FAIL_STATUSES = frozenset({"failed", "error", "timeout", "cancelled", "interrupted"})

"""R-278：专注写作里「选中一段让 AI 改写/扩写」的服务层。

只管一次同步调用：拼上下文 → 调模型 → 清洗 → 长度护栏。
不读草稿、不落库（新稿还没保存也能用）；人设取当前主博主，保证口吻一致。
"""

from __future__ import annotations

import re
import time

from sqlalchemy.orm import Session

from ..core.log import get_logger
from . import llm_router
from .draft_meta_suggest import persona_lines
from .llm import LLMError
from .prompt_service import get_prompt

log = get_logger("draft_rewrite")

# R-255：代码默认/回退；运行时调用点走 get_prompt 读表。
SELECTION_REWRITE_SYSTEM = (
    "你是短视频口播稿编辑。作者会给你「选中的一段」，以及它的前后文和整篇标题。\n"
    "请完成其中一个任务：\n"
    "- 改写：保持原意与信息量，换成更口语、更像作者本人说的话，去掉书面语与 AI 腔；长度约原文的 0.8~1.2 倍。\n"
    "- 扩写：保留原有信息，把已有的意思说得更具体（动作、细节、情绪），长度不超过原文的 1.8 倍。\n"
    "硬规则：\n"
    "1. 只输出改写后的这一段纯文本；不要解释、不要引号、不要 Markdown 代码块、不要标题。\n"
    "2. 不新增原文没有的事实、数字、人名、机构与结论；扩写只能把原文已有的意思说得更具体。\n"
    "3. 保持人称与语气，符合作者人设；保留原有段落结构。"
)

MAX_TEXT_CHARS = 2000
CONTEXT_CHARS = 200
MAX_TITLE_CHARS = 120
MAX_PERSONA_LINES = 20
OUTPUT_CAP_BASE = 600
OUTPUT_CAP_RATIO = 2.2
OUTPUT_CAP_EXTRA = 50
CALL_TIMEOUT_SECONDS = 30
MAX_TOKENS = 1200
TEMPERATURE = 0.6

_LABEL_RE = re.compile(r"^(改写|扩写|结果|输出|修改后)\s*[:：]\s*")
_QUOTE_PAIRS = {"“": "”", '"': '"', "'": "'"}


def clean_output(raw: str) -> str:
    """去代码围栏/开头标签/包裹引号；返回空串表示模型没给出可用内容。"""
    s = (raw or "").strip().lstrip("\ufeff")
    if s.startswith("```"):
        lines = s.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        s = "\n".join(lines).strip()
    s = _LABEL_RE.sub("", s, count=1)
    if len(s) >= 2 and s[0] in _QUOTE_PAIRS and s[-1] == _QUOTE_PAIRS[s[0]]:
        s = s[1:-1].strip()
    return s


def output_limit(text: str) -> int:
    """异常输出护栏：正常改写/扩写远小于它；超过就按模型异常处理，不静默截断。"""
    return max(OUTPUT_CAP_BASE, int(len(text) * OUTPUT_CAP_RATIO) + OUTPUT_CAP_EXTRA)


def _build_messages(db: Session, text: str, before: str, after: str, title: str, mode: str) -> list[dict]:
    parts: list[str] = []
    title = (title or "").strip()[:MAX_TITLE_CHARS]
    if title:
        parts.append(f"【标题】{title}")
    from .author_samples import collect_samples
    from .creator_service import current_creator_id

    creator_id = current_creator_id(db)
    if creator_id:
        samples = collect_samples(db, creator_id, title + " " + text, limit=1)["samples"]
        if samples:
            parts.append("【本人原话，只参考表达和节奏，禁止照抄或引入新事实】\n" + samples[0]["quote"])
    persona = persona_lines(db)
    if persona:
        parts.append("【作者人设】\n" + "\n".join(f"- {line}" for line in persona[:MAX_PERSONA_LINES]))
    if before:
        parts.append(f"【前文】\n{before[-CONTEXT_CHARS:]}")
    parts.append(f"【选中原文】\n{text}")
    if after:
        parts.append(f"【后文】\n{after[:CONTEXT_CHARS]}")
    parts.append("【任务】扩写" if mode == "expand" else "【任务】改写")
    return [
        {"role": "system", "content": get_prompt("draft_selection_rewrite", db)},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def rewrite_selection_text(
    db: Session,
    *,
    text: str,
    before: str = "",
    after: str = "",
    title: str = "",
    mode: str = "rewrite",
) -> str:
    """同步改写/扩写一段；失败抛 LLMError（API 层统一转 502，正文不动）。"""
    text = (text or "").strip()
    if not text:
        raise LLMError("选中内容不能为空")
    if len(text) > MAX_TEXT_CHARS:
        raise LLMError("选中内容过长")

    messages = _build_messages(db, text, before or "", after or "", title or "", mode)
    started = time.monotonic()
    try:
        llm = llm_router.primary_llm(db, "draft_meta")
        raw = llm.chat(
            messages,
            temperature=TEMPERATURE,
            max_tokens=MAX_TOKENS,
            timeout_seconds=CALL_TIMEOUT_SECONDS,
        )
        out = clean_output(raw)
        if not out:
            raise LLMError("返回空正文")
        limit = output_limit(text)
        if len(out) > limit:
            raise LLMError(f"返回内容超出上限（{len(out)} > {limit}）")
    except LLMError as exc:
        log.warning(
            "selection_rewrite failed mode=%s in=%d ms=%d reason=%s",
            mode,
            len(text),
            int((time.monotonic() - started) * 1000),
            exc,
        )
        raise
    log.info(
        "selection_rewrite ok mode=%s in=%d out=%d ms=%d model=%s",
        mode,
        len(text),
        len(out),
        int((time.monotonic() - started) * 1000),
        getattr(llm, "model", ""),
    )
    return out


__all__ = [
    "SELECTION_REWRITE_SYSTEM",
    "clean_output",
    "output_limit",
    "rewrite_selection_text",
]

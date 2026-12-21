"""与提词器 promptText + spokenCharCount 保持一致。"""

import re
from typing import Any

MIN_CHARS = 240
CHARS_PER_SECOND = 4


def duration(script: str) -> dict[str, Any]:
    chars = 0
    for line in script.split("\n"):
        if re.match(r"^\s*(?:```|~~~)", line) or re.fullmatch(r"(?:[-*_]\s*){3,}|[\s:|-]*-[\s:|-]*", line.strip()):
            continue
        if len(line.strip()) > 1 and line.strip().startswith("|") and line.strip().endswith("|"):
            line = line.replace("|", " ")
        line = re.sub(r'!?\[([^\]]*)\]\([^)\s]*(?:\s+"[^"]*")?\)', r"\1", line)
        line = re.sub(r"<(?:https?|mailto):[^>\s]+>", "", line)
        line = re.sub(r"`([^`\n]*)`", r"\1", line)
        for mark in (r"\*\*", "__", "~~"):
            line = re.sub(mark + r"(.+?)" + mark, r"\1", line)
        line = re.sub(r"\*([^*\n]+)\*", r"\1", line)
        line = re.sub(r"(^|\s)_([^_\n]+)_(?=\s|$)", r"\1\2", line)
        line = re.sub(r"</?[a-zA-Z][^>\n]*>", "", line)
        line = re.sub(r"\\([\\`*_{}[\]()#+.!-])", r"\1", line)
        line = re.sub(r"^\s{0,3}#{1,6}\s+", "", line)
        line = re.sub(r"^\s{0,3}>\s?", "", line)
        line = re.sub(r"^\s*(?:[-*+]|[0-9]+[.)])\s+", "", line)
        # JavaScript 字符串按 UTF-16 计数，表情等可能占两个单位。
        chars += len(re.sub(r"[\s\ufeff]", "", line).encode("utf-16-le")) // 2
    return {"chars": chars, "seconds": chars / CHARS_PER_SECOND, "min_chars": MIN_CHARS,
            "missing_chars": max(0, MIN_CHARS - chars), "met": chars >= MIN_CHARS}

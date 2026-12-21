"""仅供创作记录和公开来源使用的字段清理。"""
from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

_PRIVATE = re.compile(
    r"(?i)(?:\b(?:bearer|basic)\s+\S+|\bsk-[\w-]{8,}|"
    r"(?:authorization|cookie|api[_-]?key|(?:access[_-]?|refresh[_-]?)?token|password|secret(?:_key)?"
    r"|system[_ -]?prompt|系统提示词|密钥)[\"']?\s*[:=：]\s*[^\n]+)"
)
_UNSAFE_URL = re.compile(r"[\s\x00-\x1f\x7f\\]")


def safe_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return _PRIVATE.sub("〔已隐藏〕", value)


def safe_query(value: object) -> str | None:
    if not isinstance(value, str) or _PRIVATE.search(value):
        return None
    return value.strip()[:100] or None


def safe_url(value: object) -> str | None:
    if not isinstance(value, str) or not value or _UNSAFE_URL.search(value):
        return None
    try:
        parts = urlsplit(value)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
                or parts.port == 0 or _PRIVATE.search(unquote(value)) or "%" in parts.hostname):
            return None
        parts.hostname.encode("idna")
    except (ValueError, UnicodeError):
        return None
    return value


def public_note(value: object) -> str:
    """旧运行说明可能拼接供应商原始异常，只保留阶段和处置结果。"""
    text = safe_text(value)
    if re.search(r"Traceback|(?:https?://|HTTP [45]\d\d|request_id|error_code)|[\[{].*[\]}]", text, re.I):
        return "该步骤未完成，请查看已保存的结果"
    return re.sub(r"(失败|中断)(?:：|（).*?(?=，已|，保留|；切换|$)", r"\1", text)


def as_dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def array(value: object) -> list:
    return value if isinstance(value, list) else []


def objects(value: object) -> list[dict]:
    return [v for v in array(value) if isinstance(v, dict)]


def number(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None

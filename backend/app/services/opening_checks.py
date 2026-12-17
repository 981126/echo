"""R-266：开头程序化检查（替代 LLM 吸引力自评的硬门禁）。

四条规则（顺序固定，便于页面稳定展示）：
1. 首句 ≤25 字；
2. 前 70 字至少命中一项「具体性」（数字/金额单位/结果/冲突）；
3. 不得以「大家好/我是/今天想/最近/先介绍/这一期/hello/哈喽」起手；
4. 蓝图 hook.payoff 在正文首次出现位置 ≤30%。
"""

from __future__ import annotations

import json
import re
from difflib import SequenceMatcher
from statistics import median
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..models.video import Video

MAX_FIRST_CHARS = 25
WINDOW_CHARS = 70
MAX_PAYOFF_RATIO = 0.30

_SENTENCE_SPLIT = re.compile(r"[。！？!?…\n]")
_PUNCT = re.compile(r"[\s。！？!?；;，,、…—“”\"'（）()：:]+")
_BANNED_OPENERS = ("大家好", "我是", "今天想", "最近", "先介绍", "这一期", "hello", "哈喽")
_SIGNAL_WORDS = (
    "万", "块", "元", "岁", "天", "份", "次", "个月", "年", "小时", "分钟",
    "结果", "最后", "拿到", "赚", "过了", "成了", "面过", "涨", "降", "亏",
    "却", "反而", "居然", "偏偏", "崩", "翻车", "后悔", "被拒", "卡壳", "没人", "裁了", "凉了",
)


def clean_text(text: str) -> str:
    return _PUNCT.sub("", text or "")


def _first_sentence(text: str) -> str:
    parts = [part.strip() for part in _SENTENCE_SPLIT.split(text or "") if part.strip()]
    return parts[0] if parts else ""


def _specific_hits(window: str) -> list[str]:
    hits: list[str] = []
    if re.search(r"\d", window):
        hits.append("数字")
    for word in _SIGNAL_WORDS:
        if word in {"万", "块", "元", "岁", "天", "份", "次", "个月", "年", "小时", "分钟"}:
            if not re.search(r"[一二三四五六七八九十百千万亿两0-9]" + word, window):
                continue
        if word in window:
            hits.append(word)
            if len(hits) >= 3:
                break
    return hits


def _payoff_ratio(script: str, payoff: str) -> float | None:
    clean_script = clean_text(script)
    clean_payoff = clean_text(payoff)
    if not clean_payoff or not clean_script:
        return None
    index = clean_script.find(clean_payoff)
    if index < 0:
        return None
    return round(index / len(clean_script), 4)


def check_opening(script: str, payoff: str = "") -> dict:
    """返回 {passed, issues[], metrics{}}；issues 顺序固定。"""
    text = (script or "").strip()
    sentence = _first_sentence(text)
    window = clean_text(text)[:WINDOW_CHARS]
    issues: list[dict] = []

    if not text:
        return {
            "passed": False,
            "issues": [{"rule": "empty_script", "detail": "正文为空", "fix": "先生成正文"}],
            "metrics": {"first_chars": 0, "window_chars": 0, "hits": [], "payoff_ratio": None},
        }

    first_chars = len(clean_text(sentence))
    if first_chars > MAX_FIRST_CHARS:
        issues.append(
            {
                "rule": "first_too_long",
                "detail": f"首句 {first_chars} 字（上限 {MAX_FIRST_CHARS}）",
                "fix": f"压到 {MAX_FIRST_CHARS} 字内，先给结论或冲突",
            }
        )

    hits = _specific_hits(window)
    if not hits:
        issues.append(
            {
                "rule": "no_specific",
                "detail": f"前 {WINDOW_CHARS} 字没有数字、结果或冲突",
                "fix": "开头补一个具体数字、结果或代价，不要只讲道理",
            }
        )

    opener = next((word for word in _BANNED_OPENERS if clean_text(text).startswith(word)), "")
    if opener:
        issues.append(
            {
                "rule": "banned_opener",
                "detail": f"以「{opener}」起手",
                "fix": "删掉自我介绍与铺垫，直接从结论或冲突开始",
            }
        )

    ratio = _payoff_ratio(text, payoff)
    payoff_state = "skipped"
    if ratio is not None:
        payoff_state = "passed" if ratio <= MAX_PAYOFF_RATIO else "late"
        if ratio > MAX_PAYOFF_RATIO:
            issues.append(
                {
                    "rule": "late_payoff",
                    "detail": f"开头承诺到全文 {ratio * 100:.0f}% 才首次兑现（上限 {int(MAX_PAYOFF_RATIO * 100)}%）",
                    "fix": "把承诺的兑现提前到前 30%",
                }
            )

    return {
        "passed": not issues,
        "issues": issues,
        "metrics": {
            "first_chars": first_chars,
            "window_chars": len(window),
            "hits": hits,
            "payoff_ratio": ratio,
            "payoff_state": payoff_state,
        },
    }


MIN_SAMPLE_OVERLAP = 8
OVERLAP_SCAN_CHARS = 150


def max_sample_overlap(script: str, samples: list[str]) -> int:
    """生成稿开头与样本的最长连续重合字数（忽略标点与空白）。"""
    head = clean_text(script)[:OVERLAP_SCAN_CHARS]
    best = 0
    for sample in samples or []:
        other = clean_text(sample)
        if not head or not other:
            continue
        match = SequenceMatcher(None, head, other, autojunk=False).find_longest_match(
            0, len(head), 0, len(other)
        )
        best = max(best, match.size)
    return best


def evaluate_opening(script: str, payoff: str = "", samples: list[str] | None = None, *, allowed_quotes: list[str] | None = None) -> dict:
    """R-280 句型和词表只提醒。缺正文和抄袭仍阻断。"""
    result = check_opening(script, payoff)
    result["warnings"] = [item for item in result["issues"] if item["rule"] != "empty_script"]
    result["issues"] = [item for item in result["issues"] if item["rule"] == "empty_script"]
    if payoff.strip() and result["metrics"].get("payoff_ratio") is None:
        result["warnings"].append({"rule": "payoff_missing", "detail": "未找到提纲中的兑现原句，需结合审稿核对"})
    head = clean_text(script)[:OVERLAP_SCAN_CHARS]
    for excerpt in dict.fromkeys(clean_text(q) for q in allowed_quotes or [] if q in script):
        if len(excerpt) >= MIN_SAMPLE_OVERLAP:
            head = head.replace(excerpt, "□" * len(excerpt), 1)
    overlap = max_sample_overlap(head, samples or [])
    result["metrics"]["max_overlap"] = overlap
    if overlap >= MIN_SAMPLE_OVERLAP:
        result["issues"].append(
            {
                "rule": "opening_sample_overlap",
                "detail": f"与开头样本连续重合 {overlap} 字（上限 {MIN_SAMPLE_OVERLAP}）",
                "fix": "换一种说法，只借结构与节奏，不要照抄",
            }
        )
    result["passed"] = not result["issues"]
    return result


_SPOKEN_CHAR = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")
_TRAILING_MARKS = re.compile(r"""[。！？!?….”’」』）】"')\]]*""")


def opening_pace(corpus: list[tuple[Video, str]]) -> tuple[int, int]:
    """估算本人开头五秒能念的字数。时间从成片起点算，不补偿静默。"""
    counts: list[float] = []
    for video, _ in corpus:
        tr = video.transcript
        if not tr or tr.timeline_precision != "sentence":
            continue
        try:
            rows = json.loads(tr.sentences)
        except (TypeError, ValueError):
            continue
        if not isinstance(rows, list):
            continue
        previous, total = 0, 0.0
        for row in rows:
            if not isinstance(row, dict):
                break
            start, end, text = row.get("start_ms"), row.get("end_ms"), row.get("text")
            if type(start) is not int or type(end) is not int or not previous <= start < end:
                break
            if not isinstance(text, str) or not text.strip():
                break
            if start < 5000:
                total += len(_SPOKEN_CHAR.findall(text)) * (min(end, 5000) - start) / (end - start)
            previous = end
        else:
            if previous >= 5000 and 5 <= total <= 50:
                counts.append(total)
    return (int(median(counts) + 0.5), len(counts)) if len(counts) >= 3 else (20, 0)


def opening_preview(script: str, pace: tuple[int, int]) -> dict[str, Any]:
    characters, sample_count = pace
    text = script.strip()
    for index, char in enumerate(_SPOKEN_CHAR.finditer(text), 1):
        if index == characters:
            marks = _TRAILING_MARKS.match(text, char.end())
            text = text[:marks.end() if marks else char.end()]
            break
    return {"text": text, "characters": characters, "sample_count": sample_count}


def alternative_openings(raw: Any, script: str, samples: list[str]) -> list[str]:
    """保留最多两个未被正文采用、未照抄原片且彼此不同的短开场。"""
    if not isinstance(raw, list):
        return []

    def plain(text: str) -> str:
        return "".join(_SPOKEN_CHAR.findall(text)).lower()

    body = plain(script)
    originals = [plain(sample) for sample in samples]
    alternatives: list[str] = []
    for item in raw:
        if not isinstance(item, str) or len(item.strip()) > 60:
            continue
        key = plain(item)
        if not key or max_sample_overlap(key, originals) >= MIN_SAMPLE_OVERLAP:
            continue
        others = [body[:len(key)], *(plain(other) for other in alternatives)]
        if any(SequenceMatcher(None, key, other).ratio() >= 0.8 for other in others):
            continue
        alternatives.append(item.strip())
        if len(alternatives) == 2:
            break
    return alternatives

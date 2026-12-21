"""平台计数的有效性判定。缺失、负数和公开接口占位值不能覆盖历史快照。"""

from __future__ import annotations

from typing import Any

POST_FIELDS = ("plays", "likes", "favorites", "shares", "comments")
PROFILE_FIELDS = ("followers", "likes_total", "posts_total", "following")


def count_value(value: Any) -> int | None:
    if isinstance(value, dict):
        value = value.get("count", value.get("total"))
    if isinstance(value, bool) or isinstance(value, float) and not value.is_integer():
        return None
    try:
        count = int(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return count if 0 <= count <= 2_147_483_647 else None


def public_stats(platform: str, data: dict, *, statistics: bool = False) -> dict:
    """返回有依据的字段；0 是有效读数，公开抖音和小红书的占位播放数除外。"""
    fields = {
        "douyin": ("play_count", "digg_count", "collect_count", "share_count", "comment_count"),
        "xiaohongshu": ("view_count pre_view_count play_count", "liked_count likes digg_count",
                        "collected_count collect_count", "share_count", "comments_count comment_count"),
        "bilibili": ("view", "like", "favorite", "share share_count", "reply"),
    }
    out: dict[str, Any] = {}
    for key, aliases in zip(POST_FIELDS, fields[platform]):
        for alias in aliases.split():
            value = count_value(data.get(alias))
            if value is not None:
                if key != "plays" or value or platform == "bilibili" or statistics:
                    out[key] = value
                break
    if platform == "bilibili":
        extra = {k: v for k in ("danmaku", "coin") if (v := count_value(data.get(k))) is not None}
        if extra:
            out["extra"] = extra
    return out

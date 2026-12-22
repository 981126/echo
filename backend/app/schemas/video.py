"""视频相关接口契约（Pydantic v2）。"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _parse_str_list(value):
    if isinstance(value, str):
        try:
            data = json.loads(value)
            return [str(x) for x in data] if isinstance(data, list) else []
        except json.JSONDecodeError:
            return []
    return value or []


class VideoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    filename: str
    title: str = ""
    creator_id: Optional[int] = None  # R-152：归属博主（前端判断是否非主博主素材，决定洗稿入口）
    cover_url: Optional[str] = None
    platforms: list[str] = []
    status: str = "planned"
    planned_publish_at: Optional[datetime] = None
    published_at: Optional[datetime] = None
    is_ad: bool = False
    ad_price: Optional[int] = None
    main_topics: list[str] = []
    tags: list[str] = []
    tags_confirmed: bool = False
    created_at: datetime

    @field_validator("platforms", "main_topics", "tags", mode="before")
    @classmethod
    def _parse_lists(cls, value):
        return _parse_str_list(value)


class TranscriptOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source_text: str = ""
    transcript_text: str = ""
    corrected_text: str = ""
    asr_status: str = "pending"
    asr_provider: str = ""
    asr_model: str = ""


class PlatformLinkOut(BaseModel):
    """素材绑定的平台作品链接（R-035/R-037：展示三平台链接与评论用）。"""

    platform: str
    platform_post_id: str = ""
    post_id: Optional[int] = None  # platform_posts.id（本地素材评论 tab 用）
    url: str = ""
    publish_time: Optional[datetime] = None


class VideoDetailOut(VideoOut):
    cover_candidates: list[str] = Field(default_factory=list)
    cover_origin: str = "none"
    cover_missing_count: int = 0
    hasVideo: bool = False
    transcript: Optional[TranscriptOut] = None
    platform_links: list[PlatformLinkOut] = []


class VideoUpdate(BaseModel):
    title: Optional[str] = None
    platforms: Optional[list[str]] = None
    status: Optional[str] = Field(default=None, pattern="^(planned|published)$")
    planned_publish_at: Optional[datetime] = None
    published_at: Optional[datetime] = None
    is_ad: Optional[bool] = None
    ad_price: Optional[int] = None
    main_topics: Optional[list[str]] = None
    tags: Optional[list[str]] = None
    source_text: Optional[str] = None
    corrected_text: Optional[str] = None


class TagConfirmIn(BaseModel):
    tags_confirmed: bool = True


class VideoListOut(BaseModel):
    total: int
    items: list[VideoOut]

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, ConfigDict


class AnalyzeIn(BaseModel):
    post_id: int
    refresh: bool = False
    force: bool = False
    media_task_id: int | None = Field(default=None, gt=0)
    retry_review_id: int | None = Field(default=None, gt=0)


class SegmentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    modalities: set[Literal["image", "audio"]] = Field(default_factory=set)
    preview_only: bool = True
    confirmation: str = Field(default="", max_length=64)


class VerificationIn(BaseModel):
    run_id: int = Field(gt=0)
    post_id: int = Field(gt=0)
    adoption: Literal["applied", "not_applied", "unknown"]


class ReferenceRefreshIn(BaseModel):
    category_id: str = "0"
    keyword: str = ""
    date_window: int = 168
    duration_type: int = 0
    tags: list[dict] = Field(default_factory=list)
    limit: int = 20


class CredentialIn(BaseModel):
    account_id: int
    cookie: str = Field(min_length=1, max_length=30000)


class HomepageIn(BaseModel):
    account_id: int
    bio: str = Field(default="", max_length=1000)
    pinned_post_ids: list[int] = Field(default_factory=list, max_length=3)
    direction_note: str = Field(default="", max_length=500)

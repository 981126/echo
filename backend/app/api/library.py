"""素材库统一列表接口（R-179）。

一个请求就是一页卡片：本地素材 + 云端作品合并去重、按日期倒序、游标分页；
筛选/搜索/计数一并下推（前端不再全量拉取 + 内存过滤）。
"""

from __future__ import annotations

from typing import Annotated, Self

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.orm import Session

from ..db import get_db
from ..services import library_service
from ..services.library_service import CardFilters
from ..services.video_query import Deletion
from .operation_route import OperationRoute

router = APIRouter(route_class=OperationRoute)


@router.get("", response_model=dict)
def library_cards(
    creator_id: int = 0,
    cursor: str = "",
    limit: int = 20,
    platforms: list[str] = Query(default=[]),
    status: str = "",
    deletion: Deletion = "normal",
    video: str = "",
    ad: str = "",
    kw: str = "",
    tags: list[str] = Query(default=[]),
    likes_min: int | None = None,
    likes_max: int | None = None,
    db: Session = Depends(get_db),
) -> dict:
    """素材库卡片页（每批默认 20 条）。

    返回 `{total, filtered_total, facets:{tags}, items, next_cursor, has_more}`：
    - `total` 是**未筛选**的卡片总数，`filtered_total` 是当前筛选命中的总数（页头「共 N · 筛选后 M」）；
    - `next_cursor` 原样回传即可取下一批，游标按 `(date,kind,id,key)` 定位；
    - `facets.tags` 是标签多选的候选（来自全部卡片，不受当前筛选影响）。
    """
    return library_service.page(
        db,
        creator_id=creator_id,
        deletion=deletion,
        filters=CardFilters(
            platforms=[p for p in platforms if p],
            status=status,
            video=video,
            ad=ad,
            kw=kw,
            tags=[t for t in tags if t],
            likes_min=likes_min,
            likes_max=likes_max,
        ),
        cursor=library_service.decode_cursor(cursor),
        limit=limit,
    )


_Id = Annotated[int, Field(strict=True, gt=0, le=2**31 - 1)]


class RestoreIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    creator_id: _Id | None
    video_id: _Id | None = None
    post_id: _Id | None = None
    work_id: _Id | None = None
    restore_version: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def target(self) -> Self:
        if sum(x is not None for x in (self.video_id, self.post_id, self.work_id)) != 1:
            raise ValueError("请选择一张素材卡片")
        if self.creator_id is None and self.video_id is None:
            raise ValueError("云端素材必须指定所属博主")
        return self


@router.post("/restore", response_model=dict)
def restore_library_item(payload: RestoreIn, db: Session = Depends(get_db)) -> dict:
    target = payload.model_dump(exclude_none=True, exclude={"restore_version", "creator_id"})
    return library_service.restore_item(db, payload.creator_id, target, payload.restore_version)

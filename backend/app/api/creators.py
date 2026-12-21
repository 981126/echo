"""博主管理接口（M13，R-029）：主博主/对标 CRUD、切换（确认在页面）、账号配置。"""

from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models.platform import Creator, CreatorAccount
from ..schemas.platform import (
    AccountCreated, AccountCreateIn, AccountIn, AccountOut, CreatorCreated, CreatorCreateIn,
    CreatorIn, CreatorOut, DouyinCredentialIn, LinkParseIn, LinkParseOut,
)
from ..services import creator_service
from ..services.media_naming import store_upload
from ..services.creator_service import (
    creator_public_meta,
    delete_creator,
    get_current_creator,
    get_visible_account,
    get_visible_creator,
    list_accounts_meta,
    list_creators_with_meta,
    switch_current,
)
from ..services.douyin_account_policy import credential_summary

from .operation_route import OperationRoute

router = APIRouter(route_class=OperationRoute)


def _douyin_account(account_id: int, db: Session) -> CreatorAccount:
    account = get_visible_account(db, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="账号不存在")
    if account.platform != "douyin":
        raise HTTPException(status_code=400, detail="只有抖音账号支持创作者数据配置")
    return account


@router.get("/accounts/{account_id}/douyin-credential", response_model=dict)
def get_douyin_credential(account_id: int, db: Session = Depends(get_db)) -> dict | None:
    account = _douyin_account(account_id, db)
    return credential_summary(db, account)


@router.put("/accounts/{account_id}/douyin-credential", response_model=dict)
def put_douyin_credential(account_id: int, payload: DouyinCredentialIn, db: Session = Depends(get_db)) -> dict:
    account = _douyin_account(account_id, db)
    return creator_service.apply_credential(db, account, payload)


@router.get("", response_model=list[dict])
def list_creators(db: Session = Depends(get_db)) -> list[dict]:
    return list_creators_with_meta(db)


@router.get("/current", response_model=dict)
def get_current(db: Session = Depends(get_db)) -> dict:
    c = get_current_creator(db)
    if c is None:
        return {"id": None, "name": "", "avatar": None, "followers_total": 0}
    meta = creator_public_meta(db, c)
    return {
        "id": c.id,
        "name": c.name,
        "kind": c.kind,
        "avatar": meta["avatar"],
        "followers_total": meta["followers_total"],
    }


@router.post("", response_model=CreatorCreated)
def create_creator(payload: CreatorCreateIn, db: Session = Depends(get_db)) -> CreatorCreated:
    return creator_service.create_creator(db, payload)


@router.patch("/{creator_id}", response_model=CreatorOut)
def update_creator(creator_id: int, payload: CreatorIn, db: Session = Depends(get_db)) -> Creator:
    c = get_visible_creator(db, creator_id)
    if c is None:
        raise HTTPException(status_code=404, detail="博主不存在")
    if payload.name is not None:
        c.name = payload.name.strip() or c.name
    if payload.note is not None:
        c.note = payload.note.strip()
    db.commit()
    db.refresh(c)
    return c


@router.post("/{creator_id}/activate", response_model=CreatorOut)
def activate_creator(creator_id: int, db: Session = Depends(get_db)) -> Creator:
    """切换当前主博主（前端弹框确认后调用）。"""
    return switch_current(db, creator_id)


@router.delete("/{creator_id}", response_model=dict)
def remove_creator(creator_id: int, db: Session = Depends(get_db)) -> dict:
    return {"ok": True, "hidden": True, "changed": delete_creator(db, creator_id)}


# ---------- 账号配置 ----------
@router.get("/{creator_id}/accounts", response_model=list[dict])
def list_accounts(creator_id: int, db: Session = Depends(get_db)) -> list[dict]:
    if get_visible_creator(db, creator_id) is None:
        raise HTTPException(status_code=404, detail="博主不存在")
    return list_accounts_meta(db, creator_id)


@router.post("/{creator_id}/accounts", response_model=AccountCreated)
def create_account(creator_id: int, payload: AccountCreateIn, db: Session = Depends(get_db)) -> AccountCreated:
    return creator_service.create_account(db, creator_id, payload)


@router.patch("/accounts/{account_id}", response_model=AccountOut)
def update_account(account_id: int, payload: AccountIn, db: Session = Depends(get_db)) -> CreatorAccount:
    return creator_service.update_account(db, account_id, payload)


@router.delete("/accounts/{account_id}", response_model=dict)
def remove_account(account_id: int, db: Session = Depends(get_db)) -> dict:
    return {"ok": True, "hidden": True, "changed": creator_service.delete_account(db, account_id)}


class AccountEnabledIn(BaseModel):
    enabled: bool


@router.post("/accounts/{account_id}/enabled", response_model=AccountOut)
def set_account_enabled(account_id: int, payload: AccountEnabledIn, db: Session = Depends(get_db)) -> CreatorAccount:
    """R-101：启用/禁用账号——禁用后不再自动同步，素材库/对标隐藏该账号数据。"""
    a = get_visible_account(db, account_id)
    if a is None:
        raise HTTPException(status_code=404, detail="账号不存在")
    a.enabled = payload.enabled
    db.commit()
    db.refresh(a)
    return a


@router.post("/accounts/{account_id}/avatar", response_model=dict)
def upload_account_avatar(account_id: int, file: UploadFile = File(...), db: Session = Depends(get_db)) -> dict:
    """手动上传账号头像（jpg/png，存 covers/，之后自动同步不再覆盖）。"""
    a = get_visible_account(db, account_id)
    if a is None:
        raise HTTPException(status_code=404, detail="账号不存在")
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png"}:
        raise HTTPException(status_code=400, detail="头像仅支持 jpg/png")
    settings = get_settings()
    settings.covers_dir.mkdir(parents=True, exist_ok=True)
    dest = store_upload(file.file, settings.covers_dir, "avatar_" + uuid.uuid4().hex[:10], suffix)
    previous = a.avatar_path
    try:
        db.refresh(a, with_for_update=True)
        if a.deleted_at or a.avatar_path != previous:
            raise HTTPException(409, "账号已变化，请核对后再上传")
        a.avatar_path = dest.name
        db.commit()
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    if previous:
        try:
            (settings.covers_dir / previous).unlink(missing_ok=True)
        except OSError:
            pass
    from ..services.creator_service import account_meta

    return account_meta(db, a)


@router.post("/parse-link", response_model=LinkParseOut)
def parse_account_link(payload: LinkParseIn) -> dict:
    platform = payload.platform.strip()
    link = payload.home_link.strip()
    if platform not in ("douyin", "xiaohongshu", "bilibili"):
        raise HTTPException(status_code=400, detail="platform 仅支持 douyin/xiaohongshu/bilibili")
    if not link:
        raise HTTPException(status_code=400, detail="请填写主页分享链接")
    uid = creator_service.resolve_identity(platform, link)
    if not uid:
        raise HTTPException(status_code=400, detail="未能从链接解析出账号 ID（请直接粘贴主页分享链接，或手动填写平台用户 ID）")
    return {"platform": platform, "platform_user_id": uid}


class BenchmarkToggleIn(BaseModel):
    on: bool


@router.post("/{creator_id}/benchmark", response_model=dict)
def toggle_benchmark(creator_id: int, payload: BenchmarkToggleIn, db: Session = Depends(get_db)) -> dict:
    """R-098：把某个博主标为当前主博主的对标（on），或恢复为独立主博主（off）。"""
    target = creator_service.set_benchmark(db, creator_id, payload.on)
    return {"ok": True, "id": target.id, "kind": target.kind, "parent_id": target.parent_id}

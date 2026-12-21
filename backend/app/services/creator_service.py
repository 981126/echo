"""博主（主/对标）业务：当前主博主解析、切换、账号聚合（M13，R-029）。"""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

from fastapi import HTTPException
from sqlalchemy import ColumnElement, and_, or_, select, text
from sqlalchemy.orm import Query, Session, aliased

from ..core.platform_links import parse_raw
from ..core.timeutil import now
from ..models.platform import Creator, CreatorAccount, CreatorAccountSnapshot
from ..models.video_review import DouyinCreatorCredential
from ..schemas.platform import (
    AccountCreated, AccountCreateIn, AccountIn, CreatorCreated, CreatorCreateIn, DouyinCredentialIn,
)
from .platform.link_utils import parse_link
from .platform.readings import PROFILE_FIELDS


def visible_creator_condition() -> ColumnElement[bool]:
    """博主列表与卡片版本共用的可见条件。独立删除与上级隐藏分开处理。"""
    parent = aliased(Creator)
    owners = select(parent.id).where(parent.kind == "owner", parent.deleted_at.is_(None))
    return and_(
        Creator.deleted_at.is_(None),
        or_(Creator.kind == "owner", and_(Creator.kind == "benchmark", Creator.parent_id.in_(owners))),
    )


def visible_creators(db: Session) -> Query[Creator]:
    return db.query(Creator).filter(visible_creator_condition())


def visible_accounts(db: Session) -> Query[CreatorAccount]:
    return db.query(CreatorAccount).filter(
        CreatorAccount.deleted_at.is_(None),
        CreatorAccount.creator_id.in_(visible_creators(db).with_entities(Creator.id)),
    )


def get_visible_creator(db: Session, creator_id: int) -> Creator | None:
    return visible_creators(db).filter(Creator.id == creator_id).first()


def get_visible_account(db: Session, account_id: int) -> CreatorAccount | None:
    return visible_accounts(db).filter(CreatorAccount.id == account_id).first()


def _current_owner(db: Session) -> Query[Creator]:
    return db.query(Creator).filter(
        Creator.deleted_at.is_(None), Creator.kind == "owner", Creator.is_current.is_(True),
    )


def get_current_creator(db: Session) -> Creator | None:
    """当前主博主（kind=owner 且 is_current）；未创建时返回 None。"""
    return _current_owner(db).first()


def current_creator_id(db: Session) -> int | None:
    return _current_owner(db).with_entities(Creator.id).limit(1).scalar()


def _lock_owners(db: Session) -> list[Creator]:
    return (
        db.query(Creator)
        .filter(Creator.kind == "owner", Creator.deleted_at.is_(None))
        .order_by(Creator.id)
        .populate_existing()
        .with_for_update()
        .all()
    )


def _protect_owner(target: Creator, owners: list[Creator]) -> None:
    if len(owners) <= 1:
        raise HTTPException(status_code=409, detail="至少保留一位主博主")
    if target.is_current:
        raise HTTPException(status_code=409, detail="请先切换到其他主博主再操作")


def switch_current(db: Session, creator_id: int) -> Creator:
    owners = _lock_owners(db)
    target = get_visible_creator(db, creator_id)
    if target is None:
        raise HTTPException(status_code=404, detail="博主不存在")
    if target.kind != "owner":
        raise HTTPException(status_code=400, detail="只能切换主博主")
    for c in owners:
        c.is_current = c.id == target.id
    db.commit()
    db.refresh(target)
    return target


def set_benchmark(db: Session, creator_id: int, on: bool) -> Creator:
    owners = _lock_owners(db)
    target = visible_creators(db).filter(Creator.id == creator_id).with_for_update().first()
    if target is None:
        raise HTTPException(status_code=404, detail="博主不存在")
    if on:
        if target.kind != "owner":
            raise HTTPException(status_code=400, detail="只能将主博主设为对标")
        _protect_owner(target, owners)
        owner = next((c for c in owners if c.is_current), None)
        if owner is None:
            raise HTTPException(status_code=400, detail="请先创建并切换到主博主")
        target.kind, target.parent_id = "benchmark", owner.id
    else:
        if target.kind != "benchmark":
            raise HTTPException(status_code=400, detail="只能恢复对标博主")
        target.kind, target.parent_id = "owner", None
    target.is_current = False
    db.commit()
    return target


def latest_account_snapshot(db: Session, account_id: int) -> CreatorAccountSnapshot | None:
    return (
        db.query(CreatorAccountSnapshot)
        .filter(CreatorAccountSnapshot.account_id == account_id)
        .order_by(CreatorAccountSnapshot.snapshot_date.desc())
        .first()
    )


def account_meta(db: Session, a: CreatorAccount) -> dict:
    """单个账号的展示信息：头像 + 最新粉丝/作品数（主页快照）+ 抖音创作者凭据状态。"""
    from .douyin_account_policy import credential_summary

    return _account_meta(a, latest_account_snapshot(db, a.id), credential_summary(db, a))


def _account_meta(a: CreatorAccount, snap: CreatorAccountSnapshot | None, credential: dict | None) -> dict:
    flags = parse_raw(snap.raw).get("_echo") if snap else {"unknown_fields": list(PROFILE_FIELDS)}
    fields = {
        key: flags[key] for key in ("unknown_fields", "retained_fields")
        if isinstance(flags, dict) and isinstance(flags.get(key), list)
    }
    return {
        **fields,
        "id": a.id,
        "creator_id": a.creator_id,
        "platform": a.platform,
        "nickname": snap.nickname if (snap and snap.nickname) else a.nickname,
        "home_link": a.home_link,
        "platform_user_id": a.platform_user_id,
        "avatar": a.avatar,
        "avatar_path": a.avatar_path,
        "avatar_url": a.avatar_url,
        "extra_config": a.extra(),
        "enabled": a.enabled,
        "sync_frequency": a.sync_frequency,
        "followers": snap.followers if snap else 0,
        "likes_total": snap.likes_total if snap else 0,
        "posts_total": snap.posts_total if snap else 0,
        "last_sync_at": a.last_sync_at.isoformat() if a.last_sync_at else None,
        "sync_status": a.sync_status,
        "sync_message": a.sync_message,
        "douyin_credential": credential,
    }


def _accounts_by_creator(db: Session, creator_ids: list[int]) -> dict[int, list[dict]]:
    from .douyin_account_policy import credential_summary_from_row

    if not creator_ids:
        return {}
    accounts = (
        visible_accounts(db)
        .filter(CreatorAccount.creator_id.in_(creator_ids))
        .order_by(CreatorAccount.id)
        .all()
    )
    if not accounts:
        return {}
    snapshots = {
        s.account_id: s for s in db.query(CreatorAccountSnapshot)
        .filter(CreatorAccountSnapshot.account_id.in_([a.id for a in accounts]))
        .distinct(CreatorAccountSnapshot.account_id)
        .order_by(CreatorAccountSnapshot.account_id, CreatorAccountSnapshot.snapshot_date.desc())
    }
    douyin = [a.id for a in accounts if a.platform == "douyin"]
    credentials = {
        row.account_id: row for row in db.query(DouyinCreatorCredential)
        .filter(DouyinCreatorCredential.account_id.in_(douyin))
    } if douyin else {}
    grouped: dict[int, list[dict]] = {}
    for a in accounts:
        credential = credential_summary_from_row(a, credentials.get(a.id))
        grouped.setdefault(a.creator_id, []).append(_account_meta(a, snapshots.get(a.id), credential))
    return grouped


def list_accounts_meta(db: Session, creator_id: int) -> list[dict]:
    return _accounts_by_creator(db, [creator_id]).get(creator_id, [])


def creator_public_meta(db: Session, c: Creator) -> dict:
    return _creator_meta(c, list_accounts_meta(db, c.id))


def _creator_meta(c: Creator, accounts: list[dict]) -> dict:
    """账号列表 + 全网粉丝数 + 代表头像。粉丝数相同时保留首个有头像的账号。"""
    followers_total = sum(int(a["followers"] or 0) for a in accounts)
    rep = None
    for a in accounts:
        if a.get("avatar"):
            if rep is None or int(a["followers"] or 0) > int(rep["followers"] or 0):
                rep = a
    return {
        "id": c.id,
        "kind": c.kind,
        "parent_id": c.parent_id,
        "name": c.name,
        "note": c.note,
        "is_current": c.is_current,
        "avatar": (rep or {}).get("avatar"),
        "followers_total": followers_total,
        "accounts": accounts,
        "account_count": len(accounts),
        "created_at": c.created_at.isoformat() if c.created_at else None,
    }


def list_creators_with_meta(db: Session) -> list[dict]:
    creators = visible_creators(db).order_by(Creator.id).all()
    accounts = _accounts_by_creator(db, [c.id for c in creators])
    return [_creator_meta(c, accounts.get(c.id, [])) for c in creators]


def delete_creator(db: Session, creator_id: int) -> bool:
    owners = _lock_owners(db)
    target = db.get(Creator, creator_id, with_for_update=True, populate_existing=True)
    if target is None or (target.kind == "benchmark" and target.parent_id not in {o.id for o in owners}):
        raise HTTPException(status_code=404, detail="博主不存在")
    if target.deleted_at is not None:
        return False
    if target.kind == "owner":
        _protect_owner(target, owners)
    target.deleted_at = now()
    db.commit()
    return True


def delete_account(db: Session, account_id: int) -> bool:
    account = db.get(CreatorAccount, account_id, with_for_update=True, populate_existing=True)
    if account is None or get_visible_creator(db, account.creator_id) is None:
        raise HTTPException(status_code=404, detail="账号不存在")
    if account.deleted_at is not None:
        return False
    account.deleted_at = now()
    db.commit()
    return True


def _profile(platform: str, link: str) -> tuple[str, str]:
    """离线读取平台 ID 或可校验的短链。不能向历史记录中的链接发起请求。"""
    if not link:
        return "", ""
    try:
        url = urlsplit(link if "://" in link else f"https://{link}")
        host = url.hostname or ""
    except ValueError:
        return "", ""
    if url.scheme not in ("http", "https") or url.username or url.password:
        return "", ""
    path = url.path.strip("/")
    short = {"douyin": "v.douyin.com", "xiaohongshu": "xhslink.com", "bilibili": "b23.tv"}
    if host == short.get(platform) and path:
        return "", f"https://{host}/{path}"
    parts = path.split("/")
    if platform == "douyin" and host in {"www.douyin.com", "douyin.com"}:
        if len(parts) == 2 and parts[0] == "user" and not parts[1].endswith((".html", ".do")):
            return parts[1], ""
    if platform == "xiaohongshu" and host in {"www.xiaohongshu.com", "xiaohongshu.com"}:
        if path == "user/profile":
            return parse_qs(url.query).get("userId", [""])[0], ""
        if parts[:-1] in (["user"], ["user", "profile"]):
            return parts[-1], ""
    if platform == "bilibili" and host == "space.bilibili.com" and parts[0].isdigit():
        return parts[0], ""
    return "", ""


def resolve_identity(platform: str, link: str, manual: str = "") -> str:
    uid, short = _profile(platform, link.strip())
    if short:
        uid = parse_link(platform, f"{short}/")
    if link.strip() and not (short or uid):
        raise HTTPException(status_code=400, detail="请填写对应平台的完整主页链接，或直接填写平台用户 ID")
    manual = manual.strip()
    if uid and manual and uid != manual:
        raise HTTPException(status_code=400, detail="主页链接与填写的平台用户 ID 不一致")
    value = uid or manual
    if len(value) > 200 or any(ch.isspace() or ch in "/?#" for ch in value):
        raise HTTPException(status_code=400, detail="平台用户 ID 格式错误")
    return value


def _lock_identity(db: Session, data: AccountIn) -> str:
    """先解析再加事务锁。新建、恢复和编辑均按身份、博主、账号的顺序加锁。"""
    if isinstance(data, AccountCreateIn) and data.douyin_credential and data.platform != "douyin":
        raise HTTPException(status_code=400, detail="只有抖音账号支持创作者数据配置")
    uid = resolve_identity(data.platform, data.home_link, data.platform_user_id)
    key = uid or _profile(data.platform, data.home_link.strip())[1]
    if key:
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:identity, 0))"),
            {"identity": f"creator:{data.platform}:{key}"},
        )
    return uid


def _match_account(
    db: Session, data: AccountIn, uid: str, *, creator_id: int | None = None,
    kind: str = "", parent_id: int | None = None,
) -> CreatorAccount | None:
    """资料查询只取身份列。跨角色或父级的记录不能成为恢复目标。"""
    _, short = _profile(data.platform, data.home_link.strip())
    if not uid and not short:
        raise HTTPException(status_code=400, detail="请提供主页链接或平台用户 ID")
    rows = (
        db.query(CreatorAccount.id, CreatorAccount.creator_id, CreatorAccount.platform_user_id,
                 CreatorAccount.home_link, Creator.kind, Creator.parent_id)
        .join(Creator, Creator.id == CreatorAccount.creator_id)
        .filter(CreatorAccount.platform == data.platform)
    )
    matches: list[int] = []
    outside = False
    for row in rows:
        old_id = row.platform_user_id.strip()
        home_id, old_short = _profile(data.platform, row.home_link.strip())
        if not ((uid and uid in (old_id, home_id)) or (short and short == old_short)):
            continue
        if creator_id is not None:
            in_scope = row.creator_id == creator_id
        else:
            in_scope = row.kind == kind and (kind == "owner" or row.parent_id == parent_id)
        if not in_scope:
            outside = True
            continue
        if old_id and ((uid and uid != old_id) or (home_id and home_id != old_id)):
            raise HTTPException(status_code=409, detail="主页与已保存的平台用户 ID 冲突")
        if not uid and not old_id:
            raise HTTPException(status_code=400, detail="分享链接解析失败，请填写平台用户 ID")
        matches.append(row.id)
    if len(matches) > 1:
        raise HTTPException(status_code=409, detail="存在多个匹配账号，无法唯一确定归属")
    if matches:
        return db.get(CreatorAccount, matches[0], populate_existing=True, with_for_update=True)
    if outside:
        raise HTTPException(status_code=409, detail="请按原博主身份和归属重新配置账号")
    if not uid:
        raise HTTPException(status_code=400, detail="分享链接解析失败，请填写平台用户 ID")
    return None


def _save_account(
    db: Session, creator: Creator, data: AccountCreateIn, uid: str, existing: CreatorAccount | None,
) -> CreatorAccount:
    if existing is None:
        account = CreatorAccount(
            creator_id=creator.id, platform=data.platform, enabled=data.enabled,
            sync_frequency=data.sync_frequency, platform_user_id=uid,
            home_link=data.home_link.strip(), nickname=data.nickname.strip(),
            extra_config=json.dumps(data.extra_config, ensure_ascii=False),
        )
        db.add(account)
        return account
    existing.deleted_at = None
    existing.nickname = data.nickname.strip() or existing.nickname
    existing.home_link = data.home_link.strip() or existing.home_link
    existing.platform_user_id = uid or existing.platform_user_id
    if data.extra_config:
        existing.extra_config = json.dumps({**existing.extra(), **data.extra_config}, ensure_ascii=False)
    return existing


def apply_credential(db: Session, account: CreatorAccount, credential: DouyinCredentialIn) -> dict:
    from .douyin_creator_sync import CredentialError, save_credential, set_credential_enabled

    cookie = (credential.cookie or "").strip()
    if len(cookie) > 30000:
        raise HTTPException(status_code=400, detail="Cookie 过长（上限 30000 字符）")
    try:
        if cookie:
            return save_credential(db, account, cookie, enabled=credential.enabled)
        if credential.enabled is None:
            raise HTTPException(status_code=400, detail="请提供 cookie 或 enabled")
        return set_credential_enabled(db, account, credential.enabled)
    except CredentialError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _after_save(
    db: Session, result: CreatorCreated | AccountCreated, creator_id: int,
    account: CreatorAccount | None, credential: DouyinCredentialIn | None,
) -> None:
    """身份已提交。外部授权或任务失败只返回可操作提示，不撤销已经成功的恢复。"""
    if account is not None and credential is not None:
        try:
            apply_credential(db, account, credential)
        except Exception:
            db.rollback()
            result.sync_warning = "请在原账号下更新抖音创作者凭据后重试同步"
            return
    if not result.restored:
        return
    from .platform_sync import start_restore_sync

    if account is None:
        result.sync_warning = "此账号之前已单独删除，请在原博主下点“+ 账号”恢复"
    account_id = result.id if isinstance(result, AccountCreated) else None
    try:
        result.sync_task_id = start_restore_sync(db, creator_id=creator_id, account_id=account_id)
        if result.sync_task_id is None and not result.sync_warning:
            result.sync_warning = "没有可同步的已启用账号"
    except Exception:
        db.rollback()
        result.sync_warning = (result.sync_warning + "。数据未更新，请重试").lstrip("。")


def create_creator(db: Session, data: CreatorCreateIn) -> CreatorCreated:
    if data.kind == "owner" and not data.name.strip():
        raise HTTPException(status_code=400, detail="主博主名称不能为空")
    first = data.account
    uid = _lock_identity(db, first) if first else ""
    owners = _lock_owners(db)
    if data.kind == "benchmark" and data.parent_id not in {owner.id for owner in owners}:
        raise HTTPException(status_code=400, detail="对标博主的主博主不存在")
    matched = _match_account(db, first, uid, kind=data.kind, parent_id=data.parent_id) if first else None
    if matched:
        target = db.get(Creator, matched.creator_id, with_for_update=True, populate_existing=True)
        if target is None or target.deleted_at is None:
            raise HTTPException(status_code=409, detail="博主已存在，请在原博主下配置账号")
        target.deleted_at = None
        target.name = data.name.strip() or target.name
        target.note = data.note.strip() or target.note
    else:
        target = Creator(
            kind=data.kind, name=data.name.strip() or "未命名", note=data.note.strip(),
            parent_id=data.parent_id if data.kind == "benchmark" else None,
            is_current=data.kind == "owner" and not any(c.is_current for c in owners),
        )
        db.add(target)
        db.flush()
    account = None
    if first and (matched is None or matched.deleted_at is None):
        account = _save_account(db, target, first, uid, matched)
    db.commit()
    result = CreatorCreated.model_validate(target)
    result.account_id = account.id if account else None
    result.restored = matched is not None
    _after_save(db, result, target.id, account, first.douyin_credential if first else None)
    return result


def create_account(db: Session, creator_id: int, data: AccountCreateIn) -> AccountCreated:
    uid = _lock_identity(db, data)
    target = visible_creators(db).filter(Creator.id == creator_id).with_for_update().first()
    if target is None:
        raise HTTPException(status_code=404, detail="博主不存在")
    matched = _match_account(db, data, uid, creator_id=creator_id)
    occupied = db.query(CreatorAccount.id).filter(
        CreatorAccount.creator_id == creator_id, CreatorAccount.platform == data.platform,
        CreatorAccount.deleted_at.is_(None),
    ).first()
    if occupied:
        raise HTTPException(status_code=409, detail="该博主已配置此平台账号")
    account = _save_account(db, target, data, uid, matched)
    db.commit()
    result = AccountCreated.model_validate(account)
    result.restored = matched is not None
    _after_save(db, result, creator_id, account, data.douyin_credential)
    return result


def update_account(db: Session, account_id: int, data: AccountIn) -> CreatorAccount:
    uid = _lock_identity(db, data)
    account = visible_accounts(db).filter(CreatorAccount.id == account_id).with_for_update().first()
    if account is None:
        raise HTTPException(status_code=404, detail="账号不存在")
    home_id, _ = _profile(account.platform, account.home_link.strip())
    old_id = account.platform_user_id.strip() or home_id
    if home_id and home_id != old_id:
        raise HTTPException(status_code=409, detail="主页与已保存的平台用户 ID 冲突")
    if account.platform != data.platform or (uid and old_id and old_id != uid):
        raise HTTPException(status_code=409, detail="不能改绑账号身份，请先删除后重新配置")
    if data.home_link and not uid:
        raise HTTPException(status_code=400, detail="分享链接解析失败，请填写平台用户 ID")
    if uid and not account.platform_user_id:
        matched = _match_account(db, data, uid, creator_id=account.creator_id)
        if matched is not None and matched.id != account.id:
            raise HTTPException(status_code=409, detail="该平台身份已配置")
    account.nickname = data.nickname.strip()
    account.home_link = data.home_link.strip() or account.home_link
    if uid:
        account.platform_user_id = uid
    account.extra_config = json.dumps({**account.extra(), **data.extra_config}, ensure_ascii=False)
    account.enabled = data.enabled
    account.sync_frequency = data.sync_frequency
    db.commit()
    return account

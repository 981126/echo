"""平台作品只能在已核实的同账号间共享公开资源。"""
from __future__ import annotations

from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..models.platform import CreatorAccount, PlatformPost
from ..models.video import Video
from .video_query import library_posts


def _author(platform: str, raw: dict) -> str:
    if platform == "douyin":
        return str((raw.get("author") or {}).get("sec_uid") or raw.get("sec_user_id") or "")
    if platform == "xiaohongshu":
        user = raw.get("user") or raw.get("user_info") or {}
        return str(user.get("user_id") or user.get("userid") or raw.get("user_id") or "")
    if platform == "bilibili":
        return str((raw.get("owner") or {}).get("mid") or raw.get("mid") or "")
    return ""


def public_origin(platform: str, uid: str, raw: dict) -> bool:
    if not uid or not raw or platform not in ("douyin", "xiaohongshu", "bilibili"):
        return False
    status = raw.get("status")
    flags = status if isinstance(status, dict) else {}
    if any(value not in (None, False, 0, "0", "false", "") for data in (raw, flags)
           for value in (data.get("is_private"), data.get("private_status"), data.get("is_hidden"),
                         data.get("need_login"), data.get("is_delete"), data.get("is_friends_only"))):
        return False
    if flags.get("allow_share") is False or raw.get("r291_private"):
        return False
    author, verified = _author(platform, raw), raw.get("r291_public_uid")
    return bool((author or verified) and (not author or author == uid) and (not verified or verified == uid))


def check_author(account: CreatorAccount, raw: dict) -> None:
    author = _author(account.platform, raw)
    if author and account.platform_user_id and author != account.platform_user_id:
        raise ValueError("作品归属冲突")


def foreign_conflicts(db: Session, account: CreatorAccount, ids: list[str]) -> set[str]:
    """相同平台作品号在别的本地身份出现时，要求两侧有相同的平台账号编号。"""
    if not ids:
        return set()
    rows = (db.query(PlatformPost.platform_post_id, CreatorAccount.platform_user_id, CreatorAccount.platform)
            .join(CreatorAccount, CreatorAccount.id == PlatformPost.account_id)
            .filter(PlatformPost.platform == account.platform, PlatformPost.platform_post_id.in_(ids),
                    PlatformPost.account_id != account.id))
    return {pid for pid, uid, platform in rows
            if not uid or platform != account.platform or uid != account.platform_user_id}


def bound_platform_posts(db: Session, video: Video) -> list[PlatformPost]:
    matches = [PlatformPost.local_video_id == video.id]
    if video.work_id:
        matches.append(PlatformPost.work_id == video.work_id)
    query = library_posts(db, video.creator_id)
    direct = query.filter(or_(*matches)).order_by(PlatformPost.id).all()
    if not video.creator_id or ":" not in (video.platform_post_id or ""):
        return direct
    platform, ext = video.platform_post_id.split(":", 1)
    if any(p.platform == platform for p in direct):
        return direct
    fallback = query.filter_by(platform=platform, platform_post_id=ext).limit(2).all()
    if len(fallback) == 1 and not fallback[0].local_video_id:
        direct.append(fallback[0])
    return direct

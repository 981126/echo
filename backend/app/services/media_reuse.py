"""只允许同一公开作品的已核实文件与对应版本的 ASR 原文跨身份复用。"""
from __future__ import annotations

import hashlib
import json
import stat
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import or_
from sqlalchemy.orm import Session, load_only

from ..core.timeutil import tz
from ..models.platform import CreatorAccount, PlatformPost
from ..models.task import BackgroundTask
from ..models.video import Transcript, Video
from .outbound import step_key
from .public_post import public_origin


def file_digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file() or not path.stat().st_size:
        raise FileNotFoundError("视频不可用")
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def json_object(value: str | None) -> dict:
    try:
        obj = json.loads(value or "{}")
    except ValueError:
        return {}
    return obj if isinstance(obj, dict) else {}


def public_key(db: Session, post: PlatformPost) -> str:
    account = db.get(CreatorAccount, post.account_id)
    pid = post.platform_post_id.strip()
    if not account or account.platform != post.platform or pid in ("", "aid:"):
        return ""
    uid = (account.platform_user_id or "").strip()
    raw = json_object(post.raw)
    field = {"douyin": "aweme_id", "xiaohongshu": "note_id", "bilibili": "aid"}.get(post.platform)
    if field and raw.get(field) and str(raw[field]) != pid.removeprefix("aid:"):
        return ""
    if not public_origin(post.platform, uid, raw):
        return ""
    # B 站兜底可能使用本账号 Cookie，该文件不作为公开来源。
    if post.platform == "bilibili" and account.extra().get("cookie"):
        return ""
    return step_key("public", post.platform, uid, pid).split(":")[1]


def _video_version(raw: dict) -> str:
    video = raw.get("video") or raw.get("video_info_v2") or {}
    if isinstance(video, dict):
        addr = video.get("play_addr") or {}
        return str(video.get("vid") or video.get("video_id") or raw.get("cid")
                   or (addr.get("uri") if isinstance(addr, dict) else "") or "")
    return ""


def _checksum(raw: dict) -> str:
    video = raw.get("video")
    value = raw.get("video_sha256") or (video.get("sha256") if isinstance(video, dict) else "")
    return value.lower() if isinstance(value, str) and len(value) == 64 else ""


def _legacy_evidence(
    db: Session, video: Video, post: PlatformPost, path: Path, digest: str, transcript: Transcript | None,
) -> tuple[bool, bool]:
    """老文件只读核实，不在来源身份上补写任何字段。"""
    if video.platform_post_id != f"{post.platform}:{post.platform_post_id}":
        return False, False
    if db.query(PlatformPost.id).filter_by(local_video_id=video.id).count() != 1:
        return False, False
    info = path.stat()
    birth = getattr(info, "st_birthtime", None)
    modified = datetime.fromtimestamp(info.st_mtime, tz()).replace(tzinfo=None)
    events = db.query(BackgroundTask).filter(
        BackgroundTask.kind.in_(("card_sync", "platform_media")), BackgroundTask.status == "done",
        BackgroundTask.created_at <= modified, BackgroundTask.updated_at >= modified,
        BackgroundTask.updated_at >= video.created_at,
    )
    proofs = []
    for task in events:
        payload = task.payload_dict()
        if (payload.get("post_id") != post.id or payload.get("account_id", post.account_id) != post.account_id
                or payload.get("creator_id", video.creator_id) != video.creator_id):
            continue
        result = json_object(task.result)
        if result:
            if (not result.get("downloaded") or result.get("file") != video.filename
                    or result.get("video_id") != video.id or result.get("sha256", digest) != digest):
                continue
            transcribed = bool(result.get("transcribed"))
        elif (task.kind == "card_sync" and task.created_at <= video.created_at
              and task.note.startswith(f"已下载视频（{post.platform}）")):
            transcribed = "已自动转写" in task.note
        else:
            continue
        if not birth and not result.get("sha256"):
            continue
        if not all(task.created_at <= datetime.fromtimestamp(t, tz()).replace(tzinfo=None) <= task.updated_at
                   for t in (birth, info.st_mtime) if t):
            continue
        proofs.append(bool(transcribed and transcript and transcript.asr_provider not in ("", "mock")
                           and task.created_at <= transcript.created_at <= task.updated_at))
    return (True, proofs[0]) if len(proofs) == 1 else (False, False)


@dataclass(frozen=True)
class PublicCopy:
    path: Path
    digest: str
    text: str


def find_copy(
    db: Session, directory: Path, post: PlatformPost, key: str, *, digest: str | None = None,
) -> PublicCopy | None:
    """唯一允许查隐藏来源的入口。只返回验证过的文件位置、内容摘要和原始文字。"""
    if not key:
        return None
    rows = (
        db.query(Video, PlatformPost, Transcript)
        .options(
            load_only(Video.filename, Video.public_source_key, Video.public_file_sha256, Video.creator_id,
                      Video.created_at, Video.platform_post_id),
            load_only(PlatformPost.account_id, PlatformPost.platform, PlatformPost.platform_post_id, PlatformPost.raw),
            load_only(Transcript.transcript_text, Transcript.asr_status, Transcript.asr_provider,
                      Transcript.raw_file_sha256, Transcript.created_at),
        )
        .join(PlatformPost, PlatformPost.local_video_id == Video.id)
        .join(CreatorAccount, CreatorAccount.id == PlatformPost.account_id)
        .outerjoin(Transcript, Transcript.video_id == Video.id)
        .filter(
            or_(Video.public_source_key == key, Video.public_source_key.is_(None)),
            PlatformPost.platform == post.platform, PlatformPost.platform_post_id == post.platform_post_id,
            CreatorAccount.creator_id == Video.creator_id,
        ).order_by(Video.id)
    )
    copies: list[PublicCopy] = []
    raw_post = json_object(post.raw)
    version = _video_version(raw_post)
    if digest:
        rows = rows.filter(Transcript.asr_status == "done")
    for video, source, tr in rows:
        name = video.filename
        if not name or name.startswith("__cloud__") or Path(name).name != name or public_key(db, source) != key:
            continue
        raw_source = json_object(source.raw)
        old_version = _video_version(raw_source)
        if version and old_version and old_version != version:
            continue
        path = directory / name
        try:
            if not stat.S_ISREG(path.lstat().st_mode):
                continue
            actual = file_digest(path)
            if any(value and value != actual for value in (_checksum(raw_post), _checksum(raw_source))):
                continue
            if (digest and digest != actual) or (video.public_source_key and video.public_file_sha256 != actual):
                continue
            text_ok = tr and tr.raw_file_sha256 == actual
            if video.public_source_key is None:
                verified, text_ok = _legacy_evidence(db, video, source, path, actual, tr)
                if not verified:
                    continue
        except FileNotFoundError:
            continue
        raw = tr.transcript_text if tr and text_ok and tr.asr_status == "done" else ""
        copies.append(PublicCopy(path, actual, raw if raw and raw.strip() else ""))
    if len({copy.digest for copy in copies}) != 1:
        return None
    return next((copy for copy in copies if copy.text), copies[0])

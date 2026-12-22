"""素材库与抽屉只读本地资源，不在查询时访问平台。"""
from __future__ import annotations

import hashlib
import os
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models.platform import PlatformPost
from ..models.video import Video

_ORDER = {"douyin": 0, "xiaohongshu": 1, "bilibili": 2}


def has_video_file(filename: str | None, directory: Path | None = None) -> bool:
    if not filename or filename.startswith("__cloud__") or Path(filename).name != filename:
        return False
    path = (directory or get_settings().videos_dir) / filename
    try:
        return path.is_file() and not path.is_symlink() and path.stat().st_size > 0 and os.access(path, os.R_OK)
    except OSError:
        return False


def can_retry_video(posts: list[PlatformPost]) -> bool:
    return any(p.platform in _ORDER and p.platform_post_id not in ("", "aid:") for p in posts)


def cover_key(url: str) -> str:
    if not url:
        return ""
    try:
        resource = urlsplit(url).path
    except ValueError:
        return ""
    return hashlib.sha256(resource.encode()).hexdigest() if resource else ""


@lru_cache(maxsize=4096)
def _decodes(path: Path, size: int, mtime: int) -> bool:
    try:
        with Image.open(path) as im:
            im.load()
            return im.width > 0 and im.height > 0
    except (OSError, ValueError, Image.DecompressionBombError):
        return False


def valid_cover(name: str) -> bool:
    if not name or name.lower().endswith(".svg") or Path(name).name != name:
        return False
    path = get_settings().covers_dir / name
    try:
        stat = path.stat()
        return (stat.st_size > 0 and path.is_file() and not path.is_symlink()
                and _decodes(path, stat.st_size, stat.st_mtime_ns))
    except OSError:
        return False


def has_post_cover(post: PlatformPost) -> bool:
    return valid_cover(post.cover_path) and (
        post.cover_source_key is None or not post.cover_url or post.cover_source_key == cover_key(post.cover_url)
    )


def referenced(db: Session, name: str, video_id: int | None = None) -> bool:
    if not name:
        return False
    return (db.query(PlatformPost.id).filter_by(cover_path=name).first() is not None
            or db.query(Video.id).filter(Video.cover_path == name, Video.id != video_id).first() is not None)


def cover_fields(video: Video | None, posts: list[PlatformPost], *, mirrored: bool = False) -> dict:
    custom = (video.cover_path or "") if video else ""
    if mirrored or any(p.cover_path == custom for p in posts):
        custom = ""
    names = [custom] if valid_cover(custom) else []
    origin = "custom" if names else "none"
    missing = 0
    for post in sorted(posts, key=lambda p: (_ORDER.get(p.platform, 3), p.id)):
        if not has_post_cover(post):
            missing += 1
        if post.cover_path not in names and valid_cover(post.cover_path):
            names.append(post.cover_path)
            if origin == "none":
                origin = "platform"
    urls = [f"/covers/{name}" for name in names]
    return {"cover_url": urls[0] if urls else None, "cover_candidates": urls,
            "cover_origin": origin, "cover_missing_count": missing}

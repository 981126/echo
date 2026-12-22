"""平台媒体资产工具（R-061-C）：图片识别/HEIC转换/封面与头像下载命名。

同步时校验和发布可解码原图，失败保留旧图。
"""

from __future__ import annotations

import errno
import json
import uuid
from contextlib import nullcontext
from io import BytesIO
from pathlib import Path

import httpx
from sqlalchemy import or_
from sqlalchemy.orm import Session

from ..config import get_settings
from ..core.http import get_client
from ..models.platform import CreatorAccount, PlatformPost
from ..models.video import Video
from .creator_service import visible_accounts
from .douyin_account_policy import resolve_data_policy
from .local_covers import cover_key, has_post_cover, referenced, valid_cover
from .media_naming import media_stem, store_upload
from .operations import OperationPending
from .platform.budget import BudgetExceeded
from .platform.tikhub import TikHubError, TikHubUnknownResult, make_client, refresh_details
from .public_post import check_author
from .video_query import library_posts


def _img_ext(data: bytes) -> str | None:
    """按文件头识别图片真实格式；HEIC/未知格式返回 None（需转换或放弃）。"""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    # HEIC/HEIF（苹果格式，浏览器不支持，需转 jpeg）
    if data[4:12] in (b"ftypheic", b"ftypheix", b"ftypmif1", b"ftypmsf1", b"ftyphevc"):
        return None
    return None


def _ensure_web_image(data: bytes) -> bytes | None:
    """把下载内容转成浏览器可渲染的图片（HEIC→JPEG），非图片返回 None。"""
    ext = _img_ext(data)
    if ext is not None:
        return data
    if data[4:12].startswith(b"ftyp"):
        return _heic_to_jpeg(data)
    return None


def _heic_to_jpeg(data: bytes) -> bytes | None:
    """macOS 用 sips 把 HEIC 转 JPEG；失败返回 None（走占位图）。"""
    import shutil
    import subprocess
    import tempfile

    if not shutil.which("sips"):
        return None
    try:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "in.heic"
            dst = Path(tmp) / "out.jpg"
            src.write_bytes(data)
            proc = subprocess.run(
                ["sips", "-s", "format", "jpeg", "-s", "formatOptions", "85", str(src), "--out", str(dst)],
                capture_output=True,
                timeout=60,
            )
            if proc.returncode == 0 and dst.exists():
                return dst.read_bytes()
    except Exception:  # noqa: BLE001
        pass
    return None


def _cdn_headers(platform: str) -> dict:
    return {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0 Safari/537.36",
        "Referer": {"xiaohongshu": "https://www.xiaohongshu.com/", "douyin": "https://www.douyin.com/", "bilibili": "https://www.bilibili.com/"}.get(platform, ""),
    }


def _ensure_account_avatar(account: CreatorAccount, profile) -> str | None:
    """自动同步头像：有远端 URL 则下载本地；没有/失败返回 None。

    注意：本函数只做网络/文件 I/O，不持有数据库事务/锁；调用方自行在短事务里更新 avatar_path。
    """
    if account.avatar_path:
        return None
    if not profile.avatar_url:
        return None
    settings = get_settings()
    settings.covers_dir.mkdir(parents=True, exist_ok=True)
    name = f"avatar_{uuid.uuid4().hex[:12]}"
    try:
        resp = get_client("cdn", timeout=8.0).get(
            profile.avatar_url, timeout=8.0, headers=_cdn_headers(account.platform)
        )
        if resp.status_code == 200 and resp.content:
            img = _ensure_web_image(resp.content)
            if img:
                dest = settings.covers_dir / f"{name}.jpg"
                dest.write_bytes(img)
                return dest.name
    except Exception:  # noqa: BLE001 下载失败保持空，前端显示空圆框
        pass
    return None


def _image_urls(platform: str, raw: dict) -> list[str]:
    if platform == "douyin":
        video = raw.get("video") or {}
        images = [video.get("cover"), video.get("origin_cover"), raw.get("cover"), *(raw.get("images") or [])[:1]]
    elif platform == "xiaohongshu":
        images = (raw.get("images_list") or raw.get("image_list") or [])[:1]
    else:
        images = [raw.get("pic")]
    urls: list[str] = []
    for image in images:
        if isinstance(image, dict):
            urls.extend(image.get("url_list") or [])
            urls.extend([image.get("url") or "", image.get("url_size_large") or ""])
        elif isinstance(image, str):
            urls.append(image)
    return [u for u in urls if isinstance(u, str) and u.startswith(("https://", "http://"))]


def _cover_result(state: str, code: str = "", reason: str = "") -> dict:
    return {"state": state, "reason_code": code, "reason": reason,
            "retryable": state == "failed" and code not in ("budget_exhausted", "credential_invalid", "hidden")}


def _fetch_cover(url: str, platform: str, stem: str, directory: Path) -> Path:
    resp = get_client("cdn", timeout=8.0, follow_redirects=True).get(url, timeout=8.0, headers=_cdn_headers(platform))
    if resp.status_code != 200:
        raise httpx.HTTPStatusError("封面下载失败", request=httpx.Request("GET", url), response=resp)
    data = _ensure_web_image(resp.content)
    if not data:
        raise ValueError("图片无效")
    directory.mkdir(parents=True, exist_ok=True)
    dest = store_upload(BytesIO(data), directory, stem, _img_ext(data) or ".jpg")
    if not valid_cover(dest.name):
        dest.unlink(missing_ok=True)
        raise ValueError("图片损坏")
    return dest


def ensure_post_cover(db: Session, post: PlatformPost, *, historical: bool = False) -> dict:
    """只在同步工作线程中调用。图片 I/O 期间不持有数据库锁，写回前重查原绑定。"""
    from ..core import thumbs

    account = visible_accounts(db).filter_by(id=post.account_id, enabled=True).first()
    if account is None or post.library_hidden_at:
        return _cover_result("skipped", "hidden", "素材已隐藏或账号不可用")
    if resolve_data_policy(db, account).is_blocked:
        return _cover_result("failed", "credential_invalid", "账号授权已失效")
    platform, pid, remote = post.platform, post.platform_post_id, post.cover_url or ""
    post_id, account_id, creator_id = post.id, account.id, account.creator_id
    old, previous = post.cover_path, post.cover_source_key
    stem = media_stem(platform, post.title or pid, "封面")
    directory = get_settings().covers_dir
    client = make_client()
    try:
        raw = json.loads(post.raw or "{}")
    except ValueError:
        raw = {}
    new_urls: list[str] = []
    try:
        detail_error: Exception | None = None
        try:
            detail = {} if historical else client.post_detail(platform, pid, cached_only=True)
        except (TikHubError, OperationPending, BudgetExceeded) as exc:
            detail_error = exc
            detail = {}
        if detail:
            check_author(account, detail)
            new_urls = _image_urls(platform, detail)
        if has_post_cover(post) and (not new_urls or cover_key(new_urls[0]) == cover_key(remote)):
            return _cover_result("existing")
        sources = [*new_urls, remote, *_image_urls(platform, raw)] if not historical else [remote]
        if new_urls and cover_key(new_urls[0]) != cover_key(remote):
            # 先记录期望地址。新图写入失败时，旧文件仍能展示，下一次可以重试。
            updated = library_posts(db, creator_id).filter_by(
                id=post_id, account_id=account_id, platform_post_id=pid, cover_url=remote,
                cover_path=old, cover_source_key=previous,
            ).update({"cover_url": new_urls[0], "cover_source_key": previous or cover_key(remote)},
                     synchronize_session=False)
            if not updated:
                db.rollback()
                return _cover_result("skipped", "changed", "作品已变化，请重新同步")
            previous, remote = previous or cover_key(remote), new_urls[0]
        # 新原图缺失时，旧图继续展示，但不能把它标成已更新。
        wanted = cover_key(new_urls[0] if new_urls else remote)
        if old and valid_cover(old) and wanted:
            sources = [url for url in sources if cover_key(url) == wanted]
        tried: set[str] = set()
        code, reason = "cover_missing", "平台未提供封面"
        db.commit()
        for attempt in range(2):
            if attempt:
                if detail_error:
                    raise detail_error
                if historical or code not in ("cover_expired", "cover_missing") or len(tried) >= 3:
                    break
                if not library_posts(db, creator_id).filter_by(id=post_id, account_id=account_id).first():
                    return _cover_result("skipped", "hidden", "素材已隐藏或账号不可用")
                db.commit()
                if detail and code == "cover_missing":
                    break
                with refresh_details() if detail else nullcontext():
                    fresh = client.post_detail(platform, pid)
                check_author(account, fresh)
                sources = _image_urls(platform, fresh)
                db.commit()
            for url in sources:
                if not url or url in tried or len(tried) >= 3 or not url.startswith(("https://", "http://")):
                    continue
                tried.add(url)
                try:
                    dest = _fetch_cover(url, platform, stem, directory)
                except httpx.HTTPStatusError as exc:
                    if exc.response.status_code in (401, 403, 404, 410):
                        code, reason = "cover_expired", "图片地址失效"
                    else:
                        code, reason = "cover_http", "平台图片请求失败"
                    continue
                except httpx.HTTPError:
                    code, reason = "cover_http", "平台图片连接失败"
                    continue
                except ValueError:
                    code, reason = "cover_invalid", "平台返回的图片无效"
                    continue
                try:
                    target = (library_posts(db, creator_id).filter_by(id=post_id, account_id=account_id)
                              .populate_existing().with_for_update().first())
                    if (not target or target.platform_post_id != pid or target.cover_path != old
                            or target.cover_source_key != previous or target.cover_url != remote):
                        dest.unlink(missing_ok=True)
                        db.rollback()
                        if target and has_post_cover(target):
                            return _cover_result("existing")
                        return _cover_result("skipped", "changed", "作品已变化，请重新同步")
                    if old:
                        links = [Video.id == target.local_video_id]
                        if target.work_id:
                            links.append(Video.work_id == target.work_id)
                        if library_posts(db, creator_id, include_hidden=True).filter_by(
                            platform=platform, platform_post_id=pid
                        ).count() == 1:
                            links.append(Video.platform_post_id == f"{platform}:{pid}")
                        db.query(Video).filter(Video.creator_id == creator_id, Video.cover_path == old,
                                               or_(*links)).update({"cover_path": ""})
                    target.cover_path, target.cover_url = dest.name, url
                    target.cover_source_key = cover_key(url)
                    db.commit()
                except Exception:
                    db.rollback()
                    dest.unlink(missing_ok=True)
                    raise
                try:
                    thumbs.make_thumb(dest, thumbs.thumb_file(directory, dest.name, 400), 400)
                    if old and old.endswith(".svg") and Path(old).name == old and not referenced(db, old):
                        (directory / old).unlink(missing_ok=True)
                except Exception:
                    db.rollback()
                return _cover_result("downloaded")
        return _cover_result("failed", code, reason)
    except (OperationPending, TikHubUnknownResult):
        return _cover_result("pending_check", "request_unknown", "封面查询待核对")
    except BudgetExceeded:
        return _cover_result("failed", "budget_exhausted", "平台查询预算不足")
    except TikHubError:
        return _cover_result("failed", "cover_detail", "平台封面查询失败")
    except OSError as exc:
        if exc.errno == errno.ENOSPC:
            return _cover_result("failed", "disk_full", "封面目录空间不足")
        return _cover_result("failed", "cover_dir_denied", "封面目录不可写")
    except Exception:
        db.rollback()
        return _cover_result("failed", "cover_write", "封面保存失败")

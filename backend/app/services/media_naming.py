"""媒体文件命名（R-058）：落盘文件名用「标题-封面 / 标题-视频」。

提供安全清理（去掉路径非法字符、控制长度、重名自动加 -2/-3），
上传/同步/改标题后统一调用，保证文件夹里一眼能认出是哪个素材。
"""

from __future__ import annotations

import errno
import os
import re
import shutil
from tempfile import NamedTemporaryFile
from typing import BinaryIO
from pathlib import Path

_ILLEGAL = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
_WS = re.compile(r"\s+")


def unique_path(directory: Path, stem: str, ext: str) -> Path:
    """同目录下不重名：已存在则追加 -2、-3…"""
    ext = ext if ext.startswith(".") else f".{ext}"
    target = directory / f"{stem}{ext}"
    index = 2
    while os.path.lexists(target):
        target = directory / f"{stem}-{index}{ext}"
        index += 1
    return target


def publish_file(source: Path, directory: Path, stem: str, ext: str) -> Path:
    """同卷独占发布。仅在明确不支持硬链接时退回独立副本。"""
    while True:
        dest = unique_path(directory, stem, ext)
        try:
            try:
                os.link(source, dest, follow_symlinks=False)
            except OSError as exc:
                if exc.errno not in (errno.EXDEV, errno.ENOTSUP, errno.ENOSYS):
                    raise
                with source.open("rb") as src, dest.open("xb") as copy:
                    try:
                        shutil.copyfileobj(src, copy)
                        copy.flush()
                    except Exception:
                        dest.unlink(missing_ok=True)
                        raise
            return dest
        except FileExistsError:
            continue


def store_upload(source: BinaryIO, directory: Path, stem: str, ext: str) -> Path:
    """同目录临时文件全部写完才发布；并发重名时绝不覆盖已存在文件。"""
    with NamedTemporaryFile(dir=directory) as temp:
        shutil.copyfileobj(source, temp)
        temp.flush()
        return publish_file(Path(temp.name), directory, stem, ext)


def rename_to(path: Path, new_stem: str) -> str:
    """把文件改名为 new_stem + 原后缀（重名自动加后缀），返回新文件名。"""
    if not path.exists():
        return path.name
    ext = path.suffix or ""
    dest = publish_file(path, path.parent, new_stem, ext)
    path.unlink()
    return dest.name


PLATFORM_LABEL = {"douyin": "抖音", "bilibili": "B站", "xiaohongshu": "小红书"}
_TAG_RE = re.compile(r"[#＃][^\s#＃，,。！？!?、；;：:]*")


def clean_title(text: str, limit: int = 30) -> str:
    """标题清洗：去掉 #话题 等标签、非法字符，保留主标题。"""
    t = _TAG_RE.sub(" ", str(text or ""))
    t = _WS.sub(" ", t)
    t = _ILLEGAL.sub("_", t)
    t = t.strip("._ ")
    t = re.sub(r"[_\-]+", "_", t)
    return (t[:limit] or "未命名").rstrip("._ ")


def media_stem(platform: str, title: str, kind: str) -> str:
    """统一命名：{平台前缀}-{主标题}-{视频/封面}；无平台前缀则从主标题开始。"""
    label = PLATFORM_LABEL.get((platform or "").strip().lower(), "")
    parts = [label, clean_title(title), kind]
    return "-".join(x for x in parts if x)

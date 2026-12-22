"""只在同一轮同步内共享公开单帖查询，持久回执仍由 paid_call 负责。"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock

from ..outbound import step_key

DETAILS = {
    "douyin": ("/douyin/app/v3/fetch_one_video_v2", "aweme_id"),
    "xiaohongshu": ("/xiaohongshu/app_v2/get_video_note_detail", "note_id"),
    "bilibili": ("/bilibili/web/fetch_video_detail", "aid"),
}
PUBLIC_PATHS = {pair[0] for pair in DETAILS.values()} | {"/bilibili/web/fetch_video_playurl"}
_refresh = ContextVar("refresh_details", default=False)


class DetailScope:
    def __init__(self) -> None:
        self.lock = Lock()
        self.results: dict[str, Future[dict]] = {}

    def fetch(self, key: str, send: Callable[[], dict]) -> dict:
        with self.lock:
            future = self.results.get(key)
            if future is None:
                future = self.results[key] = Future()
                leader = True
            else:
                leader = False
        if leader:
            try:
                future.set_result(send())
            except BaseException as exc:
                future.set_exception(exc)
                raise
        return future.result()


current_details: ContextVar[DetailScope | None] = ContextVar("public_details", default=None)


@contextmanager
def detail_scope(shared: DetailScope | None = None) -> Iterator[None]:
    token = current_details.set(shared or current_details.get() or DetailScope())
    try:
        yield
    finally:
        current_details.reset(token)


@contextmanager
def refresh_details() -> Iterator[None]:
    token = _refresh.set(True)
    try:
        yield
    finally:
        _refresh.reset(token)


def detail_key(base: str, path: str, params: dict | None) -> str:
    return step_key("public", base, path, params, _refresh.get())

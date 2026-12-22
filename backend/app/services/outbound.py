"""同一进程内合并在途工作。没有结果缓存，完成后仍允许作者发起新操作。"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from concurrent.futures import Future
from threading import Lock
from typing import Any, TypeVar

import httpx

T = TypeVar("T")
_lock = Lock()
_pending: dict[tuple, Future[Any]] = {}


def single_flight(key: tuple, call: Callable[[], T]) -> tuple[T, bool]:
    with _lock:
        future = _pending.get(key)
        if future is None:
            future = _pending[key] = Future()
            leader = True
        else:
            leader = False
    if not leader:
        return future.result(), False
    try:
        result = call()
        future.set_result(result)
        return result, True
    except BaseException as exc:
        future.set_exception(exc)
        raise
    finally:
        with _lock:
            _pending.pop(key, None)


def step_key(kind: str, *inputs: object) -> str:
    encoded = json.dumps(inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return kind + ":" + hashlib.sha256(encoded.encode()).hexdigest()


_stage: ContextVar[tuple[object, ...]] = ContextVar("outbound_stage", default=())


@contextmanager
def operation_stage(*parts: object) -> Iterator[None]:
    """相同输入允许按业务规则重复的步骤，额外绑定所属项目和轮次。"""
    token = _stage.set((*_stage.get(), *parts))
    try:
        yield
    finally:
        _stage.reset(token)


def paid_call(
    kind: str, inputs: tuple, call: Callable[[], T], *, rejected: tuple[type[Exception], ...] = (),
    shared_key: str = "",
) -> T:
    """按操作和逻辑步骤认领。回执不保存供应方响应，明确失败和未知结果分开记录。"""
    from .operations import DefinitelyFailed, current_operation, run_step

    if not current_operation():
        return call()

    def send() -> dict[str, Any]:
        try:
            response = call()
        except Exception as exc:
            # 只匹配指定类型本身，其表示“已发送后中断”的子类应保留 unknown。
            if type(exc) in rejected or isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)):
                raise DefinitelyFailed("请求未发出或已明确拒绝") from exc
            raise
        if isinstance(response, httpx.Response):
            if response.status_code == 408 or response.status_code >= 500:
                raise httpx.ReadTimeout("外部查询结果待核对")
            return {"ok": response.status_code < 400, "value": response}
        return {"value": response}

    try:
        return run_step(shared_key or step_key(kind, _stage.get(), *inputs), send)["value"]
    except DefinitelyFailed as exc:
        if exc.__cause__ is not None:
            raise exc.__cause__ from None
        raise

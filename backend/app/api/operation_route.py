"""写请求先认领再执行。流式响应与文件上传均不复制完整响应体。"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Coroutine
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import UploadFile

from ..config import get_settings
from ..db import get_db, write_session
from ..services import operations

router = APIRouter()


@router.get("/{operation_id}")
def operation_status(operation_id: UUID, db: Session = Depends(get_db)) -> dict:
    return operations.lookup(db, str(operation_id))


async def _digest(request: Request, expected: str | None) -> str:
    content_type = request.headers.get("content-type", "")
    body: Any
    if "multipart/form-data" in content_type:
        body = []
        for key, part in (await request.form()).multi_items():
            if isinstance(part, UploadFile):
                digest = hashlib.sha256()
                while chunk := await part.read(1024 * 1024):
                    digest.update(chunk)
                await part.seek(0)
                body.append([key, part.filename, digest.hexdigest()])
            else:
                body.append([key, part])
    else:
        raw = await request.body()
        try:
            body = json.loads(raw) if raw else None
        except (ValueError, UnicodeDecodeError):
            body = hashlib.sha256(raw).hexdigest()
    return operations.digest_input(
        [request.query_params.multi_items(), expected, request.headers.get("x-expected-creator-id"), body],
        sensitive=request.url.path.startswith(("/api/settings/models", "/api/creators")),
    )


_ATOMIC = {
    "restore_library_item",
    "generate_async", "draft_rework", "draft_discuss", "create_draft", "update_draft",
    "draft_finalize", "draft_version_rollback", "feedback", "review_edit", "develop_note",
    "create_conversation", "rename_conversation", "delete_conversation", "publish_draft", "unpublish_draft",
    "create_note", "delete_note", "dismiss_idea", "generate_from_idea", "confirm_agent_action", "cancel_agent_action",
}


class OperationRoute(APIRoute):
    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handler = super().get_route_handler()
        if self.methods == {"GET"}:
            return handler

        async def guarded(request: Request) -> Response:
            key = request.headers.get("idempotency-key")
            expected = request.headers.get("x-expected-draft-revision")
            owner = request.headers.get("x-expected-creator-id")
            token = operations.revision.set(expected)
            try:
                # 重放及身份预检查都要先鉴权。其余兼容请求仍由原依赖处理。
                auth = get_settings().access_token
                if (key or owner) and auth and request.headers.get("x-access-token") != auth:
                    raise HTTPException(401, "无效访问令牌")
                if not key:
                    if owner:
                        await run_in_threadpool(operations.check_owner, owner)
                    return await handler(request)
                try:
                    op = str(UUID(key))
                except ValueError as exc:
                    raise HTTPException(422, "无效的操作编号") from exc
                action = request.method + " " + request.url.path
                if len(action) > 160:
                    action = request.method + " " + operations.digest_input(request.url.path)
                digest = await _digest(request, expected)
                row = await run_in_threadpool(operations.claim, op, action, digest, owner)
                if row is not None:
                    code, body = await run_in_threadpool(operations.replay, row)
                    return JSONResponse(content=body, status_code=code, headers={
                        "Idempotency-Key": op, "Idempotency-Replayed": "true",
                    })
                unit = operations.WriteSession() if self.name in _ATOMIC else None
                session_token = write_session.set(unit)
                try:
                    with operations.operation_context(op):
                        try:
                            if unit and self.name != "develop_note":
                                await run_in_threadpool(operations.lock_owner, unit, op)
                            response = await handler(request)
                        except Exception as exc:
                            code = int(getattr(exc, "status_code", 422 if hasattr(exc, "errors") else 500))
                            if unit:
                                await run_in_threadpool(unit.rollback)
                            await run_in_threadpool(operations.finish, op, action, code, {}, failed=True)
                            if isinstance(exc, operations.OperationPending):
                                return JSONResponse({"operation_id": op, "state": "unknown"}, 202)
                            raise
                        response.headers["Idempotency-Key"] = op
                        response.headers["Idempotency-Replayed"] = "false"
                        # 流式问答由工作线程随助手消息原子确认，断开浏览器不改变执行结果。
                        if isinstance(response, StreamingResponse):
                            return response
                        raw = getattr(response, "body", None)
                        result = json.loads(raw) if raw and "json" in response.headers.get("content-type", "") else {}
                        await run_in_threadpool(operations.finish, op, action, response.status_code,
                                                result if isinstance(result, dict) else {},
                                                failed=response.status_code >= 400)
                        return response
                finally:
                    write_session.reset(session_token)
                    if unit:
                        await run_in_threadpool(unit.close)
            finally:
                operations.revision.reset(token)
                if key and "multipart/form-data" in request.headers.get("content-type", ""):
                    await request.close()

        return guarded

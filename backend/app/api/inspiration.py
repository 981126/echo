"""灵感随手记接口（R-186）：随手记 CRUD + 一键发展成选题初稿。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from ..db import get_db
from ..models.inspiration import InspirationNote
from ..services.creator_service import current_creator_id
from ..services.draft_flow import start_generation
from ..services.inspiration import note_payload, refine_topic
from ..services.operations import current_operation, lock_owner

from .operation_route import OperationRoute

router = APIRouter(route_class=OperationRoute)


class NoteIn(BaseModel):
    text: str = ""
    image_url: str = ""
    source: str = "text"


@router.get("", response_model=list[dict])
def list_notes(status: str = "", limit: int = 100, db: Session = Depends(get_db)):
    q = db.query(InspirationNote)
    cid = current_creator_id(db)
    if not cid:
        return []
    q = q.filter(InspirationNote.creator_id == cid)
    if status:
        q = q.filter(InspirationNote.status == status)
    rows = q.order_by(InspirationNote.id.desc()).limit(max(1, min(limit, 300))).all()
    return [note_payload(n) for n in rows]


@router.post("", response_model=dict)
def create_note(payload: NoteIn, db: Session = Depends(get_db)):
    text = (payload.text or "").strip()
    if not text and not (payload.image_url or "").strip():
        raise HTTPException(status_code=400, detail="随手记不能为空")
    note = InspirationNote(
        creator_id=current_creator_id(db),
        text=text,
        image_url=(payload.image_url or "").strip(),
        source=(payload.source or "text")[:20],
    )
    db.add(note)
    db.commit()
    db.refresh(note)
    return note_payload(note)


@router.post("/{note_id}/develop", response_model=dict)
def develop_note(note_id: int, db: Session = Depends(get_db)):
    """把随手记提炼成选题并直接入队生成一篇草稿；标记该条已用。

    R-240 M7：**遗留同步接口**——请求路径同步等 1 次 `refine_topic` LLM（M6 已收紧到 ideas 30s 预算），
    后续应改为后台任务；本次不改返回结构/前端契约。
    """
    note = db.get(InspirationNote, note_id)
    owner = current_creator_id(db)
    if not owner:
        raise HTTPException(status_code=400, detail="请先选择当前主博主")
    if note is None or note.creator_id != owner:
        raise HTTPException(status_code=404, detail="随手记不存在")
    source = note.text
    topic = refine_topic(db, source)
    op = current_operation()
    if op:
        lock_owner(db, op)
    note = db.get(InspirationNote, note_id, with_for_update=True, populate_existing=True)
    if not note or note.creator_id != owner or note.text != source or current_creator_id(db) != owner:
        raise HTTPException(409, detail="灵感或主博主已变化，请核对后再生成")
    if not topic:
        raise HTTPException(status_code=400, detail="内容为空，无法生成")
    # R-227：随手记原文作为联网检索的 query 源（比标题更具体）
    task_id, draft_id, run_id = start_generation(
        db, topic, query_source=note.text, duration_source=("inspiration", note.id), owner_id=owner,
    )
    note.status = "used"
    note.draft_id = draft_id
    db.commit()
    return {"task_id": task_id, "draft_id": draft_id, "run_id": run_id, "topic": topic}


@router.delete("/{note_id}", response_model=dict)
def delete_note(note_id: int, db: Session = Depends(get_db)):
    note = db.get(InspirationNote, note_id)
    if note is None or not note.creator_id or note.creator_id != current_creator_id(db):
        raise HTTPException(status_code=404, detail="随手记不存在")
    db.delete(note)
    db.commit()
    return {"ok": True}

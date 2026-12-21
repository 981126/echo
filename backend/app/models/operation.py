"""同一次提交的最小回执。子项由服务器确定键，绝不存请求正文。"""
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, SmallInteger, String, Uuid
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ..core.timeutil import now
from ..db import Base


class OperationReceipt(Base):
    __tablename__ = "operation_receipts"

    operation_id: Mapped[str] = mapped_column(Uuid(as_uuid=False), primary_key=True)
    item_key: Mapped[str] = mapped_column(String(160), primary_key=True, default="")
    scope: Mapped[str] = mapped_column(String(160))
    action: Mapped[str] = mapped_column(String(160))
    request_digest: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), default="pending")
    status_code: Mapped[int | None] = mapped_column(SmallInteger)
    result_ref: Mapped[dict[str, Any]] = mapped_column(JSON().with_variant(JSONB, "postgresql"), default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)

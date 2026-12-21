"""PostgreSQL 连接与会话；结构演进由 Alembic migration 负责。"""

from __future__ import annotations

from contextvars import ContextVar

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


def _make_engine():
    settings = get_settings()
    return create_engine(
        settings.database_url,
        pool_size=10,
        max_overflow=20,
        pool_pre_ping=True,
        pool_recycle=1800,
        connect_args={"connect_timeout": 10},
    )


engine = _make_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)


# 需要回执与业务行一起提交的短事务由请求边界负责关闭。
write_session: ContextVar[Session | None] = ContextVar("write_session", default=None)


def get_db():
    db = write_session.get()
    if db is not None:
        yield db
        return
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()

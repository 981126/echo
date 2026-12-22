from __future__ import annotations

import uuid

import psycopg
import pytest
from psycopg import sql
from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import make_url

from app.config import get_settings
from app.core.analytics_views import allowed_views
from app.db import Base
from app.migrations import run_migrations


@pytest.fixture()
def migration_url():
    base = make_url(get_settings().database_url)
    name = f"echo_test_migration_{uuid.uuid4().hex}"
    admin = psycopg.connect(
        host=base.host,
        port=base.port,
        dbname=base.database,
        user=base.username,
        password=base.password,
        autocommit=True,
    )
    admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield base.set(database=name).render_as_string(hide_password=False)
    finally:
        admin.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
            (name,),
        )
        admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(name)))
        admin.close()


def test_empty_database_upgrade_and_repeat(migration_url):
    run_migrations(migration_url)
    run_migrations(migration_url)

    engine = create_engine(migration_url)
    inspector = inspect(engine)
    assert set(Base.metadata.tables) <= set(inspector.get_table_names())
    assert allowed_views() <= set(inspector.get_view_names())
    for table in ("creators", "creator_accounts", "videos", "platform_posts"):
        flag = "deleted_at" if table in ("creators", "creator_accounts") else "library_hidden_at"
        assert any(column["name"] == flag and column["nullable"] for column in inspector.get_columns(table))
    assert "verdict" in {column["name"] for column in inspector.get_columns("video_review_findings")}
    with engine.connect() as connection:
        # R-284 新增构思、口播与独审，52 条版本记录和 58 条注册项（契约不版本化）
        assert connection.exec_driver_sql("SELECT count(*) FROM ai_prompts").scalar() == 52
        assert connection.exec_driver_sql("SELECT count(*) FROM ai_prompt_defs").scalar() == 58
        assert connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar() == "r291syncmedia"
    engine.dispose()


def test_matching_legacy_database_is_baselines(migration_url):
    run_migrations(migration_url)
    engine = create_engine(migration_url)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TABLE alembic_version")
    engine.dispose()

    run_migrations(migration_url)

    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT version_num FROM alembic_version").scalar() == "r291syncmedia"
    engine.dispose()


def test_incomplete_legacy_database_is_rejected(migration_url):
    engine = create_engine(migration_url)
    with engine.begin() as connection:
        connection.exec_driver_sql("CREATE TABLE orphan (id integer PRIMARY KEY)")
    engine.dispose()

    with pytest.raises(RuntimeError, match="Cannot baseline"):
        run_migrations(migration_url)


def test_legacy_discussions_migrate_only_clear_normal_generation(migration_url):
    from alembic import command
    from sqlalchemy import text

    from app.migrations import _config

    run_migrations(migration_url)
    engine = create_engine(migration_url)
    from sqlalchemy.orm import sessionmaker

    from app.models.discussion import DraftDiscussion
    from app.models.draft import Draft
    from app.models.platform import Creator

    session = sessionmaker(bind=engine)()
    with session.begin():
        owner = Creator(kind="owner", name="我", is_current=True)
        session.add(owner)
        session.flush()
        normal = Draft(creator_id=owner.id, title="旧普通生成", source="ai", original_script="", script="最终稿")
        benchmark = Draft(
            creator_id=owner.id,
            title="洗稿",
            source="ai",
            original_script="原文",
            script="洗稿后",
            source_ref='{"kind":"benchmark"}',
        )
        manual = Draft(creator_id=owner.id, title="历史原文讨论", source="manual", original_script="原文", script="讨论后")
        session.add_all([normal, benchmark, manual])
        session.flush()
        for draft in (normal, benchmark, manual):
            session.add_all(
                [
                    DraftDiscussion(draft_id=draft.id, actor="system", kind="run", content="留痕"),
                    DraftDiscussion(draft_id=draft.id, actor="system", kind="draft", content="留痕"),
                ]
            )
        session.flush()
        normal_id, benchmark_id, manual_id = normal.id, benchmark.id, manual.id
    session.close()
    command.downgrade(_config(migration_url), "r255promptdefs")
    run_migrations(migration_url)

    with engine.connect() as connection:
        legacy = connection.execute(
            text("SELECT draft_id, attempts_json, quality_passed FROM generation_runs WHERE status = 'legacy'")
        ).mappings().one()
        assert legacy["draft_id"] == normal_id
        assert legacy["quality_passed"] is False
        import json

        assert len(json.loads(legacy["attempts_json"])["legacy_discussions"]) == 2
        remaining = {
            row[0]
            for row in connection.execute(text("SELECT DISTINCT draft_id FROM draft_discussions")).all()
        }
        assert remaining == {benchmark_id, manual_id}
    engine.dispose()


def test_receipt_migration_preserves_existing_draft(migration_url: str) -> None:
    from alembic import command
    from sqlalchemy.orm import Session

    from app.migrations import _config
    from app.models.draft import Draft

    config = _config(migration_url)
    command.upgrade(config, "r285softdelete")
    engine = create_engine(migration_url)
    try:
        with Session(engine) as db:
            db.add(Draft(script="迁移前合成样本", status="deleted", version=9))
            db.commit()
        for i in range(2):
            command.upgrade(config, "head")
            inspector = inspect(engine)
            assert inspector.get_pk_constraint("operation_receipts")["constrained_columns"] == ["operation_id", "item_key"]
            with engine.connect() as connection:
                assert connection.exec_driver_sql("SELECT count(*) FROM operation_receipts").scalar() == 0
                assert connection.exec_driver_sql("SELECT script, status, version FROM drafts").one() == (
                    "迁移前合成样本", "deleted", 9,
                )
            if i == 0:
                command.downgrade(config, "r285softdelete")
                assert not inspect(engine).has_table("operation_receipts")
    finally:
        engine.dispose()


def test_r291_downgrade_guards_shared_posts(migration_url: str) -> None:
    from alembic import command
    from sqlalchemy.orm import Session

    from app.migrations import _config
    from app.models.platform import Creator, CreatorAccount, PlatformPost

    run_migrations(migration_url)
    engine = create_engine(migration_url)
    command.downgrade(_config(migration_url), "r288operations")
    assert "uq_platform_post" in {k["name"] for k in inspect(engine).get_unique_constraints("platform_posts")}
    run_migrations(migration_url)
    with Session(engine) as db:
        for name in ("原身份", "对标"):
            creator = Creator(name=name)
            db.add(creator)
            db.flush()
            account = CreatorAccount(creator_id=creator.id, platform="douyin", platform_user_id="uid")
            db.add(account)
            db.flush()
            db.add(PlatformPost(account_id=account.id, platform="douyin", platform_post_id="one"))
        db.commit()
        with pytest.raises(RuntimeError, match="多账号作品"):
            command.downgrade(_config(migration_url), "r288operations")
        assert db.query(PlatformPost).count() == 2
    engine.dispose()

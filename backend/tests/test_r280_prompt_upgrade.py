"""R-280 启动只升级未被作者操作过的旧版写稿与审稿种子。"""

from collections.abc import Iterator
from hashlib import sha256

import pytest
from conftest import fresh_engine
from sqlalchemy.orm import Session, sessionmaker

from app import db as database
from app.models.prompt import AiPrompt
from app.services import prompt_service as prompts

COMPOSE = "author_script_compose"
VERIFY = "author_script_verify"
OLD = {COMPOSE: "旧写稿系统词", VERIFY: "旧审稿系统词"}


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    factory = sessionmaker(bind=fresh_engine(), autoflush=False)
    monkeypatch.setattr(database, "SessionLocal", factory)
    monkeypatch.setattr(prompts, "_R280_SCRIPT_SEEDS", {
        key: {sha256(text.encode()).hexdigest()} for key, text in OLD.items()
    })
    with factory() as session:
        yield session


def test_startup_archives_each_old_seed_once_and_respects_rollback(db: Session) -> None:
    for key, note in ((COMPOSE, prompts.PROMPT_CATALOG_SEED_NOTE), (VERIFY, "系统默认")):
        db.add(AiPrompt(key=key, version=1, content=OLD[key], note=note))
    db.commit()
    prompts.init_prompt_registry_on_startup()
    prompts.init_prompt_registry_on_startup()
    for key in OLD:
        rows = db.query(AiPrompt).filter_by(key=key).order_by(AiPrompt.version).all()
        assert [(r.version, r.status, r.content) for r in rows] == [
            (1, "archived", OLD[key]), (2, "enabled", prompts.default_content(key)),
        ]
        assert prompts.get_prompt(key, db) == prompts.default_content(key)
        prompts.enable_version(db, key, 1)
    prompts.init_prompt_registry_on_startup()
    db.expire_all()
    for key in OLD:
        assert prompts.get_prompt(key, db) == OLD[key]
        assert db.query(AiPrompt).filter_by(key=key).count() == 2


def test_startup_preserves_custom_content_and_manual_copies(db: Session) -> None:
    db.add_all([
        AiPrompt(key=COMPOSE, version=1, content=OLD[COMPOSE] + " ", note=prompts.PROMPT_CATALOG_SEED_NOTE),
        AiPrompt(key=VERIFY, version=1, content=OLD[VERIFY], note="手动编辑"),
    ])
    db.commit()
    prompts.init_prompt_registry_on_startup()
    assert prompts.get_prompt(COMPOSE, db) == OLD[COMPOSE] + " "
    assert prompts.get_prompt(VERIFY, db) == OLD[VERIFY]
    assert db.query(AiPrompt).filter(AiPrompt.key.in_((COMPOSE, VERIFY))).count() == 2


def test_startup_preserves_other_versions_and_pending_candidates(db: Session) -> None:
    db.add_all([
        AiPrompt(key=COMPOSE, version=3, content=OLD[COMPOSE], note="系统默认"),
        AiPrompt(key=VERIFY, version=1, content=OLD[VERIFY], note="系统默认"),
        AiPrompt(key=VERIFY, version=2, content="候选版本", status="candidate"),
    ])
    db.commit()
    prompts.init_prompt_registry_on_startup()
    assert prompts.get_prompt_version(COMPOSE, db) == 3
    assert prompts.get_prompt_version(VERIFY, db) == 1
    assert db.query(AiPrompt).filter_by(key=VERIFY, status="candidate").count() == 1

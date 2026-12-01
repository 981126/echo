"""R-278：选中段落 AI 改写/扩写（接口 + 清洗/护栏单测）。"""

from __future__ import annotations

import pytest
from conftest import fresh_engine
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.api import drafts as drafts_api
from app.db import get_db
from app.models.persona import PersonaTag
from app.models.platform import Creator
from app.services import draft_selection_rewrite as svc
from app.services.llm import LLMError
from app.services.prompt_catalog import SPEC_BY_KEY


class FakeLLM:
    model = "fake-model"

    def __init__(self, out: str):
        self.out = out
        self.calls: list[dict] = []

    def chat(self, messages, **kwargs):
        self.calls.append({"messages": messages, **kwargs})
        return self.out


@pytest.fixture()
def db():
    engine = fresh_engine()
    session = sessionmaker(bind=engine, autoflush=False, autocommit=False)()
    owner = Creator(kind="owner", name="我", is_current=True)
    session.add(owner)
    session.commit()
    session.refresh(owner)
    yield session, owner
    session.close()


@pytest.fixture()
def client(db):
    session, _owner = db

    app = FastAPI()
    app.include_router(drafts_api.router, prefix="/api/drafts")

    def override():
        yield session

    app.dependency_overrides[get_db] = override
    return TestClient(app)


def _fake_llm(monkeypatch, out: str) -> FakeLLM:
    fake = FakeLLM(out)
    seen: list[str] = []

    def factory(_db, feature: str):
        seen.append(feature)
        return fake

    monkeypatch.setattr(svc.llm_router, "primary_llm", factory)
    return fake


def test_prompt_registered():
    spec = SPEC_BY_KEY.get("draft_selection_rewrite")
    assert spec is not None
    assert spec.module == "draft_meta"
    assert spec.llm_feature == "draft_meta"


def test_reject_empty_text(client):
    r = client.post("/api/drafts/rewrite-selection", json={"text": "   "})
    assert r.status_code == 400
    assert "不能为空" in r.json()["detail"]


def test_reject_too_long_text(client):
    r = client.post("/api/drafts/rewrite-selection", json={"text": "字" * 2001})
    assert r.status_code == 422
    assert "2000" in r.json()["detail"]


def test_reject_invalid_mode(client):
    r = client.post("/api/drafts/rewrite-selection", json={"text": "一句话", "mode": "shrink"})
    assert r.status_code == 422


def test_success_returns_only_text(client, db, monkeypatch):
    _session, owner = db
    _session.add(
        PersonaTag(creator_id=owner.id, label="犀利敢说", description="不绕弯", category="style", layer="stance", status="confirmed")
    )
    _session.commit()
    fake = _fake_llm(monkeypatch, "  我毕业那会儿也以为，考研是唯一的路。\n")

    r = client.post(
        "/api/drafts/rewrite-selection",
        json={
            "text": "很多人以为考研是唯一出路",
            "before": "我大学毕业那年",
            "after": "后来我才发现",
            "title": "考研不是唯一出路",
            "mode": "rewrite",
        },
    )
    assert r.status_code == 200
    assert r.json() == {"text": "我毕业那会儿也以为，考研是唯一的路。"}

    call = fake.calls[0]
    user = call["messages"][1]["content"]
    assert "【标题】考研不是唯一出路" in user
    assert "【作者人设】" in user and "犀利敢说" in user
    assert "【前文】" in user and "我大学毕业那年" in user
    assert "【选中原文】" in user
    assert "【后文】" in user and "后来我才发现" in user
    assert "【任务】改写" in user
    assert call["timeout_seconds"] == 30
    assert call["max_tokens"] == 1200


def test_context_clamped_and_title_truncated(client, monkeypatch):
    fake = _fake_llm(monkeypatch, "改好了")
    before = "上" * 300 + "下" * 200
    after = "左" * 200 + "右" * 300
    r = client.post(
        "/api/drafts/rewrite-selection",
        json={"text": "原文", "before": before, "after": after, "title": "标" * 200, "mode": "expand"},
    )
    assert r.status_code == 200
    user = fake.calls[0]["messages"][1]["content"]
    assert "下" * 200 in user
    assert "上" * 200 not in user  # 只保留靠近选区的 200 字
    assert "左" * 200 in user
    assert "右" * 200 not in user
    assert "标" * 120 in user and "标" * 121 not in user
    assert "【任务】扩写" in user


def test_llm_error_maps_to_502(client, monkeypatch):
    def boom(_db, _feature):
        raise LLMError("模型不可用")

    monkeypatch.setattr(svc.llm_router, "primary_llm", boom)
    r = client.post("/api/drafts/rewrite-selection", json={"text": "一句话"})
    assert r.status_code == 502
    assert r.json()["detail"] == "AI 改写失败，请重试"


def test_oversized_output_rejected(client, monkeypatch):
    _fake_llm(monkeypatch, "字" * 2000)
    r = client.post("/api/drafts/rewrite-selection", json={"text": "十个字左右的原文"})
    assert r.status_code == 502


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("```\n改写后的句子\n```", "改写后的句子"),
        ("改写：我毕业那会儿也以为。", "我毕业那会儿也以为。"),
        ("“原话”", "原话"),
        ("  ", ""),
        ("\ufeff第一行", "第一行"),
    ],
)
def test_clean_output(raw, expected):
    assert svc.clean_output(raw) == expected


def test_output_limit_thresholds():
    assert svc.output_limit("短") == 600
    assert svc.output_limit("字" * 2000) == int(2000 * 2.2) + 50

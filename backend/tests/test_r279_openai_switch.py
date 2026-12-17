"""R-279 只用内存配置与模拟 HTTP，禁止访问真实模型。"""

from __future__ import annotations

import base64
import json
import secrets
from collections.abc import Iterator

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app import db as database
from app import tasks
from app.api import settings
from app.config import get_settings
from app.models.kv import Kv
from app.services import llm, llm_router, model_settings
from app.services.persona import PersonaService


@pytest.fixture()
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    engine = create_engine(
        "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    Kv.__table__.create(engine)
    factory = sessionmaker(engine, autoflush=False)
    monkeypatch.setattr(database, "SessionLocal", factory)
    for vendor in ("deepseek", "kimi", "openai"):
        monkeypatch.setattr(get_settings(), vendor + "_api_key", secrets.token_hex(), raising=False)
    monkeypatch.setattr(tasks, "start_task", lambda *args: pytest.fail("保存不应触发模型测试"))
    monkeypatch.setattr(llm, "_client_for", lambda *_: pytest.fail("禁止真实模型请求"))
    with factory() as session:
        yield session
    engine.dispose()


def payload(*uses: str, enabled: bool = True) -> dict:
    return {
        "model1": {"vendor": "deepseek"},
        "model2": {"vendor": "kimi"},
        "gen_role": "model1",
        "referee_role": "model2",
        "asr_mode": "mock",
        "openai": {"enabled": enabled, "model": "gpt-6.3-astra", "uses": list(uses)},
    }


def client(db: Session) -> TestClient:
    app = FastAPI()
    app.include_router(settings.router, prefix="/api/settings")
    app.dependency_overrides[database.get_db] = lambda: db
    return TestClient(app)


URL = "/api/settings/models"


def test_save_is_offline_and_atomic(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    c = client(db)
    legacy = secrets.token_hex()
    db.add(Kv(key="model1_vendor", value="deepseek"))
    db.add(Kv(key="model1_key", value=legacy))
    db.commit()
    before = c.get(URL)
    assert legacy not in before.text
    assert before.json()["openai"]["enabled"] is False
    result = c.put(URL, json=payload("writer"))
    assert result.status_code == 200
    assert result.json()["effective"]["writer"]["target"] == "openai"
    assert result.json()["effective"]["reviewer"]["target"] == "model2"
    assert get_settings().openai_api_key not in result.text
    assert (
        c.put(URL, json={**payload("ideas"), "feature_routes": {"chat": "bad"}}).status_code == 400
    )
    assert c.get(URL).json()["openai"]["uses"] == ["writer"]
    assert c.put(URL, json=payload("chat")).status_code == 400
    assert (
        c.put(URL, json={**payload(), "model1": {"vendor": "kimi", "key": legacy}}).status_code
        == 400
    )
    swapped = payload()
    swapped["model1"] = {"vendor": "kimi"}
    assert c.put(URL, json=swapped).status_code == 200
    assert model_settings.resolve_slots(db)["model1"]["api_key"] == get_settings().kimi_api_key
    assert c.put(URL, json=payload("ideas")).status_code == 200
    assert model_settings.resolve_slots(db)["model1"]["api_key"] == legacy
    monkeypatch.setattr(get_settings(), "openai_api_key", "")
    assert c.put(URL, json=payload("writer")).status_code == 400
    assert c.put(URL, json=payload("writer", enabled=False)).json()["openai"]["uses"] == []
    assert c.post(URL + "/test", json={"target": "openai"}).status_code == 409


def test_only_selected_routes_and_revocation(db: Session) -> None:
    c = client(db)
    assert c.put(URL, json=payload("writer", "ideas")).is_success
    route = llm_router.snapshot(db)
    assert route.generation_pair()[0]["slot"] == "model1"
    assert [s["slot"] for s in route.author_pair()] == ["openai", "model2"]
    assert PersonaService(db=db).llm_for("ideas").used_vendor == "openai"
    assert llm_router.llm_from_snapshot(route, "misc").used_vendor == "deepseek"
    assert llm_router.primary_llm(db, "video_review").used_vendor == "deepseek"
    old = llm_router.primary_llm(db, "ideas")
    assert old.fallback_slot_name is None
    assert c.put(URL, json=payload(enabled=False)).is_success
    with pytest.raises(llm.LLMError, match="设置已变化"):
        old.chat_json([])
    assert llm_router.snapshot(db).author_pair()[0]["slot"] == "model1"


def response(body: str) -> dict:
    return {
        "status": "completed",
        "output": [
            {"type": "reasoning"},
            {"type": "message", "content": [{"type": "output_text", "text": body}]},
        ],
    }


def capture(
    monkeypatch: pytest.MonkeyPatch, result: dict, status: int = 200
) -> list[httpx.Request]:
    calls: list[httpx.Request] = []

    def send(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(status, json=result)

    transport = httpx.Client(transport=httpx.MockTransport(send))
    monkeypatch.setattr(llm, "_client_for", lambda _: transport)
    return calls


def test_json_one_request_and_test_connection(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    c = client(db)
    assert c.put(URL, json=payload()).is_success
    calls = capture(monkeypatch, response('{"ok":true}'))
    issued: list[dict] = []
    monkeypatch.setattr(tasks, "start_task", lambda kind, data, fn: issued.append(data) or 17)
    res = c.post(URL + "/test", json={"target": "openai"})
    assert res.status_code == 202 and res.json()["task_id"] == 17
    assert len(issued) == 1 and not calls
    assert settings.model_health.test_target(db, issued[0])["ok"]
    assert len(calls) == 1 and str(calls[0].url) == "https://api.openai.com/v1/responses"
    body = json.loads(calls[0].content)
    assert body["store"] is False and body["text"]["format"]["type"] == "json_object"
    assert "temperature" not in body and "max_tokens" not in body
    assert body["input"][0]["role"] == "developer"


@pytest.mark.parametrize(
    "data",
    [
        response("bad"),
        response("{}"),
        {**response('{"ok":true}'), "status": "incomplete"},
        {"status": "completed", "output": [{"type": "message", "content": [{"type": "refusal"}]}]},
    ],
)
def test_no_retry(db: Session, monkeypatch: pytest.MonkeyPatch, data: dict) -> None:
    model_settings.save_model_config(db, payload("ideas"))
    calls = capture(monkeypatch, data)
    with pytest.raises(llm.LLMError):
        llm_router.primary_llm(db, "ideas").chat_json([], require=("ok",))
    assert len(calls) == 1


@pytest.mark.parametrize("status", [307, 401, 403, 404, 429, 503])
def test_failures_never_forward_or_echo_vendor_response(
    db: Session, monkeypatch: pytest.MonkeyPatch, status: int
) -> None:
    model_settings.save_model_config(db, payload("ideas"))
    marker = secrets.token_hex()
    calls = capture(monkeypatch, {"error": marker}, status)
    with pytest.raises(llm.LLMError, match=str(status)) as exc:
        llm_router.primary_llm(db, "ideas").chat_json([])
    assert len(calls) == 1
    assert marker not in str(exc.value)
    assert get_settings().openai_api_key not in str(exc.value)


def test_media_modalities(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    model_settings.save_model_config(db, payload(enabled=False))
    model_settings.save_feature_routes(db, {"video_review": "model2"})
    target = llm_router.primary_llm(db, "video_review")
    calls = capture(monkeypatch, {"choices": [{"message": {"content": '{"observations":[]}'}}]})
    with pytest.raises(llm.LLMError):
        target.observe_media("检查", [], b"forbidden")
    assert not calls
    target.observe_media("检查", [(1200, b"jpeg")], None)
    assert len(calls) == 1
    parts = json.loads(calls[0].content)["messages"][-1]["content"]
    assert "1200" in str(parts)
    url = next(p["image_url"]["url"] for p in parts if p["type"] == "image_url")
    assert base64.b64decode(url.split(",")[1]) == b"jpeg"
    model_settings.save_model_config(db, payload("video_review"))
    calls = capture(monkeypatch, response('{"observations":[]}'))
    llm_router.primary_llm(db, "video_review").observe_media("检查", [], b"audio")
    parts = json.loads(calls[0].content)["input"][-1]["content"]
    assert {p["type"] for p in parts} == {"input_text", "input_audio"}

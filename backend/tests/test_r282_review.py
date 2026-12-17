"""R-282 复盘证据与按需媒体回放，全部使用本地样本。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from app.services.video_review_comparison import curve_points
from app.services.video_review_timeline import align_drops, review_segments


def test_review_32_matches_time_and_all_intersecting_sentences() -> None:
    def points(values: list[float]) -> list[dict]:
        return [
            {"key": f"00:{index * 2:02d}", "value": value} for index, value in enumerate(values)
        ]

    own = points([1, 0.7283, 0.60, 0.4330, 0.425])
    ref = points([1, 0.7139, 0.55, 0.4603, 0.45])
    actual, warnings = curve_points(own, [ref[3], ref[1]])
    assert not warnings
    assert actual[0]["similar_author"] is None
    sentences = [
        {"text": "第一句", "start_ms": 200, "end_ms": 3325},
        {"text": "第二句", "start_ms": 3325, "end_ms": 6000},
        {"text": "下一句", "start_ms": 6000, "end_ms": 8600},
    ]
    drops, _ = align_drops(actual, sentences, "sentence", 200, True)
    segment = review_segments(drops, sentences, "sentence", 10)[0]
    assert (segment["start_ms"], segment["end_ms"]) == (2000, 6000)
    assert [segment[k] for k in ("drop_pp", "reference_drop_pp", "delta_pp")] == [
        29.53,
        25.36,
        4.17,
    ]
    assert [s["role"] for s in segment["sentences"]] == ["inside", "inside", "after"]
    assert segment["sentences"][1]["start_ms"] == 3325
    assert align_drops(actual, [], "none", 199, True)[0] == []
    assert review_segments([], sentences, "none", 4)[0]["sentences"] == []
    assert review_segments([], sentences, "chunk", 4)[0]["precision"] == "chunk"
    broken, warnings = curve_points(
        own, [ref[1], ref[3], {"key": "00:06", "value": 0.1}, {"key": "bad", "value": 0.2}]
    )
    assert warnings and broken[3]["similar_author"] is None
    assert align_drops(broken, [], "none", 210, True)[0][0]["delta_pp"] is None


def test_media_validation_requires_authorized_frame_or_audio_window() -> None:
    from app.services.video_review_media import observations

    raw = {
        "observations": [
            {"kind": "image", "frame_id": 1, "observation": "手里拿着杯子"},
            {"kind": "image", "frame_id": 9, "observation": "未知"},
            {"kind": "image", "frame_id": 1, "observation": "声音很大"},
            {"kind": "audio", "start_ms": 0, "end_ms": 880, "observation": "音量下降"},
            {"kind": "audio", "start_ms": 0, "end_ms": 1001, "observation": "越界"},
        ]
    }
    items = observations(raw, [1400], (1000, 2000))
    assert [i["start_ms"] for i in items] == [1400, 1000]
    assert observations(raw, [], None) == []
    assert len(observations(raw, [1400], None)) == 1
    assert len(observations(raw, [], (2000, 3000))) == 1


def test_local_media_and_fingerprints(tmp_path: Path) -> None:
    from app.services.media_tools import _ffmpeg_exe
    from app.services.video_review_media import measure, frames, audio_clip

    videos = []
    for color in ["white", "black"]:
        path = tmp_path / f"{color}.mp4"
        subprocess.run(
            [
                _ffmpeg_exe(),
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"color={color}:size=96x64:d=3",
                "-f",
                "lavfi",
                "-i",
                "anullsrc=r=16000:cl=mono",
                "-t",
                "3",
                "-shortest",
                str(path),
            ],
            check=True,
        )
        local = measure(path, 300, 2000)
        assert any(mark["kind"] == "quiet" for mark in local["local_marks"])
        assert json.dumps(local)
        images = frames(path, local["frame_ms"])
        assert all(300 <= pos < 2000 and data.startswith(b"\xff\xd8") for pos, data in images)
        assert images
        videos.append(images[0][1])
        assert len(audio_clip(path, 300, 2000)) > 100
    assert videos[0] != videos[1]


@pytest.mark.parametrize("bad", [None, 3.0, True, -1, 1.01, "1.5", float("inf")])
def test_bad_curve_values_are_never_treated_as_zero(bad: object) -> None:
    assert curve_points([{"key": "00:00", "value": bad}], [])[0] == []


def test_report_roundtrip_and_segment_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实 API 和测试库，模型与后台线程均替换为可计数的同步测试。"""
    from types import SimpleNamespace
    from collections.abc import Callable

    from conftest import fresh_engine
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from sqlalchemy.orm import Session

    from app import tasks
    from app.api import douyin_review
    from app.db import get_db
    from app.models.platform import Creator, CreatorAccount, PlatformPost, PlatformPostStat
    from app.models.video import Video, Transcript
    from app.models.video_review import DouyinPostMetric
    from app.services import video_review_media as media, video_review_evidence as evidence
    from app.services import video_review_service as service

    file = tmp_path / "example.mp4"
    file.write_bytes(b"local test media")
    monkeypatch.setattr(media, "get_settings", lambda: SimpleNamespace(videos_dir=tmp_path))
    calls: list[str] = []
    sent: list[dict] = []
    jobs: list[tuple[Callable, dict]] = []

    def queue(kind: str, payload: dict, fn: Callable, **kwargs: object) -> int:
        jobs.append((fn, payload))
        return len(jobs)

    monkeypatch.setattr(tasks, "start_task", queue)

    def ask(messages: list[dict], **kwargs: object) -> dict:
        calls.append("text")
        data = json.loads(messages[-1]["content"])
        sent.append(data)
        return {
            "findings": [
                {
                    "segment_id": "2000-6000",
                    "evidence_id": "line:1",
                    "content_quotes": ["问问他上一个人为什么离开"],
                    "metric_keys": ["finish_5s_rate"],
                    "title": "问题出现得晚",
                    "conclusion": "前面解释太多",
                    "alternative": "观众更想知道该怎么追问",
                    "suggestion": "直接问，上一个人怎么离开的？",
                }
            ]
        }

    def see(prompt: str, images: list, audio: bytes | None) -> dict:
        assert images == [(2500, b"frame")] and not audio
        calls.append("image")
        return {"observations": [{"kind": "image", "frame_id": 1, "observation": "手里拿着杯子"}]}

    model = SimpleNamespace(
        used_vendor="kimi",
        used_model="kimi-k2.6",
        primary_slot_name="model2",
        capabilities={"image": True, "audio": False},
        route=SimpleNamespace(slot=lambda _: {"api_key": True}),
        chat_json=ask,
        observe_media=see,
    )
    for module in (service, media, evidence):
        monkeypatch.setattr(module, "primary_llm", lambda *a, **kw: model)
    with Session(fresh_engine(), autoflush=False) as db:
        owner = Creator(kind="owner", name="作者", is_current=True)
        db.add(owner)
        db.flush()
        account = CreatorAccount(creator_id=owner.id, platform="douyin", nickname="作者")
        video = Video(
            filename=file.name, creator_id=owner.id, main_topics='["面试"]', status="published"
        )
        db.add_all([account, video])
        db.flush()
        lines = [
            {"start_ms": 0, "end_ms": 3150, "text": "面试结束先别走。"},
            {"start_ms": 3325, "end_ms": 6500, "text": "问问他上一个人为什么离开。"},
        ]
        db.add(
            Transcript(
                video_id=video.id,
                transcript_text="".join(s["text"] for s in lines),
                asr_status="done",
                timeline_precision="sentence",
                sentences=json.dumps(lines),
            )
        )
        post = PlatformPost(
            account_id=account.id,
            platform="douyin",
            platform_post_id="review-test",
            title="面试",
            local_video_id=video.id,
            duration_seconds=30,
        )
        db.add(post)
        db.flush()

        def curve(vals: list[float]) -> list[dict]:
            return [{"key": f"00:{i * 2:02d}", "value": v} for i, v in enumerate(vals)]

        db.add_all(
            [
                PlatformPostStat(post_id=post.id, stat_date="2026-12-11", plays=1067379),
                DouyinPostMetric(
                    post_id=post.id,
                    snapshot_date="2026-12-11",
                    trend_reliable=False,
                    finish_5s_rate=0.51,
                ),
                DouyinPostMetric(
                    post_id=post.id,
                    snapshot_date="2026-12-07",
                    trend_reliable=True,
                    retention_trend=json.dumps(curve([1, 0.7283, 0.5319, 0.433, 0.42])),
                    similar_author_trend=json.dumps(
                        {"retention": curve([1, 0.7139, 0.5473, 0.4603, 0.45])}
                    ),
                    raw=json.dumps({"item": {"metrics": {"view_count": 817658}}}),
                ),
            ]
        )
        db.commit()
        app = FastAPI()
        app.include_router(douyin_review.router)
        app.dependency_overrides[get_db] = lambda: db
        c = TestClient(app)
        response = c.post("/analyze", json={"post_id": post.id})
        assert response.status_code == 202 and not calls

        def run() -> None:
            fn, payload = jobs.pop(0)
            db.commit()
            fn(db, payload, lambda *_: None)

        run()
        assert calls == ["text"] and model.retry is False and model.fallback_slot_name is None
        assert sent[0]["curve_snapshot"] == dict(
            historical=True, data_at="2026-12-07", plays=817658
        )
        url = f"/reviews/{response.json()['review_id']}"
        report = c.get(url).json()
        assert report["charts"]["retention"]["drops"][0]["delta_pp"] == 4.17
        assert next(m["value"] for m in report["metrics"] if m["key"] == "plays") == 1067379
        assert report["evidence_review"]["experiment"]["target_metric"] == "finish_5s_rate"
        assert c.post("/analyze", json={"post_id": post.id, "force": True}).json()["reused"]
        assert not jobs and calls == ["text"]
        analysis = url + "/segments/2000-6000/analyze"
        assert (
            c.post(analysis, json={"modalities": ["image"], "preview_only": False}).status_code
            == 409
        )
        assert (
            c.post(analysis, json={"modalities": ["image"], "raw_url": "test"}).status_code == 422
        )
        assert c.post(analysis, json={}).status_code == 202
        monkeypatch.setattr(
            media,
            "measure",
            lambda *_: dict(
                measured=media.MEDIA_VERSION,
                frame_ms=[2500],
                audio_allowed=False,
                local_marks=[],
                has_audio=False,
            ),
        )
        run()
        assert calls == ["text"]
        assert c.post(analysis, json={"modalities": ["audio"]}).status_code == 409
        proposed = c.post(analysis, json={"modalities": ["image"]}).json()
        assert proposed["frame_count"] == 1 and not jobs
        payload = {
            "modalities": ["image"],
            "preview_only": False,
            "confirmation": proposed["confirmation"],
        }
        assert c.post(analysis, json=payload).status_code == 202
        monkeypatch.setattr(media, "frames", lambda *_: [(2500, b"frame")])
        run()
        assert calls == ["text", "image"]
        assert c.post(analysis, json={"modalities": ["image"]}).json()["reused"]
        assert not jobs
        file.write_bytes(b"changed on disk")
        assert c.get(url).json()["local_video_url"] is None
        assert c.post(analysis, json=payload).status_code == 409
        assert not jobs and calls == ["text", "image"]


def test_text_must_not_invent_image_or_quote_neighbour() -> None:
    from app.services.video_review_evidence import _validated

    rows = [
        {
            "segment_id": "a",
            "evidence_id": "s1",
            "metric_keys": ["plays"],
            "content_quotes": ["台词原句"],
            "title": "转折晚",
            "conclusion": "镜头切换太快",
            "alternative": "重复太多",
            "suggestion": "把问题提前",
        }
    ]
    sources = {"s1": "台词原句", "s2": "前一句话"}
    segments = [
        {"id": "a", "sentences": [{"id": "s1", "role": "inside"}, {"id": "s2", "role": "before"}]}
    ]
    facts = {"plays": {"value": 190, "sample_count": 2}}
    assert not _validated(rows, segments, sources, facts)
    rows[0].update(conclusion="转折较晚", evidence_id="s2", content_quotes=["前一句话"])
    assert not _validated(rows, segments, sources, facts)
    rows[0].update(evidence_id="s1", content_quotes=["不存在的台词"])
    assert not _validated(rows, segments, sources, facts)


def test_adoption_requires_matching_age_and_current_binding() -> None:
    from datetime import datetime, timedelta

    from conftest import fresh_engine
    from sqlalchemy.orm import Session

    from app.models.author_generation import GenerationRun
    from app.models.draft import Draft
    from app.models.platform import Creator, CreatorAccount, PlatformPost
    from app.models.video import Video
    from app.models.video_review import DouyinPostMetric, VideoReview
    from app.services.video_review_verification import confirm, verification_rows

    with Session(fresh_engine()) as db:
        owner = Creator(kind="owner", name="测试", is_current=True)
        db.add(owner)
        db.flush()
        account = CreatorAccount(creator_id=owner.id, platform="douyin", nickname="博主")
        db.add(account)
        db.flush()

        def publish(day: int, values: dict[int, float]) -> PlatformPost:
            video = Video(
                filename=f"adoption-{day}.mp4",
                creator_id=owner.id,
                main_topics='["面试"]',
                status="published",
            )
            db.add(video)
            db.flush()
            when = datetime(2026, 11, day)
            post = PlatformPost(
                account_id=account.id,
                platform="douyin",
                platform_post_id=str(day),
                local_video_id=video.id,
                publish_time=when,
                duration_seconds=40,
            )
            db.add(post)
            db.flush()
            for age, rate in values.items():
                db.add(
                    DouyinPostMetric(
                        post_id=post.id,
                        snapshot_date=(when + timedelta(days=age)).date().isoformat(),
                        bounce_2s_rate=rate,
                    )
                )
            return post

        first = publish(1, {1: 0.4, 3: 0.35, 8: 0.5})
        second = publish(12, {1: 0.38, 3: 0.3, 6: 0.6})
        other = publish(24, {2: 0.22})
        report = VideoReview(account_id=account.id, post_id=first.id, status="partial")
        draft = Draft(post_id=second.id, creator_id=owner.id, status="used")
        db.add_all([report, draft])
        db.flush()
        origin = dict(
            kind="review",
            source_id=str(report.id),
            angle="先报结果",
            evidence={"target_metric": "bounce_2s_rate"},
        )
        run = GenerationRun(
            creator_id=owner.id,
            draft_id=draft.id,
            input_context=json.dumps(dict(origin=origin)),
            topic="面试",
            status="succeeded",
        )
        db.add(run)
        db.commit()
        assert confirm(db, report, run.id, second.id, "not_applied")["delta"] is None
        result = confirm(db, report, run.id, second.id, "applied")
        assert result["age_days"] == 3 and result["delta"] == pytest.approx(-0.05)
        assert "改善" in result["limitations"][0] and "不能" in result["limitations"][0]
        draft.post_id = other.id
        db.commit()
        assert verification_rows(db, report)[0]["adoption"] == "unknown"
        with pytest.raises(RuntimeError):
            confirm(db, report, run.id, second.id, "applied")
        assert confirm(db, report, run.id, other.id, "applied")["delta"] is None

"""R-288 读路径回归。固定合成身份、最新快照、绑定、缺测及排序边界。"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Any

import pytest
from conftest import fresh_engine
from sqlalchemy import event
from sqlalchemy.orm import Session

from app.api.works import get_works
from app.models.platform import (
    Creator, CreatorAccount, CreatorAccountSnapshot, PlatformPost, PlatformPostStat,
)
from app.models.video import Transcript, Video
from app.models.video_review import DouyinCreatorCredential
from app.models.work import Work
from app.services import benchmark, creator_service, library_service, video_query, works_service

DAY = datetime(2026, 12, 22, 9)


@pytest.fixture()
def db() -> Iterator[Session]:
    library_service._CARD_CACHE.clear()
    works_service._WORKS_CACHE.clear()
    with Session(fresh_engine()) as session:
        yield session
    library_service._CARD_CACHE.clear()
    works_service._WORKS_CACHE.clear()


@contextmanager
def capture(db: Session) -> Iterator[list[str]]:
    statements: list[str] = []

    def before(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement.lower())

    bind = db.get_bind()
    event.listen(bind, "before_cursor_execute", before)
    try:
        yield statements
    finally:
        event.remove(bind, "before_cursor_execute", before)


def seed_posts(db: Session, count: int = 6, owner: int = 1) -> None:
    db.add(Creator(id=owner, name=f"作者{owner}", is_current=owner == 1))
    db.flush()
    db.add(CreatorAccount(id=owner, creator_id=owner, platform="douyin", platform_user_id="same"))
    db.flush()
    db.add_all(
        PlatformPost(
            account_id=owner, platform="douyin", platform_post_id=f"{owner}.{n}",
            title=f"标题{n}", tags='["tag"]', publish_time=DAY - timedelta(days=n),
        )
        for n in range(count)
    )
    db.commit()


def test_creator_summary_batched_and_equivalent(db: Session) -> None:
    for n in range(1, 10):
        db.add(Creator(id=n, name=f"作者{n}", deleted_at=DAY if n == 9 else None))
    db.flush()
    db.add(Creator(id=10, kind="benchmark", parent_id=9))
    db.flush()
    for n in range(1, 11):
        for k, platform in enumerate(("douyin", "bilibili", "xiaohongshu", "douyin")):
            db.add(CreatorAccount(
                id=n * 10 + k, creator_id=n, platform=platform, avatar_path=f"{n}{k}.jpg",
                enabled=k != 1, deleted_at=DAY if k == 3 else None,
            ))
    db.flush()
    for n in range(1, 11):
        for k in (0, 1):
            db.add_all([
                CreatorAccountSnapshot(account_id=n * 10 + k, snapshot_date="2026-12-20", followers=999),
                CreatorAccountSnapshot(
                    account_id=n * 10 + k, snapshot_date="2026-12-21", followers=5,
                    raw='{"_echo":{"unknown_fields":["likes_total"],"retained_fields":["followers"]}}',
                ),
            ])
    db.add(DouyinCreatorCredential(account_id=10, cookie_value="synthetic-do-not-return", status="valid"))
    db.commit()
    with capture(db) as sql:
        actual = creator_service.list_creators_with_meta(db)
    assert len(sql) <= 4
    assert [c["id"] for c in actual] == list(range(1, 9))
    assert actual == [creator_service.creator_public_meta(db, c)
                      for c in creator_service.visible_creators(db).order_by(Creator.id)]
    assert actual[0]["avatar"] == "/covers/10.jpg"
    assert actual[0]["followers_total"] == 10
    accounts = actual[0]["accounts"]
    assert [a["id"] for a in accounts] == [10, 11, 12]
    assert not accounts[1]["enabled"] and accounts[1]["douyin_credential"] is None
    assert accounts[0]["douyin_credential"]["has_cookie"] and "synthetic-do-not-return" not in str(actual)
    assert accounts[0]["retained_fields"] == ["followers"] and accounts[2]["followers"] == 0


@pytest.mark.parametrize("first", [1, None])
def test_library_resolves_owner_once(db: Session, monkeypatch: pytest.MonkeyPatch, first: int | None) -> None:
    for owner in (1, 2):
        seed_posts(db, owner=owner)
        db.add(Video(filename=f"{owner}.mp4", creator_id=owner))
    db.commit()
    reads: list[int | None] = []

    def changing(_db: Session) -> int | None:
        reads.append(2 if reads else first)
        return reads[-1]

    monkeypatch.setattr(library_service, "current_creator_id", changing)
    monkeypatch.setattr(video_query, "current_creator_id", changing)
    result = library_service.page(db)
    assert reads == [first]
    assert {c["creator_id"] for c in result["items"]} == ({1} if first else {1, 2})
    if first:
        assert result == library_service.page(db, creator_id=first)
    else:
        assert result["total"] == 14


def test_library_cache_reuses_facets_and_protects_nested_fields(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    seed_posts(db, 60)
    db.add(PlatformPostStat(post_id=1, stat_date="2026-12-22", likes=4))
    db.commit()
    page = library_service.page(db)
    assert page["total"] == page["filtered_total"] == 60
    page["items"][0]["cloudPosts"][0]["latest_stat"]["likes"] = -1
    page["items"][0]["tags"].clear()
    page["facets"]["tags"].clear()

    def forbidden(*_args: Any) -> None:
        pytest.fail("命中不应重新遍历全部卡片构建标签或无条件筛选")

    monkeypatch.setattr(library_service, "facets", forbidden)
    monkeypatch.setattr(library_service, "apply_filters", forbidden)
    again = library_service.page(db)
    assert again["items"][0]["cloudPosts"][0]["latest_stat"]["likes"] == 4
    assert again["items"][0]["tags"] == again["facets"]["tags"] == ["tag"]
    cursor = library_service.decode_cursor(page["next_cursor"])
    following = library_service.page(db, cursor=cursor)
    assert following["items"][0]["id"] == 21 and following["filtered_total"] == 60


def test_slim_does_not_construct_members_and_missing_stats_are_batched(db: Session) -> None:
    seed_posts(db, 25)
    db.add(Work(id=1, creator_id=1, title="合并"))
    db.flush()
    db.query(PlatformPost).filter(PlatformPost.id.in_([1, 2])).update({"work_id": 1})
    db.commit()
    with capture(db) as sql:
        slim = json.loads(bytes(get_works(1, True, db).body))
    assert all("platform_posts.raw" not in stmt and "platform_posts.desc" not in stmt for stmt in sql)
    assert len(sql) <= 4
    with capture(db) as sql:
        full = json.loads(bytes(get_works(1, False, db).body))
    assert len(sql) <= 6
    assert slim["items"] == [{**item, "posts": []} for item in full["items"]]
    assert full["items"][0]["title"] == "合并" and len(full["items"][0]["posts"]) == 2
    full["items"][0]["posts"][0]["tags"].clear()
    assert works_service.list_works(db, 1)[0]["posts"][0]["tags"] == ["tag"]


def test_rank_keeps_missing_markers_and_latest_stats(db: Session) -> None:
    seed_posts(db, 0)
    seed_posts(db, 20, 2)
    db.query(Creator).filter_by(id=2).update({"kind": "benchmark", "parent_id": 1})
    db.add(Video(id=1, creator_id=2, filename="clip.mp4"))
    db.flush()
    db.add(Transcript(video_id=1, transcript_text="口播"))
    db.query(PlatformPost).filter_by(id=7).update({"local_video_id": 1})
    for n in range(1, 21):
        db.add_all([
            PlatformPostStat(post_id=n, stat_date="2026-12-21", likes=999 - n),
            PlatformPostStat(post_id=n, stat_date="2026-12-22", likes=n, extra='{"unknown_fields":["plays"]}'),
        ])
    db.commit()
    owner = db.get(Creator, 1)
    assert owner
    with capture(db) as sql:
        result = benchmark.benchmarks_top(db, owner)
    rows = result["benchmarks"][0]["items"]
    assert [r["post_id"] for r in rows] == [7, 15, 14, 1]
    assert rows[0]["text"] == "口播" and rows[1]["unknown_fields"] == ["plays"]
    assert any("distinct on" in s and "platform_post_stats" in s for s in sql)
    assert len(sql) <= 5  # 对标名单、候选与广告、文案、最新统计、已选分析


def test_comparator_rejects_substitution_missing_owner_and_tie_order() -> None:
    from r288_read_benchmark import differences

    a: list[dict] = [{"id": 1, "owner": 2, "likes": None}, {"id": 3, "owner": 2, "likes": 0}]
    assert not differences(a, a)
    assert differences(a, a[::-1])
    substitutions: list[dict] = [{"owner": 1}, {"likes": 0}, {"id": True}]
    for changed in substitutions:
        assert differences(a, [{**a[0], **changed}, a[1]])
    assert differences(a, [{"id": 1, "owner": 2}, a[1]])


def test_likes_never_substitute_unknown_for_real_zero() -> None:
    cards: list[dict] = [
        {"cloudPosts": [{"latest_stat": {"likes": 0, "unknown_fields": ["likes"]}}]},
        {"cloudPosts": [{"latest_stat": {"likes": 0}}]},
        {"cloudPosts": [{"latest_stat": {"likes": 9}}, {"latest_stat": {"likes": 60}}]},
    ]
    assert library_service.apply_filters(cards, library_service.CardFilters(likes_max=0)) == [cards[1]]
    assert library_service.apply_filters(cards, library_service.CardFilters(likes_min=10, likes_max=50)) == []


def test_failed_version_query_falls_back_in_original_scope(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from sqlalchemy import text

    seed_posts(db)
    seed_posts(db, owner=2)

    def broken(session: Session, _creator_id: int | None) -> None:
        session.execute(text("select 1 / 0"))

    monkeypatch.setattr(library_service, "cards_version", broken)
    monkeypatch.setattr(works_service, "cards_version", broken)
    assert {c["creator_id"] for c in library_service.page(db, creator_id=2)["items"]} == {2}
    assert {w["creator_id"] for w in works_service.list_works(db, 2)} == {2}
    assert not library_service._CARD_CACHE and not works_service._WORKS_CACHE


def test_pagination_matches_full_sort_with_filters_and_removed_boundary(db: Session) -> None:
    seed_posts(db, 35)
    db.query(PlatformPost).update({"publish_time": DAY})
    db.add_all(PlatformPostStat(post_id=n, stat_date="2026-12-22", likes=n) for n in range(1, 35))
    db.add(Video(filename="same-day.mp4", creator_id=1, tags='["本地独有"]', created_at=DAY))
    db.commit()
    filters = library_service.CardFilters(
        platforms=["bilibili", "douyin"], tags=["tag"], kw="  标题  ",
        likes_min=10, likes_max=24, status="published", video="no", ad="no",
    )
    first = library_service.page(db, filters=filters, limit=5)
    assert first["total"] == 36 and first["filtered_total"] == 15
    assert first["facets"] == {"tags": ["tag", "本地独有"]}
    assert [c["id"] for c in first["items"]] == [24, 23, 22, 21, 20]
    cursor = library_service.decode_cursor(first["next_cursor"])
    db.query(PlatformPost).filter_by(id=20).update({"library_hidden_at": DAY})
    db.commit()
    rest = library_service.page(db, filters=filters, cursor=cursor, limit=100)
    assert [c["id"] for c in rest["items"]] == list(range(19, 9, -1))
    assert rest["total"] == 35 and rest["filtered_total"] == 14 and not rest["has_more"]
    assert library_service.decode_cursor("broken!") is None
    assert len(library_service.page(db, limit=-1)["items"]) == 1


def test_empty_scope_and_alternating_visible_creators(db: Session) -> None:
    assert library_service.page(db) == {
        "total": 0, "filtered_total": 0, "facets": {"tags": []},
        "items": [], "next_cursor": None, "has_more": False,
    }
    assert creator_service.list_creators_with_meta(db) == []
    seed_posts(db)
    seed_posts(db, owner=2)
    for creator_id in (1, 2, 1, 2):
        assert {x["creator_id"] for x in works_service.list_works(db, creator_id)} == {creator_id}
        assert {x["creator_id"] for x in library_service.page(db, creator_id=creator_id)["items"]} == {creator_id}
    db.query(CreatorAccount).filter_by(id=1).update({"enabled": False})
    db.commit()
    assert not library_service.page(db, creator_id=1)["items"]
    assert works_service.list_works(db, 1) == []
    assert len(works_service.list_works(db, 2)) == 6


def test_foreign_links_are_masked_without_hiding_the_post_or_mutating_either_creator(db: Session) -> None:
    from fastapi import HTTPException

    from app.api.platform import list_posts
    from app.api.works import MetaIn, set_meta

    seed_posts(db, 2)
    seed_posts(db, 0, 2)
    db.add_all([
        Work(id=1, creator_id=2, title="B 专属作品"),
        Video(id=1, creator_id=2, filename="B-private.mp4", tags='["B 专属"]'),
        Work(id=2, creator_id=None, title="旧作品"),
        Video(id=2, creator_id=None, filename="legacy.mp4"),
    ])
    db.flush()
    for index in (1, 2):
        db.query(PlatformPost).filter_by(id=index).update({"work_id": index, "local_video_id": index})
    db.commit()
    original = db.get(PlatformPost, 1)
    assert original
    cards = {card["key"]: card for card in library_service.page(db, creator_id=1)["items"]}
    assert set(cards) == {"p1", "w2"}
    assert cards["p1"]["title"] == "标题0" and cards["p1"]["creator_id"] == 1
    assert cards["p1"]["local_video_id"] is None and cards["p1"]["cloudPosts"][0]["local_video_id"] is None
    assert cards["p1"]["filename"] is None and "B 专属" not in cards["p1"]["tags"]
    assert cards["w2"]["title"] == "旧作品" and cards["w2"]["filename"] == "legacy.mp4"
    items = works_service.list_works(db, 1)
    single = next(item for item in items if item["type"] == "post")
    assert single["creator_id"] == 1 and single["posts"][0]["local_video_id"] is None
    assert single == works_service.work_item_for_post(db, 1)
    assert not any("B 专属" in str(row) for row in works_service.list_works(db, 1, slim=True))
    posts = list_posts(creator_id=1, db=db)["items"]
    assert {p["id"]: p["local_video_id"] for p in posts} == {1: None, 2: 2}
    with pytest.raises(HTTPException):
        set_meta(MetaIn(post_id=1, is_ad=True), db)
    with pytest.raises(HTTPException):
        works_service.merge_manual(db, [1, 2])
    assert (original.work_id, original.local_video_id) == (1, 1)
    foreign = db.get(Video, 1)
    assert foreign and not foreign.is_ad
    assert not db.dirty


@pytest.mark.parametrize("foreign_owner", [1, 2])
def test_benchmark_never_borrows_another_creators_transcript(db: Session, foreign_owner: int) -> None:
    seed_posts(db, 0)
    seed_posts(db, 0, 2)
    seed_posts(db, 3, 3)
    db.query(Creator).filter_by(id=3).update({"kind": "benchmark", "parent_id": 1})
    db.add_all([Work(id=1, creator_id=foreign_owner), Work(id=2, creator_id=3)])
    db.flush()
    db.add_all([
        Video(id=1, creator_id=foreign_owner, filename="B.mp4"),
        Video(id=2, creator_id=foreign_owner, work_id=2, filename="B-fallback.mp4"),
        Video(id=3, creator_id=None, filename="legacy.mp4"),
    ])
    db.flush()
    for n in range(1, 4):
        db.add(Transcript(video_id=n, transcript_text=f"转写{n}"))
    db.query(PlatformPost).filter_by(id=1).update({"work_id": 1, "local_video_id": 1})
    db.query(PlatformPost).filter_by(id=2).update({"work_id": 2})
    db.query(PlatformPost).filter_by(id=3).update({"local_video_id": 3})
    db.commit()
    owner = db.get(Creator, 1)
    assert owner
    rows = {row["post_id"]: row for row in benchmark.benchmarks_top(db, owner)["benchmarks"][0]["items"]}
    assert set(rows) == {1, 2, 3}
    assert rows[1]["work_id"] is None and rows[1]["key"] == "p1"
    assert rows[1]["text"] == rows[2]["text"] == ""
    assert rows[3]["text"] == "转写3"
    for n in (1, 2):
        with pytest.raises(ValueError):
            benchmark.resolve_rewrite_source(db, owner, post_id=n)


def test_legacy_binding_newly_assigned_elsewhere_invalidates_warm_cache(db: Session) -> None:
    seed_posts(db, 1)
    seed_posts(db, 0, 2)
    work = Work(id=1, title="原先无归属")
    video = Video(id=1, filename="legacy.mp4")
    db.add_all([work, video])
    db.flush()
    db.query(PlatformPost).filter_by(id=1).update({"work_id": 1, "local_video_id": 1})
    db.commit()
    assert library_service.page(db, creator_id=1)["items"][0]["filename"] == "legacy.mp4"
    assert works_service.list_works(db, 1)[0]["type"] == "work"
    work.creator_id = video.creator_id = 2
    db.commit()
    card = library_service.page(db, creator_id=1)["items"][0]
    assert card["key"] == "p1" and card["filename"] is None
    assert works_service.list_works(db, 1)[0]["type"] == "post"

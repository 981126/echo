"""R-288 合成读路径对照。只在两份隔离源码的 backend 下分别执行同一脚本。

python - --reset-local-echo-test --scale 1 --out before.json < tests/r288_read_benchmark.py
python - --reset-local-echo-test --scale 1 --out after.json < tests/r288_read_benchmark.py
python tests/r288_read_benchmark.py --compare before.json after.json

运行实际 ASGI 应用（无 lifespan），客户端接收完整响应。仅清空本机明确指定的隔离测试库。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
from contextvars import ContextVar
from datetime import datetime, timedelta
from pathlib import Path
from time import perf_counter
from typing import Any

import httpx
from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

DAY = datetime(2026, 12, 22, 9)
_SQL: ContextVar[list[float] | None] = ContextVar("r288_sql", default=None)


def differences(a: Any, b: Any, path: str = "$") -> list[str]:
    """逐字段对照，不把 False、0、缺失或 null 当作同值。"""
    if type(a) is type(b):
        if isinstance(a, dict):
            out = [f"{path}.{k} 缺字段于{'新版' if k in a else '旧版'}" for k in a.keys() ^ b.keys()]
            for k in a.keys() & b.keys():
                out.extend(differences(a[k], b[k], f"{path}.{k}"))
            return out
        if isinstance(a, list):
            out = [f"{path} 长度 {len(a)} / {len(b)}"] if len(a) != len(b) else []
            for i, (x, y) in enumerate(zip(a, b)):
                out.extend(differences(x, y, f"{path}[{i}]"))
            return out
        if a == b:
            return []
    return [f"{path} {a!r} / {b!r}"]


def seed(db: Session, scale: int) -> None:
    from app.models.draft import Draft
    from app.models.platform import Creator, CreatorAccount, CreatorAccountSnapshot, PlatformPost, PlatformPostStat
    from app.models.video import Transcript, Video
    from app.models.work import Work

    db.add(Creator(id=1, kind="owner", name="作者", is_current=True, created_at=DAY))
    if not scale:
        db.commit()
        return
    db.flush()
    last = 13 * scale
    db.add_all(Creator(
        id=i, kind="benchmark" if i < last else "owner", parent_id=1 if i < last else None,
        name=f"博主{i}", created_at=DAY,
    ) for i in range(2, last + 1))
    db.flush()
    db.add_all(CreatorAccount(
        id=i, creator_id=i, platform="douyin", platform_user_id=f"uid-{i if i < last else 1}",
        avatar_path=f"{i}.jpg", nickname=f"账号{i}", created_at=DAY,
    ) for i in range(1, last + 1))
    db.add(CreatorAccount(id=last + 1, creator_id=1, platform="bilibili", nickname="跨平台", created_at=DAY))
    db.add(Work(id=1, creator_id=1, title="跨平台作品", created_at=DAY, updated_at=DAY))
    db.flush()
    db.add_all(CreatorAccountSnapshot(
        account_id=i, snapshot_date=f"2026-12-{n}", followers=i * n, created_at=DAY,
    ) for i in range(1, last + 1) for n in (21, 22))
    db.add_all(Video(
        id=i, filename=f"{i}.mp4", creator_id=1, title=f"本地{i}", tags='["本地"]',
        created_at=DAY - timedelta(days=i), updated_at=DAY,
    ) for i in range(1, 194 * scale + 1))
    db.add_all(Video(id=10000 + i, filename=f"bound{i}.mp4", creator_id=i, created_at=DAY, updated_at=DAY)
               for i in range(1, last + 1))
    db.add_all(Draft(creator_id=1, title=f"草稿{i}", script="合成文稿", source="manual" if i % 2 else "ai",
                     version=i % 3 + 1, created_at=DAY, updated_at=DAY) for i in range(14 * scale))
    db.flush()
    db.add_all(Transcript(video_id=10000 + i, transcript_text="转写", created_at=DAY) for i in range(1, last + 1))
    posts: list[PlatformPost] = []
    for i in range(1, last + 2):
        count = 436 * scale if i == 1 else 2 if i > last else 30
        for n in range(count):
            posts.append(PlatformPost(
                id=len(posts) + 1, account_id=i, platform="douyin" if i <= last else "bilibili",
                platform_post_id=f"{i}-{n}", title=f"作品{n} #标签{n % 7}", desc=f"正文{n}",
                tags='["测试"]', raw=json.dumps({"detail": "x" * 19000}), is_ad=n % 11 == 10,
                library_hidden_at=DAY if i > last and n == 1 else None,
                local_video_id=10000 + i if n == 2 else None,
                work_id=1 if i in (1, last + 1) and n == 0 else None,
                publish_time=DAY - timedelta(hours=n), created_at=DAY, updated_at=DAY,
            ))
    db.add_all(posts)
    db.flush()
    db.add_all(PlatformPostStat(
        post_id=p.id, stat_date=f"2026-12-{n}", likes=(p.id + n) % 107, favorites=2, comments=1,
        extra='{"unknown_fields":["plays"]}', created_at=DAY, updated_at=DAY,
    ) for p in posts if p.id % 19 for n in (21, 22))
    db.commit()


def percentiles(values: list[float]) -> list[float]:
    ordered = sorted(values)
    return [ordered[math.ceil(len(values) * q) - 1] for q in (0.5, 0.95)]


def compare(old: dict, new: dict) -> None:
    diff = differences(old["conditions"], new["conditions"]) + differences(old["responses"], new["responses"])
    if diff:
        raise SystemExit("\n".join(diff[:20]))
    for name, stats in old["samples"].items():
        other = new["samples"][name]
        x, y = stats["ms"], other["ms"]
        ratios = [a / b for a, b in zip(x, y)]
        print(name, "n", stats["n"], "SQL", stats["sql"], other["sql"], "P50/P95 ms",
              *[tuple(round(v, 3) for v in pair) for pair in (x, y, ratios)], "达标" if min(ratios) >= 100 else "未达标")


async def measure(args: argparse.Namespace) -> dict:
    url = make_url(os.environ["ECHO_DATABASE_URL"])
    if url.database != "echo_test" or url.host not in {"127.0.0.1", "::1", "localhost"} or url.query:
        raise SystemExit("只允许本地专用 echo_test 隔离实例")
    sys.path[:0] = [str(Path.cwd() / "tests"), str(Path.cwd())]
    from conftest import fresh_engine

    from app.main import app
    from app.services import library_service, works_service

    engine = fresh_engine()
    with Session(engine) as db:
        seed(db, args.scale)

    @event.listens_for(engine, "before_cursor_execute")
    def before(_c: Any, _cur: Any, statement: str, _params: Any, context: Any, _many: bool) -> None:
        if not statement.lstrip().lower().startswith(("select", "with")):
            raise RuntimeError(f"读请求意外写入 {statement[:80]}")
        context.r288_start = perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def after(_c: Any, _cur: Any, _sql: str, _params: Any, context: Any, _many: bool) -> None:
        calls = _SQL.get()
        if calls is not None:
            calls.append((perf_counter() - context.r288_start) * 1000)

    conditions = {k: getattr(args, k) for k in ("scale", "cold", "warm", "concurrency")}
    samples: dict[str, dict] = {}
    responses: dict[str, Any] = {}
    wire: dict[str, bytes] = {}
    paths = ["/api/creators", "/api/library", "/api/library?tags=测试&likes_min=5&likes_max=30",
             "/api/works?slim=1", "/api/works", "/api/benchmark/top"]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:

        async def read(path: str) -> dict:
            sql: list[float] = []
            _SQL.set(sql)
            start = perf_counter()
            response = await client.get(path, timeout=60)
            elapsed = (perf_counter() - start) * 1000
            response.raise_for_status()
            if path not in responses:
                responses[path] = {"status": response.status_code, "body": response.json()}
                wire[path] = response.content
            elif response.content != wire[path] or response.status_code != responses[path]["status"]:
                observed = {"status": response.status_code, "body": response.json()}
                assert not differences(responses[path], observed)
            return {"ms": elapsed, "server_ms": float(response.headers["x-response-time"]),
                    "sql": len(sql), "sql_ms": sum(sql), "bytes": int(response.headers["content-length"])}

        for path in paths:
            for mode, count in [("cold", args.cold), ("warm", args.warm)]:
                if mode == "warm":
                    await read(path)
                rows = []
                for _ in range(count):
                    if mode == "cold":
                        library_service._CARD_CACHE.clear()
                        works_service._WORKS_CACHE.clear()
                    rows.extend(await asyncio.gather(*(read(path) for _ in range(args.concurrency))))
                key = f"{path} {mode}"
                samples[key] = {k: percentiles([r[k] for r in rows]) for k in rows[0]}
                samples[key]["n"] = len(rows)
                print(key, samples[key], flush=True)
            if path == "/api/library" and args.scale:
                body = responses[path]["body"]
                assert body["total"] == 630 * args.scale
                paths.append(f"/api/library?cursor={body['next_cursor']}")
    return {"conditions": conditions, "responses": responses, "samples": samples}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reset-local-echo-test", action="store_true")
    parser.add_argument("--compare", nargs=2, type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--scale", type=int, choices=(0, 1, 10), default=1)
    parser.add_argument("--cold", type=int, default=30)
    parser.add_argument("--warm", type=int, default=100)
    parser.add_argument("--concurrency", type=int, choices=(1, 2, 8), default=1)
    opts = parser.parse_args()
    if opts.compare:
        compare(*(json.loads(path.read_text()) for path in opts.compare))
    elif opts.reset_local_echo_test and opts.out and min(opts.cold, opts.warm) > 0:
        opts.out.write_text(json.dumps(asyncio.run(measure(opts)), ensure_ascii=False))
    else:
        parser.error("需要 --compare 或 --reset-local-echo-test --out 和有效采样数量")

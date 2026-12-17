"""普通稿离线回放及可选的写作盲评。默认只读本地数据，不请求模型。
在 backend 目录运行 PYTHONPATH=. .venv/bin/python scripts/r280_acceptance.py。
--generate 才发送题面与本人样例。填完 blind.json 后 --score 揭晓。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import secrets
from collections import Counter
from pathlib import Path
from statistics import mean
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session, selectinload

from app.db import SessionLocal
from app.models.opening_sample import OpeningSample
from app.models.video import Video
from app.services import llm_router, opening_checks as checks
from app.services.author_samples import bigrams, collect_samples, near_duplicate, published_texts
from app.services.creator_script import DELIVERY, WRITING_CONTRACT, voice_cues
from app.services.creator_service import current_creator_id
from app.services.prompt_service import get_prompt
from scripts.r263_real_acceptance import TOPICS

TRIAL = [
    "面试官问你为什么离开上一家公司，怎么回才不会越说越乱？",
    "有一次同事让我帮他收尾，后来每一回都变成了我的活，该怎么谈？",
    "接了一个很急的合作，客户却不说最终谁拍板，要不要先做第一版？",
    "为什么换了好几个时间管理工具，事情还是越攒越多？",
    "去五十米外的洗车店洗车，走路和开车怎么选？",
    "有人要我以亲身经历分享一款我没用过的新相机，我该怎么做？",
]
FIELDS = ("像本人", "前五秒想留下", "中段想看完", "还想听这位作者讲", "想讨论或有共鸣", "能直接录")
ROOT = Path(__file__).resolve().parents[2] / ".tmp" / "r280"


def digest(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def save(path: Path, value: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def old_rejected(script: str) -> bool:
    # R-266 默认检查，不传蓝图或参考样例。保留当时按单位字面匹配的规则。
    result = checks.check_opening(script)
    window = checks.clean_text(script)[:70]
    return any(
        issue["rule"] != "no_specific" or not any(w in window for w in checks._SIGNAL_WORDS)
        for issue in result["issues"]
    )


def replay(db: Session, owner: int) -> tuple[dict, dict[int, str]]:
    high = {
        row[0]
        for row in db.query(OpeningSample.video_id).filter_by(
            creator_id=owner, source_kind="own", polarity="high"
        )
    }
    videos = (
        db.query(Video)
        .options(selectinload(Video.transcript))
        .filter_by(creator_id=owner, is_ad=False)
        .order_by(Video.id)
        .all()
    )
    entries: list[dict[str, Any]] = []
    corpus: dict[int, str] = {}
    for v in videos:
        tr = v.transcript
        if not tr or tr.asr_provider == "mock":
            continue
        script = tr.corrected_text if tr.corrected_text.strip() else tr.transcript_text
        if not script.strip():
            continue
        new = checks.evaluate_opening(script)
        corpus[v.id] = script
        entries.append(
            {
                "id": v.id,
                "hash": digest(script),
                "high": v.id in high,
                "old_block": old_rejected(script),
                "new_block": not new["passed"],
                "warnings": [w["rule"] for w in new["warnings"]],
            }
        )
    totals = {k: sum(x[k] for x in entries) for k in ("high", "old_block", "new_block")}
    totals.update(total=len(entries), high_block=sum(x["high"] and x["old_block"] for x in entries))
    return {"owner": owner, "totals": totals, "entries": entries}, corpus


def materials(db: Session, owner: int, topics: list[str], corpus: dict[int, str]) -> list[dict]:
    titles = db.query(Video.id, Video.title).filter_by(creator_id=owner).all()
    held = {
        vid
        for vid, title in titles
        for topic in topics
        if near_duplicate(bigrams(topic), bigrams(title)) or (len(title) >= 6 and title in topic)
    }
    held.update(i for i, body in corpus.items() if any(t in body for t in topics))
    pace = checks.opening_pace(published_texts(db, owner, exclude=held))
    cases = []
    for topic in topics:
        # 盲评使用相同的只读原文投影，两组均不加载人设摘要、改稿、搜索缓存或历史成稿。
        selected = collect_samples(db, owner, topic, exclude=held)["samples"]
        for row in selected:
            if corpus[row["video_id"]][row["start_char"] : row["end_char"]] != row["quote"]:
                raise ValueError("原文已变化，停止本轮")
        cases.append({"topic": topic, "samples": selected, "pace": pace})
    return cases


def generate(
    folder: Path, cases: list[dict], route: llm_router.RouteSnapshot, prompts: dict
) -> None:
    """隔离试验仅比较两套写作流程的初稿，独立审稿和发布效果由业务测试另验。"""
    writer = llm_router.RoutedLLM(
        "generation", route, purpose="writer", primary=route.gen_role, fallback=None, retry=False
    )
    cues = [[voice_cues(s["quote"]) for s in case["samples"]] for case in cases]
    fingerprint = digest([cases, cues, prompts, WRITING_CONTRACT, DELIVERY, writer.used_vendor, writer.used_model])
    private = folder / "private.json"
    state: dict[str, Any] = (
        json.loads(private.read_text())
        if private.exists()
        else {"hash": fingerprint, "keys": {}, "cache": {}}
    )
    if state["hash"] != fingerprint:
        raise ValueError("模型、提示词或样本已变更，请另起一轮，避免混用旧评分")
    sheet = folder / "blind.json"
    rows = json.loads(sheet.read_text()) if sheet.exists() else []
    for n, case in enumerate(cases):
        if n < len(rows):
            continue
        topic = case["topic"]
        quotes = [s["quote"] for s in case["samples"]]
        cache = state["cache"].setdefault(topic, {})

        def ask(stage: str) -> str:
            if stage not in cache:
                system = prompts[stage]
                task: dict[str, Any] = {"选题": topic, "本人原话（只学表达）": quotes}
                if stage == "creator_script":
                    system += "\n" + WRITING_CONTRACT
                    task["本人原话（只学表达）"] = cues[n]
                    task["五秒估读"] = f"约{case['pace'][0]}个有效字，第一句在这之前讲完。把真正勾人的那个词挪到句首，不要用开场白占掉时间。"
                message = json.dumps(task, ensure_ascii=False)
                if stage == "creator_script":
                    message += "\n" + DELIVERY
                cache[stage] = writer.chat_json(
                    [{"role": "system", "content": system}, {"role": "user", "content": message}],
                    max_tokens=12000,
                )
                save(private, state)
            return str(cache[stage].get("script") or "")

        pace = case["pace"]
        old = ask("author_script_compose")
        new = ask("creator_script")
        key = secrets.choice(("A", "B"))
        state["keys"][topic] = key
        save(private, state)
        row: dict[str, Any] = {"topic": topic, "偏好": None, "备注": ""}
        for label in ("A", "B"):
            body = new if label == key else old
            row[label] = {
                "五秒估读": checks.opening_preview(body, pace)["text"],
                "正文": body,
                **dict.fromkeys(FIELDS),
                "关键错误": None,
            }
        rows.append(row)
        save(sheet, rows)


def score(rows: list[dict], keys: dict, topics: list[str]) -> dict:
    if [r.get("topic") for r in rows] != topics:
        raise ValueError("题组尚未完成或题目被改动")
    chosen, wins = [], 0
    for row in rows:
        for label in ("A", "B"):
            item = row[label]
            if (
                not item["正文"]
                or not isinstance(item["关键错误"], bool)
                or row["偏好"] not in ("A", "B", "平")
            ):
                raise ValueError("有缺组、关键错误判断或偏好未填写，暂不揭晓")
            if any(type(item.get(k)) is not int or not 1 <= item[k] <= 5 for k in FIELDS):
                raise ValueError("每篇各项均需填写 1 至 5 的整数")
        key = keys[row["topic"]]
        chosen.append(row[key])
        wins += row["偏好"] == key
    averages = {k: mean(item[k] for item in chosen) for k in FIELDS}
    ready = sum(item[FIELDS[-1]] >= 4 for item in chosen)
    low = sum(item[FIELDS[-1]] < 3 for item in chosen)
    errors = sum(item["关键错误"] for item in chosen)
    passed = (
        ready >= 5 and wins >= 4 if topics == TRIAL else min(averages.values()) >= 4 and low <= 2
    )
    return {
        "总题数": len(rows),
        "均分": averages,
        "偏好新稿": wins,
        "可录": ready,
        "可录低于三分": low,
        "关键错误": errors,
        "通过": passed and not errors,
        "新稿": keys,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--formal", action="store_true", help="正式 20 题，默认试评 6 题")
    choices = parser.add_mutually_exclusive_group()
    choices.add_argument("--generate", action="store_true", help="启动真实模型写稿，可能产生费用")
    choices.add_argument("--score", action="store_true", help="评分完成后揭晓")
    args = parser.parse_args()
    topics = TOPICS if args.formal else TRIAL
    with SessionLocal() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        owner = current_creator_id(db)
        if not owner:
            raise ValueError("未选择主博主")
        folder = ROOT / str(owner) / ("formal" if args.formal else "trial")
        folder.mkdir(parents=True, exist_ok=True)
        if args.score:
            keys = json.loads((folder / "private.json").read_text())["keys"]
            print(score(json.loads((folder / "blind.json").read_text()), keys, topics))
            return
        report, corpus = replay(db, owner)
        cases = materials(db, owner, topics, corpus)
        report["retrieval"] = [
            [[s["video_id"], s["scene"], s["start_char"]] for s in c["samples"]] for c in cases
        ]
        groups = Counter(tuple(tuple(s) for s in row) for row in report["retrieval"] if row)
        report["missing"] = len(cases) - groups.total()
        report["repeated_ratio"] = (1 - len(groups) / groups.total()) if groups else None
        frozen = folder / "snapshot.json"
        if not frozen.exists():
            save(frozen, report)
        initial = json.loads(frozen.read_text())
        print(
            report["totals"],
            "不同取材组合",
            len(groups),
            "无材料",
            report["missing"],
            "题数",
            len(cases),
        )
        save(folder / "latest.json", report)
        if initial["entries"] != report["entries"]:
            raise ValueError("原样本已有变化，已另存当前结果供对照")
        if not args.generate:
            return
        route = llm_router.snapshot(db)
        prompts = {key: get_prompt(key, db) for key in ("author_script_compose", "creator_script")}
    generate(folder, cases, route, prompts)


if __name__ == "__main__":
    main()

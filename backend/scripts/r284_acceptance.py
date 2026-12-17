"""R-284 离线首稿盲评。默认只读本地准备，只有 --generate 会向模型发送题目和隔离后的原话。

在 backend 目录把 10 行清单存成 JSON 数组，例如
[{"topic":"新题面","kind":"实用","video_id":123}, ...]。四类各至少两题，先由作者排除调试题。
PYTHONPATH=. .venv/bin/python scripts/r284_acceptance.py --manifest ../.tmp/cases.json --folder ../.tmp/r284/a
PYTHONPATH=. .venv/bin/python scripts/r284_acceptance.py --manifest ../.tmp/cases.json --folder ../.tmp/r284/a --generate
只交付 blind.json，勿分享 private.json 或 snapshot.json。每篇填“像本人”“虚构经历”布尔值，
“录制”填直接录、轻改、大改或弃用。非直接录填写违和原句、原因、本人改法，轻改另填完整修改稿。
PYTHONPATH=. .venv/bin/python scripts/r284_acceptance.py --folder ../.tmp/r284/a --score
另开批次，生成命令追加 --compare-models，可固定 R-284 分别比较模型 1 和模型 2。
"""

from __future__ import annotations

import argparse
import json
import re
import secrets
from collections import Counter
from pathlib import Path
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.services import budget_settings, llm_router
from app.services.author_samples import collect_samples, published_texts
from app.services.creator_service import current_creator_id
from app.services.creator_voice import build_task, choose_pitch, select_voice, writing_message
from app.services.generation_pipeline import PITCH_CONTRACT, _spoken_response
from app.services.generation_validators import GenerationValidationError
from app.services.opening_checks import opening_pace, opening_preview
from app.services.prompt_service import get_prompt
from scripts.r263_real_acceptance import TOPICS
from scripts.r280_acceptance import TRIAL, digest, save

KINDS = ("实用", "观点", "亲历", "共鸣")
PROMPTS = ("creator_pitch", "creator_spoken", "creator_decision", "creator_voice")
BOUNDARY = "没有本人亲历可用。不讲本人往事，假设演示要让人一听就知道。"


def validate_manifest(rows: list[dict]) -> None:
    if not isinstance(rows, list) or len(rows) != 10:
        raise ValueError("需要 10 道留出题")
    used = {re.sub(r"\W", "", s) for s in [*TOPICS, *TRIAL, "面试怎么自我介绍"]}
    ids: set[int] = set()
    kinds: Counter[str] = Counter()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"topic", "kind", "video_id"} or not isinstance(row["topic"], str):
            raise ValueError("清单每项只填写 topic、kind 和 video_id")
        key, vid = re.sub(r"\W", "", row["topic"]), row["video_id"]
        if not key or key in used or type(vid) is not int or vid <= 0 or vid in ids or row["kind"] not in KINDS:
            raise ValueError("请核对重复题、调试题、原作和类型")
        used.add(key)
        ids.add(vid)
        kinds[row["kind"]] += 1
    if any(kinds[k] < 2 for k in KINDS):
        raise ValueError("实用、观点、亲历、共鸣各需至少两题")


def _check_refs(value: Any, allowed: dict[int, str]) -> None:
    if isinstance(value, list):
        for item in value:
            _check_refs(item, allowed)
    if not isinstance(value, dict):
        return
    source = value.get("video_id", value.get("source_id"))
    if source is not None or "quote" in value:
        match = re.fullmatch(r"(?:video:)?(\d+)(?::\d+)*", str(source))
        body = allowed.get(int(match[1])) if match else None
        quote = value.get("quote", "")
        if not body or not isinstance(quote, str) or not quote.strip() or quote not in body:
            raise ValueError("盲评隔离失败，来源或原话不在允许集")
        if "start_char" in value:
            start = value["start_char"]
            if (type(start) is not int or start < 0 or not body.startswith(quote, start)
                    or value.get("end_char", start + len(quote)) != start + len(quote)):
                raise ValueError("盲评隔离失败，原文位置已变化")
    for child in value.values():
        _check_refs(child, allowed)


def prepare(db: Session, owner: int, manifest: list[dict]) -> tuple[list[dict], list[str]]:
    validate_manifest(manifest)
    held = {row["video_id"] for row in manifest}
    all_texts = {v.id: body for v, body in published_texts(db, owner)}
    if not held <= all_texts.keys():
        raise ValueError("原作须为该作者可核实、未重复的非广告发布稿")
    corpus = published_texts(db, owner, exclude=held)
    allowed = {v.id: body for v, body in corpus}
    if held.intersection(allowed):
        raise ValueError("留出原作隔离失败")
    pace = opening_pace(corpus)
    cases = []
    for row in manifest:
        topic = row["topic"]
        old = collect_samples(db, owner, topic, exclude=held)["samples"][:2]
        _check_refs(old, allowed)
        # 只传允许集。两组均不加载人设摘要、手改、复盘、历史统计或未经隔离的素材。
        context = select_voice(topic, corpus, [])
        _check_refs(context, allowed)
        task = build_task({"选题": topic, "经历边界": BOUNDARY}, context, pace[0])
        _check_refs(task, allowed)
        cases.append({**row, "pace": pace, "quotes": [s["quote"] for s in old], "task": task})
    return cases, [all_texts[r["video_id"]] for r in manifest]


def _fixed(row: dict) -> str:
    return digest([row["题目"], *[(row[k]["正文"], row[k]["五秒估读"]) for k in "ABC"]])


def packet(cases: list[dict], scripts: list[dict]) -> tuple[list[dict], dict]:
    rows, keys = [], []
    for case, bodies in zip(cases, scripts, strict=True):
        order = list(bodies)
        secrets.SystemRandom().shuffle(order)
        keys.append(dict(zip("ABC", order, strict=True)))
        row: dict[str, Any] = {"题目": case["topic"]}
        for label, arm in keys[-1].items():
            body = bodies[arm]
            row[label] = {
                "五秒估读": opening_preview(body, case.get("pace", (20, 0)))["text"], "正文": body,
                "像本人": None, "录制": "", "虚构经历": None, "违和原句": "", "原因": "", "本人改法": "", "修改稿": "",
            }
        rows.append(row)
    return rows, {"keys": keys, "checks": [_fixed(row) for row in rows]}


def _change(before: str, after: str) -> float:
    a, b = ("".join(s.split()) for s in (before, after))
    if not a or not b:
        return 1.0
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        line = [i]
        for j, y in enumerate(b, 1):
            line.append(min(line[-1] + 1, prev[j] + 1, prev[j - 1] + (x != y)))
        prev = line
    return prev[-1] / max(len(a), len(b))


def score(rows: list[dict], state: dict) -> dict:
    pending = {"状态": "待验收"}
    if len(rows) != 10 or len(state.get("keys", [])) != 10 or len(state.get("checks", [])) != 10:
        return pending
    totals: dict[str, dict] = {}
    for row, keys, expected in zip(rows, state["keys"], state["checks"], strict=True):
        if ("题目" not in row or any(not isinstance(row.get(k), dict) or not {"正文", "五秒估读"} <= row[k].keys()
                                   for k in "ABC")):
            return pending
        if _fixed(row) != expected:
            raise ValueError("题目、次序或原始正文变更，请勿直接修改匿名稿")
        for label in "ABC":
            item = row[label]
            mode = item.get("录制")
            if (type(item.get("像本人")) is not bool or type(item.get("虚构经历")) is not bool
                    or mode not in ("直接录", "轻改", "大改", "弃用")):
                return pending
            body = item["正文"]
            if body and mode != "直接录" and not all(str(item.get(k) or "").strip() for k in ("违和原句", "原因", "本人改法")):
                return pending
            if item.get("违和原句") and item["违和原句"] not in body:
                raise ValueError("违和原句须逐字来自对应匿名稿")
            edited = item.get("修改稿") or ""
            if mode == "轻改" and not edited.strip():
                return pending
            ready = mode == "直接录" or (mode == "轻改" and _change(body, edited) < 0.20)
            group = totals.setdefault(keys[label], {"像本人": 0, "可录": 0, "虚构经历": 0, "空稿": 0})
            group["像本人"] += int(bool(body.strip()) and item["像本人"])
            group["可录"] += int(bool(body.strip()) and ready)
            group["虚构经历"] += int(item["虚构经历"])
            group["空稿"] += int(not body.strip())
    report: dict[str, Any] = {"状态": "已评分", "组别": totals, "揭晓": state["keys"]}
    if "R-284" in totals:
        new = totals["R-284"]
        report["通过"] = new["像本人"] >= 8 and new["可录"] >= 7 and new["虚构经历"] == 0
    return report


def _writing_input(case: dict, task: dict, plan: dict, old: bool) -> str:
    questions = plan.get("questions")
    if isinstance(questions, list) and questions and isinstance(questions[0], str) and questions[0].strip():
        return ""
    if not old:
        pitch, _ = choose_pitch(plan, task)
        if pitch["source"] == "fallback" and task.get("表达场景") == "亲历" and task.get("经历边界"):
            return ""
        return writing_message(task, pitch)
    if not isinstance(plan.get("pitch"), str) or not plan["pitch"].strip():
        return ""
    task["本人原话（仅学表达）"] = case["quotes"]
    task["五秒估读"] = f"约{case['pace'][0]}个有效字，第一口气就说到观众关心的事。"
    pitch = {"text": plan["pitch"].strip(), "source": "model"}
    pitch.update({k: plan[k].strip() for k in ("question", "answer") if isinstance(plan.get(k), str) and plan[k].strip()})
    message = json.dumps(task, ensure_ascii=False) + "\n本次构思（仅供创作，不能证明事实）\n"
    message += json.dumps(pitch, ensure_ascii=False)
    if pitch.get("question"):
        message += "\n从刚才那件事里最有劲的一句开口。不要绕回通用道理。请把追问真正答完，听众要能用你的回答解决这件小事。别在最想听答案的地方切走，也不要把问答标签念出来。"
    return message


def generate(
    folder: Path, cases: list[dict], originals: list[str], route: llm_router.RouteSnapshot, prompts: dict,
    compare_models: bool, budget: int,
) -> None:
    if compare_models:
        slots = {"model1": "model1", "model2": "model2"}
    else:
        selected = route.author_pair()[0]["slot"]
        slots = {"R-283": selected, "R-284": selected}
    writers = {
        name: llm_router.RoutedLLM(
            "generation", route, primary=slot, retry=False, fallback=None,
            purpose="r284_compare" if compare_models else "writer",
        )
        for name, slot in slots.items()
    }
    models = {arm: [w.used_vendor, w.used_model] for arm, w in writers.items()}
    if compare_models and models["model1"] == models["model2"]:
        raise ValueError("两组模型配置相同")
    fingerprint = digest([cases, originals, models, prompts, PITCH_CONTRACT, budget])
    private, sheet = folder / "private.json", folder / "blind.json"
    state: dict[str, Any] = (json.loads(private.read_text()) if private.exists()
                             else {"hash": fingerprint, "cache": {}, "models": models})
    if state["hash"] != fingerprint or (sheet.exists() and "keys" not in state):
        raise ValueError("模型、原稿、提示词或材料已变更，请另起批次")
    if sheet.exists():
        return
    scripts: list[dict] = []
    print("每题两组，各一次构思和一次写稿。全新批次预计最多 40 次模型请求，中断后复用已有结果。", flush=True)
    for case in cases:
        topic = case["topic"]
        bodies: dict[str, str] = {}
        for arm, writer in writers.items():
            cache = state["cache"].setdefault(topic, {}).setdefault(arm, {})
            old = arm == "R-283"
            task = {"选题": topic, "经历边界": BOUNDARY} if old else case["task"]
            if "plan" not in cache:
                brief = json.dumps(task, ensure_ascii=False) + ("\n" + PITCH_CONTRACT if old else "")
                cache["plan"] = writer.chat_json([
                    {"role": "system", "content": prompts["creator_pitch" if old else "creator_decision"]},
                    {"role": "user", "content": brief},
                ], temperature=0.8, max_tokens=min(budget, 480 if old else 1200), require=())
                save(private, state)
            if "body" not in cache:
                message = _writing_input(case, task, cache["plan"], old)
                cache["body"] = ""
                if message:
                    raw = writer.chat([
                        {"role": "system", "content": prompts["creator_spoken" if old else "creator_voice"]},
                        {"role": "user", "content": message},
                    ], temperature=0.85, max_tokens=budget)
                    try:
                        cache["body"] = _spoken_response(raw).get("script", "")
                    except GenerationValidationError:
                        # 无效首稿也必须计入本轮，不为提高命中率重新抽稿。
                        cache["body"] = ""
                save(private, state)
            bodies[arm] = cache["body"]
        scripts.append(bodies)
    # 直到两组全部首稿已保存，原作才加入盲评。
    for bodies, original in zip(scripts, originals, strict=True):
        bodies["本人原作"] = original
    rows, mapping = packet(cases, scripts)
    save(private, {**state, **mapping})
    save(sheet, rows)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--folder", type=Path, required=True, help="独立批次目录")
    parser.add_argument("--manifest", type=Path, help="作者确认的十题 JSON 清单")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--generate", action="store_true", help="显式生成，最多 40 次真实模型请求，可能产生费用")
    actions.add_argument("--score", action="store_true", help="离线核对评分并揭晓")
    parser.add_argument("--compare-models", action="store_true", help="单独比较两个已有模型，仅用 R-284")
    args = parser.parse_args()
    folder = args.folder
    if args.score:
        if not (folder / "blind.json").exists() or not (folder / "private.json").exists():
            print("待验收，尚无完整匿名包")
            return
        result = score(json.loads((folder / "blind.json").read_text()), json.loads((folder / "private.json").read_text()))
        save(folder / "summary.json", result)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    if not args.manifest:
        parser.error("准备和生成时须提供 --manifest")
    manifest = json.loads(args.manifest.read_text())
    validate_manifest(manifest)
    with SessionLocal() as db:
        db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        owner = current_creator_id(db)
        if not owner:
            raise ValueError("未选择主博主")
        cases, originals = prepare(db, owner, manifest)
        if args.generate:
            route = llm_router.snapshot(db)
            budget = budget_settings.budget_for(db, "debate_initial")
            prompts = {key: get_prompt(key, db) for key in PROMPTS}
            if not all(prompts.values()):
                raise ValueError("缺少必要的写稿模板")
    folder.mkdir(parents=True, exist_ok=True)
    frozen = folder / "snapshot.json"
    identity = digest([owner, cases, originals])
    if frozen.exists() and json.loads(frozen.read_text())["hash"] != identity:
        raise ValueError("作者、原稿或样本已变更，不能混用批次")
    if not frozen.exists():
        save(frozen, {"hash": identity, "owner": owner, "cases": cases})
    if args.generate:
        generate(folder, cases, originals, route, prompts, args.compare_models, budget)
        print("匿名包已准备，请只分享", folder / "blind.json")
    else:
        print("已冻结 10 题，未调用模型。待作者验收。")


if __name__ == "__main__":
    main()

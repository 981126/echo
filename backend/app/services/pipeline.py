"""每日流水线（R-073）：候选按三槽组合 —— 评论区 1 + 热榜 1 + AI 建议 1，均需符合人设。

流程：抓热点 → 组装三槽候选 → 逐篇生成（完整人设/风格上下文）→ 写 TopicCandidate(slot) → 邮件。
幂等：已完成时普通重入只补明确可重试的邮件，失败批次可手动重跑。
"""

from __future__ import annotations

import datetime as _dt
import json
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from ..config import get_settings
from ..core.log import get_logger
from ..core.matching import keyword_fallback_match
from ..core.pipeline import is_stale, today_key
from ..core.topics import MAIN_TOPICS
from ..models.hot_topic import TopicCandidate, TopicIdea
from ..models.kv import Kv
from ..core.timeutil import now as app_now
from ..models.pipeline import PipelineRun
from .creator_service import current_creator_id
from . import model_settings
from .generation_pipeline import DraftNotReady, GENERATION_PLACEHOLDER, generate_author_draft
from .generation_validators import GenerationValidationError, draft_hash, json_dict, script_hash
from .ideas_service import annotate_items, persona_profile
from .llm import LLMError, LLMUnknownResult
from .notify import MailResult, daily_mail, send_daily_best, send_daily_digest, send_daily_status
from .persona import PersonaService
from .prompt_service import get_prompt
from .sync_pool import gather, session_factory
from .topic_mining import fetch_and_store

log = get_logger("pipeline")

SLOT_COMMENT = "comment"
SLOT_HOT = "hot"
SLOT_AI = "ai"
SLOT_LABEL = {SLOT_COMMENT: "评论区", SLOT_HOT: "热榜", SLOT_AI: "AI 建议"}

_PUNCT_RE = re.compile(r"[\s，。！？、；：,.!?;:'\"“”‘’（）()【】\[\]《》<>#＃\-—…]+")


def _title_key(title: str) -> str:
    return _PUNCT_RE.sub("", title or "").strip().lower()


def _dedupe_candidates(cands: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for c in cands:
        k = _title_key(c.get("title", ""))
        if not k or k in seen:
            continue
        seen.add(k)
        out.append(c)
    return out


# R-255：流水线三条静态提示词的代码默认/回退（运行时调用点走 `get_prompt` 读表）。
MATCH_SYSTEM = (
    "你是自媒体选题匹配专家。从热点列表中挑出最匹配作者人设和赛道的选题，"
    "改写为更贴合作者的标题。只输出 JSON："
    '{"candidates":[{"title":"改写后的选题","platform":"来源平台",'
    '"score":0-100,"reason":"为什么匹配"}]}'
)
DAILY_AI_SYSTEM = (
    "你是了解作者人设的自媒体选题策划。请基于作者人设、今日热榜、评论区高频问题和赛道缺口，"
    "给出**一条**作者适合讲、又可能出圈的选题（观点/角度要新，不能是别人都讲烂的）。"
    '只输出 JSON：{"title":"完整选题标题","score":0-100,"reason":"为什么适合作者讲"}'
)
DAILY_BEST_SYSTEM = (
    "你是作者的选题主编。今天已生成以下候选选题，请按「与作者人设的契合度 × 当下热度/传播潜力」"
    "选出**最适合今天开拍的一条**。只输出 JSON："
    '{"index":编号,"reason":"一句话说明为什么它今天最值得拍"}'
)


def _match_candidates(db: Session, hot_items: list[dict], settings) -> list[dict]:
    """人设×热点匹配（兜底/补充用）：先试 LLM，失败/无密钥时用关键词兜底。"""
    persona = PersonaService()
    confirmed_keywords = []
    from ..models.persona import PersonaTag

    for t in (
        db.query(PersonaTag)
        .filter(PersonaTag.status == "confirmed", PersonaTag.category != "redline")
        .all()
    ):
        confirmed_keywords.append(t.label)
    confirmed_keywords += ["求职", "面试", "赚钱", "知识"]

    try:
        items_text = "\n".join(
            f"- [{i['platform']}] {i['title']} (热度:{i.get('heat','')})" for i in hot_items
        )
        tags = "\n".join(f"- {t}" for t in confirmed_keywords) or "（无）"
        system = get_prompt("ideas_match", db)
        user = f"作者赛道/风格关键词：\n{tags}\n\n今日热点：\n{items_text}"
        data = persona.call_json(
            "ideas",
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.4,
        )
        cands = []
        for c in data.get("candidates") or []:
            title = str(c.get("title", "")).strip() if isinstance(c, dict) else ""
            if title:
                cands.append(
                    {
                        "title": title,
                        "platform": str(c.get("platform", "")),
                        "score": max(0, min(100, int(c.get("score") or 0))),
                        "reason": str(c.get("reason", "")),
                        "slot": "",
                    }
                )
        if cands:
            return cands
    except LLMError:
        pass

    fallback = keyword_fallback_match(hot_items, confirmed_keywords, top_n=10)
    return [
        {
            "title": f["title"],
            "platform": f["platform"],
            "score": f["score"],
            "reason": f["reason"],
            "slot": "",
        }
        for f in fallback
    ]


# ---------- R-073：三槽候选 ----------

def _comment_candidates(db: Session, profile: dict, days: int = 7) -> list[dict]:
    """近 days 天评论区灵感：人设命中的排前，再按点赞。"""
    cutoff = (_dt.date.today() - _dt.timedelta(days=max(1, days))).isoformat()
    q = db.query(TopicIdea).filter(
        TopicIdea.source == "comment", TopicIdea.used.is_(False), TopicIdea.snapshot_date >= cutoff
    )
    cid = current_creator_id(db)
    if cid:
        q = q.filter(TopicIdea.creator_id == cid)  # R-135：只取当前主博主的评论灵感（原来会把对标评论串进来）
    rows = (
        q.order_by(TopicIdea.snapshot_date.desc(), TopicIdea.likes.desc(), TopicIdea.id.desc())
        .limit(200)
        .all()
    )
    items = [
        {
            "title": r.title,
            "platform": r.platform or "",
            "likes": r.likes or 0,
            "post_title": r.post_title or "",
            "snapshot_date": r.snapshot_date,
        }
        for r in rows
    ]
    ann = annotate_items(db, items, profile)
    # 人设命中优先，其次点赞高；都不命中也能作为“评论区问题”兜底（最后才用）
    ann.sort(key=lambda x: (x["matched"], x.get("likes", 0)), reverse=True)
    return ann


def _hot_candidates(db: Session, hot_items: list[dict], profile: dict) -> list[dict]:
    """今日热榜：人设打分排序，红线词剔除。"""
    items = [
        {"platform": h.get("platform", ""), "title": h.get("title", ""), "heat": h.get("heat", ""), "url": h.get("url", "")}
        for h in hot_items
    ]
    ann = annotate_items(db, items, profile)
    ann = [x for x in ann if not x["redlined"]]
    ann.sort(key=lambda x: (x["matched"], x["score"]), reverse=True)
    return ann


def _ai_fallback(db: Session, profile: dict) -> dict | None:
    """无 LLM/无 key 时：按「赛道缺口 + 评论区高频」给一条 AI 建议（启发式）。"""
    from ..models.video import Video

    cid = current_creator_id(db)
    counts = {t: 0 for t in MAIN_TOPICS if t != "其他"}
    if cid:
        videos = (
            db.query(Video)
            .filter(Video.creator_id == cid, Video.is_ad.is_(False), Video.status == "published")
            .all()
        )
        for v in videos:
            try:
                topics = json.loads(v.main_topics or "[]") if isinstance(v.main_topics, str) else (v.main_topics or [])
            except json.JSONDecodeError:
                topics = []
            for t in topics:
                if t in counts:
                    counts[t] += 1
    least = sorted(counts.items(), key=lambda kv: kv[1])[0] if counts else ("求职", 0)
    topic = least[0]
    # 评论区该赛道相关问题数（近 7 天）
    ask = 0
    for it in _comment_candidates(db, profile, days=7)[:50]:
        if topic in (it.get("title") or ""):
            ask += 1
    return {
        "title": f"关于{topic}，评论区问得最多的那几件事",
        "platform": "ai",
        "score": 60,
        "reason": f"AI 建议（启发式兜底）：{topic} 赛道近期发布较少、评论区相关提问 {ask} 条",
        "slot": SLOT_AI,
        "matched": True,
    }


def _ai_candidate(db: Session, hot_cands: list[dict], profile: dict) -> dict | None:
    """AI 槽：让模型基于 人设 + 今日热榜 + 评论区高频 + 赛道缺口 建议一条作者能讲的选题。"""
    persona = PersonaService()
    keywords = profile.get("keywords") or []
    avoid = profile.get("avoid") or []
    comments = _comment_candidates(db, profile, days=7)[:5]
    comment_lines = "\n".join(f"- {c['title']}" for c in comments) or "（暂无）"
    hot_lines = "\n".join(f"- [{c.get('platform','')}] {c['title']}" for c in hot_cands[:10]) or "（暂无）"
    kw_lines = "、".join(keywords[:30]) or "（暂无，作者需要先确认人设标签）"
    av_lines = "、".join(avoid[:20]) or "（无）"
    system = get_prompt("ideas_daily_ai", db)
    user = (
        f"作者人设关键词：{kw_lines}\n"
        f"红线（不要提）：{av_lines}\n\n"
        f"评论区最近高频提问：\n{comment_lines}\n\n"
        f"今日热榜（可参考切入角度）：\n{hot_lines}"
    )
    try:
        data = persona.call_json(
            "ideas",
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.7,
        )
        title = str((data or {}).get("title", "")).strip()
        if title:
            return {
                "title": title,
                "platform": "ai",
                "score": max(0, min(100, int((data or {}).get("score") or 60))),
                "reason": str((data or {}).get("reason", "")),
                "slot": SLOT_AI,
                "matched": True,
            }
    except LLMError:
        pass
    except Exception:  # noqa: BLE001 单槽失败降级启发式
        pass
    return _ai_fallback(db, profile)


def _compose_daily_candidates(db: Session, hot_items: list[dict], settings, count: int | None = None) -> list[dict]:
    """组装每日候选：评论区 1 + 热榜 1 + AI 建议 1，缺源回退；其余空位用热榜/评论补充。

    R-140：每日篇数统一取「AI 设置」的运行时配置（`app_kv` > `.env` > 默认），
    与真正生成时的切片口径一致（此前组候选用 `.env`、生成用 `app_kv`，会出现
    「候选 3 条、实际只生成 1 条」的显示不一致）。
    """
    count = int(count if count is not None else model_settings.topics_count(db))
    profile = persona_profile(db)
    comments = _comment_candidates(db, profile)
    hots = _hot_candidates(db, hot_items, profile)
    ai = _ai_candidate(db, hots, profile)

    cands: list[dict] = []
    # 评论槽：优先人设命中；没有命中也取最近一条（保证“有评论区来源”）
    if comments:
        pick = next((c for c in comments if c.get("matched")), comments[0])
        cands.append(
            {
                "title": pick.get("title", ""),
                "platform": pick.get("platform", ""),
                "score": int(pick.get("score") or 0),
                "reason": f"来自评论区（《{(pick.get('post_title') or '')[:30]}》）"
                + ("" if pick.get("matched") else "；人设未命中，仅作问题参考"),
                "slot": SLOT_COMMENT,
            }
        )
    # 热榜槽：人设匹配优先
    hot_pick = next((c for c in hots if c.get("matched")), hots[0] if hots else None)
    if hot_pick:
        cands.append(
            {
                "title": hot_pick.get("title", ""),
                "platform": hot_pick.get("platform", ""),
                "score": int(hot_pick.get("score") or 0),
                "reason": "今日热榜 · 人设匹配" if hot_pick.get("matched") else "今日热榜（人设相关度低，作兜底）",
                "slot": SLOT_HOT,
            }
        )
    if ai:
        cands.append(
            {
                "title": ai["title"],
                "platform": ai.get("platform", "ai"),
                "score": int(ai.get("score") or 60),
                "reason": ai.get("reason", "AI 根据人设建议"),
                "slot": SLOT_AI,
            }
        )
    # 补足剩余空位：从热榜/评论（人设命中优先）补充，保证不重复
    for extra in hots:
        if len(cands) >= count:
            break
        cands.append(
            {
                "title": extra.get("title", ""),
                "platform": extra.get("platform", ""),
                "score": int(extra.get("score") or 0),
                "reason": "热榜补充 · 人设匹配" if extra.get("matched") else "热榜补充",
                "slot": SLOT_HOT,
            }
        )
    cands = _dedupe_candidates(cands)[:count]
    if not cands:
        # 极端无任何源：退回原人设×热榜匹配，保证流水线仍能出稿
        cands = _match_candidates(db, hot_items, settings)[:count]
    return cands


def mark_stale_pipeline_runs_on_startup(db: Session | None = None) -> int:
    """启动自愈（R-133）：把遗留 `running` 的 PipelineRun 置 failed。

    否则 `can_run` 会永久拒绝重跑 → 每日选题/脚本生产静默停摆，只能手改库。
    """
    own = db is None
    session = db
    if session is None:
        from ..db import SessionLocal

        session = SessionLocal()
    try:
        rows = session.query(PipelineRun).filter(PipelineRun.status == "running").all()
        for row in rows:
            row.status = "failed"
            row.error = "服务重启/中断，流水线未完成（已自动标记，可直接重跑）"
        session.commit()
        if rows:
            log.warning("启动自愈：%d 个遗留 running 流水线已标记 failed", len(rows))
        return len(rows)
    finally:
        if own:
            session.close()


class PipelineError(RuntimeError):
    """流水线执行失败（R-133）：向上抛，让任务层写 failed + 站内通知，而不是谎报「完成」。"""

    def __init__(self, message: str):
        super().__init__(message)


def _pick_daily_best_index(db: Session, items: list[dict]) -> int:
    """R-208：让 AI 从当天几篇里按「人设契合 × 热点热度」选 1 篇；失败退回分数最高。"""
    if len(items) == 1:
        return 0
    lines = []
    for i, it in enumerate(items):
        lines.append(
            f"{i}. [{SLOT_LABEL.get(it['slot'], it['slot'] or '自定义')}] {it['title']}"
            f"（人设契合分 {it['score']}；入选理由：{it['reason'][:60]}）"
        )
    system = get_prompt("ideas_daily_best", db)
    user = "候选：\n" + "\n".join(lines)
    try:
        data = PersonaService().call_json(
            "ideas",
            [{"role": "system", "content": system}, {"role": "user", "content": user}],
            temperature=0.3,
        )
        raw = (data or {}).get("index")
        idx = int(raw) if raw is not None else -1
        if 0 <= idx < len(items):
            return idx
    except Exception:  # noqa: BLE001 选优失败不能拖垮流水线，退回分数最高
        pass
    return max(range(len(items)), key=lambda i: items[i]["score"])


def _daily_items(db: Session, run_date: str, candidate_ids: list[int] | None = None,
                 *, lock: bool = False) -> list[dict]:
    from ..models.author_generation import GenerationRun
    from ..models.draft import Draft

    query = (db.query(TopicCandidate, Draft).join(Draft, Draft.id == TopicCandidate.draft_id)
             .filter(TopicCandidate.run_date == run_date, Draft.status != "deleted"))
    if candidate_ids is not None:
        query = query.filter(TopicCandidate.id.in_(candidate_ids))
    if lock:
        # 回执先锁，两类邮件都按相同顺序锁定原批关联行与稿件。SQLite 由认领事务串行。
        query = query.with_for_update()
    items: list[dict] = []
    for c, draft in query.populate_existing().order_by(TopicCandidate.score.desc(), TopicCandidate.id):
        quality = json_dict(draft.quality)
        if (not draft.script.strip() or draft.script == GENERATION_PLACEHOLDER
                or quality.get("passed") is False or quality.get("quality_passed") is False
                or (quality.get("content_hash") and quality["content_hash"] != draft_hash(draft))):
            continue
        # 兼容修复前已保存的同文失格记录，即便草稿仍指向旧的合格运行。
        if type(quality.get("run_id")) is int and db.query(GenerationRun.id).filter(
            GenerationRun.draft_id == draft.id, GenerationRun.creator_id == draft.creator_id,
            GenerationRun.id > quality["run_id"], GenerationRun.final_script_hash == script_hash(draft.script),
            GenerationRun.status.in_(("needs_review", "needs_input", "failed")),
        ).first():
            continue
        items.append({
            "draft_id": draft.id, "script": draft.script, "cover_text": draft.cover_text or "",
            "candidate_id": c.id, "hash": draft_hash(draft),
            "approval": [quality.get(k) for k in ("run_id", "passed", "quality_passed", "content_hash")],
            "title": c.title, "platform": c.platform, "slot": c.slot, "score": int(c.score or 0),
            "reason": c.reason or "",
        })
    return items


def push_daily_best(db: Session, run_date: str, settings: Any = None,
                    items: list[dict] | None = None, *, batch: str = "",
                    verify: Callable[[Session], bool] | None = None) -> dict | None:
    """站内通知和 SMTP 分开认领，邮件失败不会阻止下次安全尝试。"""
    from ..tasks import push_notification

    settings = settings or get_settings()
    if not batch and db.get(Kv, f"daily_mail_batch:{run_date}") is not None:
        # 已选优的批次只允许从流水线核对全部原稿后恢复。
        return None
    if items is None:
        items = _daily_items(db, run_date)
    if not items:
        return None
    legacy = db.get(Kv, f"daily_best_pushed:{run_date}") is not None
    chosen = items[0] if legacy or batch else items[_pick_daily_best_index(db, items)]
    slot = SLOT_LABEL.get(chosen["slot"], chosen["slot"] or "自定义")
    reason = chosen["reason"] or f"来自{slot}"
    title, draft_id = chosen["title"], chosen["draft_id"]
    try:
        if not legacy and db.scalar(insert(Kv).values(
            key=f"daily_best_notified:{run_date}", value=str(draft_id),
        ).on_conflict_do_nothing().returning(Kv.key)):
            push_notification(
                db, kind="daily_best", status="done", title=f"今日最佳选题：{title[:40]}",
                message=f"【{slot}】{title}\n\n选题理由：{reason}\n\n口播稿：\n{chosen['script']}",
                target=f"/drafts?id={draft_id}",
            )
        db.commit()
    except Exception:
        db.rollback()
        log.warning("今日最佳站内通知写入失败（run_date=%s）", run_date)

    def current(session: Session) -> bool:
        return chosen in _daily_items(session, run_date, [chosen["candidate_id"]], lock=True)

    item = {**chosen, "reason": f"【今日最佳 · {slot}】{reason}"}
    mail = daily_mail(db, run_date, "best", lambda: send_daily_best(item, run_date, settings),
                      batch=batch, verify=verify if batch else current)
    if legacy:
        return None
    return {"draft_id": draft_id, "title": title, "reason": reason, "mail": mail}


@dataclass(frozen=True)
class _Failure:
    index: int
    status: str
    reason: str


def _failure(index: int, error: Exception | None) -> _Failure:
    if isinstance(error, DraftNotReady) and error.status == "needs_input":
        return _Failure(index, "需补充", f"草稿 #{error.draft_id} 缺少材料")
    if isinstance(error, GenerationValidationError) and (
        not isinstance(error, DraftNotReady) or error.status == "needs_review"
    ):
        reason = "需核对正文与审稿意见"
        if str(error).startswith(("逻辑硬失败引用", "纠错重审", "逻辑硬失败缺少正文")):
            reason = "硬问题引文无法核实"
        elif any(word in str(error) for word in ("来源", "证据", "作者经历", "数字")):
            reason = "需核对来源、数字或作者证据"
        if isinstance(error, DraftNotReady):
            reason = f"草稿 #{error.draft_id} {reason}"
        return _Failure(index, "待审", reason)
    if error is None:
        return _Failure(index, "未执行", "未取得执行记录")
    if isinstance(error, (TimeoutError, LLMUnknownResult)):
        reason = "模型超时或中断，请先核对结果"
    elif isinstance(error, LLMError):
        reason = "模型超时" if "超时" in str(error) else "模型调用失败"
    else:
        reason = "生成过程异常"
    return _Failure(index, "技术异常", reason)


def _generate_candidates(db: Session, candidates: list[dict], settings: Any) -> tuple[list[tuple[dict, int]], list[_Failure]]:
    """每篇独立会话，按输入顺序收集结果。池中断时只补没有执行过的候选。"""
    workers = int(settings.pipeline_generate_concurrency or 1)
    try:
        factory = session_factory(db)
    except Exception:
        return [], [_failure(i, None) for i in range(1, len(candidates) + 1)]
    by_index: dict[int, int | Exception] = {}

    def generate(item: tuple[int, dict]) -> None:
        idx, candidate = item
        try:
            with factory() as session:
                by_index[idx] = int(generate_author_draft(session, candidate["title"]).id)
        except Exception as exc:
            by_index[idx] = exc

    indexed = list(enumerate(candidates))
    if workers > 1 and len(indexed) > 1:
        try:
            gather(generate, indexed, workers=workers)
        except Exception:
            log.warning("流水线并发池不可用，串行补未执行项")
    for item in indexed:
        if item[0] not in by_index:
            generate(item)

    generated: list[tuple[dict, int]] = []
    failed: list[_Failure] = []
    for idx, candidate in indexed:
        result = by_index.get(idx)
        if isinstance(result, int):
            generated.append((candidate, result))
        else:
            failed.append(_failure(idx + 1, result))
    return generated, failed


def _summary(count: int, failed: list[_Failure], reason: str = "") -> str:
    counts = Counter(item.status for item in failed)
    labels = ("待审", "需补充", "技术异常", "未执行")
    totals = "，".join(f"{label} {counts[label]}" for label in labels)
    details = "；".join(f"第{item.index}篇{item.status}（{item.reason}）" for item in failed)
    return "。".join(part for part in (reason, f"候选 {count} 篇，{totals}", details) if part)


def daily_active(db: Session, run: PipelineRun) -> bool:
    marker = db.get(Kv, f"pipeline_start:{run.run_date}", populate_existing=True)
    started = marker.value if marker and marker.value else run.created_at
    return run.status == "running" and not is_stale(started, now=app_now())


def _batch_plan(items: list[dict], stamp: str, best: int, summary: str) -> dict:
    """仅留原稿引用和指纹。指纹同时绑定顺序、选题展示字段和选优结果。"""
    signature = script_hash(json.dumps([stamp, best, summary, items], sort_keys=True))
    return {"stamp": stamp, "refs": [[it["candidate_id"], it["draft_id"]] for it in items],
            "kinds": ["digest", "best"], "best": best, "summary": summary, "signature": signature}


def _resume_batch(db: Session, key: str, run: PipelineRun, batch: Kv) -> dict:
    """终态事务和待补索引都可能丢失，按发送前已提交的原批与独立回执复原。"""
    plan = json_dict(batch.value)
    if (not plan.get("stamp") or plan.get("kinds") != ["digest", "best"]
            or not plan.get("refs") or len(plan["refs"]) != run.generated_count):
        raise PipelineError("晨报批次缺失，请核对")
    retry: dict = {"plan": plan, "summary": plan["summary"], "unresolved": []}
    for kind, label in (("digest", "摘要"), ("best", "今日最佳")):
        row = db.get(Kv, f"daily_mail:{key}:{kind}", populate_existing=True)
        receipt = json_dict(row.value) if row else {}
        if receipt.get("batch") != plan["stamp"]:
            raise PipelineError("晨报回执缺失，请核对")
        state = receipt.get("state")
        history = receipt.get("history") or []
        if state == "accepted" and not any(event["status"] == state for event in history):
            raise PipelineError("晨报缺少受理记录，已暂停补发，请核对")
        if state in ("failed", "skipped"):
            if (len(history) < 2 or history[-1]["status"] != state or history[-2]["status"] != "sending"
                    or (kind == "best" and db.get(Kv, f"daily_best_pushed:{key}", populate_existing=True))
                    or any(event["status"] in ("accepted", "unknown") for event in history)):
                raise PipelineError("晨报回执不一致，已暂停补发，请核对")
            retry[kind] = plan["best"] if kind == "best" else 1
        elif state != "accepted":
            retry["unresolved"].append(f"{label}邮件未确认，请核对服务端记录")
    return retry


def _claim_daily(db: Session, key: str, force: bool, scheduled: bool) -> tuple[PipelineRun, str, dict]:
    """首轮与强制重跑都按日串行认领。只锁占位和状态写入，不跨外部调用。"""
    marker_key = f"pipeline_start:{key}"
    db.execute(insert(Kv).values(key=marker_key, value="").on_conflict_do_nothing())
    marker = db.query(Kv).filter_by(key=marker_key).populate_existing().with_for_update().one()
    run = db.query(PipelineRun).filter_by(run_date=key).populate_existing().first()
    retry: dict = {}
    if run and (daily_active(db, run) or (scheduled and run.status == "failed")):
        db.commit()
        return run, "", {}
    batch = db.get(Kv, f"daily_mail_batch:{key}", populate_existing=True)
    if batch and run:
        retry = _resume_batch(db, key, run, batch)
        if run.status == "done" and "digest" not in retry and "best" not in retry:
            db.commit()
            return run, "", {}
    elif (batch or (run and run.generated_count) or db.get(Kv, f"daily_best_pushed:{key}")
          or db.get(Kv, f"daily_best_notified:{key}")
          or db.get(Kv, f"daily_mail:{key}:digest") or db.get(Kv, f"daily_mail:{key}:best")):
        raise PipelineError("缺少晨报原批次，已暂停补发，请核对")
    elif run and run.status == "done" and not force:
        pending = db.get(Kv, f"daily_mail_retry:{key}", populate_existing=True)
        retry = json_dict(pending.value) if pending else {}
        if "status" not in retry:
            db.commit()
            return run, "", {}
    stamp = app_now().isoformat(timespec="microseconds")
    marker.value = stamp
    if run is None:
        run = PipelineRun(run_date=key)
        db.add(run)
    run.status = "running"
    if not retry:
        run.candidates_count = run.generated_count = 0
        run.error = ""
    db.commit()
    return run, stamp, retry


def _owns_daily(db: Session, key: str, stamp: str) -> bool:
    current = db.query(Kv.value).filter_by(key=f"pipeline_start:{key}").with_for_update().scalar()
    if current == stamp:
        return True
    db.rollback()
    return False


def _prepare_daily(db: Session, run: PipelineRun, key: str, stamp: str, settings: Any) -> tuple[list[dict], str, bool]:
    """返回本批可推送稿件、脱敏说明、是否正常完成（含正常空批次）。"""
    failed: list[_Failure] = []
    problem = "上游采集异常，未执行生成"
    try:
        report: list[dict] = []
        hot_items = fetch_and_store(db, settings, report=report)
        if not hot_items and any(source.get("status") == "failed" for source in report):
            return [], _summary(0, [], problem), False
        problem = "候选准备异常，未执行生成"
        topics = model_settings.topics_count(db)
        candidates = _compose_daily_candidates(db, [h.to_dict() for h in hot_items], settings, count=topics)
        if not _owns_daily(db, key, stamp):
            return [], "", False
        count = run.candidates_count = len(candidates)
        db.commit()
        if not count:
            return [], _summary(0, [], "无候选，未执行生成"), True

        problem = "生成过程异常，执行结果待核对"
        generated, failed = _generate_candidates(db, candidates, settings)
        if not _owns_daily(db, key, stamp):
            return [], "", False
        rows = [TopicCandidate(
            run_date=key, title=c["title"], platform=c.get("platform", ""),
            score=c.get("score", 0), slot=c.get("slot", ""), reason=c.get("reason", ""),
            draft_id=draft_id,
        ) for c, draft_id in generated]
        db.add_all(rows)
        db.flush()
        items = _daily_items(db, key, [row.id for row in rows])
        eligible = {item["draft_id"] for item in items}
        for (candidate, draft_id), row in zip(generated, rows):
            if draft_id not in eligible:
                failed.append(_Failure(candidates.index(candidate) + 1, "待审", "稿件已变更或不可用"))
                db.delete(row)
        run.generated_count = len(items)
        db.commit()
        if not items:
            return [], _summary(count, failed, "本次没有合格稿"), False
        summary = _summary(count, failed, f"{len(failed)} 篇生成失败，已保留 {len(items)} 篇") if failed else ""
        return items, summary, True
    except Exception:
        db.rollback()
        return [], _summary(run.candidates_count, failed, problem), False


def _dispatch_daily(db: Session, key: str, stamp: str, settings: Any, summary: str,
                    retry: dict) -> tuple[str, dict]:
    """逐类取回已验证的原稿快照。已受理和结果不明均不进入重试队列。"""
    notes: list[str] = []
    unresolved = list(retry.get("unresolved", []))
    pending: dict = {}

    def record(kind: str, label: str, mail: MailResult, target: int = 1) -> None:
        if mail.status == "unknown":
            unresolved.append(mail.note(label))
        else:
            notes.append(mail.note(label))
        if mail.status in ("failed", "skipped"):
            pending[kind] = target

    plan = retry.get("plan")
    if not plan:
        record("status", "状态", daily_mail(db, key, "status", lambda: send_daily_status(summary, key, settings)))
    else:
        def verified(session: Session, *, lock: bool = False) -> list[dict]:
            originals = _daily_items(session, key, [ref[0] for ref in plan["refs"]], lock=lock)
            notified = session.get(Kv, f"daily_best_notified:{key}", populate_existing=True)
            if (notified and notified.value != str(plan["best"])) or (not notified and plan["stamp"] != stamp):
                return []
            return originals if _batch_plan(originals, plan["stamp"], plan["best"], summary) == plan else []

        def current(session: Session) -> bool:
            # 此时已拿到回执行锁。对照当前数据库中的原批，而非准备邮件时的 ORM 缓存。
            batch = session.get(Kv, f"daily_mail_batch:{key}", populate_existing=True)
            return bool(batch and json_dict(batch.value) == plan and verified(session, lock=True))

        stopped = "原批次稿件变更或不可用，已停止补发，请核对"
        if "digest" in retry:
            items = verified(db)
            if not items:
                return "；".join(filter(None, [*unresolved, stopped])), {}
            db.commit()
            record("digest", "摘要", daily_mail(db, key, "digest", lambda: send_daily_digest(items, key, settings),
                                                batch=plan["stamp"], verify=current))
        if "best" in retry:
            try:
                if not _owns_daily(db, key, stamp):
                    return "", {}
                items = verified(db)
                if not items:
                    return "；".join(filter(None, [*unresolved, *notes, stopped])), {}
                db.commit()
                choices = [item for item in items if item["draft_id"] == plan["best"]]
                best = push_daily_best(db, key, settings, choices, batch=plan["stamp"], verify=current)
                if best:
                    record("best", "今日最佳", best["mail"], best["draft_id"])
            except Exception:
                db.rollback()
                unresolved.append("今日最佳推送异常，请核对回执")
    if pending:
        pending.update(summary=summary, unresolved=unresolved)
    return "；".join(filter(None, [summary, *unresolved, *notes]))[:2000], pending


def run_daily_pipeline(db: Session, force: bool = False, settings: Any = None,
                       *, scheduled: bool = False) -> PipelineRun:
    """仅本轮合格稿进入常规推送。已完成批次普通重入仅补明确可重试的类别。"""
    settings = settings or get_settings()
    key = today_key()
    stamp = ""
    try:
        run, stamp, retry = _claim_daily(db, key, force, scheduled)
        if not stamp:
            return run
        if retry:
            summary, done = retry["summary"], True
        else:
            items, summary, done = _prepare_daily(db, run, key, stamp, settings)
            if items:
                best = items[_pick_daily_best_index(db, items)]["draft_id"]
                plan = _batch_plan(items, stamp, best, summary)
                retry = {"plan": plan, "digest": 1, "best": best}
                if not _owns_daily(db, key, stamp):
                    return run
                db.add(Kv(key=f"daily_mail_batch:{key}", value=json.dumps(plan, ensure_ascii=False)))
                for kind in plan["kinds"]:
                    ledger = {"batch": stamp, "state": "new", "history": []}
                    db.add(Kv(key=f"daily_mail:{key}:{kind}", value=json.dumps(ledger)))
                db.commit()
        if not _owns_daily(db, key, stamp):
            return run
        db.commit()
        note, pending = _dispatch_daily(db, key, stamp, settings, summary, retry)
        if not _owns_daily(db, key, stamp):
            return run
        retry_key = f"daily_mail_retry:{key}"
        if done and pending:
            db.merge(Kv(key=retry_key, value=json.dumps(pending, ensure_ascii=False)))
        else:
            db.query(Kv).filter_by(key=retry_key).delete()
        run.status = "done" if done else "failed"
        run.error = note
        db.commit()
    except PipelineError:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        message = "流水线状态写入异常，请核对执行记录及邮件回执"
        if stamp:
            try:
                if _owns_daily(db, key, stamp):
                    db.query(PipelineRun).filter_by(run_date=key, status="running").update(
                        {"status": "failed", "error": message},
                    )
                    db.commit()
            except Exception:
                db.rollback()
        raise PipelineError(message) from None
    if not done:
        log.warning("每日流水线失败（run_date=%s）：%s", key, note)
        raise PipelineError(f"每日流水线失败：{note[:300]}")
    return run

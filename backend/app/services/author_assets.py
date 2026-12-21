"""作者内容资产的提取、原文校验、去重、检索与学习（R-263）。"""

from __future__ import annotations

from contextvars import copy_context

import hashlib
import json
import math
import re
from collections import Counter
from typing import Any, Iterable

from sqlalchemy import or_
from sqlalchemy.orm import Session, contains_eager, selectinload

from ..core.retrieval import TfidfIndex, tokenize
from ..core.timeutil import now as _app_now
from ..models.author_generation import AuthorAsset
from ..models.platform import Creator, CreatorAccount, PlatformPost
from ..models.video import Transcript, Video
from . import llm_router
from .generation_validators import json_dict, json_list
from .prompt_service import get_prompt
from .script_references import reference_topics

ASSET_KINDS = {"fact", "viewpoint", "experience", "structure", "expression"}
TOPIC_KINDS = {"fact", "viewpoint", "experience"}

AUTHOR_ASSET_EXTRACT_SYSTEM = """你在整理一位作者自己的口播内容资产，不是在创作。
只能提取原文明确存在的信息，不得补充时间、数字、人物、结果、因果或适用条件。
资产类型：fact=作者稳定事实；viewpoint=带理由和边界的观点；experience=目标/行动/结果明确或不明的真实经历；
structure=开头承诺/推进/转折/收尾方式；expression=句长节奏/称呼/比喻/情绪变化。
每条资产必须原子化、保留成立条件，并附原文逐字 quote；structure/expression 聚合资产至少引用两篇不同 video_id。
只输出 JSON：{"assets":[{"asset_kind":"fact|viewpoint|experience|structure|expression","content":"一条资产",
"context":{"topic":"议题","conditions":"适用条件","limitations":"边界或未知项"},
"evidence":[{"video_id":123,"quote":"与对应视频原文逐字一致的连续片段"}]}]}。
没有可靠资产就返回空数组，绝不能编造。"""


def transcript_text(video: Video) -> str:
    transcript = video.transcript
    if transcript is None:
        return ""
    return (transcript.corrected_text or "").strip() or (transcript.transcript_text or "").strip()


def source_videos(
    db: Session, creator_id: int, ids: Iterable[int] | None = None, *, lock: bool = False, published: bool = True,
) -> list[Video]:
    """一次读取作品及其有效转写。写回时一起锁定，避免使用模型调用前的旧文本。"""
    query = (db.query(Video).join(Transcript).options(contains_eager(Video.transcript))
             .filter(Video.creator_id == creator_id, Video.is_ad.is_(False), Transcript.asr_provider != "mock"))
    if ids is not None:
        query = query.filter(Video.id.in_(list(ids)))
    if published:
        linked = (db.query(PlatformPost.local_video_id).join(CreatorAccount)
                  .filter(CreatorAccount.creator_id == creator_id, CreatorAccount.enabled.is_(True), CreatorAccount.deleted_at.is_(None),
                          PlatformPost.is_ad.is_(False)))
        query = query.filter(or_(Video.status == "published", Video.published_at.isnot(None), Video.id.in_(linked)))
    if lock:
        query = query.with_for_update()
    return [v for v in query.order_by(Video.id).populate_existing().all() if transcript_text(v)]


def content_hash(creator_id: int, asset_kind: str, content: str) -> str:
    normalized = re.sub(r"\s+", "", content or "").lower()
    return hashlib.sha256(f"{creator_id}:{asset_kind}:{normalized}".encode("utf-8")).hexdigest()


def _transcript_map(videos: Iterable[Video]) -> dict[int, tuple[Transcript, str]]:
    return {
        video.id: (video.transcript, transcript_text(video))
        for video in videos
        if video.transcript is not None and video.transcript.asr_provider != "mock" and transcript_text(video)
    }


def resolve_evidence(
    raw: Any,
    transcripts: dict[int, tuple[Transcript, str]],
) -> list[dict[str, Any]]:
    resolved: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return resolved
    for item in raw:
        if not isinstance(item, dict):
            continue
        video_id = item.get("video_id")
        if isinstance(video_id, str) and video_id.isdecimal() and len(video_id) < 20:
            video_id = int(video_id)
        if type(video_id) is not int or not isinstance(item.get("quote"), str):
            continue
        pair = transcripts.get(video_id)
        quote = str(item.get("quote") or "").strip()
        if pair is None or not quote:
            continue
        transcript, text = pair
        if "transcript_id" in item and (type(item["transcript_id"]) is not int or item["transcript_id"] != transcript.id):
            continue
        start, end = item.get("start_char"), item.get("end_char")
        if not (type(start) is int and type(end) is int and 0 <= start < end <= len(text) and text[start:end] == quote):
            start = text.find(quote)
            if start < 0 or text.find(quote, start + 1) >= 0:
                continue
        resolved.append(
            {
                "video_id": video_id,
                "transcript_id": transcript.id,
                "start_char": start,
                "end_char": start + len(quote),
                "quote": quote,
            }
        )
    return resolved


def validate_asset_evidence(db: Session, asset: AuthorAsset) -> bool:
    refs = json_list(asset.evidence_refs)
    if not refs:
        return False
    video_refs = [ref for ref in refs if isinstance(ref, dict) and ref.get("video_id")]
    other_refs = [ref for ref in refs if ref not in video_refs]
    video_ids = [ref["video_id"] for ref in video_refs if type(ref["video_id"]) is int]
    rows = source_videos(db, asset.creator_id, video_ids, published=False) if video_ids else []
    transcripts = _transcript_map(rows)
    if len(resolve_evidence(video_refs, transcripts)) != len(video_refs):
        return False
    from ..models.author_generation import GenerationRun
    from ..models.draft import Draft
    from ..models.draft_version import DraftVersion

    for ref in other_refs:
        if not isinstance(ref, dict):
            return False
        quote = str(ref.get("quote") or "")
        if ref.get("draft_id"):
            draft = db.get(Draft, int(ref["draft_id"]))
            version = db.get(DraftVersion, int(ref.get("version_id") or 0)) if ref.get("version_id") else None
            if ref.get("version_id") and (not version or version.draft_id != ref["draft_id"]):
                return False
            text = version.script if version is not None else draft.script if draft is not None else ""
            if draft is None or draft.creator_id != asset.creator_id or not quote or quote not in text:
                return False
        elif ref.get("run_id"):
            run = db.get(GenerationRun, int(ref["run_id"]))
            if run is None or run.creator_id != asset.creator_id or not quote:
                return False
            if quote not in run.topic + "\n" + run.input_context:
                return False
        else:
            return False
    return True


def upsert_asset(
    db: Session,
    *,
    creator_id: int,
    asset_kind: str,
    source_kind: str,
    source_id: str,
    content: str,
    context: dict[str, Any],
    evidence_refs: list[dict[str, Any]],
    status: str,
    quality_score: float,
) -> AuthorAsset:
    digest = content_hash(creator_id, asset_kind, content)
    row = (
        db.query(AuthorAsset)
        .filter(
            AuthorAsset.creator_id == creator_id,
            AuthorAsset.asset_kind == asset_kind,
            AuthorAsset.content_hash == digest,
        )
        .with_for_update()
        .populate_existing()
        .first()
    )
    if row is not None and row.status == "archived":
        return row
    if row is None:
        row = AuthorAsset(
            creator_id=creator_id,
            asset_kind=asset_kind,
            source_kind=source_kind,
            source_id=source_id,
            content=content.strip(),
            content_hash=digest,
        )
        db.add(row)
    old_refs = json_list(row.evidence_refs)
    merged = old_refs + [ref for ref in evidence_refs if ref not in old_refs]
    recovery = json_dict(row.context_json).get("recovery")
    row.context_json = json.dumps({**context, **({"recovery": recovery} if recovery else {})}, ensure_ascii=False)
    row.evidence_refs = json.dumps(merged, ensure_ascii=False)
    row.quality_score = max(float(row.quality_score or 0), quality_score)
    row.status = status if row.status != "active" or status == "archived" else "active"
    row.updated_at = _app_now()
    return row


def covered_video_ids(db: Session, creator_id: int, videos: list[Video]) -> set[int]:
    transcripts = _transcript_map(videos)
    rows = db.query(AuthorAsset).filter(
        AuthorAsset.creator_id == creator_id, AuthorAsset.status == "active", AuthorAsset.asset_kind.in_(TOPIC_KINDS),
    ).populate_existing()
    covered: set[int] = set()
    for asset in rows:
        refs = json_list(asset.evidence_refs)
        checked = resolve_evidence(refs, transcripts)
        if not checked:
            continue
        if len(checked) != len(refs) and not validate_asset_evidence(db, asset):
            continue
        covered.update(ref["video_id"] for ref in checked)
    return covered


def _clean_video_refs(db: Session, creator_id: int, video: Video) -> None:
    """成功提取后只处理本篇机器引用，保留未重新抽中的有效原话及其它篇。"""
    transcripts = _transcript_map([video])
    rows = db.query(AuthorAsset).filter(
        AuthorAsset.creator_id == creator_id, AuthorAsset.source_kind.in_(["asr", "published"]),
        AuthorAsset.status.in_(["candidate", "active"]),
    ).order_by(AuthorAsset.id).with_for_update().populate_existing().all()
    for row in rows:
        old = json_list(row.evidence_refs)
        kept: list[Any] = []
        for ref in old:
            if isinstance(ref, dict) and ref.get("video_id") == video.id:
                kept.extend(r for r in resolve_evidence([ref], transcripts) if r not in kept)
            else:
                kept.append(ref)
        if kept != old:
            row.evidence_refs = json.dumps(kept, ensure_ascii=False)
            if not kept:
                row.status = "superseded"


def _source_snapshot(videos: list[Video]) -> dict[int, tuple[Any, ...]]:
    return {v.id: (v.creator_id, v.title, v.status, v.transcript.id, transcript_text(v))
            for v in videos if v.transcript}


def extract_assets_from_videos(
    db: Session,
    videos: list[Video],
    *,
    llm: Any | None = None,
    aggregate: bool = False,
    published_only: bool = False,
) -> dict[str, int]:
    stats = {"created": 0, "rejected": 0}
    usable = [v for v in videos if not v.is_ad and v.transcript and v.transcript.asr_provider != "mock" and transcript_text(v)]
    if not usable:
        return stats
    creator_id = usable[0].creator_id
    if not creator_id or any(v.creator_id != creator_id for v in usable):
        raise ValueError("素材来源不属于同一作者")
    if not db.query(Creator.id).filter(Creator.id == creator_id, Creator.kind == "owner").first():
        raise ValueError("素材来源不属于主博主")
    before = _source_snapshot(usable)
    client = llm or llm_router.primary_llm(db, "persona_updates")
    system = get_prompt("author_asset_extract", db)
    source = "\n\n".join(f"【video_id={v.id}｜标题={v.title or '无题'}】\n{transcript_text(v)}" for v in usable)
    db.commit()  # 等待模型时不占事务，写入前重新读取并锁定实际引用的来源。
    data = client.chat_json(
        [
            {"role": "system", "content": system},
            {
                "role": "user",
                "content": ("请聚合多篇资产，结构与表达必须引用至少两篇。" if aggregate else "请逐篇提取这篇原文的资产。")
                + "\n\n"
                + source,
            },
        ],
        temperature=0.2,
        max_tokens=8000,
        require=(),
    )
    items = data.get("assets") if isinstance(data, dict) else None
    if not isinstance(items, list) or not items:
        return stats
    try:
        owner = db.query(Creator.id).filter(Creator.id == creator_id, Creator.kind == "owner").with_for_update().first()
        current = source_videos(db, creator_id, before, lock=True, published=published_only)
        if not owner or before != _source_snapshot(current):
            raise ValueError("作者或转写来源已变化，请重新提取")
        transcripts = _transcript_map(current)
        published = published_only or all(video.status == "published" for video in current)
        for item in items:
            if not isinstance(item, dict):
                stats["rejected"] += 1
                continue
            kind = str(item.get("asset_kind") or "").strip()
            content = item.get("content")
            evidence = item.get("evidence")
            refs = resolve_evidence(evidence, transcripts)
            if (
                kind not in ASSET_KINDS or not isinstance(content, str) or not content.strip()
                or not refs or not isinstance(evidence, list) or len(refs) != len(evidence)
                or (aggregate and kind not in TOPIC_KINDS and len({ref["video_id"] for ref in refs}) < 2)
            ):
                stats["rejected"] += 1
                continue
            context = item.get("context")
            row = upsert_asset(
                db, creator_id=creator_id, asset_kind=kind, source_kind="published" if published else "asr",
                source_id=f"video:{current[0].id}" if len(current) == 1 else "", content=content,
                context=context if isinstance(context, dict) else {}, evidence_refs=refs,
                status="active" if kind in TOPIC_KINDS or aggregate else "candidate",
                quality_score=1.0 if published or len(refs) > 1 else 0.8,
            )
            stats["rejected" if row.status == "archived" else "created"] += 1
            db.flush()
        if not stats["created"]:
            db.rollback()
            return stats
        if len(current) == 1 and not aggregate:
            _clean_video_refs(db, creator_id, current[0])
        db.commit()
    except Exception:
        db.rollback()
        raise
    return stats


def rebuild_author_assets(
    db: Session,
    creator_id: int,
    *,
    llm: Any | None = None,
    progress: Any | None = None,
) -> dict[str, Any]:
    from concurrent.futures import ThreadPoolExecutor, as_completed

    ids = [v.id for v in source_videos(db, creator_id)]
    bind = db.get_bind()
    db.commit()
    report: dict[str, Any] = {"total": len(ids), "succeeded": 0, "failed": 0, "retained": 0, "rejected": 0, "errors": []}
    failed: set[int] = set()

    def _one(video_id: int) -> dict[str, int]:
        with Session(bind, autoflush=False) as session:
            videos = source_videos(session, creator_id, [video_id])
            if not videos:
                raise ValueError("视频来源已变化")
            return extract_assets_from_videos(session, videos, llm=llm, published_only=True)

    # PostgreSQL 以作者行锁串行合并相同素材。SQLite 不支持行锁，逐篇执行。
    workers = 1 if bind.dialect.name == "sqlite" else 4
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="author-assets") as executor:
        futures = {executor.submit(copy_context().run, _one, id_): id_ for id_ in ids}
        for index, future in enumerate(as_completed(futures), 1):
            video_id = futures[future]
            if progress:
                progress(index, len(ids), f"已完成 {index}/{len(ids)} 篇 ASR")
            try:
                result = future.result()
                report["rejected"] += result["rejected"]
                if not result["created"]:
                    raise ValueError("没有提取到可核实的新素材")
                report["succeeded"] += 1
            except Exception as exc:  # noqa: BLE001 单篇失败不丢其它篇，报告必须留痕
                failed.add(video_id)
                report["errors"].append({"video_id": video_id, "error": str(exc)[:300]})
    report["failed"] = len(failed)
    videos = source_videos(db, creator_id, ids)
    report["retained"] = len(covered_video_ids(db, creator_id, videos) & failed)
    succeeded = [v for v in videos if v.id not in failed]
    if len(succeeded) >= 2:
        try:
            result = extract_assets_from_videos(db, succeeded[:12], llm=llm, aggregate=True, published_only=True)
            report["rejected"] += result["rejected"]
            if not result["created"]:
                raise ValueError("未提取到可核实的聚合素材")
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            report["errors"].append({"aggregate": True, "error": str(exc)[:300]})
    style_count = db.query(AuthorAsset).filter(
        AuthorAsset.creator_id == creator_id,
        AuthorAsset.asset_kind.in_(["structure", "expression"]),
        AuthorAsset.status == "active",
    ).count()
    if not style_count and len(succeeded) >= 2:
        try:
            build_programmatic_style_assets(db, creator_id, source_videos(db, creator_id, set(ids) - failed, lock=True))
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            report["errors"].append({"aggregate": True, "error": str(exc)[:300]})
    counts: dict[str, int] = {}
    for kind, status in (
        db.query(AuthorAsset.asset_kind, AuthorAsset.status)
        .filter(AuthorAsset.creator_id == creator_id)
        .all()
    ):
        key = f"{kind}:{status}"
        counts[key] = counts.get(key, 0) + 1
    report["counts"] = counts
    return report


def build_programmatic_style_assets(db: Session, creator_id: int, videos: list[Video]) -> int:
    """用真实样本统计补结构/表达，避免模型聚合失败导致两类资产长期为空。"""
    from ..core.style_profile import build_style_profile

    usable = [video for video in videos if video.creator_id == creator_id and not video.is_ad and transcript_text(video)]
    if len(usable) < 2:
        return 0

    def evidence(video: Video, quote: str) -> dict[str, Any]:
        transcript = video.transcript
        assert transcript is not None
        text = transcript_text(video)
        start = text.index(quote)
        return {
            "video_id": video.id,
            "transcript_id": transcript.id,
            "start_char": start,
            "end_char": start + len(quote),
            "quote": quote,
        }

    from ..core.style_profile import sentence_spans

    texts = [transcript_text(v) for v in usable]
    bounds = [sentence_spans(text) for text in texts]
    if not all(bounds):
        return 0
    openings = [text[slice(*spans[0])] for text, spans in zip(texts, bounds)]
    endings = [
        [sentence.strip() for sentence in re.split(r"[。！？!?…\n]+", transcript_text(video)) if sentence.strip()][-1]
        for video in usable
    ]
    question_count = sum(1 for text in openings if re.search(r"[？?]", text))
    action_count = sum(
        1 for text in endings if re.search(r"先|把|去|别|不要|可以|应该|记得|直接|行动|试|做", text)
    )
    structure_refs = [evidence(video, quote) for video, quote in zip(usable[:2], openings[:2])]
    structure_refs += [evidence(video, quote) for video, quote in zip(usable[-2:], endings[-2:])]
    upsert_asset(
        db,
        creator_id=creator_id,
        asset_kind="structure",
        source_kind="published" if all(video.status == "published" for video in usable) else "asr",
        source_id="",
        content=(
            f"抽样 {len(usable)} 篇：{question_count} 篇以问句开场，{action_count} 篇以行动或建议收尾；"
            "主体按开场承诺→具体论证→结尾回扣组织，结构随主题变化，不设固定模板"
        ),
        context={"sample_size": len(usable), "generated_by": "programmatic_counts"},
        evidence_refs=structure_refs,
        status="active",
        quality_score=1.0,
    )
    profile = build_style_profile(texts)
    expression_refs = [evidence(video, opening) for video, opening in zip(usable[:2], openings[:2])]
    upsert_asset(
        db,
        creator_id=creator_id,
        asset_kind="expression",
        source_kind="published" if all(video.status == "published" for video in usable) else "asr",
        source_id="",
        content=(
            f"句子平均 {profile['avg_sent_len']} 字（中位 {profile['median_sent_len']}）；"
            f"问号句占比 {profile['question_ratio'] if profile['question_ratio'] is not None else '未知'}，"
            f"感叹句占比 {profile['exclaim_ratio'] if profile['exclaim_ratio'] is not None else '未知'}；"
            "高频词仅作节奏参考，不机械塞入口头禅"
        ),
        context={"sample_size": len(usable), "generated_by": "programmatic_counts", "top_phrases": profile.get("top_phrases") or []},
        evidence_refs=expression_refs,
        status="active",
        quality_score=1.0,
    )
    db.commit()
    return 2


def _cosine(query: str, document: str) -> float:
    left, right = Counter(tokenize(query)), Counter(tokenize(document))
    if not left or not right:
        return 0.0
    dot = sum(value * right.get(term, 0) for term, value in left.items())
    denominator = math.sqrt(sum(value * value for value in left.values())) * math.sqrt(
        sum(value * value for value in right.values())
    )
    return dot / denominator if denominator else 0.0


def retrieve_author_assets(
    db: Session, creator_id: int, topic: str, input_text: str = "", *,
    samples: list[dict[str, Any]] | None = None,
    focus: str | None = None,
    required_ids: set[int] | None = None,
) -> list[dict[str, Any]]:
    """先找相关材料再验证原文，检索不改变作者资产的时间和权重。"""
    rows = (db.query(AuthorAsset)
            .filter(AuthorAsset.creator_id == creator_id, AuthorAsset.status == "active")
            .order_by(AuthorAsset.id).all())
    query = focus if focus is not None else f"{topic}\n{input_text}".strip()
    required = required_ids or set()
    terms = reference_topics(focus) if focus is not None else set()
    windows = {s["video_id"]: s["quote"] for s in samples or [] if s.get("reason") == "相近处境的判断"}
    matched: dict[int, list[dict[str, Any]]] = {}
    topic_rows: list[AuthorAsset] = []
    docs: list[str] = []
    for asset in rows:
        if asset.asset_kind not in TOPIC_KINDS or asset.id in required:
            continue
        if focus is None:
            docs.append(asset.content + " " + asset.context_json)
        else:
            # 先查可引用原句，再排前六。摘要、附带材料和其他引文不能替原句证明切题。
            refs = [ref for ref in json_list(asset.evidence_refs)
                    if isinstance(ref, dict) and isinstance(ref.get("quote"), str)
                    and (any(term in ref["quote"].lower() for term in terms)
                         or (len(ref["quote"]) >= 8 and ref["quote"] in windows.get(ref.get("video_id"), "")))]
            if not refs:
                continue
            matched[asset.id] = refs
            docs.append("\n".join(ref["quote"] for ref in refs))
        topic_rows.append(asset)
    ranked: list[tuple[float, int, float, int, AuthorAsset]] = []
    search = query + " " + " ".join(windows.values()) if windows else query
    for hit in TfidfIndex().build(docs).search(search, top_k=40):
        i = int(hit["index"])
        asset = topic_rows[i]
        r = _cosine(query, docs[i])
        if focus is None and r < 0.08:
            continue
        evidence = matched.get(asset.id) or json_list(asset.evidence_refs)
        count = len({ref["video_id"] for ref in evidence if isinstance(ref, dict) and ref.get("video_id")})
        ranked.append((-r, -count, -asset.quality_score, asset.id, asset))

    selected: list[dict[str, Any]] = []

    def include(item: AuthorAsset, score: float, reason: str) -> None:
        selected.append({"id": item.id, "kind": item.asset_kind, "content": item.content,
                         "context": json_dict(item.context_json),
                         "evidence_refs": matched.get(item.id) or json_list(item.evidence_refs),
                         "score": round(score * 100, 3), "score_parts": {"reason": reason}})

    for asset in rows:
        if asset.id in required and validate_asset_evidence(db, asset):
            include(asset, 1.0, "指定角度或复核的原始依据")
    remaining = 6 - sum(item["kind"] in TOPIC_KINDS for item in selected)
    for neg_score, _, _, _, asset in sorted(ranked):
        if remaining <= 0:
            break
        if validate_asset_evidence(db, asset):
            include(asset, -neg_score, "主题与原文对应")
            remaining -= 1
    quotes = {x["video_id"]: x["quote"] for x in samples or []}
    counts: Counter[str] = Counter()
    for asset in rows:
        if asset.id in required or asset.asset_kind not in {"structure", "expression"} or counts[asset.asset_kind] >= 2:
            continue
        refs = json_list(asset.evidence_refs)
        if json_dict(asset.context_json).get("generated_by") == "programmatic_counts" or ("sample_size" in json_dict(asset.context_json) and not asset.source_id):
            continue
        if any(ref.get("quote") and ref["quote"] in quotes.get(ref.get("video_id"), "") for ref in refs):
            if validate_asset_evidence(db, asset):
                include(asset, 1.0, "结构或表达引用本次选中原话")
                counts[asset.asset_kind] += 1
    return selected


def public_asset(item: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in item.items() if key != "asset"}


def assets_prompt(selected: list[dict[str, Any]]) -> str:
    return json.dumps(
        [
            {
                "id": item["id"],
                "kind": item["kind"],
                "content": item["content"],
                "context": item["context"],
                "evidence": item["evidence_refs"],
            }
            for item in selected
        ],
        ensure_ascii=False,
    )


def author_asset_task(db: Session, payload: dict[str, Any], update: Any = None) -> dict[str, Any]:
    creator_id = int(payload.get("creator_id") or 0)
    video_id = int(payload.get("video_id") or 0)
    if not creator_id:
        raise ValueError("缺少作者资产所属主博主")
    if video_id:
        video = db.get(Video, video_id)
        if video is None or video.creator_id != creator_id or video.is_ad:
            return {"created": 0, "rejected": 0, "skipped": True}
        result = extract_assets_from_videos(db, [video])
        transcript_count = (
            db.query(Transcript)
            .join(Video, Video.id == Transcript.video_id)
            .filter(Video.creator_id == creator_id, Video.is_ad.is_(False))
            .count()
        )
        if transcript_count % 5 == 0:
            videos = (
                db.query(Video)
                .options(selectinload(Video.transcript))
                .filter(Video.creator_id == creator_id, Video.is_ad.is_(False))
                .order_by(Video.id.desc())
                .limit(12)
                .all()
            )
            extract_assets_from_videos(db, videos, aggregate=True)
        return result
    def progress(index: int, total: int, note: str) -> None:
        if update:
            update(max(1, int(index / max(total, 1) * 95)), note)
    report = rebuild_author_assets(db, creator_id, progress=progress)
    if not report["errors"]:
        from ..models.kv import Kv

        key = f"author_assets_rebuilt:{creator_id}"
        if db.get(Kv, key) is None:
            db.add(Kv(key=key, value=str(report["total"])))
        db.commit()
    if update:
        update(100, "作者内容资产整理完成")
    return report


__all__ = [
    "AUTHOR_ASSET_EXTRACT_SYSTEM",
    "author_asset_task",
    "assets_prompt",
    "build_programmatic_style_assets",
    "content_hash",
    "extract_assets_from_videos",
    "public_asset",
    "rebuild_author_assets",
    "resolve_evidence",
    "retrieve_author_assets",
    "transcript_text",
    "upsert_asset",
    "validate_asset_evidence",
]

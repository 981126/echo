"""普通生成的程序契约与质量门禁（R-263）。"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .script_duration import duration


class GenerationValidationError(ValueError):
    """模型候选不满足程序契约，可带原因进入针对修订。"""


def json_dict(raw: str | None) -> dict[str, Any]:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def json_list(raw: str | None) -> list[Any]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def script_hash(script: str) -> str:
    return hashlib.sha256((script or "").encode("utf-8")).hexdigest()


def content_hash(title: str | None, cover: str | None, script: str | None) -> str:
    return script_hash(json.dumps([title or "", cover or "", script or ""], ensure_ascii=False))


def draft_hash(draft: Any) -> str:
    return content_hash(draft.title, draft.cover_text, draft.script)


def invalidate_changed_quality(draft: Any) -> None:
    quality = json_dict(draft.quality)
    if quality.get("content_hash") and quality["content_hash"] != draft_hash(draft):
        quality.update(passed=False, quality_passed=False, changed=True)
        quality.pop("duration", None)
        draft.quality = json.dumps(quality, ensure_ascii=False)


def _text(value: Any) -> str:
    return str(value or "").strip()


def _score(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise GenerationValidationError("角度评分必须是数字") from exc
    if not 0 <= number <= 25:
        raise GenerationValidationError("角度单项评分必须在 0～25 之间")
    return number


def validate_angles(
    raw: Any,
    *,
    asset_ids: set[int],
    asset_kinds: dict[int, str],
    online_source_ids: set[str],
    supplement: str = "",
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    if not isinstance(raw, dict) or not isinstance(raw.get("angles"), list):
        raise GenerationValidationError("角度结果缺少 angles 数组")
    accepted: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    promises: set[str] = set()
    for index, item in enumerate(raw["angles"][:3], 1):
        if not isinstance(item, dict):
            continue
        angle = dict(item)
        angle["angle_id"] = _text(angle.get("angle_id")) or f"a{index}"
        reasons: list[str] = []
        for field in ("title", "audience", "promise", "hook"):
            if not _text(angle.get(field)):
                reasons.append(f"缺少 {field}")
        if not isinstance(angle.get("reasoning"), list) or not angle["reasoning"]:
            reasons.append("缺少推理步骤")
        promise_key = re.sub(r"\s+", "", _text(angle.get("promise")))
        if promise_key and promise_key in promises:
            reasons.append("与其他角度核心承诺重复")
        try:
            scores = {
                key: _score(angle.get(key))
                for key in ("author_fit", "evidence_fit", "audience_value", "distinctiveness")
            }
        except GenerationValidationError as exc:
            reasons.append(str(exc))
            scores = {}
        total = sum(scores.values())
        if scores and total < 65:
            reasons.append(f"总分 {total:g} 低于 65")
        required = angle.get("required_asset_ids")
        if not isinstance(required, list):
            reasons.append("required_asset_ids 必须是数组")
            required = []
        try:
            required_ids = {int(value) for value in required}
        except (TypeError, ValueError):
            required_ids = set()
            reasons.append("资产 ID 不是整数")
        if not required_ids.issubset(asset_ids):
            reasons.append("引用了未选中或不属于当前作者的资产")
        external_ids = {_text(value) for value in angle.get("external_source_ids") or []}
        if not external_ids.issubset(online_source_ids):
            reasons.append("引用了不存在的外部来源")
        claim_type = _text(angle.get("claim_type")) or "inference"
        if claim_type not in {"author_experience", "external_fact", "inference", "opinion"}:
            reasons.append("未知角度主张类型")
        if claim_type == "author_experience" and not supplement and not any(
            asset_kinds.get(asset_id) == "experience" for asset_id in required_ids
        ):
            reasons.append("个人经历角度没有作者经历资产")
        if claim_type == "external_fact" and not required_ids and not external_ids:
            reasons.append("事实角度没有证据")
        angle["claim_type"] = claim_type
        angle["required_asset_ids"] = sorted(required_ids)
        angle["external_source_ids"] = sorted(external_ids)
        angle["total_score"] = total
        if reasons:
            rejected.append({**angle, "reject_reasons": reasons})
            continue
        promises.add(promise_key)
        accepted.append(angle)
    questions = [_text(value) for value in raw.get("questions") or [] if _text(value)][:3]
    return accepted, rejected, questions


def validate_blueprint(
    raw: Any,
    *,
    angle: dict[str, Any],
    asset_ids: set[int],
    online_source_ids: set[str],
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise GenerationValidationError("蓝图不是 JSON 对象")
    problems: list[str] = []
    for field in ("goal", "audience", "core_promise", "ending"):
        if not _text(raw.get(field)):
            problems.append(f"缺少 {field}")
    if angle.get("promise") and _text(raw.get("core_promise")) != _text(angle.get("promise")):
        problems.append("核心承诺与选中角度不一致")
    hook = raw.get("hook")
    if not isinstance(hook, dict) or not _text(hook.get("text")) or not _text(hook.get("payoff")):
        problems.append("开头及兑现位置不能为空")
    steps = raw.get("reasoning_steps")
    if not isinstance(steps, list) or not steps:
        problems.append("推理步骤不能为空")
        steps = []
    valid_types = {"author_experience", "external_fact", "inference", "opinion"}
    for step in steps:
        if not isinstance(step, dict):
            problems.append("推理步骤格式错误")
            continue
        if not _text(step.get("claim")) or not _text(step.get("inference")):
            problems.append("推理步骤缺少结论或证据关系")
        claim_type = _claim_type(step.get("claim_type"))
        step["claim_type"] = claim_type
        if claim_type not in valid_types:
            problems.append("推理步骤主张类型错误")
        ids = step.get("evidence_ids")
        if (ids is None or (isinstance(ids, list) and not ids)) and claim_type in {"inference", "opinion"}:
            ids = ["input:topic"] if claim_type == "inference" else []
        elif not isinstance(ids, list):
            problems.append("推理步骤 evidence_ids 必须是数组")
            ids = []
        step["evidence_ids"] = ids
        if any(type(value) not in (int, str) for value in ids):
            problems.append("证据 ID 只能是整数或字符串")
        numeric_ids = {value for value in ids if type(value) is int}
        external_ids = {_text(value) for value in ids if isinstance(value, str)}
        if not numeric_ids.issubset(asset_ids) or not external_ids.issubset(online_source_ids | {"input:topic"}):
            problems.append("推理步骤引用未知证据")
        if claim_type in {"author_experience", "external_fact"} and not ids:
            problems.append("事实或经历步骤没有证据")
        if claim_type == "inference" and not _text(step.get("limitations")):
            problems.append("推论步骤缺少边界或反例")
    actions = raw.get("actions")
    if not isinstance(actions, list):
        problems.append("actions 必须是数组")
        actions = []
    for action in actions:
        if not isinstance(action, dict) or any(
            not _text(action.get(field)) for field in ("precondition", "action", "expected_result")
        ):
            problems.append("每条建议必须包含前提、行动和不超证据的预期结果")
    if problems:
        raise GenerationValidationError("；".join(dict.fromkeys(problems)))
    return raw


_ARABIC_NUMBER = re.compile(r"(?<![A-Za-z0-9])\d+(?:,\d{3})*(?:\.\d+)?\s*(?:%|％|元|块|米|公里|岁|年|月|日|天|次|个|条|篇|倍|小时|分钟|秒|人|台|步|分)?")
_CHINESE_NUMBER = re.compile(
    r"[零一二三四五六七八九十百千万亿两]{2,}\s*(?:%|％|元|块|米|公里|岁|年|月|日|天|次|个|条|篇|倍|小时|分钟|秒|人|台|步|分)?"
)
_MEASURED_CHANGE = re.compile(
    r"([一二三四五六七八九两](?:趟|次|天|小时|分钟|秒|件|单|人|元|倍))"
    r"[，, ]*(?:降|减|缩短|提升|增|涨|变|压缩|提高)(?:低|少|加)?[到成至]"
    r"([一二三四五六七八九两](?:趟|次|天|小时|分钟|秒|件|单|人|元|倍))"
)


_VAGUE_QUANTITIES = {"一个", "两个", "几个", "一两个", "两三个"}
_SPOKEN_IDIOMS = re.compile(
    r"十有八九|(?<![零一二三四五六七八九十百千万亿两0-9])"
    r"(?:万一|千万(?=别|不|要|得|记|注|当心|小心|莫)|一两(?=句|件|回|下|个|种|点|招))"
)


def extract_numbers(text: str) -> list[str]:
    text = _SPOKEN_IDIOMS.sub(" ", text or "")
    values = _ARABIC_NUMBER.findall(text) + _CHINESE_NUMBER.findall(text)
    values += re.findall(r"(?<![零一二三四五六七八九十百千万亿两])[二三四五六七八九十两]遍", text)
    values.extend(value for pair in _MEASURED_CHANGE.findall(text) for value in pair)
    normalized = [re.sub(r"\s+", "", value) for value in values]
    return list(dict.fromkeys(value for value in normalized if value not in _VAGUE_QUANTITIES))


def _calculation_numbers(text: str) -> set[str]:
    allowed: set[str] = set()
    for left, operator, right in re.findall(r"(\d+(?:\.\d+)?)\s*([+\-*/×÷])\s*(\d+(?:\.\d+)?)", text or ""):
        a, b = float(left), float(right)
        if operator == "+":
            result = a + b
        elif operator == "-":
            result = a - b
        elif operator in {"*", "×"}:
            result = a * b
        elif b:
            result = a / b
        else:
            continue
        allowed.update({left, right})
        allowed.add(str(int(result) if result.is_integer() else round(result, 6)))
    return allowed


def _number_key(value: str) -> str:
    normalized = value.replace(",", "").replace(" ", "").replace("％", "%")
    return re.sub(r"(?:人民币|块钱|块)$", "元", normalized)


_CLAIM_TYPE_ALIASES = {
    "experience": "author_experience",
    "personal_experience": "author_experience",
    "author_experiences": "author_experience",
    "fact": "external_fact",
    "factual": "external_fact",
    "external_facts": "external_fact",
    "analysis": "inference",
    "reasoning": "inference",
    "deduction": "inference",
    "personal_opinion": "opinion",
    "author_opinion": "opinion",
    "viewpoint": "opinion",
}


def _claim_type(value: Any) -> str:
    raw = _text(value)
    return _CLAIM_TYPE_ALIASES.get(raw, raw)


def matches_experience(text: str, quotes: list[str]) -> bool:
    """完整经历须能逐字回源，不能剪掉句内的否定、金额或前提。"""
    def normalized(raw: str) -> str:
        return re.sub(r'[\s。！？!?…，,；;“”「」"]', "", raw)

    target = normalized(text)
    return bool(target and any(
        target == normalized(sentence)
        for quote in quotes for sentence in re.split(r"[。！？!?…\n]", quote)
    ))


# 仅限明确假设或请观众录音试说且引号成对的台词。数字和主动声明的经历仍用全文逐条核实。
_AUDIENCE_EXAMPLE = re.compile(
    r"(?:(?:假设|假如|比如|比方说)(?:你[^我“”「」\n]{0,80}|[^我“”「」\n。]{1,20}“[^我“”\n。]{1,20}”[，, ]*)"
    r"(?:你(?:可以|就|不妨)?(?:这么|这样)?(?:说|讲|回答)|(?:那几句|这句话|你)就?换成)"
    r"|(?:你(?:现在|先)?|请|(?:^|[。！？，\n])先)打开(?:手机)?录音[，, ]*(?:只|试着)?说一句)"
    r"[：:，, ]*(?:“[^“”\n]{1,180}”|「[^「」\n]{1,180}」)"
)


def validate_claims(
    draft: dict[str, Any],
    *,
    asset_kinds: dict[int, str],
    online_source_ids: set[str],
    evidence_text: str,
    supplement: str = "",
    experience_quotes: dict[int, list[str]] | None = None,
) -> None:
    script = _text(draft.get("script"))
    if not script:
        raise GenerationValidationError("正文为空")
    claims = draft.get("claims")
    if not isinstance(claims, list):
        raise GenerationValidationError("正文缺少 claims 数组")
    problems: list[str] = []
    for claim in claims:
        if not isinstance(claim, dict):
            problems.append("主张格式错误")
            continue
        text = _text(claim.get("text"))
        claim_type = _claim_type(claim.get("type"))
        claim["type"] = claim_type
        ids = claim.get("evidence_ids")
        field = claim.get("field", "script")
        if field not in ("script", "title", "cover_text") or not text or text not in _text(draft.get(field)):
            problems.append("主张必须逐字出现在指定的正文、标题或封面中")
        if (ids is None or (isinstance(ids, list) and not ids)) and claim_type in {"inference", "opinion"}:
            ids = ["input:topic"] if claim_type == "inference" else []
        elif not isinstance(ids, list):
            problems.append("主张 evidence_ids 必须是数组")
            ids = []
        claim["evidence_ids"] = ids
        if any(type(value) not in (int, str) for value in ids):
            problems.append("证据 ID 只能是整数或字符串")
        numeric_ids = {value for value in ids if type(value) is int}
        external_ids = {_text(value) for value in ids if isinstance(value, str)}
        if claim_type == "author_experience":
            if not numeric_ids and not ("input:topic" in external_ids and matches_experience(text, [supplement])):
                problems.append("作者经历没有作者证据")
            for asset_id in numeric_ids:
                quotes = experience_quotes.get(asset_id, []) if experience_quotes is not None else [evidence_text]
                if not matches_experience(text, quotes):
                    problems.append(f"作者经历原话与所引素材 #{asset_id} 不一致，请核对否定词、数字和前提")
            if any(asset_kinds.get(value) != "experience" for value in numeric_ids):
                problems.append("作者经历引用了非作者事实/经历资产")
        elif claim_type == "external_fact":
            if not external_ids or not external_ids.issubset(online_source_ids):
                problems.append("外部事实没有有效外部来源")
        elif claim_type == "inference":
            if not ids:
                problems.append("推论没有蓝图证据")
        elif claim_type != "opinion":
            problems.append("未知主张类型")
        if set(numeric_ids) - set(asset_kinds):
            problems.append("主张引用未知作者资产")
        if external_ids - online_source_ids - {"input:topic"}:
            problems.append("主张引用未知外部来源")
    for name in ("title", "cover_text", "script"):
        narration = _AUDIENCE_EXAMPLE.sub(" ", script) if name == "script" else _text(draft.get(name))
        for match in re.finditer(r"我以前在|(?:昨天|上周|上个月|去年)我(?:在|去|面试|入职)|我曾经|我之前|我当年|我亲测|我试过|我花了|我赚了|我遇到过|我的经历|我做过", narration):
            # 单独引用经历动词讨论措辞，不代表声称做过某件事。
            if name == "script" and (narration[match.start()-1:match.start()], narration[match.end():match.end()+1]) in {("“", "”"), ("「", "」")}:
                continue
            declared = any(isinstance(item, dict) and item.get("field", "script") == name
                           and item.get("type") == "author_experience" and match[0] in _text(item.get("text"))
                           for item in claims)
            if not declared:
                problems.append("第一人称经历未声明作者证据")
    allowed = {_number_key(value) for value in extract_numbers(evidence_text)}
    calculated = _calculation_numbers(evidence_text + "\n" + script)
    allowed |= calculated
    for salary in re.findall(r"(?:月薪|年薪|工资|收入|价格|花费)\s*([零一二三四五六七八九十百千万亿两0-9.]+)", evidence_text):
        allowed.add(salary + "元")
    actual = extract_numbers(_text(draft.get("title")) + "\n" + _text(draft.get("cover_text")) + "\n" + script)
    for number in actual:
        normalized = _number_key(number)
        if normalized not in allowed and not (normalized.endswith("元") and normalized[:-1] in calculated):
            problems.append(f"数字无证据或计算过程：{number}")
    if problems:
        raise GenerationValidationError("；".join(dict.fromkeys(problems)))


WATCH_CRITERIA = {
    "first5": ("前五秒留人", 4), "hold": ("中段推进", 4),
    "follow": ("关注理由", 3), "response": ("讨论或共鸣", 3),
}


def watch_problem(review: dict[str, Any], script: str, preview: str, *, ordered: bool = False,
                  include_reason: bool = True) -> str:
    """核验编辑判断的依据，不把模型打分当作平台留存率。"""
    def words(text: str) -> str:
        return re.sub(r"[\W_]", "", text).lower()

    promise, payoff = _text(review.get("promise_quote")), _text(review.get("payoff_quote"))
    if not preview or not script.startswith(preview) or not words(promise) or promise not in preview:
        return "前五秒没有可核实的开场，请检查开头是否切题"
    if (words(payoff) in words(promise)
            or script.find(payoff, script.find(promise) + len(promise)) < 0):
        return "正文未兑现开场，或只是重复了开头"
    watch = review.get("watch")
    if not isinstance(watch, dict):
        return "缺少分项审稿依据"
    for key, (label, minimum) in WATCH_CRITERIA.items():
        item = watch.get(key)
        if not isinstance(item, dict):
            return f"缺少{label}的判断"
        score, quote, reason = item.get("score"), item.get("quote"), item.get("reason")
        if (isinstance(score, bool) or not isinstance(score, (int, float)) or not 1 <= score <= 5
                or not isinstance(reason, str) or not reason.strip()):
            return f"{label}缺少有效评分或理由"
        source = preview if key == "first5" else script[len(preview):] if key == "hold" else script
        if not isinstance(quote, str) or not words(quote) or quote.strip() not in source:
            return f"{label}未能定位对应片段，请对照正文核实"
        if key == "hold" and words(quote) in words(preview):
            return "中段推进只引用了开场，请核实正文是否有新信息"
        if ordered and key == "hold":
            middle = script.find(quote.strip(), len(preview))
            if script.find(payoff, middle + len(quote.strip())) < 0 or words(quote) == words(payoff):
                return "中段新信息和后文兑现没有按顺序定位，请核实原句"
        if score < minimum:
            if not include_reason:
                return f"{label}需要修改，请查看审稿意见"
            return f"{label}需要修改，{reason[:120]}"
    attraction = review.get("attraction_score")
    if not isinstance(attraction, (int, float)) or not 4 <= attraction <= 5:
        return "吸引力不足，请查看审稿意见"
    return ""


def compute_quality_passed(run: Any, *, verified_parent_id: int | None = None) -> bool:
    attempts = json_dict(getattr(run, "attempts_json", "{}"))
    stages = attempts.get("stages") if isinstance(attempts, dict) else {}
    required_stages = {"assets", "angles", "blueprint", "writing", "review"}
    spoken = attempts.get("composition_version") in ("R-283", "R-284")
    if spoken:
        required_stages = {"assets", "writing", "facts", "opening_check", "review"}
    elif attempts.get("pipeline_version") == "R-280":
        required_stages.add("facts")
    completed = isinstance(stages, dict) and all(
        isinstance(stages.get(name), dict) and stages[name].get("status") == "completed"
        for name in required_stages
    )
    reviews = json_list(getattr(run, "reviews_json", "[]"))
    final_review = reviews[-1] if reviews and isinstance(reviews[-1], dict) else {}
    final_hash = getattr(run, "final_script_hash", "")
    opening = stages.get("opening_check") if isinstance(stages, dict) else None
    written = int(attempts.get("write_count") or 0) >= 1
    if attempts.get("pipeline_version") == "R-280":
        data = json_dict(run.draft_json)
        if json_dict(getattr(run, "input_context", "{}")).get("duration_rule"):
            body = data.get("script")
            if not isinstance(body, str) or not duration(body)["met"]:
                return False
            revision = data.get("duration_revision")
            if attempts.get("expand_count") or revision:
                if (attempts.get("expand_count") != 1 or not isinstance(revision, dict)
                        or revision.get("state") != "accepted" or revision.get("expanded_script") != body
                        or not isinstance(stages, dict) or stages.get("expand", {}).get("status") != "completed"
                        or not json_dict(run.model_trace_json).get("expand")):
                    return False
        if spoken:
            if not isinstance(data.get("claims"), list) or not data.get("script") or script_hash(data["script"]) != final_hash:
                return False
            if written and not json_dict(run.model_trace_json).get("writing"):
                return False
        if final_review.get("content_hash") != content_hash(data.get("title"), data.get("cover_text"), data.get("script")):
            return False
        if attempts.get("watch_version") and watch_problem(
            final_review, _text(data.get("script")), ((opening or {}).get("preview") or {}).get("text", ""),
            ordered=attempts.get("composition_version") == "R-284",
        ):
            return False
        if verified_parent_id and completed and isinstance(stages, dict):
            written |= (json_dict(run.input_context).get("parent_run_id") == verified_parent_id
                        and stages["writing"].get("reused_from") == verified_parent_id)
    return bool(
        getattr(run, "status", "") == "succeeded"
        and completed
        and written
        and int(attempts.get("review_count") or 0) >= 1
        and 0 <= int(attempts.get("revision_count") or 0) <= 2
        and final_review.get("executed") is True
        and final_review.get("script_hash") == final_hash
        and final_hash
        and final_review.get("logic_passed") is True
        and not final_review.get("hard_issues")
        # 历史稿保留原判定，新版口播还须满足上面的逐项要求。
        and float(final_review.get("author_score") or 0) >= 4
        and isinstance(opening, dict)
        and opening.get("status") == "completed"
        and opening.get("passed") is True
    )

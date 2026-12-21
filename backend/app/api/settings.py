"""AI 设置（R-023/R-108/R-138）：模型1/2 槽位、生成方/评审方、ASR、讨论轮次、每日篇数。

模型选择存 `app_kv`，凭据由服务端读取。旧 `/generation-model` 接口保留以兼容。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, StrictBool
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import get_db
from ..models.kv import Kv
from ..services import budget_settings, llm_router, model_health, model_settings

from .operation_route import OperationRoute

router = APIRouter(route_class=OperationRoute)

MODES = ["deepseek", "kimi", "random", "alternate"]


class ModeIn(BaseModel):
    mode: str = Field(pattern="^(deepseek|kimi|random|alternate)$")


class RoundsIn(BaseModel):
    rounds: int = Field(default=5, ge=1, le=10)


class SlotIn(BaseModel):
    vendor: str
    model: str = ""
    key: str = ""


class OpenAIIn(BaseModel):
    enabled: StrictBool
    model: str
    uses: list[str]


class TestTargetIn(BaseModel):
    target: str
    model: str | None = None
    vendor: str | None = None


class ModelsIn(BaseModel):
    openai: OpenAIIn | None = None
    model1: SlotIn
    model2: SlotIn
    gen_role: str
    referee_role: str
    asr_mode: str
    asr_model: str = ""
    debate_rounds: int | None = Field(default=None, ge=1, le=10)
    topics_count: int | None = Field(default=None, ge=1, le=10)
    # R-143：各功能推理预算（键见 budget_settings.SLOTS）；reset_budgets=true 一键回默认。
    # 故意用 object 而不是 int：让「非整数」也走 budget_settings 的校验，
    # 与「未知键 / 越界」统一返回 400 + 中文可读原因（而不是 FastAPI 的 422 英文结构）。
    budgets: dict[str, object] | None = None
    reset_budgets: bool = False
    # R-232：功能级模型路由（组键见 model_settings.FEATURE_GROUPS；值 model1/model2，
    # prompt_opt 组可 gen=跟随生成方）；缺省不传则不动现有路由。
    feature_routes: dict[str, str] | None = None


def _effective_key(config_slot: dict, vendor: str) -> tuple[bool, bool]:
    """返回 (是否已配置有效 Key, 是否来自 .env)。"""
    if config_slot.get("key"):
        return True, False
    return bool(model_settings.env_key_for(vendor)), True


def _feature_routes_payload(db: Session, slots: dict[str, dict]) -> dict:
    """R-232：各功能组的当前路由（原始值 + 解析后的实际模型名 + 可选项）。

    选项标签内嵌槽位当前模型名（`模型1（DeepSeek · deepseek-flash）`），下拉展开
    即可看到每个槽位实际是什么模型；`resolved` 供行内静态展示（gen 展开成具体槽位）。
    """
    out: dict[str, dict] = {}
    for group, meta in model_settings.FEATURE_GROUPS.items():
        row = db.get(Kv, f"feature_route_{group}")
        raw = ((row.value or "").strip() if row is not None else "")
        value = raw or model_settings.FEATURE_ROUTE_DEFAULTS[group]
        options = [
            {"v": slot, "label": f"{slot.replace('model', '模型')}（{slots[slot]['vendor_label']} · {slots[slot]['model']}）"}
            for slot in ("model1", "model2")
        ]
        if group == "prompt_opt":
            options.insert(0, {"v": "gen", "label": "跟随生成方"})
        resolved_slot = model_settings.feature_route(db, meta["features"][0])
        out[group] = {
            "label": meta["label"],
            "value": value,
            "resolved": f"{resolved_slot.replace('model', '模型')}（{slots[resolved_slot]['vendor_label']} · {slots[resolved_slot]['model']}）",
            "options": options,
        }
    return out


def _models_payload(db: Session) -> dict:
    config = model_settings.get_model_config(db)
    route = llm_router.snapshot(db, config)
    slots: dict[str, dict] = {}
    for slot in ("model1", "model2"):
        item: dict = {"vendor": config[slot]["vendor"], "model": config[slot]["model"], "key": ""}
        vendor = item["vendor"]
        has_key, from_env = _effective_key(config[slot], vendor)
        item["ready"] = has_key
        item["capabilities"] = model_settings.capabilities(vendor, str(item["model"]))
        item["base_url"] = model_settings.env_base_url_for(vendor)
        item["key_present"] = has_key
        item["key_from_env"] = from_env
        item["vendor_label"] = model_settings.VENDORS[vendor]["label"]
        item["key_hint"] = model_settings.VENDORS[vendor]["key_hint"]
        slots[slot] = item

    selected = config["openai"]
    base = {"writer": route.gen_role, "reviewer": route.referee_role, **route.routes}
    effective = {}
    for purpose, default in base.items():
        target = route.selected(purpose, default if default in model_settings.ROLES else "model1")
        current = route.slot(target)
        effective[purpose] = {"target": target, "vendor": current["vendor"], "model": current["model"],
                              "ready": bool(current["api_key"])}
    return {
        **slots,
        "openai": {
            **selected, "models": model_settings.OPENAI_MODELS,
            "key_present": bool(model_settings.openai_key()),
            "ready": bool(route.slot("openai")["api_key"]),
            "capabilities": model_settings.capabilities("openai", selected["model"]),
        },
        "effective": effective,
        "gen_role": config["gen_role"],
        "referee_role": config["referee_role"],
        "asr": {
            "mode": config["asr_mode"],
            "model": config["asr_model"],
            "options": model_settings.ASR_MODES,
            "siliconflow_models": model_settings.ASR_SILICONFLOW_MODELS,
            "tencent_models": model_settings.ASR_TENCENT_MODELS,
            "deepseek_models": model_settings.ASR_DEEPSEEK_MODELS,
        },
        "debate_rounds": get_rounds(db)["rounds"],
        "topics_count": model_settings.topics_count(db),
        "vendors": {
            vid: {
                "label": meta["label"],
                "models": meta["models"],
                "default_model": meta["default_model"],
                "key_hint": meta["key_hint"],
                "has_env_key": bool(model_settings.env_key_for(vid)),
            }
            for vid, meta in model_settings.VENDORS.items()
        },
        "warnings": (["OpenAI 配置无法识别，已停用。请重新选择型号并保存。"]
                     if selected.get("invalid") else ["保存后立即生效。仅手动测试会发送测试请求。"]),
        "selfcheck": model_health.public_history(db),
        "budgets": budget_settings.budget_map(db),  # R-143：各功能推理预算
        "feature_routes": _feature_routes_payload(db, route.slots),  # R-232
        "migrated_from_legacy": bool(config.get("migrated_from_legacy")),
    }


@router.get("/models", response_model=dict)
def get_models(db: Session = Depends(get_db)) -> dict:
    """AI 设置 → 模型设置：当前模型1/2、生成方/评审方、ASR、轮次、每日篇数。"""
    return _models_payload(db)


@router.put("/models", response_model=dict)
def put_models(payload: ModelsIn, db: Session = Depends(get_db)) -> dict:
    """保存模型设置；非法配置返回 400 并给出可读原因。保存后立即生效。"""
    try:
        model_settings.save_model_config(db, payload.model_dump(), commit=False)
        if payload.debate_rounds is not None:
            model_settings._kv_set(db, "debate_rounds", str(payload.debate_rounds))
        if payload.topics_count is not None:
            model_settings.save_topics_count(db, payload.topics_count, commit=False)
        if payload.reset_budgets:
            budget_settings.reset_budgets(db, commit=False)
        elif payload.budgets:
            budget_settings.save_budgets(db, payload.budgets, commit=False)
        if payload.feature_routes:
            model_settings.save_feature_routes(db, payload.feature_routes, commit=False)
        db.commit()
    except (model_settings.ModelConfigError, budget_settings.BudgetConfigError) as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _models_payload(db)


@router.post("/models/test", status_code=202)
def test_model(payload: TestTargetIn, db: Session = Depends(get_db)) -> dict[str, int]:
    from ..tasks import start_task

    if payload.target not in (*model_settings.ROLES, "openai"):
        raise HTTPException(status_code=400, detail="未知的测试目标")
    try:
        target = model_health.connection_target(db, payload.target)
    except model_settings.ModelConfigError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if ((payload.model and payload.model != target["model"])
            or (payload.vendor and payload.vendor != target["vendor"])):
        raise HTTPException(status_code=409, detail="设置已变化，请重新读取后再测试")
    try:
        return {"task_id": start_task("model_selfcheck", target, model_health.test_target)}
    except Exception:
        raise HTTPException(status_code=502, detail="测试任务暂时无法启动") from None


@router.get("/asr", response_model=dict)
def get_asr_config(db: Session = Depends(get_db)):
    """当前 ASR 服务商与模型（R-138 起读运行时配置，随设置页实时变化）。"""
    cfg = model_settings.asr_config(db)
    return {"mode": cfg["mode"], "model": cfg["model"]}


# ---------- 兼容旧接口（前端已改用 /models） ----------
@router.get("/generation-model", response_model=dict)
def get_mode(db: Session = Depends(get_db)) -> dict:
    """旧接口：把「生成方」映射回 deepseek/kimi 以便展示。"""
    slots = model_settings.resolve_slots(db)
    gen_role, _ref = model_settings.generation_roles(db)
    gen_vendor = slots[gen_role]["vendor"]
    writer = llm_router.snapshot(db).author_pair()[0]
    return {"mode": gen_vendor, "modes": MODES, "detailed": True,
            "effective_writer": {"target": writer["slot"], "vendor": writer["vendor"],
                                 "model": writer["model"], "ready": bool(writer["api_key"])}}


@router.put("/generation-model", response_model=dict)
def set_mode(payload: ModeIn, db: Session = Depends(get_db)) -> dict:
    """旧接口：deepseek/kimi 映射为对应槽位当生成方；random/alternate 已下线。"""
    if payload.mode in ("random", "alternate"):
        raise HTTPException(
            status_code=400,
            detail="随机/轮流策略已下线；请在「AI 设置 → 模型设置」里直接选择生成方与评审方",
        )
    slots = model_settings.resolve_slots(db)
    if (llm_router.snapshot(db).author_pair()[0]["slot"] == "openai"
            or all(slot["vendor"] == payload.mode for slot in slots.values())):
        raise HTTPException(status_code=409, detail="请通过完整模型设置选择写作模型")
    target = next((slot for slot in ("model1", "model2") if slots[slot]["vendor"] == payload.mode), None)
    if target is None:
        raise HTTPException(status_code=400, detail=f"没有厂家为 {payload.mode} 的模型槽位，请先在「模型设置」里配置")
    row = db.get(Kv, "gen_role")
    if row is None:
        db.add(Kv(key="gen_role", value=target))
    else:
        row.value = target
    db.commit()
    return {"mode": payload.mode}


@router.get("/debate-rounds", response_model=dict)
def get_rounds(db: Session = Depends(get_db)):
    row = db.get(Kv, "debate_rounds")
    rounds = int(row.value) if row and str(row.value).isdigit() else int(get_settings().debate_rounds or 5)
    return {"rounds": max(1, min(rounds, 10)), "min": 1, "max": 10}


@router.put("/debate-rounds", response_model=dict)
def set_rounds(payload: RoundsIn, db: Session = Depends(get_db)):
    row = db.get(Kv, "debate_rounds")
    if row is None:
        db.add(Kv(key="debate_rounds", value=str(payload.rounds)))
    else:
        row.value = str(payload.rounds)
    db.commit()
    return {"rounds": payload.rounds}

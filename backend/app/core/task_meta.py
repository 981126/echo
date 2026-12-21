"""后台任务展示元数据（R-202）：中文名 + 前端跳转目标。

抽出来供 `app/tasks.py`（写通知）与 `app/api/tasks.py`（任务列表/进行中指示器）共用，
避免 api 反向依赖 tasks 的私有函数。
"""

from __future__ import annotations

KIND_LABELS = {
    "import_video": "素材转写",
    "persona_init": "人设初始化",
    "persona_rebuild": "人设重建",
    "persona_incremental": "人设增量校验",
    "persona_auto_confirm_backlog": "待确认建议清理",
    "prompt_eval": "提示词候选评测",
    "prompt_rule_optimize": "规则型提示词优化",
    "prompt_optimize": "提示词优化",
    "prompt_refresh_hint": "提示词优化提醒",
    "daily_pipeline": "每日流水线",
    "diff_analysis": "草稿差异分析",
    "feedback_analysis": "反馈学习分析",
    "generate_draft": "AI 文案生成",
    "author_assets": "作者内容资产整理",
    "generation_feedback": "作者改稿学习",
    "platform_sync": "平台数据同步",
    "platform_sync_single": "素材数据同步",
    "platform_media": "素材媒体补齐",
    "card_sync": "素材同步",
    "benchmark_rerun": "重新对标",
    "benchmark_prepare": "对标转写补齐",
    "benchmark_analyze": "AI 分析",
    "benchmark_rewrite": "洗稿",
    "opportunity_clusters": "观众提问榜",
    "opportunity_weekly": "每周灵感包",
    "opportunity_gap": "缺口选题",
    "draft_suggest_meta": "生成标题封面标签",
    "hot_refresh": "抓取热点",
    "publish_backfill": "回填历史发布",
    "llm_fallback": "模型降级",
    "model_selfcheck": "模型连接测试",
    "schema_check": "库结构自检",
    "task_interrupted": "任务中断",
    "douyin_review_analyze": "视频复盘分析",
    "douyin_review_segment": "核对复盘片段",
    "douyin_review_references": "低粉爆款更新",
    "douyin_creator_backfill": "抖音历史作品数据补齐",
    "peer_plays_backfill": "同行播放量补齐",  # R-240：从日更主链路移出的独立补采任务
    "douyin_dashboard_overview": "数据看板账号更新",
    "douyin_dashboard_post": "数据看板作品更新",
    "retention_backfill": "留存曲线补齐",
    "opening_samples": "开头样本重建",
}


def kind_label(kind: str) -> str:
    return KIND_LABELS.get(kind, kind)


def target(kind: str, payload: dict | None = None, result=None) -> str:
    """任务完成/进行中时前端点击要跳转的路径。"""
    payload = payload or {}
    if kind == "import_video":
        return f"/videos?edit={payload.get('video_id', '')}"
    if kind in ("douyin_creator_backfill", "douyin_credential_invalid", "peer_plays_backfill"):
        return "/creators"
    if kind == "platform_media":
        if isinstance(result, dict) and result.get("video_id"):
            return f"/videos?edit={result['video_id']}"
        return "/videos"
    if kind in ("persona_init", "persona_rebuild", "persona_incremental", "persona_auto_confirm_backlog"):
        return "/persona"
    if kind == "prompt_eval":
        return f"/prompts?key={payload.get('key', '')}"
    if kind in ("prompt_rule_optimize", "prompt_optimize"):
        return f"/prompts?key={payload.get('key', '')}" if payload.get("key") else "/prompts"
    if kind == "prompt_refresh_hint":
        return "/prompts?key=author_write"
    if kind == "daily_pipeline":
        return "/topics"
    if kind == "diff_analysis":
        return f"/drafts?id={payload.get('draft_id', '')}"
    if kind == "feedback_analysis":
        return f"/drafts?id={payload.get('draft_id', '')}"
    if kind in ("generate_draft", "draft_discuss"):
        draft_id = (result.get("draft_id") if isinstance(result, dict) else None) or payload.get("draft_id")
        return f"/drafts?id={draft_id}" if draft_id else "/drafts"
    if kind in ("platform_sync", "platform_sync_single"):
        return "/creators"
    if kind in ("benchmark_rerun", "benchmark_prepare", "benchmark_analyze", "benchmark_rewrite"):
        return "/benchmark"
    if kind in ("opportunity_clusters", "opportunity_weekly", "opportunity_gap", "hot_refresh", "publish_backfill"):
        return "/topics"
    if kind == "draft_suggest_meta":
        return f"/drafts?id={payload.get('draft_id', '')}"
    if kind == "model_selfcheck":
        return "/prompts"
    if kind in ("douyin_review_analyze", "douyin_review_segment"):
        return f"/video-review?post={payload.get('post_id', '')}"
    if kind in ("douyin_dashboard_overview", "douyin_dashboard_post", "retention_backfill"):
        return "/dashboard"
    if kind == "opening_samples":
        return "/drafts"
    if kind == "douyin_review_references":
        return "/video-review"
    return "/topics"

"""Versioned financial research outlines merging Anthropic financial skills by task.

Each outline carries an explicit ``prompt_version`` hash included in the exact
model cache key so any outline update invalidates stale cached responses cleanly.
"""
from __future__ import annotations

import hashlib
from typing import Literal

from .domain import Record


class ResearchOutline(Record):
    """Structured research outline selected per analysis task."""

    outline_id: str
    title: str
    skills_merged: tuple[str, ...]
    default_tier: Literal["light", "strong"]
    default_effort: Literal["low", "medium", "high"]
    sections: tuple[str, ...]
    rules: tuple[str, ...]
    prompt_version: str


def _make_outline(
    *,
    outline_id: str,
    title: str,
    skills_merged: tuple[str, ...],
    default_tier: Literal["light", "strong"],
    default_effort: Literal["low", "medium", "high"],
    sections: tuple[str, ...],
    rules: tuple[str, ...],
) -> ResearchOutline:
    body = "|".join([outline_id, title, *skills_merged, *sections, *rules])
    version = hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]
    return ResearchOutline(
        outline_id=outline_id,
        title=title,
        skills_merged=skills_merged,
        default_tier=default_tier,
        default_effort=default_effort,
        sections=sections,
        rules=rules,
        prompt_version=f"{outline_id}-v{version}",
    )


RESEARCH_OUTLINES: dict[str, ResearchOutline] = {
    "routine_extraction": _make_outline(
        outline_id="routine_extraction",
        title="单篇资料常规观点与数据抽取",
        skills_merged=("earnings-analysis",),
        default_tier="light",
        default_effort="low",
        sections=("原文事实摘录", "关键经营指标", "预测与评级", "风险提示"),
        rules=(
            "严格逐字绑定原页与表格坐标，不得跨期拼接或猜测缺失数字。",
            "区分实际发生与机构预测，单篇材料不制造跨期变化。",
        ),
    ),
    "pdf_review": _make_outline(
        outline_id="pdf_review",
        title="PDF 首检证据独立复查",
        skills_merged=("earnings-analysis", "3-statement-model"),
        default_tier="light",
        default_effort="low",
        sections=("锚点回放核验", "分部表与算术复核", "口径与单位审查", "模糊金额甄别"),
        rules=(
            "只审阅首检摘要与疑点，不编造原件未出现的数据。",
            "区分真正需 Docling/人工复核的缺损与无害非金额误报。",
        ),
    ),
    "financial_two_year_review": _make_outline(
        outline_id="financial_two_year_review",
        title="财报页两年经营复盘",
        skills_merged=("initiating-coverage", "earnings-analysis", "3-statement-model", "model-update"),
        default_tier="strong",
        default_effort="medium",
        sections=(
            "公司赚钱主线与商业模式拆解",
            "两年核心经营转折点识别",
            "业务结构、利润率、现金流与资本投入联动解释",
            "证据分层：披露事实 / 管理层解释 / AI 推论",
            "尚未被材料证实的关键不确定性",
        ),
        rules=(
            "换公司不写死模板，必须先从分业务收入与毛利识别真实赚钱主线。",
            "正文严格区分披露事实、管理层解释与 AI 推论，材料支持到哪一层结论写到哪一层。",
            "关键数字、毛利变动与解释均挂载可点击证据锚点。",
            "从证据最充分的经营转折切入，以同期现金回款或业务结构查找相反信号，"
            "说明什么后续披露会推翻当前解释。缺少同口径数据时明确列出缺口，禁用模型补算。",
        ),
    ),
    "broker_thesis_tracker": _make_outline(
        outline_id="broker_thesis_tracker",
        title="综合页机构判断回看与兑现验证",
        skills_merged=("thesis-tracker", "earnings-preview", "catalyst-calendar", "model-update"),
        default_tier="strong",
        default_effort="high",
        sections=(
            "同机构前后观点纵向追踪",
            "不同机构围绕同一财报事件的观点分歧与共识",
            "与后续公开财报／公告逐项对照（方向兑现 / 幅度未兑现 / 仍待观察）",
            "新增公告触发的旧判断修正清单",
        ),
        rules=(
            "仅允许使用研报公开日之前或之后的合规时点证据，不把机构分歧当成公司实际经营变化。",
            "未再提及不等于撤回；每条核验左侧附研报原话，右侧附后续披露原文。",
            "只比较同范围、同指标、同量度、同目标期间的观点。区分信息时点差异与原文明示的假设差异，"
            "机构数量不代表证据强度。只使用程序已算出的数字、方向和核验状态。",
            "优先追问哪条证据最可能推翻主要判断，并指定下一份披露中可复核的指标。"
            "若尚无后续披露，应列待核问题，不能把阶段性进展当作全年兑现。",
        ),
    ),
    "valuation_context": _make_outline(
        outline_id="valuation_context",
        title="两年历史估值拆解与同行对标",
        skills_merged=("comps-analysis", "dcf-model"),
        default_tier="strong",
        default_effort="medium",
        sections=(
            "两年历史估值倍数走势（标注财报披露日）",
            "可比同行估值对标与溢折价归因",
            "盈利变化与估值倍数变化拆解",
            "可展开情景假设与敏感性矩阵",
        ),
        rules=(
            "任一历史估值点均须绑定当时价格、股本与已公开盈利，不引入未来信息。",
            "估值假设与敏感性按需展开，不替代经营事实复盘。",
        ),
    ),
    "incremental_quarter_update": _make_outline(
        outline_id="incremental_quarter_update",
        title="新增一季增量复盘与判断刷新",
        skills_merged=("model-update", "earnings-analysis", "thesis-tracker"),
        default_tier="strong",
        default_effort="medium",
        sections=(
            "复用未变动旧资料与既有判断",
            "新季报／新公告触发的新增事实与变化",
            "受新证据影响的既有机构判断重新核验",
            "增量刷新后的最终复盘正文",
        ),
        rules=(
            "未受新证据影响的旧资料与旧判断直接复用（0 新增模型调用）。",
            "明确标出新季度对上一版判断的修正点与保留项。",
        ),
    ),
}

_TASK_TO_OUTLINE = {
    "select": "routine_extraction",
    "extract": "routine_extraction",
    "chart": "routine_extraction",
    "pdf_review": "pdf_review",
    "align": "broker_thesis_tracker",
    "assess": "broker_thesis_tracker",
    "revise": "broker_thesis_tracker",
    "verify": "broker_thesis_tracker",
    "synthesize": "broker_thesis_tracker",
    "broker_review": "broker_thesis_tracker",
    "financial_review": "financial_two_year_review",
    "financial_two_year_review": "financial_two_year_review",
    "comprehensive_write": "broker_thesis_tracker",
    "valuation_context": "valuation_context",
    "incremental_quarter_update": "incremental_quarter_update",
}


def select_research_outline(task: str) -> ResearchOutline:
    """Select the merged financial research outline corresponding to a task."""
    outline_id = _TASK_TO_OUTLINE.get(task, task)
    if outline_id not in RESEARCH_OUTLINES:
        return RESEARCH_OUTLINES["routine_extraction"]
    return RESEARCH_OUTLINES[outline_id]


def outline_prompt_version(task: str) -> str:
    """Return the deterministic prompt version string for the task's selected outline."""
    return select_research_outline(task).prompt_version

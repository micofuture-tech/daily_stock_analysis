# -*- coding: utf-8 -*-
"""
Core 1.2 -> daily_stock_analysis (DSA) Native Decision Dashboard Adapter & Pipeline.

Bridges the deterministic Core 1.2 full-market screener (`core12_engine.py`)
into `daily_stock_analysis`'s native presentation layer:
  - Maps each `Core12Candidate` into a schema-complete `src.analyzer.AnalysisResult`
    with full DSA `dashboard` (`intelligence`, `core_conclusion`, `data_perspective`,
    `battle_plan`, `signal_attribution`, `strategy_synthesis`, `market_snapshot`,
    `candlestick_patterns`).
  - Renders the signature DSA 「🎯 大盘复盘 + 决策仪表盘」 Markdown report directly
    through `NotificationService.generate_dashboard_report(...)`.
  - Optionally persists results into DSA's SQLite `AnalysisHistory` via `get_db()`
    so the DSA WebUI (`apps/dsa-web`) displays every screened candidate natively.
"""

from __future__ import annotations

import datetime
import json
import logging
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from src.analyzer import AnalysisResult
from src.notification import NotificationService
from src.services.screening.core12_engine import (
    CORE12_DAILY_STOP_RATIO,
    CORE12_SINGLE_RISK_RATIO,
    CORE12_TOTAL_RISK_RATIO,
    Core12Candidate,
    IndexSummary,
    MarketBreadth,
    run_full_market_core12_screen,
)

logger = logging.getLogger(__name__)


def _model_short_code(primary_model: str) -> str:
    for code in ("模型A", "模型B", "模型C", "模型D"):
        if code in primary_model:
            return code
    if primary_model.startswith(("A", "B", "C", "D")):
        return f"模型{primary_model[0]}"
    return primary_model[:8]


def _compute_dsa_display_score(cand: Core12Candidate, weekly_down_count: int) -> int:
    """
    Compute a differentiated display score for DSA dashboard sorting/cards.

    Strictly separate from Core 1.2's 2+5 hard gate (Q/C items NEVER affect 2+5 pass/fail).
    Because automated full-market screening has no personal psychology clearance (CR-00)
    and index weekly downtrend imposes a market-level headwind, scores are calibrated
    within 44..59 so DSA natively renders `🟡 观望` (research candidate) rather than `🟢 买入`
    while preserving clear relative ranking across detail_score, RS rank, and R:R.
    """
    if not cand.passed_2plus5:
        raw = 36.0 + cand.detail_score * 2.5 + min(4.0, max(0.0, cand.conservative_rr))
        return int(max(30, min(47, round(raw))))

    # Differentiated 0..1 quality index mapped into 48..59 (strictly < 60 -> DSA 观望)
    norm_detail = min(1.0, max(0.0, (cand.detail_score - 2.0) / 3.0))  # 2..5 -> 0..1
    norm_rr = min(1.0, max(0.0, (cand.conservative_rr - 1.5) / 3.5))   # 1.5..5.0 -> 0..1
    norm_rs = min(1.0, max(0.0, (cand.rs_rank or 50.0) / 99.0))
    rs_bonus = 0.08 if cand.rs_line_up else 0.0
    headwind_penalty = 0.08 if weekly_down_count >= 3 else 0.0
    composite = max(0.0, min(1.0, 0.45 * norm_detail + 0.30 * norm_rs + 0.25 * norm_rr + rs_bonus - headwind_penalty))
    return int(round(48.0 + composite * 11.0))


def _build_market_headwind_note(breadth: MarketBreadth, indices: Sequence[IndexSummary]) -> str:
    weekly_down = [idx.name for idx in indices if "下降" in str(idx.weekly_trend)]
    weak_breadth = breadth.adv_dec_ratio is not None and breadth.adv_dec_ratio < 0.5
    parts: List[str] = []
    if weekly_down:
        parts.append(f"{'、'.join(weekly_down)}周线趋势为“下降”")
    if weak_breadth:
        parts.append(f"全市场涨跌比仅 {breadth.adv_dec_ratio}（上涨 {breadth.advancing} / 下跌 {breadth.declining}）")
    return "；".join(parts)


def candidate_to_analysis_result(
    cand: Core12Candidate,
    breadth: MarketBreadth,
    indices: Sequence[IndexSummary],
    trade_date: str,
    query_id: Optional[str] = None,
) -> AnalysisResult:
    """Convert one Core 1.2 candidate into a full DSA `AnalysisResult` (decision dashboard schema)."""
    weekly_down = [idx.name for idx in indices if "下降" in str(idx.weekly_trend)]
    headwind_note = _build_market_headwind_note(breadth, indices)
    model_short = _model_short_code(cand.primary_model)
    is_long_trend_model = model_short in ("模型A", "模型B")
    market_conflict = bool(weekly_down) and is_long_trend_model

    score = _compute_dsa_display_score(cand, len(weekly_down))

    # Core 1.2 CR-00 / CR-05: Without personal psychology self-assessment (or during index weekly
    # headwind), candidates MUST remain watch / research-only — never fake "买入".
    operation_advice = "观望"
    decision_type = "hold"
    action = "watch"
    action_label = "研究候选（观望）"

    if cand.passed_2plus5 and not market_conflict:
        trend_prediction = "看多"
        confidence_level = "中"
    elif cand.passed_2plus5 and market_conflict:
        trend_prediction = "震荡"
        confidence_level = "低"
    else:
        trend_prediction = "震荡"
        confidence_level = "低"

    bias_ma5 = round((cand.close / cand.ma5 - 1.0) * 100.0, 2) if cand.ma5 > 0 else 0.0
    if abs(bias_ma5) <= 2.0:
        bias_status = "✅ 安全区间"
    elif bias_ma5 > 5.0:
        bias_status = "⚠️ 偏离较大（防追高）"
    elif bias_ma5 < -5.0:
        bias_status = "⚠️ 偏离下方"
    else:
        bias_status = "🟡 适中"

    is_bullish_ma = cand.ma5 > cand.ma10 > cand.ma20 and cand.close >= cand.ma20
    if cand.ma5 > cand.ma10 > cand.ma20 > cand.ma50:
        ma_alignment = f"多头排列（周线:{cand.weekly_trend} / 日线:{cand.daily_trend}）"
    elif cand.close > cand.ma20 > cand.ma50:
        ma_alignment = f"偏多结构（周线:{cand.weekly_trend} / 日线:{cand.daily_trend}）"
    else:
        ma_alignment = f"结构整理/过渡（周线:{cand.weekly_trend} / 日线:{cand.daily_trend}）"

    rvol_str = f"{cand.rvol20:.2f}" if cand.rvol20 is not None else "N/A"
    if cand.rvol20 is None:
        vol_status = "数据不足"
    elif cand.rvol20 >= 1.5:
        vol_status = "放量"
    elif cand.rvol20 <= 0.8:
        vol_status = "缩量"
    else:
        vol_status = "平量"

    rs_str = f"{cand.rs_rank:.1f}" if cand.rs_rank is not None else "N/A"
    stage2_str = (
        f"趋势模板(Q) {cand.stage2_checks_passed}/8"
        + (" · 观察到 VCP 收缩(Q)" if cand.vcp_observed else "")
        if cand.stage2_checks_passed is not None
        else "非 A/B 模型，按 CR-04 不套用趋势模板"
    )

    # Risk alerts (intelligence.risk_alerts)
    risk_alerts: List[str] = []
    if headwind_note:
        risk_alerts.append(
            f"大盘环境警报（CR-03/05）：{headwind_note}。做多模型与指数周线逆风，须降低风险敞口或等待指数企稳。"
        )
    risk_alerts.append(f"心理准入未完成（CR-00/05）：{cand.psychology_gate}")
    for ce in cand.counter_evidence[:4]:
        risk_alerts.append(f"反方证据：{ce}")

    # Positive catalysts / Core 1.2 structural highlights (intelligence.positive_catalysts)
    catalysts: List[str] = [
        f"唯一主模型：{cand.primary_model}（{cand.model_reason}）",
        f"统一 2+5 硬闸门：{'通过' if cand.passed_2plus5 else '未通过（观察）'}，细节 {cand.detail_score}/5，计费后保守 R:R = {cand.conservative_rr:.2f}:1（≥1.5 要求）",
        f"相对强度（模型 E）：全市场 RS 排名 {rs_str}（RS线{'向上' if cand.rs_line_up else '未向上'}），60日涨幅 {cand.ret_60d_pct:+.1f}%，距52周高点 -{cand.dist_52w_high_pct:.1f}%",
        f"Q/C 质量观测（不计入 2+5 分数）：{stage2_str}",
    ]

    # Action checklist (DSA risk-first grouped: ❌ -> ⚠️ -> ✅)
    checklist: List[str] = []
    if market_conflict:
        checklist.append(f"❌ 大盘周线方向一致（CR-05准入1）：{headwind_note}，与{model_short}做多方向存在逆风冲突")
    elif headwind_note:
        checklist.append(f"⚠️ 大盘广度偏弱：{headwind_note}，需严控总仓位与单笔风险")
    else:
        checklist.append("✅ 大盘环境：主要指数未出现系统性周线逆风")

    checklist.append("⚠️ 个人盘前心理自评（CR-00）：尚未采集，当前仅可作为研究候选/观察，不得直接实盘下单")
    checklist.append("⚠️ 财报/公告/停牌事件核查（CR-03）：筛选引擎基于纯量价结构，触发前须人工核验近期公告与业绩窗口")
    checklist.append(
        f"{'✅' if cand.req1_clear_key_level else '❌'} 必要条件1（清晰关键位）：{cand.key_level_type} {cand.key_level_price:.2f}"
    )
    checklist.append(
        f"{'✅' if cand.req2_meaningful_zone else '❌'} 必要条件2（有意义结构区）：{cand.pattern_status}（{', '.join(cand.pattern_names) or '结构位'}）"
    )
    checklist.append(
        f"{'✅' if cand.detail_score >= 2 else '❌'} 2+5 细节达标（≥2/5）：当前 {cand.detail_score}/5"
        f"（显著形态:{'是' if cand.det1_pattern_significant else '否'} / 假突破:{'是' if cand.det2_false_breakout else '否'} / "
        f"PinBar左眼:{'是' if cand.det3_pinbar_left_eye else '否'} / 周期共振:{'是' if cand.det4_htf_aligned_or_reversal else '否'} / "
        f"R:R达标:{'是' if cand.det5_conservative_rr_pass else '否'}）"
    )
    checklist.append(
        f"{'✅' if cand.det5_conservative_rr_pass else '❌'} 保守盈亏比硬门槛（扣除0.25%往返费滑后 ≥1.5:1）：当前 {cand.conservative_rr:.2f}:1"
    )

    one_sentence = (
        f"【{model_short}｜2+5细节 {cand.detail_score}/5｜R:R {cand.conservative_rr:.2f}】"
        f"已完成日线/周线通过 Core 1.2 硬闸门，触发参考 {cand.entry_trigger:.2f}、结构止损 {cand.structure_stop:.2f}、"
        f"第一目标 {cand.first_target:.2f}；"
        + ("但大盘周线逆风且未做心理自评，当前仅列为研究候选观察，勿盲目追单。" if market_conflict else "未做心理自评，当前列为研究候选，待触发条件确认。")
    )

    no_position_advice = (
        f"研究候选先观察：不追高、不提前市价买入；仅在完成个人心理自评且满足“{cand.entry_method}”（触发 {cand.entry_trigger:.2f}）时纳入条件计划，"
        f"单笔最大风险 ≤ {CORE12_SINGLE_RISK_RATIO*100:.2f}% 净值"
        + ("（大盘周线逆风期建议减半至 ≤0.125% 或直接等待指数企稳）。" if market_conflict else "。")
    )
    has_position_advice = (
        f"若已有底仓，以结构止损 {cand.structure_stop:.2f}（-{cand.stop_distance_pct:.2f}% / {cand.stop_in_atr:.2f}×ATR）为失效红线；"
        f"抵达第一目标 {cand.first_target:.2f} 可按计划分批兑现，跌破失效位无条件离场。"
    )

    # Three-scenario & risk control summary inside entry_plan / risk_control
    entry_plan_text = (
        f"{cand.entry_method} | 乐观情景：{cand.bull_scenario} | "
        f"震荡情景：{cand.range_scenario} | 失效情景：{cand.bear_scenario}"
    )
    risk_control_text = (
        f"{cand.risk_formula_note} | 组合总开放风险 ≤{CORE12_TOTAL_RISK_RATIO*100:.2f}%，"
        f"单日亏损达 {CORE12_DAILY_STOP_RATIO*100:.2f}% 强制停手 | 失效条件：{cand.invalidation_condition}"
    )

    # Candlestick evidence (explicitly tagged as Q/C non-scoring)
    candlestick_patterns = [
        {
            "pattern": f"{code} {name}（Q/C形态标签，不计入2+5分）",
            "date": cand.trade_date,
            "direction": "bullish" if model_short in ("模型A", "模型B", "模型C") else "neutral",
            "status": cand.pattern_status,
        }
        for code, name in zip(cand.pattern_codes, cand.pattern_names)
    ]

    dashboard: Dict[str, Any] = {
        "intelligence": {
            "sentiment_summary": (
                f"Core 1.2 全市场量化筛选（{trade_date} 已完成日/周线）："
                f"当日广度 涨{breadth.advancing}/跌{breadth.declining}（涨跌比 {breadth.adv_dec_ratio}），"
                f"个股 RS 排名 {rs_str}（{'RS线向上' if cand.rs_line_up else 'RS线未向上'}），趋势阶段：{cand.trend_stage}。"
            ),
            "earnings_outlook": (
                "本引擎为纯规则量价筛选，未接入实时财报/公告抓取；按 Core 1.2 CR-03，实盘触发前必须人工核查财报窗、解禁及重大公告。"
            ),
            "risk_alerts": risk_alerts,
            "positive_catalysts": catalysts,
            "latest_news": (
                f"数据口径：前复权已完成日线 {cand.daily_bars} 根 + 周线 {cand.weekly_bars} 根（数据源：{cand.data_source}，质量等级 {cand.data_quality}）；"
                f"排除其他模型原因：{cand.excluded_models_note}"
            ),
        },
        "core_conclusion": {
            "one_sentence": one_sentence,
            "time_sensitivity": (
                "先观察等待大盘周线企稳与触发确认" if market_conflict else "条件触发有效（严禁市价追高）"
            ),
            "position_advice": {
                "no_position": no_position_advice,
                "has_position": has_position_advice,
            },
        },
        "data_perspective": {
            "trend_status": {
                "ma_alignment": ma_alignment,
                "is_bullish": is_bullish_ma,
                "trend_score": score,
            },
            "price_position": {
                "current_price": f"{cand.close:.2f}（{cand.change_pct:+.2f}%）",
                "ma5": f"{cand.ma5:.2f}",
                "ma10": f"{cand.ma10:.2f}",
                "ma20": f"{cand.ma20:.2f} · MA50 {cand.ma50:.2f} · MA200 {cand.ma200:.2f}",
                "bias_ma5": bias_ma5,
                "bias_status": bias_status,
                "support_level": f"{cand.structure_stop:.2f}（结构止损 / 关键位 {cand.key_level_price:.2f}）",
                "resistance_level": f"{cand.first_target:.2f}（第一目标） / {cand.second_target:.2f}（第二目标）",
            },
            "volume_analysis": {
                "volume_ratio": rvol_str,
                "volume_status": vol_status,
                "turnover_rate": f"{cand.turnover_pct:.2f}",
                "volume_meaning": (
                    f"前20根均量口径 RVOL20={rvol_str}，成交额 {cand.amount_million_cny/100.0:.2f} 亿元；"
                    f"RSI14={cand.rsi14:.1f} / ADX14={cand.adx14:.1f} / ATR14={cand.atr14:.2f} / MACD(H)={cand.macd_h:+.4f}。"
                ),
            },
        },
        "battle_plan": {
            "sniper_points": {
                "ideal_buy": f"{cand.entry_trigger:.2f}（{cand.entry_method}）",
                "secondary_buy": f"{cand.key_level_price:.2f}（{cand.key_level_type}，回踩不破观察）",
                "stop_loss": f"{cand.structure_stop:.2f}（结构止损，距触发 -{cand.stop_distance_pct:.2f}% / {cand.stop_in_atr:.2f}×ATR）",
                "take_profit": f"{cand.first_target:.2f}（第一目标，扣费后 R:R {cand.conservative_rr:.2f}:1） / 第二目标 {cand.second_target:.2f}",
            },
            "position_strategy": {
                "suggested_position": (
                    f"单笔风险 ≤{CORE12_SINGLE_RISK_RATIO*100:.2f}% 净值（单位风险 {cand.unit_risk:.2f} 元/股"
                    + ("，大盘逆风建议观察或减半）" if market_conflict else "）")
                ),
                "entry_plan": entry_plan_text,
                "risk_control": risk_control_text,
            },
            "action_checklist": checklist,
        },
        "signal_attribution": {
            "weights": {
                "technical": 70,
                "trend_rs": 30,
            },
            "strongest_bullish_signal": (
                f"{cand.primary_model} 结构确认（{cand.pattern_status}），2+5 细节 {cand.detail_score}/5，"
                f"计费后保守 R:R {cand.conservative_rr:.2f}:1，RS 排名 {rs_str}。"
            ),
            "strongest_bearish_signal": (
                (f"大盘逆风：{headwind_note}；" if headwind_note else "")
                + ("；".join(cand.counter_evidence[:2]) if cand.counter_evidence else "需警惕触发后假突破与流动性波动。")
            ),
        },
        "core12_meta": cand.to_dict(),
    }

    return AnalysisResult(
        code=cand.code,
        name=cand.name,
        sentiment_score=score,
        trend_prediction=trend_prediction,
        operation_advice=operation_advice,
        decision_type=decision_type,
        confidence_level=confidence_level,
        report_language="zh",
        action=action,
        action_label=action_label,
        dashboard=dashboard,
        trend_analysis=f"{cand.primary_model}：{cand.model_reason}。周线 {cand.weekly_trend} / 日线 {cand.daily_trend}（{cand.trend_stage}）。",
        short_term_outlook=cand.bull_scenario,
        medium_term_outlook=cand.range_scenario,
        technical_analysis=(
            f"RSI14={cand.rsi14:.1f}, ADX14={cand.adx14:.1f}, ATR14={cand.atr14:.2f}, "
            f"MACD(H)={cand.macd_h:+.4f} / 2H={cand.macd_2h:+.4f}, KDJ=({cand.kdj_k:.1f}/{cand.kdj_d:.1f}/{cand.kdj_j:.1f})"
        ),
        ma_analysis=f"MA5={cand.ma5:.2f} / MA10={cand.ma10:.2f} / MA20={cand.ma20:.2f} / MA50={cand.ma50:.2f} / MA200={cand.ma200:.2f}",
        volume_analysis=f"RVOL20={rvol_str}（前20根均量口径），成交额 {cand.amount_million_cny/100.0:.2f} 亿元，换手率 {cand.turnover_pct:.2f}%",
        pattern_analysis=f"{cand.pattern_status}：{', '.join(cand.pattern_names) or '结构关键位'}",
        analysis_summary=one_sentence,
        key_points=" | ".join(catalysts),
        risk_warning=" | ".join(risk_alerts),
        buy_reason=f"Core 1.2 {cand.primary_model}（2+5 细节 {cand.detail_score}/5，保守 R:R {cand.conservative_rr:.2f}:1）",
        market_snapshot=None,
        search_performed=False,
        news_result_count=None,
        news_result_count_known=True,
        news_evidence_present=False,
        data_sources=f"Core 1.2 全市场引擎 ({cand.data_source}, {cand.daily_bars}日qfq)",
        success=True,
        current_price=cand.close,
        change_pct=cand.change_pct,
        model_used="deterministic/core-1.2-rule-engine",
        query_id=query_id,
        candlestick_patterns=candlestick_patterns,
    )


def render_dsa_market_review_header(result: Dict[str, Any]) -> str:
    """Render DSA-style 「🎯 大盘复盘 + Core 1.2 全市场筛选漏斗」 header block."""
    breadth: MarketBreadth = result["breadth"]
    indices: List[IndexSummary] = result["indices"]
    funnel: Dict[str, Any] = result["funnel"]
    trade_date = str(result["trade_date"])
    weekly_down = [idx.name for idx in indices if "下降" in str(idx.weekly_trend)]
    weak_breadth = breadth.adv_dec_ratio is not None and breadth.adv_dec_ratio < 0.5
    is_intraday = bool(funnel.get("is_intraday_snapshot", False))

    lines: List[str] = [
        f"# 🎯 {trade_date} 大盘复盘与 Core 1.2 全市场筛选（daily_stock_analysis 基座）",
        "",
        f"> **规则版本**：{result['rule_version']} | **已完成日/周线截止日**：`{trade_date}` | **快照时间**：{breadth.snapshot_time_bj}"
        + ("（当前盘中，K线与指标严格采用最近已完成交易日收盘口径）" if is_intraday else "（已完成收盘口径）"),
        "> **准入声明（CR-00 / CR-05）**：未采集个人盘前心理自评与资金授权，以下所有入选标的均为 **研究候选/观望**，不构成实盘准入通过或投资建议。",
        "",
        "## 📊 主要指数（已完成日线 & 周线）",
        "",
        "| 指数 | 交易日 | 收盘 | 涨跌幅 | 周线趋势 | 日线结构 | MA20 | MA50 | MA200 | RSI14 | ADX14 |",
        "| :--- | :--- | ---: | ---: | :--- | :--- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for idx in indices:
        arrow = "🟢" if idx.change_pct > 0 else ("🔴" if idx.change_pct < 0 else "⚪")
        lines.append(
            f"| **{idx.name}** (`{idx.symbol}`) | {idx.trade_date} | {idx.close:.2f} | {arrow}{idx.change_pct:+.2f}% | "
            f"{idx.weekly_trend} | {idx.daily_trend} | {idx.ma20:.2f} | {idx.ma50:.2f} | {idx.ma200:.2f} | "
            f"{idx.rsi14:.1f} | {idx.adx14:.1f} |"
        )

    lines.extend([
        "",
        "## 📈 市场概况与筛选漏斗",
        "",
        f"- **全市场广度**：上涨 **{breadth.advancing}** | 下跌 **{breadth.declining}** | 平盘 {breadth.flat}"
        f"（涨跌比 `{breadth.adv_dec_ratio}`）| 近似涨停 **{breadth.limit_up_approx}** | 近似跌停 **{breadth.limit_down_approx}** | 成交额 **{breadth.total_amount_billion_cny:.2f} 亿元**",
        f"- **全市场漏斗**：全市场 `{funnel['total_a_shares_snapshot']}` 只 → 正常交易非ST/退市 `{funnel['after_exclude_st_and_delist']}` 只"
        f" → 成交额≥`{funnel['min_amount_million_cny']/100:.1f}`亿 `{funnel['after_liquidity_filter']}` 只"
        f" → 有效260日预热 **`{funnel['valid_260d_evaluated']}`** 只（预热不足 {funnel['insufficient_260d_warmup_excluded']} / 抓取失败 {funnel['history_fetch_failed']}）"
        f" → 匹配唯一主模型 `{funnel['matched_primary_model']}` 只（`{json.dumps(funnel['model_distribution'], ensure_ascii=False)}`）"
        f" → **通过统一 2+5 硬闸门 `{funnel['passed_2plus5_hard_gate']}` 只**（另有 `{funnel['watch_only_unconfirmed_or_rr_low']}` 只降级观察）",
    ])

    if weekly_down or weak_breadth:
        lines.extend([
            "",
            "> [!WARNING]",
            "> **🚨 大盘环境警报（CR-03 / CR-05 / CR-06）**："
            + (f"{'、'.join(weekly_down)}周线趋势为“下降”；" if weekly_down else "")
            + (f"全市场涨跌比仅 `{breadth.adv_dec_ratio}`，广度显著偏弱。" if weak_breadth else ""),
            "> 按 Core 1.2，做多模型 A/B 的准入第 1 条（大级别方向一致）不成立或存疑；所有候选均降级为**观望/研究候选**，建议等待指数周线企稳，若模拟跟踪须严格遵守单笔风险 ≤0.25%（逆风期减半）、总风险 ≤0.75%、日停 1%。",
        ])

    lines.extend(["", "---", ""])
    return "\n".join(lines)


def render_dsa_core12_markdown(
    result: Dict[str, Any],
    top_n: int = 15,
    query_id: Optional[str] = None,
) -> tuple[str, List[AnalysisResult]]:
    """
    Build `AnalysisResult` objects and render the full native DSA Decision Dashboard Markdown
    via `NotificationService.generate_dashboard_report(...)`.
    """
    breadth: MarketBreadth = result["breadth"]
    indices: List[IndexSummary] = result["indices"]
    passed: List[Core12Candidate] = result["passed_candidates"]
    watch: List[Core12Candidate] = result["watch_candidates"]
    trade_date = str(result["trade_date"])

    selected = passed[:top_n]
    analysis_results = [
        candidate_to_analysis_result(c, breadth, indices, trade_date, query_id=query_id)
        for c in selected
    ]

    header_md = render_dsa_market_review_header(result)

    if analysis_results:
        notifier = NotificationService()
        dashboard_md = notifier.generate_dashboard_report(analysis_results, report_date=trade_date)
    else:
        dashboard_md = (
            f"# 🎯 {trade_date} 决策仪表盘\n\n"
            "> 本交易日全市场无标的完全满足 Core 1.2 统一 2+5 硬性闸门（CR-01 / CR-08：无合格信号时坚持等待，不为报告制造机会）。\n"
        )

    appendix_lines: List[str] = []
    if watch:
        appendix_lines.extend([
            "",
            "---",
            "",
            f"## 👀 Core 1.2 观察名单（匹配主模型但未通过 2+5 硬闸门，展示前 {min(len(watch), 15)} / 共 {len(watch)} 只）",
            "",
            "| 代码 | 名称 | 主模型 | 收盘(涨跌) | 2+5细节 | 保守R:R | 状态 | 主要未通过原因 |",
            "| :--- | :--- | :--- | ---: | :---: | ---: | :--- | :--- |",
        ])
        for w in watch[:15]:
            reasons = []
            if w.pattern_status != "结构确认":
                reasons.append(f"状态:{w.pattern_status}")
            if w.detail_score < 2:
                reasons.append(f"细节{w.detail_score}/5<2")
            if not w.det5_conservative_rr_pass:
                reasons.append(f"R:R {w.conservative_rr:.2f}<1.5")
            if not (w.req1_clear_key_level and w.req2_meaningful_zone):
                reasons.append("必要条件未齐")
            appendix_lines.append(
                f"| `{w.code}` | {w.name} | {_model_short_code(w.primary_model)} | {w.close:.2f} ({w.change_pct:+.2f}%) | "
                f"{w.detail_score}/5 | {w.conservative_rr:.2f} | {w.pattern_status} | {'、'.join(reasons) or '观察'} |"
            )

    full_md = header_md + dashboard_md + ("\n".join(appendix_lines) if appendix_lines else "")
    return full_md, analysis_results


def render_dsa_core12_html(
    result: Dict[str, Any],
    analysis_results: Optional[Sequence[AnalysisResult]] = None,
    top_n: int = 25,
) -> str:
    """Render a standalone, theme-adaptive interactive DSA x Core 1.2 Decision Dashboard HTML."""
    breadth: MarketBreadth = result["breadth"]
    indices: List[IndexSummary] = result["indices"]
    funnel: Dict[str, Any] = result["funnel"]
    passed: List[Core12Candidate] = result["passed_candidates"][:top_n]
    watch: List[Core12Candidate] = result["watch_candidates"][:20]
    trade_date = str(result["trade_date"])

    if analysis_results is None:
        analysis_results = [
            candidate_to_analysis_result(c, breadth, indices, trade_date) for c in passed
        ]
    score_map = {r.code: r.sentiment_score for r in analysis_results}
    res_map = {r.code: r for r in analysis_results}

    def _pack_cand(c: Core12Candidate) -> Dict[str, Any]:
        r = res_map.get(c.code)
        dash = (r.dashboard if r and isinstance(r.dashboard, dict) else {}) or {}
        intel = dash.get("intelligence", {})
        core = dash.get("core_conclusion", {})
        battle = dash.get("battle_plan", {})
        return {
            "code": c.code,
            "name": c.name,
            "model": c.primary_model,
            "model_short": _model_short_code(c.primary_model),
            "score": score_map.get(c.code, 53),
            "trend_pred": r.trend_prediction if r else "震荡",
            "close": c.close,
            "chg": c.change_pct,
            "amt_yi": round(c.amount_million_cny / 100.0, 2),
            "turn": c.turnover_pct,
            "w_trend": c.weekly_trend,
            "d_trend": c.daily_trend,
            "stage": c.trend_stage,
            "detail": c.detail_score,
            "rr": c.conservative_rr,
            "rs": c.rs_rank,
            "rs_up": c.rs_line_up,
            "r60": c.ret_60d_pct,
            "d52h": c.dist_52w_high_pct,
            "s2": c.stage2_checks_passed,
            "vcp": c.vcp_observed,
            "ma5": c.ma5,
            "ma10": c.ma10,
            "ma20": c.ma20,
            "ma50": c.ma50,
            "ma200": c.ma200,
            "rsi": c.rsi14,
            "adx": c.adx14,
            "atr": c.atr14,
            "rvol": c.rvol20,
            "macdh": c.macd_h,
            "key_p": c.key_level_price,
            "key_t": c.key_level_type,
            "pats": c.pattern_names,
            "pstat": c.pattern_status,
            "reason": c.model_reason,
            "excl": c.excluded_models_note,
            "method": c.entry_method,
            "trig": c.entry_trigger,
            "stop": c.structure_stop,
            "t1": c.first_target,
            "t2": c.second_target,
            "urisk": c.unit_risk,
            "sdist": c.stop_distance_pct,
            "satr": c.stop_in_atr,
            "bull": c.bull_scenario,
            "rng": c.range_scenario,
            "bear": c.bear_scenario,
            "inv": c.invalidation_condition,
            "one_sentence": core.get("one_sentence", ""),
            "no_pos": (core.get("position_advice") or {}).get("no_position", ""),
            "has_pos": (core.get("position_advice") or {}).get("has_position", ""),
            "risk_alerts": intel.get("risk_alerts", []),
            "catalysts": intel.get("positive_catalysts", []),
            "checklist": battle.get("action_checklist", []),
            "data_source": c.data_source,
            "daily_bars": c.daily_bars,
            "weekly_bars": c.weekly_bars,
        }

    payload = {
        "trade_date": trade_date,
        "rule_version": result.get("rule_version", "Core 1.2"),
        "breadth": breadth.to_dict(),
        "indices": [i.to_dict() for i in indices],
        "funnel": funnel,
        "passed": [_pack_cand(c) for c in passed],
        "watch": [
            {
                "code": w.code,
                "name": w.name,
                "model": w.primary_model,
                "model_short": _model_short_code(w.primary_model),
                "close": w.close,
                "chg": w.change_pct,
                "detail": w.detail_score,
                "rr": w.conservative_rr,
                "pstat": w.pattern_status,
                "rs": w.rs_rank,
                "trig": w.entry_trigger,
                "stop": w.structure_stop,
                "t1": w.first_target,
            }
            for w in watch
        ],
    }
    data_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>Core 1.2 × daily_stock_analysis 决策仪表盘 ({trade_date})</title>
  <script src="https://www.gstatic.com/antigravity/web/dev/tailwindcss.min.js"></script>
</head>
<body class="bg-[var(--background)] text-[var(--foreground)] antialiased p-0 m-0">
  <div id="app" class="max-w-7xl mx-auto px-3 sm:px-6 py-4 sm:py-6 space-y-4 min-w-0">
    <!-- Header -->
    <header class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 sm:p-5 flex flex-col gap-3">
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div class="flex flex-wrap items-center gap-2">
            <span class="px-2 py-0.5 rounded-md text-xs font-semibold bg-[var(--primary)] text-[var(--primary-foreground)]">daily_stock_analysis 基座</span>
            <span class="px-2 py-0.5 rounded-md text-xs font-medium border border-[var(--border)] text-[var(--muted-foreground)]">Core 1.2 规则引擎</span>
            <span id="meta-date" class="text-xs text-[var(--muted-foreground)] font-mono"></span>
          </div>
          <h1 class="text-lg sm:text-xl font-bold mt-1.5 tracking-tight">🎯 <span id="hdr-date"></span> 决策仪表盘 &amp; 全市场选股</h1>
        </div>
        <div class="flex flex-wrap items-center gap-2 text-xs font-medium">
          <span class="px-2.5 py-1 rounded-lg border border-[var(--border)] bg-[var(--background)]">🟢 买入: <strong class="font-mono">0</strong></span>
          <span class="px-2.5 py-1 rounded-lg border border-[var(--warning)] text-[var(--warning)] bg-[var(--background)]">🟡 观望/研究候选: <strong id="cnt-passed" class="font-mono">0</strong></span>
          <span class="px-2.5 py-1 rounded-lg border border-[var(--border)] bg-[var(--background)]">🔴 卖出: <strong class="font-mono">0</strong></span>
          <span class="px-2.5 py-1 rounded-lg border border-[var(--border)] bg-[var(--background)] text-[var(--muted-foreground)]">👀 观察池: <strong id="cnt-watch" class="font-mono">0</strong></span>
        </div>
      </div>

      <!-- Market Headwind Warning -->
      <div id="market-alert" class="hidden rounded-lg border border-[var(--warning)] bg-[var(--background)] p-3 text-xs leading-relaxed">
        <div class="font-semibold text-[var(--warning)] mb-1">🚨 大盘环境警报（CR-03 / CR-05 / CR-06）</div>
        <div id="market-alert-body" class="text-[var(--foreground)]"></div>
      </div>

      <!-- Indices + Funnel Grid -->
      <div class="grid grid-cols-2 lg:grid-cols-4 gap-2.5" id="indices-grid"></div>
      <div class="pt-2 border-t border-[var(--card-border)] flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs text-[var(--muted-foreground)]" id="funnel-bar"></div>
    </header>

    <!-- Mode Switch + Filters -->
    <div class="flex flex-wrap items-center justify-between gap-2.5">
      <div class="flex flex-wrap items-center gap-1.5" id="tab-strip">
        <button data-tab="passed" class="tab-btn px-3 py-1.5 rounded-lg text-xs font-semibold border border-[var(--border)]">通过 2+5 候选</button>
        <button data-tab="watch" class="tab-btn px-3 py-1.5 rounded-lg text-xs font-semibold border border-[var(--border)]">观察名单 Top20</button>
      </div>
      <div class="flex flex-wrap items-center gap-2">
        <div class="flex flex-wrap items-center gap-1" id="model-filters"></div>
        <input id="search-input" type="text" placeholder="搜索代码或名称..." class="px-3 py-1.5 rounded-lg text-xs bg-[var(--card)] border border-[var(--border)] text-[var(--foreground)] placeholder-[var(--placeholder)] focus:outline-none focus:border-[var(--primary)] w-44" />
      </div>
    </div>

    <!-- Main Master-Detail Dashboard -->
    <div id="passed-view" class="grid grid-cols-1 lg:grid-cols-12 gap-4 items-start">
      <!-- Left: DSA Summary List -->
      <aside class="lg:col-span-4 bg-[var(--card)] border border-[var(--border)] rounded-xl overflow-hidden">
        <div class="px-4 py-2.5 border-b border-[var(--card-border)] flex items-center justify-between">
          <span class="text-xs font-semibold">📊 分析结果摘要（点击查看仪表盘）</span>
          <span id="list-count" class="text-xs font-mono text-[var(--muted-foreground)]"></span>
        </div>
        <div id="stock-list" class="divide-y divide-[var(--card-border)] max-h-[760px] overflow-y-auto"></div>
      </aside>

      <!-- Right: Selected Stock Full DSA Decision Dashboard -->
      <main id="detail-pane" class="lg:col-span-8 space-y-3 min-w-0"></main>
    </div>

    <!-- Watch List View -->
    <div id="watch-view" class="hidden bg-[var(--card)] border border-[var(--border)] rounded-xl overflow-hidden">
      <div class="px-4 py-3 border-b border-[var(--card-border)] text-xs font-semibold">👀 观察池（匹配唯一主模型但未通过 2+5 硬闸门）</div>
      <div class="overflow-x-auto">
        <table class="w-full text-xs text-left">
          <thead class="border-b border-[var(--card-border)] text-[var(--muted-foreground)]">
            <tr>
              <th class="px-3 py-2">代码 / 名称</th>
              <th class="px-3 py-2">主模型</th>
              <th class="px-3 py-2 text-right">收盘(涨跌)</th>
              <th class="px-3 py-2 text-center">2+5细节</th>
              <th class="px-3 py-2 text-right">保守R:R</th>
              <th class="px-3 py-2 text-right">RS排名</th>
              <th class="px-3 py-2">形态状态</th>
              <th class="px-3 py-2 text-right">触发 / 止损 / 目标1</th>
            </tr>
          </thead>
          <tbody id="watch-tbody" class="divide-y divide-[var(--card-border)]"></tbody>
        </table>
      </div>
    </div>

    <footer class="text-xs text-[var(--muted-foreground)] text-center py-2">
      基于 <strong>daily_stock_analysis</strong> 决策仪表盘基座 × <strong>Core 1.2</strong> 规则引擎 · 未完成个人盘前心理自评前，全部结果仅为研究候选/观察，不构成实盘准入或投资建议。
    </footer>
  </div>

  <script>
    const DATA = {data_json};
    let activeTab = "passed";
    let activeModel = "ALL";
    let searchQuery = "";
    let selectedCode = DATA.passed.length ? DATA.passed[0].code : null;
    let navCapital = 100000;
    let riskPct = 0.125; // Default halved under weekly headwind

    const fmt = (n, d = 2) => (n === null || n === undefined || Number.isNaN(Number(n))) ? "N/A" : Number(n).toFixed(d);

    function initHeader() {{
      document.getElementById("hdr-date").textContent = DATA.trade_date;
      document.getElementById("meta-date").textContent = `已完成日/周线截止: ${{DATA.trade_date}} · 快照: ${{DATA.breadth.snapshot_time_bj}}`;
      document.getElementById("cnt-passed").textContent = DATA.passed.length;
      document.getElementById("cnt-watch").textContent = DATA.funnel.watch_only_unconfirmed_or_rr_low;

      const downNames = DATA.indices.filter(i => String(i.weekly_trend).includes("下降")).map(i => i.name);
      if (downNames.length || (DATA.breadth.adv_dec_ratio !== null && DATA.breadth.adv_dec_ratio < 0.5)) {{
        const box = document.getElementById("market-alert");
        box.classList.remove("hidden");
        document.getElementById("market-alert-body").innerHTML =
          `<strong>${{downNames.join("、")}}</strong> 周线趋势为“下降”；全市场涨 <strong>${{DATA.breadth.advancing}}</strong> / 跌 <strong>${{DATA.breadth.declining}}</strong>（涨跌比 <span class="font-mono">${{DATA.breadth.adv_dec_ratio}}</span>）。` +
          `按 Core 1.2，做多模型 A/B 与大级别逆风冲突且未完成心理自评，所有候选一律标记为<strong>🟡 观望（研究候选）</strong>，风控计算器默认已切换至逆风半仓风险（0.125%）。`;
      }} else {{
        riskPct = 0.25;
      }}

      const idxGrid = document.getElementById("indices-grid");
      idxGrid.innerHTML = DATA.indices.map(i => {{
        const up = i.change_pct >= 0;
        const chgColor = up ? "text-[var(--success)]" : "text-[var(--error)]";
        return `
          <div class="rounded-lg border border-[var(--card-border)] bg-[var(--background)] p-3">
            <div class="flex items-center justify-between gap-1">
              <span class="text-xs font-semibold truncate">${{i.name}}</span>
              <span class="text-xs font-mono text-[var(--muted-foreground)]">${{i.symbol}}</span>
            </div>
            <div class="mt-1 flex items-baseline justify-between gap-2">
              <span class="text-base font-bold font-mono tabular-nums">${{fmt(i.close)}}</span>
              <span class="text-xs font-mono font-semibold ${{chgColor}}">${{i.change_pct >= 0 ? "+" : ""}}${{fmt(i.change_pct)}}%</span>
            </div>
            <div class="mt-1.5 flex items-center justify-between text-xs text-[var(--muted-foreground)]">
              <span>周线: <strong class="text-[var(--warning)]">${{i.weekly_trend}}</strong></span>
              <span>日线: ${{i.daily_trend}} · RSI ${{fmt(i.rsi14, 1)}}</span>
            </div>
          </div>`;
      }}).join("");

      const f = DATA.funnel;
      document.getElementById("funnel-bar").innerHTML = [
        `全市场快照 <strong class="text-[var(--foreground)] font-mono">${{f.total_a_shares_snapshot}}</strong>`,
        `非ST正常交易 <strong class="text-[var(--foreground)] font-mono">${{f.after_exclude_st_and_delist}}</strong>`,
        `成交额≥${{f.min_amount_million_cny/100}}亿 <strong class="text-[var(--foreground)] font-mono">${{f.after_liquidity_filter}}</strong>`,
        `260日有效评估 <strong class="text-[var(--foreground)] font-mono">${{f.valid_260d_evaluated}}</strong>`,
        `匹配主模型 <strong class="text-[var(--foreground)] font-mono">${{f.matched_primary_model}}</strong>`,
        `通过2+5硬闸门 <strong class="text-[var(--primary)] font-mono">${{f.passed_2plus5_hard_gate}}</strong>`,
      ].join(` <span class="opacity-50">→</span> `);
    }}

    function renderModelFilters() {{
      const counts = {{ ALL: DATA.passed.length }};
      DATA.passed.forEach(c => {{ counts[c.model_short] = (counts[c.model_short] || 0) + 1; }});
      const models = ["ALL", ...Object.keys(counts).filter(k => k !== "ALL").sort()];
      const wrap = document.getElementById("model-filters");
      wrap.innerHTML = models.map(m => {{
        const active = activeModel === m;
        const label = m === "ALL" ? `全部 (${{counts.ALL}})` : `${{m}} (${{counts[m]}})`;
        return `<button data-model="${{m}}" class="model-btn px-2.5 py-1 rounded-lg text-xs border ${{active ? "bg-[var(--primary)] text-[var(--primary-foreground)] border-[var(--primary)] font-semibold" : "bg-[var(--card)] border-[var(--border)] text-[var(--muted-foreground)]"}}">${{label}}</button>`;
      }}).join("");
      wrap.querySelectorAll(".model-btn").forEach(btn => {{
        btn.onclick = () => {{ activeModel = btn.dataset.model; renderAll(); }};
      }});
    }}

    function getFilteredPassed() {{
      const q = searchQuery.trim().toLowerCase();
      return DATA.passed.filter(c => {{
        if (activeModel !== "ALL" && c.model_short !== activeModel) return false;
        if (q && !c.code.toLowerCase().includes(q) && !c.name.toLowerCase().includes(q)) return false;
        return true;
      }});
    }}

    function renderList() {{
      const list = getFilteredPassed();
      document.getElementById("list-count").textContent = `${{list.length}} 只`;
      if (list.length && !list.some(x => x.code === selectedCode)) {{
        selectedCode = list[0].code;
      }}
      const el = document.getElementById("stock-list");
      if (!list.length) {{
        el.innerHTML = `<div class="p-6 text-center text-xs text-[var(--muted-foreground)]">无匹配候选标的</div>`;
        document.getElementById("detail-pane").innerHTML = `<div class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-8 text-center text-xs text-[var(--muted-foreground)]">请调整筛选条件</div>`;
        return;
      }}
      el.innerHTML = list.map(c => {{
        const isSel = c.code === selectedCode;
        const chgCls = c.chg >= 0 ? "text-[var(--success)]" : "text-[var(--error)]";
        return `
          <button data-code="${{c.code}}" class="stock-row w-full text-left px-4 py-3 transition-colors ${{isSel ? "bg-[var(--background)] border-l-4 border-l-[var(--primary)]" : "hover:bg-[var(--background)]"}}">
            <div class="flex items-center justify-between gap-2">
              <div class="min-w-0">
                <span class="text-sm font-bold">${{c.name}}</span>
                <span class="ml-1.5 text-xs font-mono text-[var(--muted-foreground)]">${{c.code}}</span>
              </div>
              <span class="px-2 py-0.5 rounded text-xs font-semibold border border-[var(--border)]">${{c.model_short}}</span>
            </div>
            <div class="mt-1.5 flex items-center justify-between text-xs">
              <span class="text-[var(--warning)] font-medium">🟡 观望 · 评分 <strong class="font-mono">${{c.score}}</strong></span>
              <span class="font-mono tabular-nums">${{fmt(c.close)}} <span class="${{chgCls}}">(${{c.chg >= 0 ? "+" : ""}}${{fmt(c.chg)}}%)</span></span>
            </div>
            <div class="mt-1 flex items-center justify-between text-xs text-[var(--muted-foreground)] font-mono">
              <span>2+5细节 ${{c.detail}}/5</span>
              <span>R:R ${{fmt(c.rr)}}:1</span>
              <span>RS ${{fmt(c.rs, 0)}}${{c.rs_up ? "↑" : ""}}</span>
            </div>
          </button>`;
      }}).join("");
      el.querySelectorAll(".stock-row").forEach(btn => {{
        btn.onclick = () => {{ selectedCode = btn.dataset.code; renderList(); renderDetail(); }};
      }});
      renderDetail();
    }}

    function renderDetail() {{
      const c = DATA.passed.find(x => x.code === selectedCode);
      const pane = document.getElementById("detail-pane");
      if (!c) return;

      const bias5 = c.ma5 > 0 ? ((c.close / c.ma5 - 1) * 100) : 0;
      const riskBudget = navCapital * (riskPct / 100);
      const rawShares = c.urisk > 0 ? Math.floor(riskBudget / c.urisk) : 0;
      const lotShares = Math.floor(rawShares / 100) * 100;
      const estCost = lotShares * c.trig;
      const posPct = navCapital > 0 ? (estCost / navCapital * 100) : 0;
      const rrWidth = Math.min(100, Math.max(20, (c.rr / 6.0) * 100));

      pane.innerHTML = `
        <!-- Core Conclusion Card -->
        <section class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 sm:p-5 space-y-3">
          <div class="flex flex-wrap items-center justify-between gap-2 pb-3 border-b border-[var(--card-border)]">
            <div>
              <div class="flex flex-wrap items-center gap-2">
                <h2 class="text-lg font-bold">⚪ ${{c.name}} <span class="font-mono text-sm text-[var(--muted-foreground)]">(${{c.code}})</span></h2>
                <span class="px-2 py-0.5 rounded-md text-xs font-semibold bg-[var(--primary)] text-[var(--primary-foreground)]">${{c.model}}</span>
                <span class="px-2 py-0.5 rounded-md text-xs border border-[var(--warning)] text-[var(--warning)]">观望 · 研究候选</span>
              </div>
              <p class="text-xs text-[var(--muted-foreground)] mt-1">${{c.reason}}</p>
            </div>
            <div class="text-right">
              <div class="text-xs text-[var(--muted-foreground)]">DSA 展示评分</div>
              <div class="text-2xl font-bold font-mono tabular-nums">${{c.score}}<span class="text-xs text-[var(--muted-foreground)]">/100</span></div>
            </div>
          </div>

          <div class="rounded-lg bg-[var(--background)] border border-[var(--card-border)] p-3 text-xs leading-relaxed">
            <div class="font-semibold mb-1">📌 一句话决策</div>
            <div>${{c.one_sentence}}</div>
          </div>

          <div class="grid grid-cols-1 sm:grid-cols-2 gap-2.5 text-xs">
            <div class="rounded-lg border border-[var(--card-border)] p-3 bg-[var(--background)]">
              <div class="font-semibold mb-1">🆕 空仓者建议</div>
              <p class="text-[var(--muted-foreground)] leading-relaxed">${{c.no_pos}}</p>
            </div>
            <div class="rounded-lg border border-[var(--card-border)] p-3 bg-[var(--background)]">
              <div class="font-semibold mb-1">💼 持仓者建议</div>
              <p class="text-[var(--muted-foreground)] leading-relaxed">${{c.has_pos}}</p>
            </div>
          </div>
        </section>

        <!-- Battle Plan + Interactive Core 1.2 Risk Calculator -->
        <section class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 sm:p-5 space-y-4">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <h3 class="text-sm font-bold">🎯 作战计划与狙击点位</h3>
            <span class="text-xs font-mono text-[var(--muted-foreground)]">计费(0.25%)后保守 R:R = <strong class="text-[var(--primary)]">${{fmt(c.rr)}}:1</strong></span>
          </div>

          <div class="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
            <div class="rounded-lg border border-[var(--card-border)] bg-[var(--background)] p-3">
              <div class="text-xs text-[var(--muted-foreground)]">📍 理想触发点</div>
              <div class="text-base font-bold font-mono mt-1">${{fmt(c.trig)}}</div>
              <div class="text-xs text-[var(--muted-foreground)] mt-0.5 truncate" title="${{c.method}}">${{c.method}}</div>
            </div>
            <div class="rounded-lg border border-[var(--card-border)] bg-[var(--background)] p-3">
              <div class="text-xs text-[var(--muted-foreground)]">🧱 关键结构位</div>
              <div class="text-base font-bold font-mono mt-1">${{fmt(c.key_p)}}</div>
              <div class="text-xs text-[var(--muted-foreground)] mt-0.5 truncate">${{c.key_t}}</div>
            </div>
            <div class="rounded-lg border border-[var(--error)] bg-[var(--background)] p-3">
              <div class="text-xs text-[var(--error)]">🛡️ 结构止损</div>
              <div class="text-base font-bold font-mono text-[var(--error)] mt-1">${{fmt(c.stop)}}</div>
              <div class="text-xs text-[var(--muted-foreground)] mt-0.5 font-mono">-${{fmt(c.sdist)}}% · ${{fmt(c.satr)}}×ATR</div>
            </div>
            <div class="rounded-lg border border-[var(--success)] bg-[var(--background)] p-3">
              <div class="text-xs text-[var(--success)]">🏁 目标位 1 / 2</div>
              <div class="text-base font-bold font-mono text-[var(--success)] mt-1">${{fmt(c.t1)}}</div>
              <div class="text-xs text-[var(--muted-foreground)] mt-0.5 font-mono">第二目标 ${{fmt(c.t2)}}</div>
            </div>
          </div>

          <!-- Interactive Core 1.2 Position & Risk Calculator -->
          <div class="rounded-lg border border-[var(--card-border)] bg-[var(--background)] p-3.5 space-y-2.5">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <span class="text-xs font-semibold">💰 Core 1.2 风控仓位公式试算（仅公式演示，非实盘指令）</span>
              <div class="flex flex-wrap items-center gap-2 text-xs">
                <label class="flex items-center gap-1 text-[var(--muted-foreground)]">
                  净值(元)
                  <input id="calc-nav" type="number" step="10000" min="10000" value="${{navCapital}}" class="w-24 px-2 py-1 rounded border border-[var(--border)] bg-[var(--card)] text-[var(--foreground)] font-mono" />
                </label>
                <button id="risk-half" class="px-2 py-1 rounded border ${{riskPct === 0.125 ? "bg-[var(--primary)] text-[var(--primary-foreground)] border-[var(--primary)]" : "border-[var(--border)] text-[var(--muted-foreground)]"}}">逆风 0.125%</button>
                <button id="risk-std" class="px-2 py-1 rounded border ${{riskPct === 0.25 ? "bg-[var(--primary)] text-[var(--primary-foreground)] border-[var(--primary)]" : "border-[var(--border)] text-[var(--muted-foreground)]"}}">常规 0.25%</button>
              </div>
            </div>
            <div class="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs pt-1">
              <div><span class="text-[var(--muted-foreground)]">单笔最大亏损预算</span><div class="font-mono font-bold mt-0.5">¥${{fmt(riskBudget, 0)}}</div></div>
              <div><span class="text-[var(--muted-foreground)]">每股计划风险 1R</span><div class="font-mono font-bold mt-0.5">¥${{fmt(c.urisk, 3)}}</div></div>
              <div><span class="text-[var(--muted-foreground)]">上限股数(100整手)</span><div class="font-mono font-bold text-[var(--primary)] mt-0.5">${{lotShares}} 股</div></div>
              <div><span class="text-[var(--muted-foreground)]">对应市值 / 仓位</span><div class="font-mono font-bold mt-0.5">¥${{fmt(estCost, 0)}} (${{fmt(posPct, 1)}}%)</div></div>
            </div>
          </div>

          <!-- Risk-First Action Checklist -->
          <div class="space-y-1.5">
            <div class="text-xs font-semibold">📋 Core 1.2 × DSA 操作检查清单（风险置顶）</div>
            <ul class="space-y-1.5 text-xs">
              ${{c.checklist.map(item => `<li class="rounded-md bg-[var(--background)] border border-[var(--card-border)] px-3 py-1.5 leading-relaxed">${{item}}</li>`).join("")}}
            </ul>
          </div>
        </section>

        <!-- Intelligence & Data Perspective -->
        <div class="grid grid-cols-1 md:grid-cols-2 gap-3">
          <section class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 space-y-2.5 text-xs">
            <h3 class="text-sm font-bold">📰 风险警报与技术亮点</h3>
            <div class="space-y-1">
              <div class="font-semibold text-[var(--error)]">🚨 风险警报 &amp; 反方证据</div>
              <ul class="list-disc pl-4 space-y-1 text-[var(--muted-foreground)]">
                ${{c.risk_alerts.map(x => `<li>${{x}}</li>`).join("")}}
              </ul>
            </div>
            <div class="space-y-1 pt-2 border-t border-[var(--card-border)]">
              <div class="font-semibold text-[var(--success)]">✨ 结构催化与 Q/C 观测（不计分）</div>
              <ul class="list-disc pl-4 space-y-1 text-[var(--muted-foreground)]">
                ${{c.catalysts.map(x => `<li>${{x}}</li>`).join("")}}
              </ul>
            </div>
          </section>

          <section class="bg-[var(--card)] border border-[var(--border)] rounded-xl p-4 space-y-2.5 text-xs">
            <h3 class="text-sm font-bold">📊 数据透视 &amp; 三情景推演</h3>
            <div class="grid grid-cols-3 gap-2 font-mono">
              <div class="p-2 rounded bg-[var(--background)] border border-[var(--card-border)]"><div class="text-[var(--muted-foreground)]">MA5 / MA20</div><div class="font-semibold">${{fmt(c.ma5)}} / ${{fmt(c.ma20)}}</div></div>
              <div class="p-2 rounded bg-[var(--background)] border border-[var(--card-border)]"><div class="text-[var(--muted-foreground)]">MA50 / 200</div><div class="font-semibold">${{fmt(c.ma50)}} / ${{fmt(c.ma200)}}</div></div>
              <div class="p-2 rounded bg-[var(--background)] border border-[var(--card-border)]"><div class="text-[var(--muted-foreground)]">MA5 乖离</div><div class="font-semibold">${{bias5 >= 0 ? "+" : ""}}${{fmt(bias5)}}%</div></div>
              <div class="p-2 rounded bg-[var(--background)] border border-[var(--card-border)]"><div class="text-[var(--muted-foreground)]">RVOL20 / 成交</div><div class="font-semibold">${{fmt(c.rvol)}} · ${{fmt(c.amt_yi)}}亿</div></div>
              <div class="p-2 rounded bg-[var(--background)] border border-[var(--card-border)]"><div class="text-[var(--muted-foreground)]">RSI14 / ADX</div><div class="font-semibold">${{fmt(c.rsi, 1)}} / ${{fmt(c.adx, 1)}}</div></div>
              <div class="p-2 rounded bg-[var(--background)] border border-[var(--card-border)]"><div class="text-[var(--muted-foreground)]">RS排名 / 60日</div><div class="font-semibold">${{fmt(c.rs, 1)}} · ${{c.r60 >= 0 ? "+" : ""}}${{fmt(c.r60, 1)}}%</div></div>
            </div>
            <div class="space-y-1.5 pt-2 border-t border-[var(--card-border)] text-[var(--muted-foreground)] leading-relaxed">
              <div><strong class="text-[var(--success)]">乐观：</strong>${{c.bull}}</div>
              <div><strong class="text-[var(--foreground)]">震荡：</strong>${{c.rng}}</div>
              <div><strong class="text-[var(--error)]">失效：</strong>${{c.bear}}</div>
            </div>
          </section>
        </div>
      `;

      document.getElementById("calc-nav").onchange = (e) => {{
        const v = Number(e.target.value);
        if (v >= 10000) {{ navCapital = v; renderDetail(); }}
      }};
      document.getElementById("risk-half").onclick = () => {{ riskPct = 0.125; renderDetail(); }};
      document.getElementById("risk-std").onclick = () => {{ riskPct = 0.25; renderDetail(); }};
    }}

    function renderWatch() {{
      const q = searchQuery.trim().toLowerCase();
      const rows = DATA.watch.filter(w => {{
        if (activeModel !== "ALL" && w.model_short !== activeModel) return false;
        if (q && !w.code.toLowerCase().includes(q) && !w.name.toLowerCase().includes(q)) return false;
        return true;
      }});
      document.getElementById("watch-tbody").innerHTML = rows.map(w => `
        <tr class="hover:bg-[var(--background)]">
          <td class="px-3 py-2 font-medium"><span class="font-mono text-[var(--muted-foreground)] mr-1.5">${{w.code}}</span>${{w.name}}</td>
          <td class="px-3 py-2">${{w.model_short}}</td>
          <td class="px-3 py-2 text-right font-mono">${{fmt(w.close)}} (${{w.chg >= 0 ? "+" : ""}}${{fmt(w.chg)}}%)</td>
          <td class="px-3 py-2 text-center font-mono">${{w.detail}}/5</td>
          <td class="px-3 py-2 text-right font-mono ${{w.rr < 1.5 ? "text-[var(--error)]" : ""}}">${{fmt(w.rr)}}</td>
          <td class="px-3 py-2 text-right font-mono">${{fmt(w.rs, 1)}}</td>
          <td class="px-3 py-2 text-[var(--muted-foreground)]">${{w.pstat}}</td>
          <td class="px-3 py-2 text-right font-mono">${{fmt(w.trig)}} / ${{fmt(w.stop)}} / ${{fmt(w.t1)}}</td>
        </tr>`).join("") || `<tr><td colspan="8" class="px-3 py-6 text-center text-[var(--muted-foreground)]">无匹配观察标的</td></tr>`;
    }}

    function renderAll() {{
      document.querySelectorAll(".tab-btn").forEach(btn => {{
        const on = btn.dataset.tab === activeTab;
        btn.className = `tab-btn px-3 py-1.5 rounded-lg text-xs font-semibold border ${{on ? "bg-[var(--primary)] text-[var(--primary-foreground)] border-[var(--primary)]" : "bg-[var(--card)] border-[var(--border)] text-[var(--muted-foreground)]"}}`;
      }});
      document.getElementById("passed-view").classList.toggle("hidden", activeTab !== "passed");
      document.getElementById("watch-view").classList.toggle("hidden", activeTab !== "watch");
      renderModelFilters();
      if (activeTab === "passed") renderList();
      else renderWatch();
    }}

    document.querySelectorAll(".tab-btn").forEach(btn => {{
      btn.onclick = () => {{ activeTab = btn.dataset.tab; renderAll(); }};
    }});
    document.getElementById("search-input").oninput = (e) => {{
      searchQuery = e.target.value;
      renderAll();
    }};

    initHeader();
    renderAll();
  </script>
</body>
</html>"""


def save_core12_results_to_dsa_db(
    analysis_results: Sequence[AnalysisResult],
    query_id: str,
) -> int:
    """Persist Core 1.2 `AnalysisResult` records into DSA's SQLite `AnalysisHistory` table."""
    if not analysis_results:
        return 0
    from src.storage import get_db

    db = get_db()
    saved = 0
    for res in analysis_results:
        try:
            row_id = db.save_analysis_history(
                result=res,
                query_id=query_id,
                report_type="core12_dashboard",
                news_content=None,
                context_snapshot=res.market_snapshot,
                save_snapshot=True,
            )
            if row_id:
                saved += 1
        except Exception as exc:
            logger.warning("Failed to save Core 1.2 result %s to DSA DB: %s", res.code, exc)
    return saved


def run_core12_dsa_pipeline(
    min_amount_yi: float = 1.0,
    exclude_bj: bool = False,
    max_stocks: Optional[int] = None,
    max_workers: int = 16,
    top_n: int = 15,
    end_date: Optional[str] = None,
    include_intraday: bool = False,
    cache_dir: str | Path = "data/core12_cache",
    output_dir: str | Path = "reports",
    save_to_db: bool = True,
    send_notification: bool = False,
) -> Dict[str, Any]:
    """End-to-end Core 1.2 screening pipeline using `daily_stock_analysis` as base."""
    query_id = f"core12-{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    result = run_full_market_core12_screen(
        min_amount_cny=min_amount_yi * 1e8,
        exclude_bj=exclude_bj,
        max_stocks=max_stocks,
        max_workers=max_workers,
        cache_dir=cache_dir,
        end_date=end_date,
        include_intraday=include_intraday,
    )
    trade_date = str(result["trade_date"])
    md_report, analysis_results = render_dsa_core12_markdown(result, top_n=top_n, query_id=query_id)
    html_report = render_dsa_core12_html(result, analysis_results=analysis_results, top_n=top_n)

    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    md_path = out_root / f"core12_dsa_dashboard_{trade_date}.md"
    html_path = out_root / f"core12_dsa_dashboard_{trade_date}.html"
    json_path = out_root / f"core12_dsa_dashboard_{trade_date}.json"

    md_path.write_text(md_report, encoding="utf-8")
    html_path.write_text(html_report, encoding="utf-8")

    serializable = {
        "query_id": query_id,
        "rule_version": result["rule_version"],
        "base_framework": "daily_stock_analysis",
        "trade_date": trade_date,
        "breadth": result["breadth"].to_dict(),
        "indices": [i.to_dict() for i in result["indices"]],
        "funnel": result["funnel"],
        "passed_candidates": [c.to_dict() for c in result["passed_candidates"]],
        "watch_candidates": [c.to_dict() for c in result["watch_candidates"]],
        "dsa_analysis_results": [r.to_dict() for r in analysis_results],
    }
    json_path.write_text(json.dumps(serializable, ensure_ascii=False, indent=2), encoding="utf-8")

    db_saved = 0
    if save_to_db and analysis_results:
        db_saved = save_core12_results_to_dsa_db(analysis_results, query_id=query_id)

    notified = False
    if send_notification:
        try:
            notifier = NotificationService()
            if notifier.is_available():
                notified = bool(notifier.send(md_report))
        except Exception as exc:
            logger.warning("Core 1.2 notification failed: %s", exc)

    return {
        "query_id": query_id,
        "trade_date": trade_date,
        "md_path": str(md_path),
        "html_path": str(html_path),
        "json_path": str(json_path),
        "db_saved": db_saved,
        "notified": notified,
        "funnel": result["funnel"],
        "passed_count": len(result["passed_candidates"]),
        "watch_count": len(result["watch_candidates"]),
        "analysis_results": analysis_results,
        "raw_result": result,
    }


def run_core12_as_screen_result(
    *,
    run_id: str,
    max_output: int = 15,
    min_amount_yi: float = 1.0,
    max_workers: int = 16,
    cache_dir: str | Path = "data/core12_cache",
    end_date: Optional[str] = None,
    progress_callback: Optional[Any] = None,
    sync_analysis_history: bool = True,
) -> Any:
    """
    Execute Core 1.2 full-market screening and return a native DSA `ScreenResult`
    so `StockScreeningPage` (apps/dsa-web) renders Core 1.2 directly inside the
    native WebUI screening workflow, history, Why Selected / Why Now explanations,
    and Watchlist promotion flow.
    """
    from src.services.screening.models import Pick, ScreenResult

    raw = run_full_market_core12_screen(
        min_amount_cny=min_amount_yi * 1e8,
        max_workers=max_workers,
        cache_dir=cache_dir,
        end_date=end_date,
        progress_callback=progress_callback,
    )
    breadth: MarketBreadth = raw["breadth"]  # type: ignore
    indices: List[IndexSummary] = raw["indices"]  # type: ignore
    funnel: Dict[str, Any] = raw["funnel"]  # type: ignore
    passed: List[Core12Candidate] = raw["passed_candidates"]  # type: ignore
    watch: List[Core12Candidate] = raw["watch_candidates"]  # type: ignore
    trade_date = str(raw["trade_date"])

    weekly_down = [idx.name for idx in indices if "下降" in str(idx.weekly_trend)]
    headwind_note = _build_market_headwind_note(breadth, indices)
    selected = passed[: max(1, int(max_output))]

    # Also build & optionally persist DSA AnalysisHistory cards so HomePage stays synced
    analysis_results = [
        candidate_to_analysis_result(c, breadth, indices, trade_date, query_id=f"screen-{run_id}")
        for c in selected
    ]
    if sync_analysis_history and analysis_results:
        try:
            save_core12_results_to_dsa_db(analysis_results, query_id=f"screen-{run_id}")
        except Exception as exc:
            logger.warning("Core 1.2 AnalysisHistory sync skipped: %s", exc)

    picks: List[Pick] = []
    for idx_pos, (cand, ares) in enumerate(zip(selected, analysis_results), start=1):
        model_short = _model_short_code(cand.primary_model)
        is_conflict = bool(weekly_down) and model_short in ("模型A", "模型B")
        # Objective 0..100 factor scores aligned with strategies/core_1_2.yaml weights
        mom_score = round(min(100.0, max(10.0, (cand.rs_rank or 50.0) * 0.75 + (15.0 if cand.rs_line_up else 0.0))), 1)
        act_score = round(min(100.0, max(15.0, (cand.rvol20 or 0.8) * 42.0)), 1)
        liq_score = round(min(100.0, max(20.0, min(cand.amount_million_cny / 100.0, 20.0) * 4.5 + 10.0)), 1)
        stab_score = round(min(100.0, max(20.0, cand.detail_score * 16.0 + min(cand.conservative_rr, 4.0) * 5.0)), 1)

        # Native screening score (0..100) for ranking display in StockScreeningPage
        screen_score = round(
            0.25 * mom_score + 0.20 * act_score + 0.25 * liq_score + 0.30 * stab_score,
            1,
        )
        risk_flags = [
            "心理准入未自评（仅研究候选/观望）",
        ]
        if is_conflict:
            risk_flags.insert(0, f"大盘周线逆风（{'、'.join(weekly_down)}周线下降）")
        risk_flags.extend(cand.counter_evidence[:2])

        stage2_note = (
            f"趋势模板(Q) {cand.stage2_checks_passed}/8"
            + (" · VCP(Q)" if cand.vcp_observed else "")
            if cand.stage2_checks_passed is not None
            else "非A/B模型不套用趋势模板"
        )
        ranking_reason = (
            f"【Core 1.2 {model_short}｜2+5细节 {cand.detail_score}/5｜扣费后R:R {cand.conservative_rr:.2f}:1】"
            f"触发 {cand.entry_trigger:.2f} / 结构止损 {cand.structure_stop:.2f} (-{cand.stop_distance_pct:.1f}%) / "
            f"第一目标 {cand.first_target:.2f}；{cand.model_reason}（{stage2_note}，Q/C不计入2+5分）"
        )
        risk_summary = "；".join(risk_flags)

        macd_status = "bullish" if cand.macd_h > 0 else "bearish"
        rsi_status = "overbought" if cand.rsi14 >= 70 else ("oversold" if cand.rsi14 <= 30 else "neutral")

        picks.append(
            Pick(
                rank=idx_pos,
                code=cand.code,
                name=cand.name,
                final_score=float(ares.sentiment_score),
                screen_score=screen_score,
                ranking_reason=ranking_reason,
                risk_summary=risk_summary,
                price=cand.close,
                change_pct=cand.change_pct,
                amount=round(cand.amount_million_cny * 1e6, 2),
                turnover_rate=cand.turnover_pct,
                volume_ratio=cand.rvol20,
                change_60d=cand.ret_60d_pct,
                signal_score=float(ares.sentiment_score),
                ma_bullish=bool(cand.ma5 > cand.ma10 > cand.ma20),
                price_above_ma20=bool(cand.close >= cand.ma20),
                macd_status=macd_status,
                rsi_status=rsi_status,
                volume_ratio_20d=cand.rvol20,
                daily_source=cand.data_source,
                factor_scores={
                    "momentum": mom_score,
                    "activity": act_score,
                    "liquidity": liq_score,
                    "stability": stab_score,
                },
                risk_level="high" if is_conflict else "medium",
                risk_flags=risk_flags,
                llm_watch_items=[
                    f"触发条件：{cand.entry_method}（参考触发 {cand.entry_trigger:.2f}，关键位 {cand.key_level_type} {cand.key_level_price:.2f}）",
                    f"第一目标 {cand.first_target:.2f} / 第二目标 {cand.second_target:.2f}（扣费后 R:R {cand.conservative_rr:.2f}:1）",
                ],
                llm_invalidators=[cand.invalidation_condition],
                post_analysis_status={"core12_rule_engine": "completed"},
                post_analysis_summaries={
                    "core12_rule_engine": (
                        f"状态: 🟡观望(研究候选) | 单位风险1R={cand.unit_risk:.3f}元/股 | "
                        f"0.25%风险公式(逆风建议减半0.125%) | {cand.bull_scenario}"
                    )
                },
                dsa_context={
                    "quote": {
                        "price": cand.close,
                        "change_pct": cand.change_pct,
                        "amount": round(cand.amount_million_cny * 1e6, 2),
                        "turnover_rate": cand.turnover_pct,
                        "volume_ratio": cand.rvol20,
                        "as_of": trade_date,
                        "source": cand.data_source,
                        "quality": "observed",
                    },
                    "core12": cand.to_dict(),
                },
                dsa_analysis_summary=ares.analysis_summary,
                deep_analysis_status="completed",
                deep_analysis_query_id=f"screen-{run_id}",
                deep_analysis_summary=ares.analysis_summary,
                deep_analysis_sentiment_score=ares.sentiment_score,
                deep_analysis_operation_advice=ares.operation_advice,
                deep_analysis_trend_prediction=ares.trend_prediction,
                deep_analysis_risk_flags=risk_flags,
            )
        )

    idx_summary_text = " | ".join(
        f"{i.name} {i.close:.2f}({i.change_pct:+.2f}%, 周线:{i.weekly_trend})" for i in indices
    )
    market_view = (
        f"【{trade_date} 已完成日/周线】{idx_summary_text}；全市场 涨{breadth.advancing}/跌{breadth.declining}（涨跌比 {breadth.adv_dec_ratio}）。"
        + (f" 🚨大盘环境警报：{headwind_note}，全部候选严格标注为观望/研究候选。" if headwind_note else "")
    )
    board_eval = funnel.get("board_evaluated") or {}
    board_pass = funnel.get("board_passed") or {}
    selection_logic = (
        f"Core 1.2 漏斗：{funnel['total_a_shares_snapshot']} → 非ST正常 {funnel['after_exclude_st_and_delist']} "
        f"→ 成交额≥{min_amount_yi:.1f}亿 {funnel['after_liquidity_filter']} → 260日预热有效 {funnel['valid_260d_evaluated']} "
        f"→ 匹配主模型 {funnel['matched_primary_model']} → 通过2+5硬闸门 {funnel['passed_2plus5_hard_gate']}（另观察 {len(watch)} 只）。"
        f" 分板块通过：{json.dumps(board_pass, ensure_ascii=False)} / 评估池：{json.dumps(board_eval, ensure_ascii=False)}。"
    )
    portfolio_risk = (
        "Core 1.2 风控红线：单笔风险 ≤0.25% 净值（大盘周线逆风期建议减半至 ≤0.125% 或空仓等待），"
        "组合总开放风险 ≤0.75%，单日亏损达 1% 强制停手；未完成个人盘前心理自评前均为研究候选，不可直接实盘。"
    )

    degradation = []
    if headwind_note:
        degradation.append(f"大盘环境警报：{headwind_note}")
    degradation.append("Core 1.2 未采集盘前心理自评，所有候选仅作研究观察")

    return ScreenResult(
        strategy="core_1_2",
        market="cn",
        strategy_version="1.2",
        strategy_category="trend",
        analysis_skills=["core_1_2"],
        effective_factor_weights={"momentum": 0.25, "activity": 0.20, "liquidity": 0.25, "stability": 0.30},
        snapshot_count=int(funnel["total_a_shares_snapshot"]),
        after_filter_count=int(funnel["valid_260d_evaluated"]),
        picks=picks,
        run_id=run_id,
        llm_ranked=False,
        llm_market_view=market_view,
        llm_selection_logic=selection_logic,
        llm_portfolio_risk=portfolio_risk,
        ranking_mode="core12_rule_engine",
        degradation=degradation,
        snapshot_source="sina_hs_a+tencent_qfq",
        snapshot_meta={
            "trade_date": trade_date,
            "breadth": breadth.to_dict(),
            "funnel": funnel,
        },
        post_analyzers=["core12_rule_engine"],
        daily_enriched=True,
        daily_enrich_count=int(funnel["valid_260d_evaluated"]),
        risk_enabled=True,
        portfolio_diversity_enabled=True,
        portfolio_concentration_notes=[portfolio_risk],
    )

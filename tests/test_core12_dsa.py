# -*- coding: utf-8 -*-
"""Unit tests for Core 1.2 full-market screener & daily_stock_analysis Dashboard integration."""

from __future__ import annotations

import numpy as np
import pandas as pd
import yaml
from pathlib import Path

from main import parse_arguments
from src.services.screening.core12_dashboard import (
    candidate_to_analysis_result,
    render_dsa_core12_markdown,
)
from src.services.screening.core12_engine import (
    IndexSummary,
    MarketBreadth,
    compute_core12_indicators,
    evaluate_stock_core12,
)
from src.services.screening.strategy import list_strategies


def _make_breakout_df(n: int = 280, breakout_close: float = 20.38) -> pd.DataFrame:
    dates = pd.bdate_range("2025-11-01", periods=n)
    closes = np.linspace(12.0, 19.6, n - 15)
    # 14-day tight base under 20.00
    base = np.array([19.4, 19.6, 19.5, 19.7, 19.6, 19.8, 19.7, 19.6, 19.8, 19.75, 19.85, 19.8, 19.9, 19.88])
    close_arr = np.concatenate([closes, base, [breakout_close]])
    open_arr = close_arr * 0.994
    open_arr[-1] = 19.92
    high_arr = np.maximum(open_arr, close_arr) * 1.008
    high_arr[-1] = breakout_close * 1.005
    low_arr = np.minimum(open_arr, close_arr) * 0.992
    low_arr[-1] = 19.85
    vol_arr = np.full(n, 100_000.0)
    vol_arr[-15:-1] = 75_000.0
    vol_arr[-1] = 210_000.0
    return pd.DataFrame(
        {
            "date": [d.strftime("%Y-%m-%d") for d in dates],
            "open": open_arr,
            "high": high_arr,
            "low": low_arr,
            "close": close_arr,
            "volume": vol_arr,
            "amount": close_arr * vol_arr * 100.0,
        }
    )


def _sample_breadth_and_indices(weekly_down: bool = True):
    breadth = MarketBreadth(
        snapshot_time_bj="2026-12-25 15:05:00 CST",
        trade_date="2026-12-25",
        total_symbols=5584,
        active_trading=5576,
        suspended_or_zero=8,
        st_count=192,
        advancing=734,
        declining=4788,
        flat=54,
        adv_dec_ratio=0.15,
        limit_up_approx=33,
        limit_down_approx=135,
        total_amount_billion_cny=12345.68,
        bj_count=260,
    )
    trend = "下降" if weekly_down else "上升"
    indices = [
        IndexSummary("sh000001", "上证指数", "2026-12-25", 3557.74, -0.72, trend, "偏空", 3600, 3650, 3500, 42.0, 22.0, -5.0, 280),
        IndexSummary("sz399001", "深证成指", "2026-12-25", 10310.05, -1.60, trend, "偏空", 10500, 10700, 10200, 39.0, 25.0, -12.0, 280),
        IndexSummary("sh000300", "沪深300", "2026-12-25", 3902.84, -0.68, trend, "偏空", 3950, 4000, 3850, 43.0, 20.0, -4.0, 280),
        IndexSummary("sz399006", "创业板指", "2026-12-25", 2189.33, -2.18, trend, "偏空", 2240, 2290, 2150, 37.0, 28.0, -9.0, 280),
    ]
    return breadth, indices


def test_core12_yaml_registered_in_dsa_catalog():
    names = [s.name for s in list_strategies()]
    assert "core_1_2" in names
    agent_yaml = Path("strategies/core_1_2.yaml")
    assert agent_yaml.exists()
    data = yaml.safe_load(agent_yaml.read_text(encoding="utf-8"))
    assert data["name"] == "core_1_2"
    assert "2+5" in data["instructions"]


def test_core12_rvol20_uses_strictly_prior_20_bars():
    df = _make_breakout_df(n=280, breakout_close=20.38)
    ind = compute_core12_indicators(df)
    prior20_mean = df["volume"].iloc[-21:-1].mean()
    expected = df["volume"].iloc[-1] / prior20_mean
    assert abs(ind["rvol20"].iloc[-1] - expected) < 1e-6


def test_core12_breakout_passes_and_maps_to_dsa_dashboard():
    df = _make_breakout_df(n=280, breakout_close=20.38)
    cand = evaluate_stock_core12(
        code="002032",
        symbol="sz002032",
        name="测试突破股",
        df=df,
        bench_df=None,
        rs_rank=88.5,
        amount_cny=3.5e8,
        turnover_pct=2.8,
        data_source="unit_test",
    )
    assert cand is not None
    assert cand.passed_2plus5 is True
    assert cand.conservative_rr >= 1.5

    breadth, indices = _sample_breadth_and_indices(weekly_down=True)
    res = candidate_to_analysis_result(cand, breadth, indices, trade_date="2026-12-25", query_id="q-test")

    # Core 1.2 discipline: never fake buy without psychology assessment & during weekly headwind
    assert res.decision_type == "hold"
    assert res.operation_advice == "观望"
    assert 48 <= res.sentiment_score <= 59
    assert res.dashboard is not None
    assert "battle_plan" in res.dashboard
    assert "sniper_points" in res.dashboard["battle_plan"]
    assert len(res.dashboard["battle_plan"]["action_checklist"]) >= 6

    mock_screen_result = {
        "rule_version": "Core 1.2 (2026-12-10)",
        "trade_date": "2026-12-25",
        "breadth": breadth,
        "indices": indices,
        "funnel": {
            "total_a_shares_snapshot": 5584,
            "active_trading": 5576,
            "after_exclude_st_and_delist": 5384,
            "after_liquidity_filter": 2282,
            "min_amount_million_cny": 100.0,
            "history_fetch_failed": 0,
            "insufficient_260d_warmup_excluded": 0,
            "valid_260d_evaluated": 2206,
            "matched_primary_model": 1,
            "passed_2plus5_hard_gate": 1,
            "watch_only_unconfirmed_or_rr_low": 0,
            "model_distribution": {cand.primary_model: 1},
            "is_intraday_snapshot": False,
        },
        "passed_candidates": [cand],
        "watch_candidates": [],
    }
    md, results = render_dsa_core12_markdown(mock_screen_result, top_n=10, query_id="q-test")
    assert len(results) == 1
    assert "🟢买入:0 🟡观望:1" in md
    assert "大盘复盘与 Core 1.2 全市场筛选" in md
    assert "决策仪表盘" in md
    assert "大盘环境警报" in md
    assert "测试突破股" in md
    assert "作战计划" in md or "检查清单" in md


def test_core12_cli_flags_parse():
    args = parse_arguments(["--core12-screen", "--core12-min-amount", "1.5", "--core12-top-n", "20", "--no-notify"])
    assert args.core12_screen is True
    assert args.core12_min_amount == 1.5
    assert args.core12_top_n == 20
    assert args.no_notify is True


def test_core12_native_screen_result_adapter(monkeypatch):
    from src.services.screening import core12_dashboard
    from src.services.screening.pipeline import screen

    df = _make_breakout_df(n=280, breakout_close=20.38)
    cand = evaluate_stock_core12(
        code="300073",
        symbol="sz300073",
        name="创业板测试股",
        df=df,
        bench_df=None,
        rs_rank=88.5,
        amount_cny=3.5e8,
        turnover_pct=2.8,
        data_source="unit_test",
    )
    assert cand is not None and cand.passed_2plus5
    breadth, indices = _sample_breadth_and_indices(weekly_down=True)

    monkeypatch.setattr(
        core12_dashboard,
        "run_full_market_core12_screen",
        lambda **kwargs: {
            "rule_version": "Core 1.2 (2026-12-10)",
            "trade_date": "2026-12-25",
            "breadth": breadth,
            "indices": indices,
            "funnel": {
                "total_a_shares_snapshot": 5583,
                "active_trading": 5576,
                "after_exclude_st_and_delist": 5382,
                "after_liquidity_filter": 2659,
                "min_amount_million_cny": 100.0,
                "history_fetch_failed": 0,
                "insufficient_260d_warmup_excluded": 0,
                "valid_260d_evaluated": 2153,
                "matched_primary_model": 1,
                "passed_2plus5_hard_gate": 1,
                "watch_only_unconfirmed_or_rr_low": 0,
                "model_distribution": {cand.primary_model: 1},
                "board_evaluated": {"创业板": 670},
                "board_passed": {"创业板": 1},
                "is_intraday_snapshot": False,
            },
            "passed_candidates": [cand],
            "watch_candidates": [],
        },
    )
    monkeypatch.setattr(core12_dashboard, "save_core12_results_to_dsa_db", lambda *a, **k: 0)

    res = screen("core_1_2", market="cn", max_output=10, use_llm=False)
    assert res.strategy == "core_1_2"
    assert res.ranking_mode == "core12_rule_engine"
    assert len(res.picks) == 1
    p = res.picks[0]
    assert p.code == "300073"
    assert p.risk_level == "high"
    assert p.dsa_context["quote"]["quality"] == "observed"
    assert "Core 1.2" in p.ranking_reason


def test_antigravity_intel_writeback_enrichment(tmp_path):
    import json
    from scripts.writeback_core12_intel import writeback_intel_to_dsa

    df = _make_breakout_df(n=280, breakout_close=20.38)
    cand = evaluate_stock_core12(
        code="002032",
        symbol="sz002032",
        name="苏泊尔测试",
        df=df,
        bench_df=None,
        rs_rank=92.0,
        amount_cny=2.5e8,
        turnover_pct=1.2,
        data_source="unit_test",
    )
    assert cand is not None
    breadth, indices = _sample_breadth_and_indices(weekly_down=True)

    screen_file = tmp_path / "core12_dsa_dashboard_2026-12-25.json"
    screen_file.write_text(
        json.dumps(
            {
                "trade_date": "2026-12-25",
                "breadth": breadth.to_dict(),
                "indices": [i.to_dict() for i in indices],
                "passed_candidates": [cand.to_dict()],
                "watch_candidates": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    intel_file = tmp_path / "intel.json"
    intel_file.write_text(
        json.dumps(
            [
                {
                    "code": "002032",
                    "sentiment_summary": "市场舆情偏稳健，高股息受防守资金关注。",
                    "earnings_outlook": "前三季度业绩稳步增长，暂无业绩暴雷。",
                    "latest_news": "2026-12-20 披露回购进展公告。",
                    "positive_catalysts": ["高股息防御属性", "回购推进"],
                    "risk_alerts": ["消费增速偏温和"],
                    "news_result_count": 3,
                    "psychology_assessed": False,
                    "analyst_note": "消息面无一票否决风险，维持观望跟踪。",
                }
            ],
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    results, db_saved, md_path = writeback_intel_to_dsa(
        screen_file, intel_file, save_to_db=False, render_markdown=True, output_dir=tmp_path
    )
    assert db_saved == 0
    assert len(results) == 1
    r = results[0]
    assert r.model_used == "antigravity/core12-copilot"
    assert r.search_performed is True
    assert r.news_evidence_present is True
    assert r.news_result_count == 3
    assert r.operation_advice == "观望"
    assert r.sentiment_score <= 59
    assert "高股息受防守资金关注" in r.dashboard["intelligence"]["sentiment_summary"]
    assert any("Antigravity 已联网核查" in x for x in r.dashboard["battle_plan"]["action_checklist"])
    assert md_path is not None and md_path.exists()
    md_text = md_path.read_text(encoding="utf-8")
    assert "2026-12-20 披露回购进展公告" in md_text
    assert "🟢买入:0 🟡观望:1" in md_text

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Write back Antigravity real-time news / earnings / sentiment intelligence into
local daily_stock_analysis SQLite `AnalysisHistory` (`data/stock_analysis.db`).

Usage:
    python scripts/writeback_core12_intel.py \
        --screen-json reports/core12_dsa_dashboard_2026-12-25.json \
        --intel-json data/antigravity_intel_2026-12-25.json
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.analyzer import AnalysisResult
from src.notification import NotificationService
from src.services.screening.core12_dashboard import (
    candidate_to_analysis_result,
    save_core12_results_to_dsa_db,
)
from src.services.screening.core12_engine import (
    Core12Candidate,
    IndexSummary,
    MarketBreadth,
)


def _find_latest_screen_json(reports_dir: Path) -> Path:
    files = sorted(reports_dir.glob("core12_dsa_dashboard_*.json"))
    if not files:
        raise FileNotFoundError(
            f"未找到 Core 1.2 筛选 JSON（{reports_dir}/core12_dsa_dashboard_*.json），"
            "请先运行 `python main.py --core12-screen --no-notify`。"
        )
    return files[-1]


def enrich_candidate_with_antigravity_intel(
    base_result: AnalysisResult,
    intel_item: Dict[str, Any],
    *,
    weekly_down_count: int,
) -> AnalysisResult:
    """Merge Antigravity real-time news/earnings/sentiment findings onto a Core 1.2 AnalysisResult."""
    dash = dict(base_result.dashboard or {})
    intel = dict(dash.get("intelligence") or {})
    core = dict(dash.get("core_conclusion") or {})
    battle = dict(dash.get("battle_plan") or {})

    sentiment_summary = str(intel_item.get("sentiment_summary") or "").strip()
    earnings_outlook = str(intel_item.get("earnings_outlook") or "").strip()
    latest_news = str(intel_item.get("latest_news") or "").strip()
    analyst_note = str(intel_item.get("analyst_note") or "").strip()

    if sentiment_summary:
        intel["sentiment_summary"] = sentiment_summary
        base_result.market_sentiment = sentiment_summary
    if earnings_outlook:
        intel["earnings_outlook"] = earnings_outlook
        base_result.fundamental_analysis = earnings_outlook
    if latest_news:
        intel["latest_news"] = latest_news
        base_result.news_summary = latest_news

    extra_catalysts = [str(x).strip() for x in (intel_item.get("positive_catalysts") or []) if str(x).strip()]
    if extra_catalysts:
        existing_cat = list(intel.get("positive_catalysts") or [])
        intel["positive_catalysts"] = extra_catalysts + existing_cat

    extra_risks = [str(x).strip() for x in (intel_item.get("risk_alerts") or []) if str(x).strip()]
    if extra_risks:
        existing_risks = list(intel.get("risk_alerts") or [])
        intel["risk_alerts"] = extra_risks + existing_risks

    if analyst_note:
        core["one_sentence"] = f"{core.get('one_sentence', '')} | Antigravity 情报补充：{analyst_note}"
        base_result.analysis_summary = core["one_sentence"]

    # Update CR-03 event check item inside DSA action_checklist
    checklist = list(battle.get("action_checklist") or [])
    new_checklist: List[str] = []
    replaced_event = False
    has_veto_risk = bool(intel_item.get("has_veto_risk", False))
    for item in checklist:
        if "财报/公告/停牌事件核查" in str(item):
            replaced_event = True
            if has_veto_risk:
                new_checklist.append(
                    f"❌ 财报/公告/事件核查（Antigravity 已核查）：存在重大事件/利空警示——{extra_risks[0] if extra_risks else '请核对风险警报'}"
                )
            else:
                new_checklist.append(
                    f"✅ 财报/公告/事件核查（Antigravity 已联网核查）：{latest_news or earnings_outlook or '已完成近30日新闻与公告排查'}"
                )
        else:
            new_checklist.append(str(item))
    if not replaced_event:
        new_checklist.append("✅ 财报/公告/事件核查（Antigravity 已联网核查）")

    # Core 1.2 safety guardrail: keep watch/hold whenever psychology is unassessed, index weekly down, or veto risk present
    psychology_assessed = bool(intel_item.get("psychology_assessed", False))
    if (not psychology_assessed) or weekly_down_count >= 3 or has_veto_risk:
        base_result.decision_type = "hold"
        base_result.operation_advice = "观望"
        base_result.action = "watch"
        base_result.action_label = "研究候选（观望）"
        base_result.sentiment_score = min(int(base_result.sentiment_score), 59)

    battle["action_checklist"] = new_checklist
    dash["intelligence"] = intel
    dash["core_conclusion"] = core
    dash["battle_plan"] = battle
    dash["antigravity_enriched_at"] = datetime.datetime.now().astimezone().isoformat()
    base_result.dashboard = dash

    news_count = intel_item.get("news_result_count")
    base_result.search_performed = True
    base_result.news_result_count = int(news_count) if news_count is not None else (1 if latest_news else 0)
    base_result.news_result_count_known = True
    base_result.news_evidence_present = bool(latest_news or sentiment_summary or earnings_outlook or extra_catalysts)
    base_result.model_used = "antigravity/core12-copilot"
    base_result.data_sources = f"{base_result.data_sources} + Antigravity 实时新闻/财报/舆情"
    return base_result


def writeback_intel_to_dsa(
    screen_json_path: Path,
    intel_json_path: Path,
    *,
    save_to_db: bool = True,
    render_markdown: bool = True,
    output_dir: Optional[Path] = None,
) -> Tuple[List[AnalysisResult], int, Optional[Path]]:
    raw_screen = json.loads(screen_json_path.read_text(encoding="utf-8"))
    raw_intel = json.loads(intel_json_path.read_text(encoding="utf-8"))
    if isinstance(raw_intel, dict):
        intel_items = raw_intel.get("items") or raw_intel.get("stocks") or [raw_intel]
    else:
        intel_items = list(raw_intel)

    breadth = MarketBreadth(**raw_screen["breadth"])
    indices = [IndexSummary(**x) for x in raw_screen["indices"]]
    trade_date = str(raw_screen["trade_date"])
    weekly_down_count = sum(1 for i in indices if "下降" in str(i.weekly_trend))

    cand_map: Dict[str, Core12Candidate] = {}
    for bucket in ("passed_candidates", "watch_candidates"):
        for item in raw_screen.get(bucket) or []:
            c = Core12Candidate(**item)
            cand_map[c.code] = c

    query_id = f"agy-core12-{datetime.datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    enriched_results: List[AnalysisResult] = []
    for intel_item in intel_items:
        code = str(intel_item.get("code") or "").strip().zfill(6)
        cand = cand_map.get(code)
        if cand is None:
            continue
        base_res = candidate_to_analysis_result(cand, breadth, indices, trade_date, query_id=query_id)
        enriched = enrich_candidate_with_antigravity_intel(
            base_res, intel_item, weekly_down_count=weekly_down_count
        )
        enriched_results.append(enriched)

    db_saved = 0
    if save_to_db and enriched_results:
        db_saved = save_core12_results_to_dsa_db(enriched_results, query_id=query_id)

    md_path: Optional[Path] = None
    if render_markdown and enriched_results:
        out_dir = output_dir or (REPO_ROOT / "reports")
        out_dir.mkdir(parents=True, exist_ok=True)
        notifier = NotificationService()
        md_content = notifier.generate_dashboard_report(enriched_results, report_date=trade_date)
        md_path = out_dir / f"core12_antigravity_enriched_{trade_date}.md"
        md_path.write_text(md_content, encoding="utf-8")

    return enriched_results, db_saved, md_path


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Write back Antigravity real-time news/earnings/sentiment intelligence into local DSA DB."
    )
    parser.add_argument("--screen-json", type=str, default=None, help="Path to core12_dsa_dashboard_*.json")
    parser.add_argument("--intel-json", type=str, required=True, help="Path to Antigravity intel JSON file")
    parser.add_argument("--no-db", action="store_true", help="Skip writing to local SQLite DB")
    parser.add_argument("--no-md", action="store_true", help="Skip rendering enriched Markdown report")
    args = parser.parse_args(argv)

    screen_path = (
        Path(args.screen_json)
        if args.screen_json
        else _find_latest_screen_json(REPO_ROOT / "reports")
    )
    intel_path = Path(args.intel_json)
    results, db_saved, md_path = writeback_intel_to_dsa(
        screen_path,
        intel_path,
        save_to_db=not args.no_db,
        render_markdown=not args.no_md,
    )
    print(
        f"Antigravity 情报回写完成: enriched={len(results)} db_saved={db_saved}"
        + (f"\n  Markdown: {md_path}" if md_path else "")
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

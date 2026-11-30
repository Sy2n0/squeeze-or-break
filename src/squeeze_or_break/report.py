"""Build a markdown table from result JSONL. (M1: minimal summary. The full leaderboard is M5.)"""

from __future__ import annotations

from collections import defaultdict
from statistics import mean

from .results import RunResult


def summarize(results: list[RunResult]) -> str:
    if not results:
        return "_no results_"
    by_tool: dict[str, list[RunResult]] = defaultdict(list)
    for r in results:
        by_tool[r.tool].append(r)

    lines = [
        "| Tool | Runs | Pass rate | Mean input tokens | Mean output tokens | Total cost (USD) |",
        "|---|---|---|---|---|---|",
    ]
    for tool in sorted(by_tool, key=lambda t: (t != "baseline", t)):
        rs = by_tool[tool]
        pass_rate = sum(r.passed for r in rs) / len(rs)
        costs = [r.cost_usd for r in rs]
        cost = "n/a" if any(c is None for c in costs) else f"{sum(costs):.4f}"
        lines.append(
            f"| {tool} | {len(rs)} | {pass_rate:.0%} | "
            f"{mean(r.input_tokens for r in rs):.1f} | {mean(r.output_tokens for r in rs):.1f} | "
            f"{cost} |"
        )
    return "\n".join(lines)

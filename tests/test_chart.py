"""README charts: one dot per sample, ×N for identical points, samples without a dot, color-safe layouts."""

import re

import pytest

from squeeze_or_break.corpus.chart import (INCOMPATIBLE, TOOL_SLOTS, render_svg, render_types_svg, sample_point,
                                           tradeoff_neighbors)

HEAD = "tok@1"
META = {"samples": 0, "counters": {"headline": {"id": HEAD, "name": "tok", "kind": "approx", "label": "approx"},
                                   "secondary": []}}


def _row(tool, sid, before, after, facts, kept, cat="pytest-failure"):
    return {"tool": tool, "sample_id": sid, "category": cat, "tool_version": "v", "method": "fixture",
            "counts_before": {HEAD: before}, "counts_after": {HEAD: after}, "facts_required": facts,
            "strict_found": kept, "recoverable_found": kept, "output_sha256": "a" if after != before else "b",
            "baseline_sha256": "b", "deterministic": True, "tool_command": "x"}


def _rows():
    rows = [_row("rtk", f"same-{i}", 100, 100, 4, 4) for i in range(3)]  # three samples at exactly (0%, 100%)
    rows += [_row("rtk", "half", 100, 50, 4, 2, "grep"), _row("rtk", "no-facts", 100, 10, 0, 0, "grep")]
    rows += [_row("squeez", f"s-{i}", 100, 20, 5, i, "grep") for i in range(4)]
    return rows


def _dots(svg: str, cls: str) -> int:
    return len(re.findall(rf'<circle class="{cls} d"', svg))


def test_per_sample_point_definition():
    assert sample_point(_row("rtk", "x", 200, 50, 4, 3), HEAD) == (0.75, 0.75)
    assert sample_point(_row("rtk", "x", 100, 10, 0, 0), HEAD) is None  # no required facts
    assert sample_point(_row("rtk", "x", 0, 0, 3, 3), HEAD) is None  # no tokens before


def test_one_dot_per_sample_and_samples_without_a_dot_are_counted():
    meta = dict(META, samples=5)
    for svg in (render_svg(_rows(), meta), render_types_svg(_rows(), meta)):
        rtk, squeez = f"c{TOOL_SLOTS['rtk']}", f"c{TOOL_SLOTS['squeez']}"
        assert _dots(svg, rtk) == 4 and _dots(svg, squeez) == 4  # rtk's sample without facts has no dot
        assert "1 sample(s) without required facts or tokens have no point" in svg
        assert "×3" in svg  # three identical points
        assert "o200k_base approximation, not Claude&#x27;s tokenizer" in svg  # html-escaped apostrophe
    clean = [r for r in _rows() if r["sample_id"] != "no-facts"]
    assert "have no point" not in render_svg(clean, META)


def test_two_identical_points_get_no_count():
    rows = [_row("rtk", f"same-{i}", 100, 100, 4, 4) for i in range(2)]
    svg = render_svg(rows, META)
    assert "×2" not in svg and _dots(svg, f"c{TOOL_SLOTS['rtk']}") == 2


def test_layout_never_puts_incompatible_colors_next_to_each_other():
    for pair in INCOMPATIBLE:
        assert pair not in {frozenset(p) for p in tradeoff_neighbors(["headroom", "rtk", "squeez", "tokenjuice"])}
    # rtk and tokenjuice alone would sit side by side: refused instead of drawn
    rows = [_row("rtk", "a", 100, 50, 2, 2), _row("tokenjuice", "a", 100, 50, 2, 2)]
    with pytest.raises(ValueError, match="next to each other"):
        render_svg(rows, META)
    with pytest.raises(ValueError, match="next to each other"):
        render_types_svg(rows, META)


def test_unknown_tool_has_no_color_and_is_refused():
    with pytest.raises(ValueError, match="no color slot"):
        render_svg([_row("newtool", "a", 100, 50, 2, 2)], META)

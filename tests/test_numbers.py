"""Measured-looking numbers in hand-written prose, the allow list, outreach placeholders and headline rounding."""

from pathlib import Path

import pytest

from squeeze_or_break.corpus.report import _pct, _pct0
from squeeze_or_break.numbers import ALLOW_END, ALLOW_START, check_prose, parse_allowlist, scan
from squeeze_or_break.outreach import Context, TemplateError, render_template, template_numbers


@pytest.mark.parametrize("text", ["saves 12%", "0.5 % fewer", "31 tokens", "87,470 bytes", "42 approximate tokens",
                                  "31 → 42", "23/53", "2 of 4", "53 samples", "3 facts", "-27.5%",
                                  # audit 2: counts with words in between, and counts written as words
                                  "2 pip samples", "one pytest sample", "three tools", "two of four",
                                  "53 corpus samples", "Two samples", "3 repeats"])
def test_measured_looking_numbers_are_found(text):
    assert [h.text for h in scan("x.md", f"before {text} after")], text


@pytest.mark.parametrize("text", ["2026-11-30", "v1.2.1", "Python 3.13", "sha256 75f64525711b", "exit 0 or 3",
                                  "UTF-8 bytes", "x86_64/linux", "HTTP 400", "commit 74f06a0", "each sample 3 times",
                                  "the one line your agent needed", "one request whose newest turn",
                                  "exit 0 or 3 runs the rewritten command", "one output type", "someone"])
def test_other_numbers_are_not_flagged(text):
    assert scan("x.md", f"before {text} after") == [], text


def _repo(tmp_path: Path, readme: str, allow: str = "") -> Path:
    (tmp_path / "README.md").write_text(readme, encoding="utf-8")
    (tmp_path / "METHODOLOGY.md").write_text(
        f"# M\n{ALLOW_START}\n| File | Exact text | Why |\n|---|---|---|\n{allow}{ALLOW_END}\n", encoding="utf-8")
    return tmp_path


def test_numbers_in_generated_blocks_are_ignored(tmp_path):
    readme = "intro\n<!-- sob:leaderboard:start -->\n| squeez | 77% |\n<!-- sob:leaderboard:end -->\n"
    assert check_prose(_repo(tmp_path, readme)) == []


def test_prose_number_fails_unless_allowed(tmp_path):
    assert any("`0%`" in p for p in check_prose(_repo(tmp_path, "not as 0% compression\n")))
    allowed = "| `README.md` | `not as 0% compression` | rule wording |\n"
    assert check_prose(_repo(tmp_path, "not as 0% compression\n", allow=allowed)) == []


def test_allow_list_entry_covers_only_its_own_text(tmp_path):
    allowed = "| `README.md` | `not as 0% compression` | rule wording |\n"
    problems = check_prose(_repo(tmp_path, "squeez saves 12%. Errors are not as 0% compression\n", allow=allowed))
    assert len(problems) == 1 and "`12%`" in problems[0]


def test_stale_allow_list_entries_fail(tmp_path):
    allowed = "| `README.md` | `gone 5%` | old |\n| `README.md` | `no number here` | old |\n"
    problems = check_prose(_repo(tmp_path, "no number here\n", allow=allowed))
    assert any("does not occur" in p for p in problems) and any("covers no number" in p for p in problems)


def test_allow_list_needs_reason_backticks_and_markers():
    with pytest.raises(ValueError):
        parse_allowlist(f"{ALLOW_START}\n| `README.md` | `x 5%` |  |\n{ALLOW_END}")
    with pytest.raises(ValueError):
        parse_allowlist(f"{ALLOW_START}\n| `README.md` | x 5% | why |\n{ALLOW_END}")
    with pytest.raises(ValueError):
        parse_allowlist("no markers")


@pytest.mark.parametrize("x,want", [(0.766, "77%"), (0.765, "77%"), (0.7649, "76%"), (0.005, "1%"), (0.0, "0%"),
                                    (-0.004, "0%"), (-0.275, "-28%"), (None, "n/a")])
def test_whole_percent_rounds_half_away_from_zero(x, want):
    assert _pct0(x) == want


def test_one_decimal_is_kept_for_details():
    assert _pct(0.9970) == "99.7%"


def _ctx() -> Context:
    def row(sid, cat, before, after, strict, req, changed=True, det=True):
        return {"tool": "t", "sample_id": sid, "category": cat, "run_id": "R", "tool_version": "t 1",
                "method": "fixture", "counts_before": {"tok": before, "utf8-bytes": before * 4},
                "counts_after": {"tok": after, "utf8-bytes": after * 4},
                "output_sha256": "a" if changed else "b", "baseline_sha256": "b", "facts_required": req,
                "strict_found": strict, "recoverable_found": req, "deterministic": det, "repeats": 3,
                "repeat_sha256_masked": ["x", "x", "x" if det else "y"]}

    rows = [row("s1", "pytest", 100, 10, 1, 2), row("s2", "git-log", 200, 200, 3, 3, changed=False, det=False)]
    meta = {"counters": {"headline": {"id": "tok"}, "secondary": [{"id": "utf8-bytes"}]}, "repeats": 3, "samples": 2}
    return Context(rows, meta, Path("unused"))


def test_placeholders_render_from_rows():
    out = render_template(
        "{{ tool t median | pct0 }} | {{ tool t strict }} | {{ tool t changed }}/{{ tool t samples }} | "
        "{{ cat t pytest median }} | {{ sample t s1 tokens_before }} → {{ sample t s1 tokens_after }} | "
        "{{ sample t s2 repeats_differing }} of {{ sample t s2 repeats }} | {{ tool t deterministic }} | "
        "{{ run t }} | {{ corpus samples }} | {{ sample t s1 bytes_before | comma }}", _ctx())
    assert out == "45% | 80.0% | 1/2 | 90.0% | 100 → 10 | 1 of 3 | no | R | 2 | 400"


@pytest.mark.parametrize("expr", ["tool t nope", "tool x median", "sample t s9 tokens_before", "cat t ls median",
                                  "tool t median | comma", "nonsense", "file_bytes t s1 missing.txt"])
def test_bad_placeholders_fail(expr):
    with pytest.raises(TemplateError):
        render_template("{{ " + expr + " }}", _ctx())


def test_template_numbers_outside_placeholders_are_reported():
    assert template_numbers("a.md", "{{ tool t median }} and {{ sample t s1 tokens_before }} tokens") == []
    assert template_numbers("a.md", "keeps 2 of 4 facts, {{ tool t median }}")

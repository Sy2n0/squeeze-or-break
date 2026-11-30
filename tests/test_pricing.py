from pathlib import Path

import pytest

from squeeze_or_break.meter.pricing import compute_cost, load_price_table
from squeeze_or_break.meter.usage import Usage

ROOT = Path(__file__).resolve().parents[1]
TABLE = load_price_table(ROOT / "configs" / "pricing" / "anthropic.yaml")


def test_table_metadata():
    assert TABLE.as_of == "2026-11-29"
    assert TABLE.source.startswith("https://platform.claude.com/docs/")


@pytest.mark.parametrize(
    "model,expected",
    [
        # (input, 5m write, 1h write, cache read, output) — exactly as in the official price table
        ("claude-opus-5-5", (4.00, 5.00, 8.00, 0.20, 20.00)),
        ("claude-sonnet-5-5", (2.00, 2.50, 4.00, 0.10, 10.00)),
        ("claude-fable-5-2", (8.00, 10.00, 16.00, 0.20, 40.00)),
        ("claude-haiku-5-5", (0.10, 0.125, 0.20, 0.01, 0.50)),
        ("claude-haiku-4-5", (1.00, 1.25, 2.00, 0.10, 5.00)),  # alias
    ],
)
def test_prices_match_official_table(model, expected):
    p = TABLE.lookup(model).base
    assert (p.input, p.cache_write_5m, p.cache_write_1h, p.cache_read, p.output) == expected


def test_cache_write_ttls_and_reads_are_priced_separately():
    u = Usage(input_tokens=1_000_000, output_tokens=1_000_000, cache_read_tokens=1_000_000,
              cache_write_tokens=2_000_000, cache_write_5m_tokens=1_000_000,
              cache_write_1h_tokens=1_000_000)
    r = compute_cost(u, "claude-opus-5-5", TABLE)
    assert r.flags == []
    assert r.cost_usd == pytest.approx(4.00 + 5.00 + 8.00 + 0.20 + 20.00)


def test_cache_breaking_costs_more_than_cache_hit():
    """Shows in numbers that cost rises when a compression tool breaks the cache and the same prompt is written again."""
    hit = Usage(input_tokens=100, cache_read_tokens=50_000, output_tokens=500)
    broken = Usage(input_tokens=100, cache_write_tokens=50_000, cache_write_5m_tokens=50_000,
                   cache_write_1h_tokens=0, output_tokens=500)
    c_hit = compute_cost(hit, "claude-opus-5-5", TABLE).cost_usd
    c_broken = compute_cost(broken, "claude-opus-5-5", TABLE).cost_usd
    assert c_broken > c_hit * 5


def test_haiku_55_long_prompt_tier_counts_all_input():
    # prompt = input + cache_write + cache_read. Above 100,000 the whole request uses the higher tier.
    at = Usage(input_tokens=50_000, cache_read_tokens=50_000, output_tokens=1_000_000)
    over = Usage(input_tokens=50_001, cache_read_tokens=50_000, output_tokens=1_000_000)
    c_at = compute_cost(at, "claude-haiku-5-5", TABLE).cost_usd
    c_over = compute_cost(over, "claude-haiku-5-5", TABLE).cost_usd
    assert c_at == pytest.approx((50_000 * 0.10 + 50_000 * 0.01) / 1e6 + 0.50)
    assert c_over == pytest.approx((50_001 * 0.50 + 50_000 * 0.05) / 1e6 + 2.50)


def test_unknown_model_is_null_not_guessed():
    r = compute_cost(Usage(input_tokens=10), "claude-imaginary-9", TABLE)
    assert r.cost_usd is None and r.flags == ["unpriced_model:claude-imaginary-9"]


@pytest.mark.parametrize(
    "kw,flag",
    [
        (dict(request_speed="fast"), "nonstandard_speed:fast"),
        (dict(request_inference_geo="us"), "nonstandard_inference_geo:us"),
    ],
)
def test_nonstandard_mode_is_null_and_flagged(kw, flag):
    r = compute_cost(Usage(input_tokens=10), "claude-opus-5-5", TABLE, **kw)
    assert r.cost_usd is None and flag in r.flags


def test_response_reported_fast_speed_is_flagged():
    r = compute_cost(Usage(input_tokens=10, speed="fast"), "claude-opus-5-5", TABLE)
    assert r.cost_usd is None and "nonstandard_speed:fast" in r.flags


def test_explicit_standard_and_global_are_fine():
    r = compute_cost(Usage(input_tokens=10, speed="standard"), "claude-opus-5-5", TABLE,
                     request_speed="standard", request_inference_geo="global")
    assert r.flags == [] and r.cost_usd is not None


def test_cache_breakdown_mismatch_and_missing_are_flagged():
    mismatch = Usage(cache_write_tokens=100, cache_write_5m_tokens=10, cache_write_1h_tokens=40)
    r = compute_cost(mismatch, "claude-opus-5-5", TABLE)
    assert "cache_breakdown_mismatch" in r.flags
    assert r.cost_usd == pytest.approx((60 * 5.00 + 40 * 8.00) / 1e6)  # the rest at the 5-minute rate

    missing = Usage(cache_write_tokens=100)
    r = compute_cost(missing, "claude-opus-5-5", TABLE)
    assert "cache_breakdown_missing" in r.flags
    assert r.cost_usd == pytest.approx(100 * 5.00 / 1e6)


def test_bad_table_rejected(tmp_path):
    p = tmp_path / "t.yaml"
    p.write_text("as_of: x\nsource: y\nmodels:\n  m: {input: 1}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing price fields"):
        load_price_table(p)

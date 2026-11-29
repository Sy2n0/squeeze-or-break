from pathlib import Path

import pytest

from squeeze_or_break.config import DEFAULT_BUDGET_USD, load_config

ROOT = Path(__file__).resolve().parents[1]


def test_defaults():
    cfg = load_config()
    assert cfg.tool == "baseline"
    assert cfg.budget_usd == DEFAULT_BUDGET_USD == 5.0


def test_load_repo_config():
    cfg = load_config(ROOT / "configs" / "baseline-toy.yaml")
    assert (cfg.tool, cfg.agent, cfg.suite, cfg.repeats, cfg.seed) == ("baseline", "fake", "toy", 2, 0)
    assert cfg.budget_usd == 5.0


def test_overrides_win_and_none_is_ignored(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("repeats: 3\nseed: 7\n", encoding="utf-8")
    cfg = load_config(p, {"repeats": 1, "seed": None})
    assert cfg.repeats == 1
    assert cfg.seed == 7


def test_unknown_key_rejected(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("tools: baseline\n", encoding="utf-8")
    with pytest.raises(ValueError, match="unknown config keys"):
        load_config(p)


@pytest.mark.parametrize("bad", [{"repeats": 0}, {"budget_usd": -1}])
def test_validation(bad):
    with pytest.raises(ValueError):
        load_config(overrides=bad)

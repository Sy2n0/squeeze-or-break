from pathlib import Path

from typer.testing import CliRunner

from squeeze_or_break.cli import app

ROOT = Path(__file__).resolve().parents[1]
runner = CliRunner()


def test_list():
    r = runner.invoke(app, ["list"])
    assert r.exit_code == 0, r.output
    assert "baseline" in r.output and "fake" in r.output
    assert "toy (3)" in r.output


def test_dry_run_writes_nothing(tmp_path):
    r = runner.invoke(app, ["run", "--suite", "toy", "--output-dir", str(tmp_path), "--dry-run"])
    assert r.exit_code == 0, r.output
    assert "runs=3" in r.output
    assert "budget cap: $5.00" in r.output
    assert "dry run" in r.output
    assert list(tmp_path.iterdir()) == []


def test_run_with_config_then_report(tmp_path):
    cfg = ROOT / "configs" / "baseline-toy.yaml"
    r = runner.invoke(app, ["run", "-c", str(cfg), "--output-dir", str(tmp_path)])
    assert r.exit_code == 0, r.output
    assert "passed=6/6" in r.output
    assert len(list(tmp_path.glob("*.jsonl"))) == 1
    assert len(list(tmp_path.glob("*.meta.json"))) == 1

    r = runner.invoke(app, ["report", "--results-dir", str(tmp_path)])
    assert r.exit_code == 0, r.output
    assert "| baseline | 6 | 100% |" in r.output


def test_paid_run_asks_for_confirmation(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text(
        f"agent_options:\n  cost_per_run: 0.01\noutput_dir: {(tmp_path / 'out').as_posix()}\n",
        encoding="utf-8",
    )
    r = runner.invoke(app, ["run", "-c", str(p)], input="n\n")
    assert r.exit_code != 0
    assert "Continue?" in r.output
    assert not (tmp_path / "out").exists()

    r = runner.invoke(app, ["run", "-c", str(p), "--yes"])
    assert r.exit_code == 0, r.output
    assert "passed=3/3" in r.output


def test_bad_tool_exit_code():
    r = runner.invoke(app, ["run", "--tool", "nope", "--dry-run"])
    assert r.exit_code == 2


def test_report_refuses_mixed_models(tmp_path):
    from squeeze_or_break.results import RunResult, append_results

    def row(model):
        return RunResult(run_id="r", timestamp="t", tool="baseline", tool_version="1", agent="a",
                         agent_version="1", model=model, suite="s", task_id="x", repeat=0, passed=True)

    append_results(tmp_path / "a.jsonl", [row("claude-haiku-5-5"), row("claude-opus-5-5")])
    r = runner.invoke(app, ["report", "--results-dir", str(tmp_path)])
    assert r.exit_code == 2 and "mix models" in r.output
    r = runner.invoke(app, ["report", "--results-dir", str(tmp_path), "--model", "claude-haiku-5-5"])
    assert r.exit_code == 0 and "| baseline | 1 |" in r.output

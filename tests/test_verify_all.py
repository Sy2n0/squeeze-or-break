"""`sob verify-all`: every published number recomputes from committed files; tampering is caught (fail-closed)."""

import shutil
from pathlib import Path

import pytest

from squeeze_or_break.verify_all import main as verify_all

ROOT = Path(__file__).resolve().parents[1]
VOCAB = ROOT / ".sob" / "cache" / "tiktoken"
needs_vocab = pytest.mark.skipif(not VOCAB.is_dir(), reason="tiktoken vocab not fetched (sob tokens fetch)")


def _copy(tmp_path: Path) -> Path:
    """The inputs verify-all reads, copied so they can be tampered with."""
    dst = tmp_path / "repo"
    for d in ("corpus/samples", "results/corpus", "configs", "docs"):
        shutil.copytree(ROOT / d, dst / d)
    shutil.copy(ROOT / "README.md", dst / "README.md")
    shutil.copy(ROOT / "METHODOLOGY.md", dst / "METHODOLOGY.md")
    shutil.copytree(VOCAB, dst / ".sob" / "cache" / "tiktoken")
    return dst


def _first_output(repo: Path, name: str) -> Path:
    files = sorted((repo / "results" / "corpus").glob(f"*/outputs/*/{name}"))
    assert files, name
    return files[0]


@needs_vocab
def test_committed_results_verify(capsys):
    assert verify_all([str(ROOT)]) == 0, capsys.readouterr().err


@needs_vocab
def test_edited_compressed_output_is_caught(tmp_path, capsys):
    repo = _copy(tmp_path)
    f = _first_output(repo, "compressed.txt")
    f.write_bytes(f.read_bytes() + b"\nextra line")
    assert verify_all([str(repo)]) == 1
    err = capsys.readouterr().err
    assert "compressed.txt sha256 differs" in err and "counts_after" in err


@needs_vocab
def test_missing_recovered_text_cannot_be_verified(tmp_path, capsys):
    repo = _copy(tmp_path)
    _first_output(repo, "recovered-1.txt").unlink()
    assert verify_all([str(repo)]) == 2
    assert "cannot verify" in capsys.readouterr().err


@needs_vocab
def test_stale_readme_and_unused_run_are_caught(tmp_path, capsys):
    repo = _copy(tmp_path)
    readme = repo / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8").replace("| squeez |", "| squeez* |", 1), encoding="utf-8")
    stale = sorted((repo / "results" / "corpus").glob("*.jsonl"))[0]
    shutil.copy(stale, stale.with_name("20200101T000000Z-corpus-000000.jsonl"))
    shutil.copy(stale.with_suffix("").with_suffix(".meta.json"),
                stale.with_name("20200101T000000Z-corpus-000000.meta.json"))
    assert verify_all([str(repo)]) == 1
    err = capsys.readouterr().err
    assert "README leaderboard differs" in err and "not used by the report" in err


@needs_vocab
def test_edited_by_type_chart_is_caught(tmp_path, capsys):
    repo = _copy(tmp_path)
    svg = repo / "docs" / "by-type.svg"
    svg.write_text(svg.read_text(encoding="utf-8").replace('r="2.5"', 'r="2.6"', 1), encoding="utf-8")
    assert verify_all([str(repo)]) == 1
    assert "docs/by-type.svg differs" in capsys.readouterr().err
    svg.unlink()
    assert verify_all([str(repo)]) == 2


def test_missing_vocab_is_an_error_not_a_pass(tmp_path, capsys):
    repo = tmp_path / "repo"
    for d in ("corpus/samples", "results/corpus", "configs", "docs"):
        shutil.copytree(ROOT / d, repo / d)
    shutil.copy(ROOT / "README.md", repo / "README.md")
    assert verify_all([str(repo)]) == 2


def _outreach(repo: Path) -> Path:
    """A minimal local outreach directory with one template (no draft yet)."""
    d = repo / "outreach"
    (d / "templates").mkdir(parents=True)
    (d / "templates" / "squeez.md").write_text(
        "median {{ tool squeez median | pct0 }}, strict {{ tool squeez strict }}, "
        "{{ tool squeez changed }}/{{ tool squeez samples }} changed\n", encoding="utf-8")
    return d


@needs_vocab
def test_hand_written_number_in_readme_prose_is_caught(tmp_path, capsys):
    repo = _copy(tmp_path)
    readme = repo / "README.md"
    text = readme.read_text(encoding="utf-8")
    assert "## Why\n" in text
    readme.write_text(text.replace("## Why\n", "## Why\n\nsqueez saves 99.9% of tokens.\n", 1), encoding="utf-8")
    assert verify_all([str(repo)]) == 1
    assert "measured-looking number `99.9%`" in capsys.readouterr().err


@needs_vocab
def test_outreach_drafts_are_rendered_and_checked(tmp_path, capsys):
    from squeeze_or_break.corpus.measure import latest_runs_per_tool, merge_runs
    from squeeze_or_break.outreach import render_all

    repo = _copy(tmp_path)
    d = _outreach(repo)
    assert verify_all([str(repo)]) == 1
    assert "squeez.md is missing" in capsys.readouterr().err

    results = repo / "results" / "corpus"
    keep = latest_runs_per_tool(results)
    rows, meta = merge_runs(list(keep), keep)
    for path, text in render_all(d, rows, meta, results).items():
        path.write_text(text, encoding="utf-8")
    assert verify_all([str(repo)]) == 0, capsys.readouterr().err
    assert "outreach: 1 draft(s) and 0 package(s) checked" in capsys.readouterr().out

    draft = d / "squeez.md"
    draft.write_text(draft.read_text(encoding="utf-8").replace("median ", "median 1", 1), encoding="utf-8")
    assert verify_all([str(repo)]) == 1
    assert "differs from its rendered template" in capsys.readouterr().err


@needs_vocab
def test_outreach_template_with_a_hand_written_number_is_caught(tmp_path, capsys):
    repo = _copy(tmp_path)
    t = _outreach(repo) / "templates" / "squeez.md"
    t.write_text(t.read_text(encoding="utf-8") + "It keeps 2 of 4 facts.\n", encoding="utf-8")
    assert verify_all([str(repo)]) == 1
    assert "number `2 of 4`" in capsys.readouterr().err


@needs_vocab
def test_outreach_draft_without_template_is_caught(tmp_path, capsys):
    repo = _copy(tmp_path)
    (repo / "outreach").mkdir()
    (repo / "outreach" / "rtk.md").write_text("hand-written draft\n", encoding="utf-8")
    assert verify_all([str(repo)]) == 1
    assert "has no template" in capsys.readouterr().err


@needs_vocab
def test_outreach_option_points_at_another_directory(tmp_path, capsys):
    repo = _copy(tmp_path)
    other = tmp_path / "elsewhere"
    other.mkdir()
    (other / "rtk.md").write_text("hand-written draft\n", encoding="utf-8")
    assert verify_all([str(repo), "--outreach", str(other)]) == 1
    assert "has no template" in capsys.readouterr().err


@needs_vocab
def test_no_outreach_directory_is_skipped_and_reported(tmp_path, capsys):
    repo = _copy(tmp_path)
    assert verify_all([str(repo)]) == 0, capsys.readouterr().err
    assert "outreach: no local drafts (skipped)" in capsys.readouterr().out


def _with_package_sources(repo: Path) -> Path:
    """Add the files a review package reads (evidence, tool setup, adapter code) to a copied repo."""
    for d in ("evidence", "docker/tools/rtk"):
        shutil.copytree(ROOT / d, repo / d)
    (repo / "src/squeeze_or_break/corpus").mkdir(parents=True)
    shutil.copy(ROOT / "src/squeeze_or_break/corpus/compressors.py", repo / "src/squeeze_or_break/corpus/compressors.py")
    d = repo / "outreach"
    (d / "templates").mkdir(parents=True)
    (d / "templates" / "rtk-details.md").write_text(
        "median {{ tool rtk median | pct0 }}, unchanged {{ tool rtk unchanged }}; rows `results/corpus/{{ run rtk }}.jsonl`, "
        "script `evidence/rtk-rewrite/check.sh`, sample `corpus/samples/uuid-tsc-byte-table/output.txt`\n",
        encoding="utf-8")
    return d


def _render_and_package(repo: Path, d: Path) -> None:
    from squeeze_or_break.corpus.measure import latest_runs_per_tool, merge_runs
    from squeeze_or_break.outreach import build_packages, render_all, write_package

    results = Path("results/corpus")
    keep = latest_runs_per_tool(repo / results)
    rows, meta = merge_runs(list(keep), keep)
    for path, text in render_all(d, rows, meta, repo / results).items():
        path.write_text(text, encoding="utf-8")
    for path, files in build_packages(repo, d, rows, meta, results).items():
        write_package(path, files)


@needs_vocab
def test_review_package_is_built_and_checked(tmp_path, capsys):
    import zipfile

    from squeeze_or_break.outreach import read_package, write_package

    repo = _copy(tmp_path)
    d = _with_package_sources(repo)
    assert verify_all([str(repo)]) == 1
    assert "rtk-review.zip is missing" in capsys.readouterr().err

    _render_and_package(repo, d)
    assert verify_all([str(repo)]) == 0, capsys.readouterr().err
    assert "1 package(s) checked" in capsys.readouterr().out
    files = read_package(d / "rtk-review.zip")
    rows = [r for f in (repo / "results/corpus").glob("*.jsonl")
            for r in map(__import__("json").loads, f.read_text(encoding="utf-8").splitlines()) if r["tool"] == "rtk"]
    unchanged = sum(r["output_sha256"] == r["baseline_sha256"] for r in rows)
    assert f"unchanged {unchanged};" in files["DETAILS.md"].decode("utf-8")
    assert {"DETAILS.md", "SHA256SUMS", "README.md", "METHODOLOGY.md", "evidence/rtk-rewrite/check.sh",
            "corpus/samples/uuid-tsc-byte-table/output.txt", "docs/banner.png", "docs/tradeoff.svg",
            "docs/by-type.svg"} <= set(files)
    assert any(n.startswith("results/corpus/") and "/outputs/" in n for n in files)
    assert zipfile.ZipFile(d / "rtk-review.zip").testzip() is None

    # a CRLF working-tree copy of an LF file is packaged as git stores it (.gitattributes: text=auto eol=lf)
    script = repo / "evidence/rtk-rewrite/check.sh"
    script.write_bytes(script.read_bytes().replace(b"\n", b"\r\n"))
    assert verify_all([str(repo)]) == 0, capsys.readouterr().err
    capsys.readouterr()

    files["evidence/rtk-rewrite/output.txt"] += b"edited"
    write_package(d / "rtk-review.zip", files)
    assert verify_all([str(repo)]) == 1
    assert "evidence/rtk-rewrite/output.txt differs" in capsys.readouterr().err


@needs_vocab
def test_details_path_outside_the_package_and_repo_url_are_caught(tmp_path, capsys):
    repo = _copy(tmp_path)
    d = _with_package_sources(repo)
    t = d / "templates" / "rtk-details.md"
    t.write_text(t.read_text(encoding="utf-8") + "See `evidence/clock-scope/result.json` and <REPO_URL>.\n",
                 encoding="utf-8")
    _render_and_package(repo, d)
    assert verify_all([str(repo)]) == 1
    err = capsys.readouterr().err
    assert "names `evidence/clock-scope/result.json`, which is not in the package" in err
    assert "still contains <REPO_URL>" in err

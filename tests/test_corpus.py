"""Corpus collection, substitution and fact matching. Runs end to end on a local synthetic repo, without network."""

import json
import os
import subprocess
from pathlib import Path

import pytest

from squeeze_or_break.corpus import Collector, Fact, Scrubber, load_corpus, preservation
from squeeze_or_break.corpus.facts import fact_found, short_error
from squeeze_or_break.corpus.verify import problems, verify_corpus

ROOT = Path(__file__).resolve().parents[1]
PEOPLE = {
    "author": ("Jane Q. Developer", "jane.dev@example.org"),
    "committer": ("Bob Builder", "bob@builder.test"),
    "coauthor": ("Carol Coder", "carol+gh@users.noreply.github.com"),
}


# --- substitution ---------------------------------------------------------------


def test_scrub_paths_users_emails_ansi():
    s = Scrubber()
    s.add_path(r"C:\Users\Someone\work\repo", "<WORKDIR>")
    s.add_path(r"C:\Users\Someone", "<HOME>")
    s.add_word("Someone", "<USER>")
    s.add_git_people({"Jane Q. Developer"}, {"jane.dev@example.org"})
    raw = ("\x1b[31mFAIL\x1b[0m C:\\Users\\Someone\\work\\repo\\tests\\t.py:3\r\n"
           "c:/users/someone/work/repo/x.py /c/Users/Someone/work/repo/y.py\r\n"
           "home C:\\Users\\Someone\\.cache by SOMEONE\n"
           "Author: Jane Q. Developer <jane.dev@example.org>\n"
           "contact other@corp.example.com\n")
    out = s(raw)
    assert "\r" not in out and "\x1b" not in out
    assert "<WORKDIR>\\tests\\t.py:3" in out
    assert "<WORKDIR>/x.py <WORKDIR>/y.py" in out
    assert "home <HOME>\\.cache by <USER>" in out
    assert "Author: <AUTHOR> <<EMAIL>>" in out
    assert "contact <EMAIL>" in out
    for leaked in ("Someone", "someone", "Jane", "example.org", "corp.example"):
        assert leaked not in out


def test_git_names_are_replaced_only_in_person_fields():
    """Regression: the committer name of GitHub web commits is "GitHub", and some author names are ordinary words
    ("admin"). They were replaced everywhere, including URLs, commit messages and directory names."""
    s = Scrubber()
    s.add_git_people({"GitHub", "admin", "Jane Q. Developer"}, {"noreply@github.com", "jane@example.org"})
    raw = "\n".join([
        "commit 0123456789abcdef",
        "Author: Jane Q. Developer <jane@example.org>",
        "Commit: GitHub <noreply@github.com>",
        "",
        "    Bump github/codeql-action, see https://github.com/GitHub/codeql-action/releases",
        "    Credential persistence through GitHub Actions artifacts",
        "",
        "    Signed-off-by: admin <jane@example.org>",
        "    Co-authored-by: GitHub",
        "drwxr-xr-x 2 u u 4096 Oct 30 15:05 admin",
        "tests/admin/hello.txt",
        "a1b2c3d Fix parser (24 hours ago) <Jane Q. Developer>",
        "merged by GitHub <noreply@github.com>",
        "",
    ])
    lines = s(raw).split("\n")
    assert lines[1] == "Author: <AUTHOR> <<EMAIL>>"
    assert lines[2] == "Commit: <AUTHOR> <<EMAIL>>"
    assert lines[7] == "    Signed-off-by: <AUTHOR> <<EMAIL>>"
    assert lines[8] == "    Co-authored-by: <AUTHOR>"
    assert lines[11] == "a1b2c3d Fix parser (24 hours ago) <<AUTHOR>>"
    assert lines[12] == "merged by <AUTHOR> <<EMAIL>>"
    # the same words outside person fields are unchanged
    assert lines[4] == "    Bump github/codeql-action, see https://github.com/GitHub/codeql-action/releases"
    assert lines[5] == "    Credential persistence through GitHub Actions artifacts"
    assert lines[9] == "drwxr-xr-x 2 u u 4096 Oct 30 15:05 admin"
    assert lines[10] == "tests/admin/hello.txt"


def test_scrub_paths_end_at_a_name_boundary():
    """Regression: with the work folder at <tmp>/repo, `<tmp>/report.json` became `<WORKDIR>rt.json`."""
    s = Scrubber()
    s.add_path("/tmp/sob-x/repo", "<WORKDIR>")
    s.add_path("/tmp/sob-x", "<TMP>")
    out = s("--report /tmp/sob-x/report.json in /tmp/sob-x/repo/src and /tmp/sob-x/repo. /tmp/sob-x/repo-2")
    assert out == "--report <TMP>/report.json in <WORKDIR>/src and <WORKDIR>. <TMP>/repo-2"


def test_scrub_does_not_touch_substrings_of_words():
    s = Scrubber()
    s.add_word("Ann", "<AUTHOR>")
    assert s("Ann wrote annotate() and Annex") == "<AUTHOR> wrote annotate() and Annex"


# --- fact matching ----------------------------------------------------------------


def test_fact_matching_rules():
    h = "c629214760c78c0a2235e896d335cccfb3a64466"
    assert fact_found(Fact("h", "commit_hash", h, "hash"), "c629214 Fix numeric_range")
    assert not fact_found(Fact("h", "commit_hash", h, "hash"), "c62921 too short")
    assert not fact_found(Fact("h", "commit_hash", h, "hash"), "xc629214760c78 not a word")
    loc = Fact("l", "location", "tests/test_more.py:937")
    assert fact_found(loc, r"tests\test_more.py:937: AssertionError")  # separator-independent
    assert not fact_found(loc, r"tests\test_more.py:93")
    err = Fact("e", "error", "AssertionError: Lists differ: [1,  2]")
    assert fact_found(err, "E   AssertionError: Lists differ:\n [1, 2] != [1]")  # whitespace normalized


def test_short_error_keeps_first_line_prefix():
    msg = "AssertionError: " + "x" * 200 + "\nsecond line"
    assert short_error(msg) == ("AssertionError: " + "x" * 200)[:80]


def test_preservation_strict_and_recoverable():
    facts = [Fact("a", "test_id", "tests/t.py::test_a"), Fact("b", "error", "ValueError: boom"),
             Fact("c", "changed_line", "detail", required=False)]
    compressed = "1 failed: tests/t.py::test_a (full log: .rtk/1.log)"
    strict = preservation(facts, [compressed])
    assert (strict.found, strict.total, strict.missing) == (1, 2, ["b"])
    recovered = preservation(facts, [compressed, "ValueError: boom\n..."])
    assert recovered.rate == 1.0


# --- end-to-end collection (local synthetic repo) --------------------------------------


def git(repo, *args, env):
    subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True)


@pytest.fixture
def synthetic_repo(tmp_path):
    repo = tmp_path / "origin"
    (repo / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "calc.py").write_text("def double(x):\n    return x * 2\n", encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(
        "from pkg.calc import double\n\n\n"
        "def test_double():\n    assert double(3) == 6\n\n\n"
        "def test_zero():\n    assert double(0) == 0\n", encoding="utf-8")
    (an, ae), (cn, ce), (con, coe) = PEOPLE["author"], PEOPLE["committer"], PEOPLE["coauthor"]
    env = dict(os.environ, GIT_AUTHOR_NAME=an, GIT_AUTHOR_EMAIL=ae, GIT_COMMITTER_NAME=cn,
               GIT_COMMITTER_EMAIL=ce, GIT_AUTHOR_DATE="2026-01-01T00:00:00Z",
               GIT_COMMITTER_DATE="2026-01-01T00:00:00Z", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM="1")
    git(repo, "init", "-q", "-b", "main", env=env)
    git(repo, "add", "-A", env=env)
    git(repo, "commit", "-q", "-m", "Add calc", env=env)
    (repo / "pkg" / "calc.py").write_text("def double(x):\n    return x + x\n", encoding="utf-8")
    git(repo, "commit", "-q", "-am",
        f"Simplify double, reported by {an}\n\nCo-authored-by: {con} <{coe}>", env=env)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True,
                          check=True).stdout.strip()
    first = subprocess.run(["git", "rev-parse", "HEAD~1"], cwd=repo, capture_output=True, text=True,
                           check=True).stdout.strip()
    return {
        "id": "synthetic", "repo": str(repo), "commit": head, "license": "MIT",
        "samples": [
            {"id": "syn-log", "kind": "git-log", "args": ["-n", "5"]},
            {"id": "syn-show", "kind": "git-show", "args": [head]},
            {"id": "syn-diff", "kind": "git-diff", "args": [first, head]},
            {"id": "syn-pytest", "kind": "pytest", "args": ["-v", "tests"],
             "mutation": {"file": "pkg/calc.py", "find": "return x + x", "replace": "return x + x + 1",
                          "why": "off by one"}},
        ],
    }


def test_collect_scrubs_git_authors_and_emails(synthetic_repo, tmp_path):
    samples = {s.sample_id: s for s in Collector(synthetic_repo).collect()}
    assert set(samples) == {"syn-log", "syn-show", "syn-diff", "syn-pytest"}
    # the commit message names the author on purpose: names are replaced only in person fields, not in messages
    msg = f"reported by {PEOPLE['author'][0]}"
    for s in samples.values():
        blob = (s.output + json.dumps([f.value for f in s.facts]) + json.dumps(s.meta)).replace(msg, "")
        for name, email in PEOPLE.values():
            for part in [name, email, *name.split()]:
                if len(part) > 2:
                    assert part not in blob, (s.sample_id, part)
        assert problems(s) == [], (s.sample_id, problems(s))

    log = samples["syn-log"].output
    assert log.count("Author: <AUTHOR> <<EMAIL>>") == 2
    assert "Co-authored-by: <AUTHOR> <<EMAIL>>" in log
    assert msg in log and "reported by <AUTHOR>" not in log
    subj = [f.value for f in samples["syn-log"].facts if f.kind == "commit_subject"]
    assert f"Simplify double, {msg}" in subj  # facts get the same substitution

    py = samples["syn-pytest"]
    kinds = {f.kind for f in py.facts}
    assert {"test_id", "error", "location"} <= kinds
    assert any(f.value == "tests/test_calc.py::test_double" for f in py.facts)
    assert py.meta["exit_code"] != 0 and py.meta["mutation"]["why"] == "off by one"
    assert "<WORKDIR>" in py.output and str(tmp_path) not in py.output


def test_git_samples_are_deterministic(synthetic_repo):
    a = {s.sample_id: s.output for s in Collector(synthetic_repo).collect({"syn-log", "syn-show", "syn-diff"})}
    b = {s.sample_id: s.output for s in Collector(synthetic_repo).collect({"syn-log", "syn-show", "syn-diff"})}
    assert a == b


def test_verify_catches_unscrubbed_people(synthetic_repo):
    s = Collector(synthetic_repo).collect({"syn-log"})[0]
    s.output = s.output.replace("Author: <AUTHOR> <<EMAIL>>", "Author: Jane <jane@x.io>", 1)
    s.meta["output_sha256"] = __import__("hashlib").sha256(s.output.encode()).hexdigest()
    probs = problems(s)
    assert any("email-like" in p for p in probs)
    assert any("Author line not scrubbed" in p for p in probs)


# --- invariants of the committed corpus ----------------------------------------------


def test_committed_corpus_is_clean_and_consistent():
    root = ROOT / "corpus" / "samples"
    samples = load_corpus(root)
    assert len(samples) >= 53  # first-release target
    assert {"pytest-failure", "git-log", "git-show", "git-diff", "pip-install", "npm", "tsc", "eslint",
            "ls", "find", "grep"} <= {s.meta["category"] for s in samples}
    assert verify_corpus(root) == {}
    for s in samples:
        assert s.meta["license"] in {"MIT", "Apache-2.0", "BSD-3-Clause", "BSD-2-Clause", "ISC"}
        if s.meta["repo"]:  # recipes without a repo (pip install logs) have no commit
            assert len(s.meta["commit"]) == 40
        if s.meta["kind"].startswith("git"):
            assert "<AUTHOR>" in s.output or s.meta["kind"] == "git-diff"
    # without compression strict preservation is 100% (facts come from the raw output)
    for s in samples:
        assert preservation(s.facts, [s.output]).rate == 1.0


def test_package_at_version_is_not_an_email():
    from squeeze_or_break.corpus.scrub import EMAIL_RE

    for not_email in ("eslint@10.0.2", "left-pad@1.3.0", "@eslint/js@10.0.1", "typescript@6.0.2",
                      "git@1.2", "node@26.13.1", "+@click.argument(\"x\")", "-@click.command()",
                      "    @property.setter"):
        assert not EMAIL_RE.search(not_email), not_email
    for email in ("jane.dev@example.org", "carol+gh@users.noreply.github.com", "a_b@sub.domain.co.kr"):
        assert EMAIL_RE.search(email), email
    s = Scrubber()
    assert s("├─┬ @eslint/js@10.0.1\n│ └── eslint@10.0.2 deduped") == "├─┬ @eslint/js@10.0.1\n│ └── eslint@10.0.2 deduped"


def test_npm_samples_keep_package_versions():
    import re

    for s in load_corpus(ROOT / "corpus" / "samples"):
        if s.sample_id.endswith("npm-ls"):
            # every dependency tree line is name@version; email scrubbing must not remove them
            assert "<EMAIL>" not in s.output, s.sample_id
            assert re.search(r"[a-z-]+@\d+\.\d+\.\d+", s.output), s.sample_id
        if s.sample_id.endswith("lock-mismatch"):
            assert "Missing: left-pad@1.3.0 from lock file" in s.output, s.sample_id


def test_location_fact_accepts_grouped_by_file_form():
    loc = Fact("l", "location", "src/requests/models.py:513")
    grouped = "src/requests/models.py\n195:  raise ValueError\n513:  raise InvalidURL(*e.args)\nsrc/requests/cookies.py\n91: x\n"
    assert fact_found(loc, grouped)
    assert fact_found(loc, "src/requests/models.py (3 matches):\n  513: raise InvalidURL\n")
    # the same line number under another file's heading does not count
    assert not fact_found(loc, "src/requests/models.py\n195: a\nsrc/requests/cookies.py\n513: b\n")
    # nor a line number that only starts with the same digits
    assert not fact_found(loc, "src/requests/models.py\n5130: a\n")
    # a path inside a sentence, not a heading, is not a group
    assert not fact_found(loc, "see src/requests/models.py for details\n513: a\n")
    # pytest location facts follow the same rule (plain substring unchanged)
    assert fact_found(Fact("p", "location", "tests/test_data.py:37"), "tests/test_data.py:37: AssertionError")

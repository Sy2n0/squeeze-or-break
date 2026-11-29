import shutil

import pytest

from squeeze_or_break.suites import list_suites, load_suite, load_task

TOY_IDS = ["add-function", "count-lines", "fix-typo"]


def test_toy_suite_listed_and_loaded():
    assert "toy" in list_suites()
    tasks = load_suite("toy")
    assert [t.id for t in tasks] == TOY_IDS
    for t in tasks:
        assert t.prompt
        assert t.check_script.suffix == ".py"
        assert t.files_dir is not None and t.solution_dir is not None


@pytest.mark.parametrize("task", load_suite("toy"), ids=lambda t: t.id)
def test_check_fails_on_initial_files_and_passes_on_solution(task, tmp_path):
    work = tmp_path / "w"
    task.prepare(work)
    ok, out = task.check(work)
    assert not ok, out
    shutil.copytree(task.solution_dir, work, dirs_exist_ok=True)
    ok, out = task.check(work)
    assert ok, out


def test_shell_check_rejected(tmp_path):
    d = tmp_path / "t"
    d.mkdir()
    (d / "task.yaml").write_text("id: t\nprompt: p\ncheck: check.sh\n", encoding="utf-8")
    (d / "check.sh").write_text("exit 0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Python script"):
        load_task(d)


def test_unknown_suite():
    with pytest.raises(ValueError, match="unknown suite"):
        load_suite("does-not-exist")

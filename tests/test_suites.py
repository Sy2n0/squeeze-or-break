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


ALL_TASKS = [t for s in list_suites() for t in load_suite(s)]


def test_small_suite_has_five_tasks_with_limits():
    tasks = {t.id: t for t in load_suite("small")}
    assert set(tasks) == {"fix-typo", "add-function", "count-lines", "fix-import-error",
                          "fix-failing-test"}
    assert tasks["fix-failing-test"].max_turns == 20
    assert all(t.max_turns and t.agent_timeout_s and t.git_init for t in tasks.values())


@pytest.mark.parametrize("task", ALL_TASKS, ids=lambda t: f"{t.task_dir.parent.name}/{t.id}")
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


def test_git_init_commits_initial_state(tmp_path):
    import subprocess

    task = {t.id: t for t in load_suite("small")}["fix-typo"]
    task.prepare(tmp_path)
    log = subprocess.run(["git", "log", "--oneline"], cwd=tmp_path, capture_output=True, text=True)
    st = subprocess.run(["git", "status", "--porcelain"], cwd=tmp_path, capture_output=True, text=True)
    assert "initial state" in log.stdout and st.stdout == ""

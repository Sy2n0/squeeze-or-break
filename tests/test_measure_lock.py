"""`sob corpus measure --docker` refuses to start while another measurement holds the lock (one at a time)."""

from pathlib import Path

from typer.testing import CliRunner

from squeeze_or_break.cli import app


def test_second_docker_measurement_is_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    lock = Path(".sob/measure.lock")
    lock.parent.mkdir()
    lock.write_text("12345")
    r = CliRunner().invoke(app, ["corpus", "measure", "--docker", "--tool", "identity"])
    assert r.exit_code == 2
    assert "another measurement is running" in r.output
    assert lock.read_text() == "12345"  # a refused run does not remove the other run's lock

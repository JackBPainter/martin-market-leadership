import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import backup_check as bc  # noqa: E402

MAIN = "30 21 * * 1-5"
BACKUP = bc.BACKUP_CRON
NOW = datetime(2026, 12, 14, 22, 31, tzinfo=timezone.utc)   # Monday, backup time


def run(created, conclusion="success", id=1):
    return {"id": id, "conclusion": conclusion, "created_at": created}


# ---------- the decision ----------
def test_backup_skips_when_main_run_already_succeeded_tonight():
    assert bc.should_skip("schedule", BACKUP, [run("2026-12-14T21:34:10Z")], NOW)


def test_backup_skips_after_a_manual_run_tonight():
    assert bc.should_skip("schedule", BACKUP, [run("2026-12-14T22:05:00Z")], NOW)


def test_backup_goes_ahead_when_main_run_never_happened():
    assert not bc.should_skip("schedule", BACKUP, [], NOW)


def test_backup_goes_ahead_when_main_run_failed_or_was_cancelled():
    runs = [run("2026-12-14T21:35:00Z", "failure"), run("2026-12-14T21:40:00Z", "cancelled")]
    assert not bc.should_skip("schedule", BACKUP, runs, NOW)


def test_earlier_days_and_daytime_tests_dont_count():
    runs = [run("2026-12-13T21:35:00Z"),      # yesterday evening
            run("2026-12-14T01:01:11Z"),      # this morning
            run("2026-12-14T20:59:59Z")]      # just before 21:00
    assert not bc.should_skip("schedule", BACKUP, runs, NOW)


def test_backup_ignores_itself():
    runs = [run("2026-12-14T22:30:40Z", id=99)]
    assert not bc.should_skip("schedule", BACKUP, runs, NOW, this_run_id=99)


@pytest.mark.parametrize("event,schedule", [
    ("schedule", MAIN),             # the main run always goes ahead
    ("workflow_dispatch", ""),      # a "Run workflow" click always goes ahead
])
def test_main_and_manual_runs_never_skip(event, schedule):
    assert not bc.should_skip(event, schedule, [run("2026-12-14T21:34:10Z")], NOW)


# ---------- main() writes the answer for the workflow ----------
def test_main_writes_skip_output(tmp_path, monkeypatch):
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("SCHEDULE", BACKUP)
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/repo")
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setenv("GITHUB_RUN_ID", "5")
    monkeypatch.setattr(bc, "recent_runs", lambda repo, token: [run("2026-12-14T21:34:10Z")])
    assert bc.main(now=NOW) is True
    assert out.read_text() == "skip=true\n"


def test_main_goes_ahead_if_github_cant_be_asked(tmp_path, monkeypatch):
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("SCHEDULE", BACKUP)
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/repo")
    monkeypatch.setenv("GITHUB_TOKEN", "x")

    def boom(repo, token):
        raise RuntimeError("API down")

    monkeypatch.setattr(bc, "recent_runs", boom)
    assert bc.main() is False
    assert out.read_text() == "skip=false\n"


def test_manual_run_doesnt_even_call_github(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.delenv("SCHEDULE", raising=False)
    monkeypatch.setattr(bc, "recent_runs", lambda *a: pytest.fail("should not be called"))
    assert bc.main() is False


# ---------- the workflow file is wired up correctly ----------
def test_workflow_has_main_and_backup_times_and_waits_in_line():
    wf = yaml.safe_load((ROOT / ".github/workflows/daily.yml").read_text())
    crons = [c["cron"] for c in wf[True]["schedule"]]          # yaml reads "on" as True
    assert crons == [MAIN, BACKUP]
    assert wf["permissions"]["actions"] == "read"
    assert wf["concurrency"]["cancel-in-progress"] is False
    jobs = wf["jobs"]
    assert jobs["build"]["needs"] == "check"
    assert jobs["build"]["if"] == "needs.check.outputs.skip != 'true'"
    assert jobs["deploy"]["needs"] == "build"                  # skipped build -> no deploy
    assert jobs["discord"]["needs"] == "deploy"                # -> no Discord post
    step = next(s for s in jobs["check"]["steps"] if s.get("id") == "check")
    assert step["env"]["SCHEDULE"] == "${{ github.event.schedule }}"

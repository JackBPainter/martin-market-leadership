import sys
from datetime import datetime, timezone
from pathlib import Path

import yaml
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import backup_check as bc  # noqa: E402

MAIN = "30 21 * * 1-5"
BACKUP = "30 22 * * 1-5"
NOW = datetime(2026, 12, 14, 22, 31, tzinfo=timezone.utc)   # Monday, backup time


def at(text):
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=timezone.utc)


def run(created, conclusion="success", id=1):
    return {"id": id, "conclusion": conclusion, "created_at": created}


# ---------- when does a "market day" start? ----------
@pytest.mark.parametrize("now,expected", [
    ("2026-12-15 21:31", "2026-12-15 21:00"),   # Tue evening, just after the close
    ("2026-12-16 09:33", "2026-12-15 21:00"),   # Wed morning: still Tuesday's market day
    ("2026-12-15 21:00", "2026-12-15 21:00"),   # exactly on the close
    ("2026-12-15 20:59", "2026-12-14 21:00"),   # a minute before -> Monday's
    ("2026-12-19 12:00", "2026-12-18 21:00"),   # Saturday -> Friday's close
    ("2026-12-21 09:00", "2026-12-18 21:00"),   # Monday morning -> still Friday's
])
def test_latest_close(now, expected):
    assert bc.latest_close(at(now)) == at(expected)


# ---------- the decision ----------
def test_backup_skips_when_main_run_already_succeeded_tonight():
    assert bc.should_skip("schedule", [run("2026-12-14T21:34:10Z")], NOW)


def test_backup_skips_after_a_manual_run_tonight():
    assert bc.should_skip("schedule", [run("2026-12-14T22:05:00Z")], NOW)


def test_goes_ahead_when_nothing_ran_yet():
    assert not bc.should_skip("schedule", [], NOW)


def test_goes_ahead_when_earlier_run_failed_or_was_cancelled():
    runs = [run("2026-12-14T21:35:00Z", "failure"), run("2026-12-14T21:40:00Z", "cancelled")]
    assert not bc.should_skip("schedule", runs, NOW)


def test_earlier_market_days_dont_count():
    runs = [run("2026-12-13T21:35:00Z"),      # the day before
            run("2026-12-14T01:01:11Z"),      # this morning (belongs to the day before)
            run("2026-12-14T20:59:59Z")]      # just before the close
    assert not bc.should_skip("schedule", runs, NOW)


def test_ignores_itself():
    runs = [run("2026-12-14T22:30:40Z", id=99)]
    assert not bc.should_skip("schedule", runs, NOW, this_run_id=99)


def test_manual_runs_never_skip():
    assert not bc.should_skip("workflow_dispatch", [run("2026-12-14T21:34:10Z")], NOW)


# ---------- the real double post of 16 Dec 2026 ----------
REAL_RUNS = [   # newest first, as GitHub lists them
    run("2026-12-16T09:55:10Z", id=6),    # Tuesday's 22:30 backup, ~11.5 hours late
    run("2026-12-16T09:33:07Z", id=5),    # Tuesday's 21:30 run, ~12 hours late
    run("2026-12-15T15:33:24Z", id=4),    # Monday's 21:30 run, ~18 hours late
    run("2026-12-14T22:43:55Z", id=3),    # Monday evening "Run workflow" click
]


def test_real_case_late_main_run_goes_ahead():
    # Wed 09:33: nothing since Tue 21:00 had gone out -> post (late, but once)
    assert not bc.should_skip("schedule", REAL_RUNS[2:], at("2026-12-16 09:33"), this_run_id=5)


def test_real_case_late_backup_now_skips():
    # Wed 09:55: the 09:33 run already posted for Tuesday's market day -> stop.
    # (The old rule only looked "since 21:00 today", missed it and posted twice.)
    assert bc.should_skip("schedule", REAL_RUNS[1:], at("2026-12-16 09:55"), this_run_id=6)


def test_real_case_mondays_18_hour_late_run_would_skip():
    # Tue 15:33: Monday's manual run at 22:43 already covered Monday's market day
    assert bc.should_skip("schedule", REAL_RUNS[3:], at("2026-12-15 15:33"), this_run_id=4)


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


def test_main_run_also_skips_if_already_posted(tmp_path, monkeypatch):
    # the 21:30 line is no longer special: a late main run checks too
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("SCHEDULE", MAIN)
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/repo")
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setattr(bc, "recent_runs", lambda repo, token: [run("2026-12-15T21:40:00Z")])
    assert bc.main(now=at("2026-12-16 09:33")) is True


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


# ---------- the outside timer (cron-job.org sends source=timer) ----------
def test_timer_run_goes_ahead_when_nothing_posted_yet():
    assert not bc.should_skip("workflow_dispatch", [], at("2026-12-18 21:35"), source="timer")


def test_timer_run_skips_if_already_posted_this_market_day():
    runs = [run("2026-12-18T21:31:00Z")]          # GitHub's schedule happened to be on time
    assert bc.should_skip("workflow_dispatch", runs, at("2026-12-18 21:36"), source="timer")


def test_late_github_run_skips_after_the_timer_posted():
    runs = [run("2026-12-18T21:35:02Z")]          # the timer's run
    assert bc.should_skip("schedule", runs, at("2026-12-19 01:51"))


def test_manual_click_still_always_posts():
    runs = [run("2026-12-18T21:35:02Z")]
    for source in ("manual", "", None):
        assert not bc.should_skip("workflow_dispatch", runs, at("2026-12-18 22:00"), source=source or "")


def test_main_reads_source_from_the_workflow(tmp_path, monkeypatch):
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch")
    monkeypatch.setenv("SOURCE", "timer")
    monkeypatch.setenv("GITHUB_REPOSITORY", "me/repo")
    monkeypatch.setenv("GITHUB_TOKEN", "x")
    monkeypatch.setattr(bc, "recent_runs", lambda repo, token: [run("2026-12-18T21:31:00Z")])
    assert bc.main(now=at("2026-12-18 21:36")) is True
    assert out.read_text() == "skip=true\n"


def test_workflow_accepts_the_timer_input():
    wf = yaml.safe_load((ROOT / ".github/workflows/daily.yml").read_text())
    source = wf[True]["workflow_dispatch"]["inputs"]["source"]
    assert source["default"] == "manual"                      # the button posts as before
    assert source["options"] == ["manual", "timer"]
    step = next(s for s in wf["jobs"]["check"]["steps"] if s.get("id") == "check")
    assert step["env"]["SOURCE"] == "${{ inputs.source }}"

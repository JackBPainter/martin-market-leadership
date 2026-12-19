"""Decide whether this run of the daily workflow should go ahead.

Goal: one page update and one Discord post per market day.

The workflow has two scheduled start times on weekdays (21:30 and 22:30 UTC),
because GitHub sometimes drops scheduled runs. GitHub can also start them
very late - we have seen 12 to 18 hours late. So the rule does not care which
start time a run came from, or when it actually starts:

    A scheduled run stops itself if any run has already finished
    successfully since the latest US market close (the most recent
    weekday 21:00 UTC).

Examples (all UTC):
    Tue 21:31  main run, nothing since Tue 21:00          -> goes ahead
    Tue 22:31  backup, main run succeeded at 21:34        -> stops
    Wed 09:33  Tuesday's main run, 12 hours late          -> goes ahead (nothing since Tue 21:00)
    Wed 09:55  Tuesday's backup, 11 hours late            -> stops (09:33 run counts)

The outside timer (cron-job.org, sending source=timer) follows the same rule,
so whichever of it and GitHub's schedule gets there first posts, and the
other stops.

Manual "Run workflow" clicks always go ahead - you asked for them.

Run inside GitHub Actions (it prints skip=true or skip=false for the workflow).
"""
import os
import sys
from datetime import datetime, timedelta, timezone

import requests

CLOSE_HOUR = 21   # 21:00 UTC: at or after the US close (16:00 New York) all year


def latest_close(now):
    """The most recent weekday 21:00 UTC at or before `now`."""
    t = now.replace(hour=CLOSE_HOUR, minute=0, second=0, microsecond=0)
    if t > now:
        t -= timedelta(days=1)
    while t.weekday() >= 5:          # Saturday=5, Sunday=6 -> back to Friday
        t -= timedelta(days=1)
    return t


def parse_time(text):
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def is_automatic(event_name, source=""):
    """Started by a timer (GitHub's schedule or the outside timer), not by a person."""
    return event_name == "schedule" or (event_name == "workflow_dispatch" and source == "timer")


def should_skip(event_name, runs, now, this_run_id=None, source=""):
    """True when this is an automatic run and this market day's update already went out.

    runs: the workflow's recent runs from the GitHub API (dicts with
          'id', 'conclusion' and 'created_at' like '2026-12-14T21:31:05Z').
    """
    if not is_automatic(event_name, source):
        return False
    since = latest_close(now)
    for r in runs:
        if r.get("id") == this_run_id or r.get("conclusion") != "success":
            continue
        if since <= parse_time(r["created_at"]) <= now:
            return True
    return False


def recent_runs(repo, token):
    url = f"https://api.github.com/repos/{repo}/actions/workflows/daily.yml/runs"
    r = requests.get(url, params={"per_page": 30}, timeout=30, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    r.raise_for_status()
    return r.json().get("workflow_runs", [])


def main(now=None):
    now = now or datetime.now(timezone.utc)
    event = os.environ.get("GITHUB_EVENT_NAME", "")
    source = os.environ.get("SOURCE", "")
    skip = False
    if is_automatic(event, source):
        started_by = (f"GitHub schedule {os.environ.get('SCHEDULE', '?')}" if event == "schedule"
                      else "outside timer")
        print(f"Automatic run ({started_by}); checking for an update "
              f"since {latest_close(now):%a %d %b %H:%M} UTC.")
        try:
            runs = recent_runs(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
            run_id = int(os.environ.get("GITHUB_RUN_ID", "0"))
            skip = should_skip(event, runs, now, run_id, source)
        except Exception as e:                            # noqa: BLE001
            # Can't tell? Better a rare double post than no post at all.
            print(f"Couldn't check earlier runs ({e}); going ahead.")
    print("This market day's update already went out - skipping." if skip
          else "Going ahead with the update.")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"skip={'true' if skip else 'false'}\n")
    return skip


if __name__ == "__main__":
    main()
    sys.exit(0)

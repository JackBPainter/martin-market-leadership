"""Decide whether this run of the daily workflow should go ahead.

GitHub sometimes starts scheduled runs late, or drops them when it is busy.
So the workflow has two start times on weekdays:

    21:30 UTC  the main run   - always goes ahead
    22:30 UTC  the backup run - goes ahead only if no run has already
                                finished successfully since 21:00 UTC today

That way you get exactly one page update and one Discord post per evening,
even if GitHub skips the main run. Manual "Run workflow" clicks always go ahead.

Run inside GitHub Actions (it prints skip=true or skip=false for the workflow).
"""
import os
import sys
from datetime import datetime, timezone

import requests

BACKUP_CRON = "30 22 * * 1-5"   # must match the second cron line in daily.yml
WINDOW_START_HOUR = 21          # a success from 21:00 UTC today counts as "already done"


def should_skip(event_name, schedule, runs, now, this_run_id=None):
    """True when this is the backup run and today's update already went out.

    runs: the workflow's recent runs from the GitHub API (dicts with
          'id', 'conclusion' and 'created_at' like '2026-12-14T21:31:05Z').
    """
    if event_name != "schedule" or schedule != BACKUP_CRON:
        return False
    window_start = now.replace(hour=WINDOW_START_HOUR, minute=0, second=0, microsecond=0)
    for r in runs:
        if r.get("id") == this_run_id or r.get("conclusion") != "success":
            continue
        created = datetime.strptime(r["created_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        if window_start <= created <= now:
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
    schedule = os.environ.get("SCHEDULE", "")
    skip = False
    if event == "schedule" and schedule == BACKUP_CRON:
        try:
            runs = recent_runs(os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
            run_id = int(os.environ.get("GITHUB_RUN_ID", "0"))
            skip = should_skip(event, schedule, runs, now, run_id)
        except Exception as e:                            # noqa: BLE001
            # Can't tell? Better a rare double post than no post at all.
            print(f"Couldn't check earlier runs ({e}); going ahead.")
    print("Today's update already went out - backup run skipping." if skip
          else "Going ahead with the update.")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a") as f:
            f.write(f"skip={'true' if skip else 'false'}\n")
    return skip


if __name__ == "__main__":
    main()
    sys.exit(0)

#!/usr/bin/env python3
"""Wait for GitHub checks, or for a live page to change, and stop the moment it is ready.

  python3 wait_for.py checks OWNER/REPO COMMIT [--name check]
  python3 wait_for.py page URL "text that only the new version has"

Exit code 0 = ready, 1 = a check failed, 2 = gave up waiting. It only reads; it never merges.
"""
import argparse, json, subprocess, sys, time, urllib.request

GOOD = {"success", "neutral", "skipped"}


def read_checks(repo, sha):
    out = subprocess.run(["gh", "api", f"repos/{repo}/commits/{sha}/check-runs?per_page=100"],
                         capture_output=True, text=True, timeout=60)
    if out.returncode:
        raise RuntimeError(out.stderr.strip() or out.stdout.strip())
    return [(c["name"], c["status"], c.get("conclusion")) for c in json.loads(out.stdout)["check_runs"]]


def judge(checks, name):
    """'wait', 'ready' or 'failed' for one look at the checks."""
    if any(status == "completed" and result not in GOOD for _, status, result in checks):
        return "failed"
    if not any(n == name for n, _, _ in checks):
        return "wait"                      # the check we care about has not even appeared yet
    return "ready" if all(status == "completed" for _, status, _ in checks) else "wait"


def wait(look, every, limit, confirm=1, sleep=time.sleep, clock=time.monotonic):
    """Look again and again. 'ready' must be seen `confirm` times in a row with the same details."""
    end, last, seen = clock() + limit, None, 0
    while True:
        try:
            state, detail = look()
        except Exception as e:             # a network blip is not an answer
            state, detail = "wait", f"could not look ({e})"
        if state == "failed":
            print("FAILED:", detail); return 1
        seen = seen + 1 if state == "ready" and detail == last else int(state == "ready")
        last = detail
        if seen >= confirm:
            print("READY:", detail); return 0
        if clock() + every > end:
            print("GAVE UP WAITING:", detail); return 2
        sleep(every)


def main(argv=None):
    p = argparse.ArgumentParser(); p.add_argument("--every", type=float, default=5)
    p.add_argument("--limit", type=float, default=480)
    s = p.add_subparsers(dest="what", required=True)
    c = s.add_parser("checks"); c.add_argument("repo"); c.add_argument("sha"); c.add_argument("--name", default="check")
    g = s.add_parser("page"); g.add_argument("url"); g.add_argument("text")
    a = p.parse_args(argv)
    if a.what == "checks":
        def look():
            checks = read_checks(a.repo, a.sha)
            return judge(checks, a.name), ", ".join(f"{n}={r or st}" for n, st, r in checks) or "no checks yet"
        return wait(look, a.every, a.limit, confirm=2)   # twice, because a late check can still appear
    def look():
        with urllib.request.urlopen(a.url, timeout=20) as r:
            found = a.text in r.read().decode("utf-8", "replace")
        return ("ready", "new version is live") if found else ("wait", "old version still showing")
    return wait(look, a.every, a.limit)


if __name__ == "__main__":
    sys.exit(main())

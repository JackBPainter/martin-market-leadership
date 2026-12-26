---
name: ship
description: Merge a finished change and confirm it is really live. Use when the user says "ship it", "merge it", "merge and pull", "make it live" or "push it live".
---

# Ship

Saying "ship it" is the user's approval to merge this one pull request and publish it. Do every step yourself.

1. Find the pull request and its full 40-character commit ID (GitHub refuses to merge with a short one):
   `gh api "repos/OWNER/REPO/pulls?state=open" --jq '.[]|[.number,.head.sha,.title]|@tsv'`
   (`gh pr` is blocked in cloud sessions.) None open but the work is pushed? Open one.
2. Wait for GitHub's checks on the newest commit:
   `python3 wait_for.py checks OWNER/REPO COMMIT` (the script is in this skill's folder; add `--name build` if the main check is not called `check`).
   If the project has no pull request checks, skip this and run its tests once instead.
3. If it prints FAILED, fix it and go back to step 2. Never merge a red check.
4. Tell the user "Merging now, about 2 minutes", then merge only that commit:
   `gh api -X PUT repos/OWNER/REPO/pulls/NUMBER/merge -f merge_method=squash -f sha=COMMIT`
5. If publishing needs a separate build, start it yourself. Ask the user to click only if that is refused.
6. Confirm the live site has it: `python3 wait_for.py page URL "text only the new version has"`. Then try the changed feature on the live site.
7. Reply in two lines: what is live, and what you could not check.

Do not use `sleep`, re-run tests GitHub already passed, or look at other pull requests.
Start the next change on a new branch made from the latest `main`.

# Martin Market Leadership

A daily page of leading stocks, built by `build.py` and posted to Discord by `discord_post.py`. GitHub Actions (`daily.yml`) runs it after the US market closes.

- Run tests with `python -m pytest -q`. First install `requirements.txt` and `requirements-discord.txt`: without Playwright the picture tests are skipped, so say how many were skipped.
- Tests cannot reach the internet (see `tests/conftest.py`). New code that downloads something needs a fake in its test.
- While editing, run only the test file you are changing. Run everything once at the end.
- Ranking uses the 9, 21 and 50 EMA.
- `backup_check.py` decides whether a run posts. Before telling the user what a run will do, call `should_skip()` with the real times. Test late starts, after midnight and weekends.
- Starting `daily.yml` by hand posts to Discord for real. Do it only when the user asks to update the page.

## Mistakes that cost time before

- **Someone else's method: check the source.** If the user asks for what a named person uses, look up what that person really uses. If you cannot confirm it, say so and ask. Never present what the code already does as theirs.
- **Build what you described.** For a visual change, use the app's own fonts and colours, start with the fewest steps, and check a picture against your own description before opening the pull request.
- **Do it yourself first.** Try the action (merge, start a build) before asking the user to click anything. Ask the user only after it fails, and say what failed.
- **Windows commands are for PowerShell.** Programs in the current folder start with `.\`. Never assume an earlier step was done: make the command check that the file or folder exists first.
- **`gh pr` commands are blocked in cloud sessions.** Use `gh api repos/OWNER/REPO/pulls`. To merge or wait for GitHub, use the `ship` skill.
- **Test the awkward cases before the user finds them:** the same item arriving from two places, a job starting hours late or after midnight, and the feature on the live site, not only in a preview.

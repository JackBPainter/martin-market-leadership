# Start the daily build on time with cron-job.org

GitHub's own schedule can start the build hours late. A free outside timer
(cron-job.org) asks GitHub to start it at **21:35 UTC on weekdays**, and GitHub
starts those within seconds. GitHub's schedule stays as a backup: if the timer
already posted, the late GitHub runs stop themselves, so Discord still gets
**one post per market day**.

Takes about 15 minutes, once.

## Part 1 – Make a key that can only start this build (GitHub, ~5 min)

1. On GitHub, click your picture (top right) → **Settings**.
2. Scroll down the left side → **Developer settings** → **Personal access tokens** → **Fine-grained tokens**.
3. Click **Generate new token**.
4. Fill in:
   - **Token name:** `cron-job timer`
   - **Expiration:** 366 days (custom). Put a reminder in your calendar to renew it.
   - **Repository access:** *Only select repositories* → `martin-market-leadership`
   - **Permissions → Repository permissions → Actions:** *Read and write*
     (leave everything else as *No access*)
5. Click **Generate token** and **copy it**. GitHub only shows it once.
   Don't paste it anywhere except cron-job.org in Part 2.

## Part 2 – Set up the timer (cron-job.org, ~10 min)

1. Go to https://cron-job.org, sign up (free) and log in.
2. Click **Create cronjob**.
3. **Common** tab:
   - **Title:** `Market leadership build`
   - **URL:**
     `https://api.github.com/repos/JackBPainter/martin-market-leadership/actions/workflows/daily.yml/dispatches`
   - **Execution schedule:** choose **Custom**, then:
     minutes `35`, hours `21`, days of month *every*, months *every*,
     days of week **Mon, Tue, Wed, Thu, Fri** only.
4. **Advanced** tab:
   - **Time zone:** `UTC` (important – otherwise it runs at 21:35 your local time)
   - **Request method:** `POST`
   - **Headers** – add these four:

     | Key | Value |
     |---|---|
     | `Authorization` | `Bearer ` then paste your token (one space after Bearer) |
     | `Accept` | `application/vnd.github+json` |
     | `X-GitHub-Api-Version` | `2022-11-28` |
     | `Content-Type` | `application/json` |

   - **Request body:**
     ```json
     {"ref":"main","inputs":{"source":"timer"}}
     ```
5. Click **Test run**. A status of **204** (or **200**) means it worked.
   A test run starts a real build. If today's update already went out, it
   stops itself straight away and nothing is posted.
6. Click **Create**.

## If something goes wrong

| cron-job.org shows | Meaning | Fix |
|---|---|---|
| 401 | Token wrong or expired | Check the `Authorization` header: `Bearer ` + token |
| 403 | Token can't start builds | Token needs **Actions: Read and write** on this repo |
| 404 | Wrong address | Check the URL in Part 2 step 3 exactly |
| 422 | Wrong body | Check the request body in Part 2 step 4 exactly |

On GitHub, runs started by the timer show as **workflow_dispatch** in the Actions
tab, and the *check* step says `Automatic run (outside timer)`.

## Summary of what runs when (UTC, weekdays)

| Time | Started by | What it does |
|---|---|---|
| 21:35 | cron-job.org timer | Builds and posts (on time) |
| 21:30 / 22:30, often hours late | GitHub's schedule (backup) | Stops itself if the timer already posted |
| Any time | You clicking **Run workflow** | Always builds and posts |

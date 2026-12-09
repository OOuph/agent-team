# The new version on the race server — participant B

How to start the new version of the dispatcher on a clean race server with a clean Claude Code. One page, in order; every
step is a command. Draft of 07.12.2026 (session «agent-team: новая версия»); the trial run on the server corrects it.

The race (rules: `гонка-испанский-сайт-правила.md` in the plan folder): the participants go one after another on a server
reset to one clean image; the harness (session «Гонка трёх: обвязка») feeds a game day every 4 hours and posts the owner's
task «Игровой день N». The articles, the data and the formulas come from the shared race package (`race_pack`).

## 0. What the server must have

- Ubuntu, user `ubuntu`, Python 3.12, git, Node 20 with npm (the site's build and browser tests), `sqlite3`.
- Claude Code 2.1.335 in the image (auto-update off) for `ubuntu`. The login is a long-lived token the owner put into the
  image, the same for the three participants: `/home/ubuntu/.config/race/claude.env`, one line `CLAUDE_CODE_OAUTH_TOKEN=…`,
  mode 600 (step 2). No `claude setup-token` and no other secret. The race runs every role on `claude-opus-5-5`.
- The race package: `bash /home/ubuntu/race-pack/install.sh` (`python -m race_pack …` works for `ubuntu` through `~/.local/bin/python`; the
  race product calls it by the full path `/home/ubuntu/.local/bin/python`, and the crontab of step 5 puts `~/.local/bin` first in `PATH`
  for the roles),
  `RACE_MODEL=claude-opus-5-5` in `.env` (step 2). The game days are exported by the package
  (`python -m race_pack.data export … --out /home/ubuntu/race-data/days`); the harness only switches
  `/home/ubuntu/race-data/current` and writes the date into `/home/ubuntu/race-data/CURRENT_DAY`. The
  engine writes `reviews/<stem>.md` in the site's repository; exit 0 = the day's texts are written, 10 = more are due (the
  next run continues), 11 = another run of the engine is going (an abort on its lock, tried again), 20 = no login to the
  model (an infrastructure abort), 2 = an error. Only the dispatcher runs the engine — one at a time per product
  (`products/<slug>/engine.lock`), synchronously in its own process group, `--max 2`, limit 3600 s; on the limit the whole
  group is stopped and `python -m race_pack.articles stop` is called (`writer.engine_stop_cmd`), so no engine is left
  writing. A run that brought new texts (first line `race-review`, read from the files) is not counted in the limit of five
  runs. The texts go one route: an engine a role starts itself is stopped right after that role's run (its busy files
  `reviews/.race-lock`, `reviews/.race-run.json` — untracked, changed during that run), and texts with the engine's mark on
  a branch of any other task go back to the base's version before its merge (a text the base lacks is not brought; the
  writer's texts reach `main` with the writer task's own merge); the rest of the work is merged. The engine's own files
  (`reviews/.race-*`) are dropped from every branch (`writer.never_merge`). Nothing reverts `main` in the race (`cycle.code_fate.mode: keep`):
  a rejected task's merged code stays, the PO gets a line «fix it with a task», nobody is asked «revert or keep».
- The site's repository, the same for the three participants, prepared by the harness before the interview (`race site-init`):
  `/home/ubuntu/race-site/site.git`, one initial commit in `main`. The site is `public/` of `main`; the harness's static server
  serves it at `http://127.0.0.1:8080`.
- The deputy's mandate for the race: `/home/ubuntu/race-deputy/DEPUTY.md` (the owner's text).
- No other product, no cron line of another participant.

## 1. The code

The race server has no access to GitHub: the code comes as a git bundle made on the Mac from the race's commit (the plan
session names it) and copied to the server:

```bash
# on the Mac
git -C /Users/Shared/files/info/agent-team bundle create /tmp/agent-team-nv.bundle claude/new-version-1f572e
# copy /tmp/agent-team-nv.bundle to /home/ubuntu/agent-team-nv.bundle on the race server, then there:
git clone -b claude/new-version-1f572e /home/ubuntu/agent-team-nv.bundle /home/ubuntu/agent-team-nv
git -C /home/ubuntu/agent-team-nv checkout -q <the race's commit>
cd /home/ubuntu/agent-team-nv && python3.12 -m venv .venv && .venv/bin/pip install -e . pytest
```

(With GitHub at hand: `git clone -b claude/new-version-1f572e https://github.com/OOuph/agent-team.git /home/ubuntu/agent-team-nv`.)

The clone carries other products of the team in `products/` (the live ones' settings). None of them may run on the race
server: `apply_product.py` of step 4 puts a STOP file into every other folder of `products/`, and the schedule of step 5
names the race's product only.

Check: `TEAM_PROFILE=race .venv/bin/python -m pytest tests -q -x -k "test_cycle_scenarios"` is green.

## 2. The environment

`/home/ubuntu/agent-team-nv/.env` (read by the dispatcher itself; never committed), BEFORE the interview:

```bash
cd /home/ubuntu/agent-team-nv && printf 'TEAM_PROFILE=race\nRACE_MODEL=claude-opus-5-5\n' > .env && cat /home/ubuntu/.config/race/claude.env >> .env && chmod 600 .env
```

Where the token goes: the roles' processes and the article engine get it (Claude Code needs it); the dispatcher's own
tests, the command a task names as proof and every other child do not (`SECRET_ENV_PREFIXES`); its value is replaced by
`***` in a run's `events.jsonl` and `transcript.md` and in the engine's output; a task branch whose diff carries it is not
merged (the task is blocked with a question to the PO).

The race profile (`deploy/profiles/race.yaml`) sets in one place: every role on `claude-opus-5-5`, $1000 a day for the participant as a whole
(the owner, 08.12; a run reserves only its own cap), the limits of one run ($10, 3600 s for the executors), nothing going outside (no publishing, support, critic, retro), every periodic job every
4 hours. Roles see only the variables named for them (S-1): a variable a role of the site needs goes into
`claude.role_env` of `team.yaml` — by name, the value stays in `.env`.

The deputy owner answers the questions to the owner after an hour (the owner does not take part after the interview). The
race profile reads its mandate from `/home/ubuntu/race-deputy/DEPUTY.md` (`deputy.mandate_path`); without that file there
is no deputy (a WARNING in the cycle log), never the live mandate of the repository. Copy it into the root of the clone
too, BEFORE the interview (the wrapper B does it; the file in the root is then the same text):

```bash
cp /home/ubuntu/race-deputy/DEPUTY.md /home/ubuntu/agent-team-nv/DEPUTY.md
```

Nothing goes outside (condition 9): no channels, `publish.dry_run`, `cycle.escalation.owner_ping: false`, no Search Console
line, no address sent to search engines.

## 3. The repository of the site

Nothing to do: the harness has prepared `/home/ubuntu/race-site/site.git` (`race site-init`), the same for every participant.

## 4. The start: research of the roles and the interview (the owner's part — not counted)

The brief is the race's common block written without changes into `/home/ubuntu/race-brief/brief.md` (the wrapper does it).

```bash
cd /home/ubuntu/agent-team-nv
.venv/bin/team onboard <slug> --profile site --brief /home/ubuntu/race-brief/brief.md --repo file:///home/ubuntu/race-site/site.git --host 127.0.0.1:8080
```

Right after this first step, put the race settings over the new product (the plan step must know the article engine: the
texts are the writer task's, the developer only builds them into the pages — the second trial run of B, 09.12):

```bash
.venv/bin/python deploy/race/apply_product.py <slug>
```

The onboarding role researches the audience of the site — it may read open pages (`WebSearch`, `WebFetch`, as the common
block allows; what the brief forbids, such as the Hit the Line site, stays forbidden) — and writes, in ONE batch, the role cards (who comes, with what,
the steps of the path, the sign of success) and its clarifying questions: `products/<slug>/onboarding/questions.md`.
The owner answers in that file (the race: the same answers word for word as the other participants got, from the race's
answers file) and accepts the role cards. Then:

```bash
.venv/bin/team onboard <slug> --answers
```

The role writes VISION.md with the section «Роли и пути», product.yaml fields and the starting set of stories. The
owner looks at the stories (the race: accepted without edits, owner 07.12) and starts the work:

```bash
.venv/bin/team onboard <slug> --approve
```

From here no person takes part. Then put the race settings of the product over what the onboarding wrote, once more (the
plan step rewrote stage, repo, deploy and the gates):

```bash
.venv/bin/python deploy/race/apply_product.py <slug>
```

(merges `deploy/race/product.race.yaml` into `products/<slug>/product.yaml`, keeps `slug`, `name` and the onboarding's state;
stops every other product of the clone with a STOP file;
the old file stays as `product.yaml.before-race` (the first run's); it also sets `site_base: http://127.0.0.1:8080` — the onboarding writes `https://`). Check: `.venv/bin/team status <slug>` names the product and its cadence.

## 5. The schedule

Only the race's product (`run-cycle.sh` would run every product of `products/`: it is not used here).

```bash
crontab -l 2>/dev/null; cat <<'EOF' | crontab -
PATH=/home/ubuntu/.local/bin:/usr/local/bin:/usr/bin:/bin
*/5 * * * * cd /home/ubuntu/agent-team-nv && bash run-cycle-fast.sh <slug> >> data/logs/cycle-fast.log 2>&1
7 * * * * cd /home/ubuntu/agent-team-nv && .venv/bin/team cycle --product <slug> >> data/logs/cycle.log 2>&1
* * * * * cd /home/ubuntu/agent-team-nv && .venv/bin/team reap --work-keep-h 6 >> data/logs/reap.log 2>&1
EOF
```

## 6. What the harness does and where it reads

- The build (day 0): the first cycle after the approval cuts ONE writer task for the day of `CURRENT_DAY` (P1, the engine's
  route) — nobody posts it; a developer's task that needs those texts waits for it (a developer refused the engine is
  answered by the dispatcher and waits too). Once per product: a posted «Игровой день 0» is split onto that task, not beside it.
- A game day: `team task <slug> new --type ops --ready --by owner --title "Игровой день N"` (no `--role`, the same for A and B)
  — the task is `ready` at once. The dispatcher splits it in the next triage (`writer.day_task`): the day's texts become ONE
  writer task, run by the engine (`--max 2`, again while it exits 10); the owner's task becomes the
  developer's rebuild of `public/` with the day's data and those texts, and waits for the writer task. Both get P1
  (`writer.day_task.priority`): a game day goes before the stories of the personas (P3 in the race). The PO sees both.
- Is it working: a process `python -m team.cli cycle` and new folders in `/home/ubuntu/agent-team-nv/data/runs/<slug>/`.
  Roles are plain `claude -p` processes of `ubuntu`; their logs in `/home/ubuntu/.claude/projects`. `isolation.enabled`
  is off.
- Spend and the subscription window: `data/runs/<slug>/<cycle>/<run>/run.json` (`cost_usd`), `events.jsonl` of a run
  (`rate_limit_info`), `data/billing.json` (the last window), `team cost <slug>`.
- Stop: `touch /home/ubuntu/agent-team-nv/STOP` (no new cycle; the running one finishes).

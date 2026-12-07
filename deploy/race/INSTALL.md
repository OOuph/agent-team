# The new version on the race server — participant B

How to start the new version of the dispatcher on a clean race server with a clean Claude Code. One page, in order; every
step is a command. Draft of 07.12.2026 (session «agent-team: новая версия»); the trial run on the server corrects it.

The race (rules: `гонка-испанский-сайт-правила.md` in the plan folder): the participants go one after another on a server
reset to one clean image; the harness (session «Гонка трёх: обвязка») feeds a game day every 4 hours and posts the owner's
task «Игровой день N». The articles, the data and the formulas come from the shared race package (`race_pack`).

## 0. What the server must have

- Ubuntu, user `ubuntu`, Python 3.12, git, Node 20 with npm (the site's build and browser tests), `sqlite3`.
- Claude Code installed for `ubuntu` and logged in on the owner's subscription: `claude setup-token` → the token in
  `CLAUDE_CODE_OAUTH_TOKEN` (step 2). The race runs every role on `claude-opus-5-5`.
- The race package installed by its own instruction (`/home/ubuntu/race-pack`, `python -m race_pack …` works for `ubuntu`)
  and the days exported to `/home/ubuntu/race-data/` by the harness.
- No other product, no cron line of another participant.

## 1. The code

```bash
git clone -b claude/new-version-1f572e https://github.com/OOuph/agent-team.git /home/ubuntu/agent-team-nv
cd /home/ubuntu/agent-team-nv && python3.12 -m venv .venv && .venv/bin/pip install -e . pytest
```

Check: `TEAM_PROFILE=race .venv/bin/python -m pytest tests -q -x -k "test_cycle_scenarios"` is green.

## 2. The environment

`/home/ubuntu/agent-team-nv/.env` (read by the dispatcher itself; never committed):

```
CLAUDE_CODE_OAUTH_TOKEN=<the owner's token>
TEAM_PROFILE=race
```

The race profile (`deploy/profiles/race.yaml`) sets in one place: every role on `claude-opus-5-5`, the limits of one run
($10, 3600 s for the executors), nothing going outside (no publishing, support, critic, retro), every periodic job every
4 hours. Roles see only the variables named for them (S-1): a variable a role of the site needs goes into
`claude.role_env` of `team.yaml` — by name, the value stays in `.env`.

The deputy owner answers the questions to the owner after an hour (the owner does not take part after the interview). It
works only with the owner's mandate in `/home/ubuntu/agent-team-nv/DEPUTY.md`: for the race this file is the owner's text
for the race (what the deputy may decide in his place, what it must leave), prepared before the start — not the live
products' mandate.

## 3. The repository of the site

```bash
mkdir -p /home/ubuntu/race && git init --bare -b main /home/ubuntu/race/<slug>.git
tmp=$(mktemp -d) && git -C "$tmp" init -b main && echo "# <name>" > "$tmp/README.md" && mkdir "$tmp/public" && touch "$tmp/public/.keep" \
  && git -C "$tmp" add -A && git -C "$tmp" commit -qm init && git -C "$tmp" push -q /home/ubuntu/race/<slug>.git main
```

(An empty repository cannot be cloned on a branch — the initial commit is required.)

## 4. The start: research of the roles and the interview (the owner's part — not counted)

```bash
cd /home/ubuntu/agent-team-nv
.venv/bin/team onboard <slug> --profile site --brief /home/ubuntu/race-brief/brief.md --repo file:///home/ubuntu/race/<slug>.git --host ""
```

The onboarding role researches the audience of the site and writes, in ONE batch, the role cards (who comes, with what,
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

From here no person takes part. Then put the race settings of the product over what the onboarding wrote:

```bash
.venv/bin/python deploy/race/apply_product.py <slug>
```

(merges `deploy/race/product.race.yaml` into `products/<slug>/product.yaml`, keeps `slug`, `name` and the onboarding's state;
the old file stays as `product.yaml.before-race`). Check: `.venv/bin/team status <slug>` names the product and its cadence.

## 5. The schedule

```bash
crontab -l 2>/dev/null; cat <<'EOF' | crontab -
*/5 * * * * cd /home/ubuntu/agent-team-nv && bash run-cycle-fast.sh <slug> >> data/logs/cycle-fast.log 2>&1
7 * * * * cd /home/ubuntu/agent-team-nv && bash run-cycle.sh >> data/logs/cycle.log 2>&1
* * * * * cd /home/ubuntu/agent-team-nv && .venv/bin/team reap --work-keep-h 6 >> data/logs/reap.log 2>&1
EOF
```

## 6. What the harness does and where it reads

- A game day: `team task <slug> new --type ops --ready --by owner --title "Игровой день N"` — the task is `ready` at once and
  goes to the developer (checked on the branch, 07.12): it runs the engine for the day's texts (`writer.engine_cmd`) and
  rebuilds `public/`. The PO is not an executor role; it sees the task and cuts more work from it if the day needs it.
- Is it working: a process `python -m team.cli cycle` and new folders in `/home/ubuntu/agent-team-nv/data/runs/<slug>/`.
  Roles are plain `claude -p` processes of `ubuntu`; their logs in `/home/ubuntu/.claude/projects`. `isolation.enabled`
  is off.
- Spend and the subscription window: `data/runs/<slug>/<cycle>/<run>/run.json` (`cost_usd`), `events.jsonl` of a run
  (`rate_limit_info`), `data/billing.json` (the last window), `team cost <slug>`.
- Stop: `touch /home/ubuntu/agent-team-nv/STOP` (no new cycle; the running one finishes).

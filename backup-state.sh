#!/usr/bin/env bash
# Daily snapshot of the state that lives outside git:
#   1. product state (products/, .env): local tarball + push of products/ to the private repo OOuph/agent-team-state
#      (no secrets in git: .env stays in the tarball only);
#   2. service data of game products (owner 22.11, ai-battles: «копия записей боёв и журнала»): <SERVICES_DIR>/<slug>/data —
#      battle records, the journal of players' requests, live balance counters. Everything goes into a local tarball;
#      the small text part (journal, battle summaries, counters) is also pushed to the state repo under services/<slug>/data,
#      so it survives the loss of the droplet. Battle bodies (*.replay.json.gz, ~30 MB a day) are too big for git and stay
#      in the local tarball only — an off-server copy of them needs object storage, which is the owner's decision.
# The service copy in the state repo is never pruned: the game deletes old records itself (retention), git keeps them.
# The script must sit in the dispatcher root (cron: `0 2 * * * bash …/backup-state.sh`); every path below is relative to it.

# ---------- parameters (environment overrides; tests point them at a temp tree)
BACKUP_DIR="${BACKUP_DIR:-data/backups}"                        # local tarballs
BACKUP_KEEP="${BACKUP_KEEP:-14}"                                # how many tarballs of each kind are kept
STATE_REPO_DIR="${STATE_REPO_DIR:-data/state-repo}"             # checkout of the private state repo
STATE_REPO_SLUG="${STATE_REPO_SLUG:-OOuph/agent-team-state}"    # github.com/<this>.git, cloned with GITHUB_TOKEN from .env
SERVICES_DIR="${SERVICES_DIR:-/var/lib/agent-team/services}"    # deploy-service.sh VAR_DIR: <slug>/data per service product
SERVICE_GIT_SKIP="${SERVICE_GIT_SKIP:-*.replay.json.gz *.tmp}"  # rsync excludes for the state repo copy (space-separated)
STATE_GIT_SKIP="${STATE_GIT_SKIP:-*__trace.zip *.webm}"        # 07.12: products/ files kept out of the state repo (still in the tarball):
                                                                # Playwright traces of up to 240 MB broke every push since 01.12 (GitHub: 100 MB a file)
STATE_GIT_MAX_SIZE="${STATE_GIT_MAX_SIZE:-90m}"                 # and any other single file above this size (rsync --max-size)

cd "$(dirname "$0")" || exit 1
log() { echo "$(date -u +%Y-%m-%dT%H:%M:%SZ) backup-state: $*"; }
stamp=$(date -u +%Y%m%d-%H%M)
prune() { ls -1t "$BACKUP_DIR"/"$1"-*.tgz 2>/dev/null | tail -n +"$((BACKUP_KEEP + 1))" | xargs -r rm -f; }

mkdir -p "$BACKUP_DIR"
log "start: backups in $BACKUP_DIR (keep $BACKUP_KEEP), services in $SERVICES_DIR, state repo $STATE_REPO_DIR"

# 1. product state: local tarball. S-3 (new version, audit R10): the products are copied into a staging folder and every
# products/*/team.db is taken there with `sqlite3 .backup` — one consistent file, not the live base and its journal
ST=$(mktemp -d); trap 'rm -rf "$ST"' EXIT
rsync -a --exclude "team.db" --exclude "team.db-wal" --exclude "team.db-shm" products/ "$ST/products/"
for db in products/*/team.db; do
  [ -f "$db" ] || continue
  if sqlite3 "$db" ".backup '$ST/$db'" && sqlite3 "$ST/$db" "PRAGMA journal_mode=DELETE" >/dev/null; then   # a plain file: no WAL to go with it
    log "base $db: snapshot by sqlite ($(sqlite3 "$ST/$db" 'PRAGMA integrity_check' 2>&1 | head -1))"
  else
    log "WARNING base $db: sqlite .backup failed — copied as a file"; cp "$db" "$ST/$db"
  fi
done
tar czf "$BACKUP_DIR/products-$stamp.tgz" -C "$ST" products -C "$PWD" .env 2>/dev/null
prune products
log "products tarball: $(du -h "$BACKUP_DIR/products-$stamp.tgz" 2>/dev/null | cut -f1)"

# 2. service data: local tarball of every <slug>/data (battle bodies included)
svc=()
if [ -d "$SERVICES_DIR" ]; then
  for d in "$SERVICES_DIR"/*/data; do [ -d "$d" ] && svc+=("$(basename "$(dirname "$d")")"); done
fi
if [ "${#svc[@]}" -gt 0 ]; then
  args=(); for s in "${svc[@]}"; do args+=("$s/data"); done
  if tar czf "$BACKUP_DIR/services-$stamp.tgz" -C "$SERVICES_DIR" "${args[@]}" 2>/dev/null; then
    log "services tarball (${svc[*]}): $(du -h "$BACKUP_DIR/services-$stamp.tgz" | cut -f1)"
  else
    log "WARNING services tarball is incomplete (a file changed or could not be read while it was written)"
  fi
  prune services
else
  log "no service data under $SERVICES_DIR: only product state is saved"
fi

# 3. private state repo: products/ as before, plus the small text part of the service data
set -a; . ./.env; set +a
S="$STATE_REPO_DIR"
if [ ! -d "$S/.git" ]; then
  git clone -q "https://x-access-token:${GITHUB_TOKEN}@github.com/${STATE_REPO_SLUG}.git" "$S" 2>/dev/null || { log "state repo not available yet (create $STATE_REPO_SLUG); local tarballs only"; exit 0; }
  git -C "$S" config user.name agent-team; git -C "$S" config user.email agent-team@formachines.ai
fi
pex=(); for pat in $STATE_GIT_SKIP; do pex+=(--exclude "$pat"); done
rsync -a --delete --delete-excluded --max-size="$STATE_GIT_MAX_SIZE" --exclude "team.db-wal" --exclude "team.db-shm" "${pex[@]}" "$ST/products/" "$S/products/"
cp team.yaml "$S/team.yaml"
for s in "${svc[@]}"; do
  ex=(); for pat in $SERVICE_GIT_SKIP; do ex+=(--exclude "$pat"); done
  mkdir -p "$S/services/$s/data"
  if rsync -a "${ex[@]}" "$SERVICES_DIR/$s/data/" "$S/services/$s/data/"; then
    log "service $s: $(find "$S/services/$s/data" -type f | wc -l | tr -d ' ') files in the state repo copy (skipped: $SERVICE_GIT_SKIP)"
  else
    log "WARNING service $s: rsync to the state repo failed"
  fi
done
git -C "$S" add -A && git -C "$S" commit -q -m "state $(date -u +%Y-%m-%dT%H:%MZ)" 2>/dev/null
out=$(git -C "$S" push -q origin main 2>&1 | tail -1 | sed -E 's#(x-access-token:)[^@]*@#\1***@#g')   # a push error quotes the remote URL: never print the token
[ -n "$out" ] && echo "$out"
log "done: state repo at $(git -C "$S" rev-parse --short HEAD 2>/dev/null)"

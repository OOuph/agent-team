#!/usr/bin/env bash
# Restore a products tarball of backup-state.sh into a folder and check it (new version, S-3: the restore drill).
#   bash restore-state.sh data/backups/products-<stamp>.tgz /path/to/clean/root
# Unpacks products/ (and .env, if the tarball has it) and checks every products/*/team.db with `PRAGMA integrity_check`.
# Exit 0 = every base is whole; 1 = a base is torn or missing; 2 = bad arguments.
set -u
tgz="${1:-}"; dest="${2:-}"
[ -f "$tgz" ] && [ -n "$dest" ] || { echo "usage: restore-state.sh <products-…tgz> <dest folder>" >&2; exit 2; }
mkdir -p "$dest"
tar xzf "$tgz" -C "$dest" || { echo "restore-state: the tarball does not unpack" >&2; exit 1; }
bad=0; n=0
for db in "$dest"/products/*/team.db; do
  [ -f "$db" ] || continue
  n=$((n + 1))
  res=$(sqlite3 "$db" "PRAGMA integrity_check" 2>&1 | head -1)
  if [ "$res" = "ok" ]; then
    echo "restore-state: $db ok ($(sqlite3 "$db" "SELECT count(*) FROM sqlite_master" 2>/dev/null) objects)"
  else
    echo "restore-state: $db TORN: $res" >&2; bad=1
  fi
done
echo "restore-state: $(find "$dest/products" -type f | wc -l | tr -d ' ') files, $n base(s) checked into $dest"
exit "$bad"

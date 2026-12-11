#!/usr/bin/env bash
# Our LanguageTool server for the langqa engine (team/langqa): localhost only, memory-capped, starts on boot.
# Runs as the `ubuntu` user on agentteam, no sudo: a JRE and LanguageTool unpacked in ~/languagetool, a systemd --user
# unit (linger is on, so it starts at boot). Idempotent: run again to update our dictionary and rules.
#
#   bash deploy/languagetool/install.sh            # on the server, from the dispatcher checkout
#   LT_SKIP_DOWNLOAD=1 bash deploy/languagetool/install.sh   # only refresh our files and restart
set -euo pipefail

# --- parameters ---
LT_HOME="${LT_HOME:-$HOME/languagetool}"
LT_ZIP_URL="${LT_ZIP_URL:-https://languagetool.org/download/LanguageTool-stable.zip}"
JRE_URL="${JRE_URL:-https://api.adoptium.net/v3/binary/latest/17/ga/linux/x64/jre/hotspot/normal/eclipse}"
LT_PORT="${LT_PORT:-8081}"
MEM_MAX="${MEM_MAX:-1300M}"          # hard cap of the service (cgroup); the dispatcher keeps the rest
HEAP="${HEAP:-900m}"
MIN_FREE_MB="${MIN_FREE_MB:-3000}"   # refuse to install when less memory is available
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
PY="${PY:-$REPO/.venv/bin/python}"
UNIT="$HOME/.config/systemd/user/languagetool.service"

log() { echo "$(date -u +%FT%TZ) [languagetool] $*"; }

avail=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)
log "available memory ${avail} MB, required ${MIN_FREE_MB} MB"
if [ "$avail" -lt "$MIN_FREE_MB" ]; then log "not enough memory — stop"; exit 2; fi

mkdir -p "$LT_HOME"
cd "$LT_HOME"
if [ -z "${LT_SKIP_DOWNLOAD:-}" ]; then
  if ! ls -d jdk-*-jre >/dev/null 2>&1; then
    log "download JRE 17 (Adoptium)"; curl -sSfL -o jre.tar.gz "$JRE_URL"; tar xzf jre.tar.gz
  fi
  if ! ls -d LanguageTool-* >/dev/null 2>&1; then
    log "download LanguageTool"; curl -sSfL -o lt.zip "$LT_ZIP_URL"
    python3 -c "import zipfile; zipfile.ZipFile('lt.zip').extractall('.')"
  fi
fi
JAVA="$(ls -d "$LT_HOME"/jdk-*-jre | tail -1)/bin/java"
LT_DIR="$(ls -d "$LT_HOME"/LanguageTool-* | sort -V | tail -1)"
log "java $JAVA, LanguageTool $LT_DIR"

# our dictionary and rules, generated from team/langqa/profiles/*.yaml and allow-*.txt
tmp="$(mktemp -d)"
( cd "$REPO" && "$PY" -m team.langqa.cli lt-files --lang pt-BR --lang es-MX --lang es-ES --lang en-GB --out "$tmp" )
cp -r "$tmp"/org "$LT_DIR"/
log "custom files: $(find "$tmp" -type f | sed "s#$tmp/##" | tr '\n' ' ')"

mkdir -p "$(dirname "$UNIT")"
cat > "$UNIT" <<EOF
[Unit]
Description=LanguageTool server (localhost only, langqa engine of agent-team)
After=network.target

[Service]
WorkingDirectory=$LT_DIR
ExecStart=$JAVA -Xms128m -Xmx$HEAP -XX:+UseSerialGC -cp languagetool-server.jar org.languagetool.server.HTTPServer --port $LT_PORT --allow-origin ""
Restart=on-failure
RestartSec=30
MemoryMax=$MEM_MAX
MemoryHigh=1100M
CPUQuota=150%
Nice=10

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable languagetool.service >/dev/null
systemctl --user restart languagetool.service
for i in $(seq 1 30); do
  if curl -sf "http://127.0.0.1:$LT_PORT/v2/languages" >/dev/null; then break; fi; sleep 2
done
hits=$(curl -s -d language=pt-BR --data-urlencode "text=A equipa marcou golos." "http://127.0.0.1:$LT_PORT/v2/check" | grep -o LANGQA_ | wc -l)
log "up on 127.0.0.1:$LT_PORT; our rules fire on a pt-PT test sentence: $hits hits (expect ≥ 2)"
[ "$hits" -ge 2 ] || { log "our rules did not load"; exit 1; }

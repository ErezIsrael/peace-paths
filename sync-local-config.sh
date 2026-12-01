#!/usr/bin/env bash
# Push this deployment's local config to the machine that runs the updates.
#
# The repository is the engine; which subjects are tracked, which sources are read, how they
# lean, whom to contact and how the prompts are worded is local config and is deliberately not in
# git (see CONFIG.md). Git therefore cannot sync it to the update server by itself, and a server
# without these files stops publishing.
#
#   PP_SERVER=erez@host ./sync-local-config.sh
#   ./sync-local-config.sh erez@host
#
# The server address is not kept in git either.
set -euo pipefail

SERVER="${1:-${PP_SERVER:-}}"
if [ -z "$SERVER" ]; then
  echo "usage: PP_SERVER=user@host ./sync-local-config.sh   (or pass the host as an argument)" >&2
  echo "no server address is stored in this repository." >&2
  exit 2
fi

cd "$(dirname "$0")"

REQUIRED=(site.json prompts.json categories.json vocabulary.json rss-feeds.json source-profiles.json stakeholders.json)
OPTIONAL=(taxonomy.json rss-feeds.retired.json)
files=()
for f in "${REQUIRED[@]}"; do
  if [ ! -f "$f" ]; then
    echo "missing $f — copy $(sed 's/\.json$/.example.json/' <<< "$f") into place first" >&2
    exit 1
  fi
  files+=("$f")
done
for f in "${OPTIONAL[@]}"; do
  [ -f "$f" ] && files+=("$f")
done

# .env is deliberately not synced: the AI server URL and the model differ per machine.
scp -p "${files[@]}" "$SERVER:~/peace-paths/"
ssh "$SERVER" "cd ~/peace-paths && ls -l ${files[*]} && python3 -c \"import json,io;[json.load(io.open(f,encoding='utf-8')) for f in '${files[*]}'.split()];print('all parse OK')\""

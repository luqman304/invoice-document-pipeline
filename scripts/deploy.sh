#!/bin/sh
# Loads the n8n workflows and starts everything. Run it again after a change to .env or config/.
#   scripts/deploy.sh --credentials    first run, or after a key changed. Afterwards sign in to Google again in n8n.
set -eu
cd "$(dirname "$0")/.."
trap 'rm -f build/credentials.json' EXIT
node n8n/build.mjs
docker compose build app
docker compose stop n8n >/dev/null 2>&1 || true
if [ "${1:-}" = "--credentials" ]; then
  docker compose run --rm -T --entrypoint sh n8n -c 'umask 077; cat > /tmp/c.json; n8n import:credentials --input=/tmp/c.json' < build/credentials.json
fi
docker compose run --rm -T --entrypoint sh n8n -c 'n8n import:workflow --separate --input=/build/workflows && while read -r id; do n8n publish:workflow --id="$id" </dev/null; done < /build/workflow-ids.txt'
docker compose up -d
echo "Started. Open n8n at http://localhost:5678, then Credentials, 'Invoices: Google sign-in', Connect."

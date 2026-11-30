#!/bin/sh
set -eu

ROOT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)"
ENV_FILE="$ROOT_DIR/.env"

if [ ! -f "$ENV_FILE" ]; then
  umask 077
  printf 'PKSCREENER_API_TOKEN=%s\n' "$(openssl rand -hex 32)" > "$ENV_FILE"
fi

TOKEN="$(sed -n 's/^PKSCREENER_API_TOKEN=//p' "$ENV_FILE" | tail -n 1)"
if [ -z "$TOKEN" ] || [ "$TOKEN" = "replace-with-a-random-local-secret" ]; then
  echo "Set PKSCREENER_API_TOKEN in .env to a unique random value." >&2
  exit 1
fi

export PKSCREENER_API_TOKEN="$TOKEN"
KITE_API_KEY="$(sed -n 's/^KITE_API_KEY=//p' "$ENV_FILE" | tail -n 1)"
KITE_API_SECRET="$(sed -n 's/^KITE_API_SECRET=//p' "$ENV_FILE" | tail -n 1)"
KITE_REDIRECT_URL="$(sed -n 's/^KITE_REDIRECT_URL=//p' "$ENV_FILE" | tail -n 1)"
[ -z "$KITE_API_KEY" ] || export KITE_API_KEY
[ -z "$KITE_API_SECRET" ] || export KITE_API_SECRET
[ -z "$KITE_REDIRECT_URL" ] || export KITE_REDIRECT_URL
cd "$ROOT_DIR"
API_PORT="${PKSCREENER_API_PORT:-8000}"
# Do not log request query strings: Kite's one-time OAuth callback includes a
# request_token in its query parameters.
exec .venv/bin/uvicorn backend.app.main:app --host 127.0.0.1 --port "$API_PORT" --no-access-log

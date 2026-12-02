#!/usr/bin/env bash
# Start the API against a chosen environment file without editing any config.
#   scripts/run-api.sh            -> .env          (local, default)
#   scripts/run-api.sh staging    -> .env.staging  (git-ignored, you create it)
# Optional: HOST (default 0.0.0.0, reachable from simulator and phone), PORT (default 8000).
set -euo pipefail
cd "$(dirname "$0")/.."

target="${1:-local}"
if [ "$target" = "local" ]; then file=".env"; else file=".env.${target}"; fi
[ -f "$file" ] || { echo "Missing $file (copy .env.example and fill it in)." >&2; exit 1; }

# shellcheck disable=SC1091
source .venv/bin/activate
exec python -m uvicorn app.main:app --reload \
  --host "${HOST:-0.0.0.0}" --port "${PORT:-8000}" \
  --no-proxy-headers --no-server-header --env-file "$file"

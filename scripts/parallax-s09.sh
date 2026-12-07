#!/usr/bin/env bash
# Run the matrix against a Tandem checkout with S01–S07 already applied.
set -euo pipefail
cd "$(dirname "$0")/.."

: "${TANDEM_SOURCE:?point TANDEM_SOURCE at the patched Tandem checkout}"
export TANDEM_SOURCE
TANDEM_SOURCE="$(cd "$TANDEM_SOURCE" && pwd)"
if command -v cygpath >/dev/null; then
    TANDEM_SOURCE="$(cygpath -m "$TANDEM_SOURCE")"
fi
export TANDEM_PARALLAX_CURSOR_KEY
TANDEM_PARALLAX_CURSOR_KEY="$(python -c 'import secrets; print(secrets.token_hex(32))')"
export COMPOSE_PROJECT_NAME="parallax-s09-${GITHUB_RUN_ID:-$$}-${GITHUB_RUN_ATTEMPT:-0}"
compose=(docker compose -f docker-compose.parallax.yml)
finish() {
    local status=$?
    if (( status != 0 )); then
        "${compose[@]}" ps -a || true
        "${compose[@]}" logs --no-color --tail 35 migrate web mcp events-gw \
            | sed -E 's/cursor=[^ &]+/cursor=[redacted]/g' || true
    fi
    "${compose[@]}" down --volumes --remove-orphans || true
    exit "$status"
}
trap finish EXIT

"${compose[@]}" config --quiet
"${compose[@]}" up --build -d postgres web mcp events-gw client-a client-b
export TANDEM_S09_COMPOSE=1
export TANDEM_S09_WEB_ORIGIN="http://$("${compose[@]}" port postgres 3000)"
export TANDEM_S09_MCP_URL="http://$("${compose[@]}" port postgres 8090)/mcp/"
export TANDEM_S09_WAKE_URL="ws://$("${compose[@]}" port postgres 8080)/api/parallax/v1/wake"
python -m pytest -q tests/parallax/acceptance/test_c_production_roles_and_tenant_boundaries.py \
    tests/parallax/acceptance/test_c_outbox_recovery.py

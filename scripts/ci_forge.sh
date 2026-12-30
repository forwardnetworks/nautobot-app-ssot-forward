#!/usr/bin/env bash
# CI run on a CI VM: the full offline gate against one Nautobot release, with Postgres and
# Redis as sidecars on 127.0.0.1. The job image carries Nautobot, nautobot-ssot, forward-sdk and
# the test/build tools; this script installs nothing from the network.
#
#   bash scripts/ci_forge.sh --nautobot 3.3.0
#
# Every step prints "STEP <name> rc=<n>"; the script exits non-zero if any step failed.
set -uo pipefail
cd "$(dirname "$0")/.."

want=""
while [ $# -gt 0 ]; do
  case "$1" in
    --nautobot) want="$2"; shift 2;;
    *) echo "unknown argument: $1"; exit 2;;
  esac
done
[ -n "$want" ] || { echo "usage: ci_forge.sh --nautobot <version>"; exit 2; }

export NAUTOBOT_CONFIG="$PWD/nautobot_config.py"
export DJANGO_SETTINGS_MODULE=nautobot_config
export PYTHONPATH="$PWD${PYTHONPATH:+:$PYTHONPATH}"
export NAUTOBOT_SECRET_KEY="${NAUTOBOT_SECRET_KEY:-forward-nautobot-ci-key}"
export NAUTOBOT_DB_ENGINE=django.db.backends.postgresql
export NAUTOBOT_DB_HOST="${NAUTOBOT_DB_HOST:-127.0.0.1}"
export NAUTOBOT_DB_PORT="${NAUTOBOT_DB_PORT:-5432}"
export NAUTOBOT_DB_USER="${NAUTOBOT_DB_USER:-nautobot}"
export NAUTOBOT_DB_PASSWORD="${NAUTOBOT_DB_PASSWORD:-nautobot}"
export NAUTOBOT_DB_NAME="${NAUTOBOT_DB_NAME:-nautobot}"
export NAUTOBOT_REDIS_HOST="${NAUTOBOT_REDIS_HOST:-127.0.0.1}"
export NAUTOBOT_REDIS_PORT="${NAUTOBOT_REDIS_PORT:-6379}"
export FORWARD_STRICT_NO_SKIPS=1
PY=python3

failed=0
step() {  # step <name> <command...>
  local name="$1"; shift
  echo "=== STEP $name: $*"
  "$@"; local rc=$?
  echo "STEP $name rc=$rc"
  [ $rc -eq 0 ] || failed=1
}
expect_pass() {  # expect_pass <name> <script> <marker>
  local name="$1" script="$2" marker="$3" out
  echo "=== STEP $name: nautobot-server shell < $script"
  out=$(nautobot-server shell < "$script" 2>&1); local rc=$?
  printf '%s\n' "$out" | tail -5
  if [ $rc -eq 0 ] && printf '%s\n' "$out" | grep -q "^$marker: PASS"; then rc=0; else rc=1; fi
  echo "STEP $name rc=$rc"
  [ $rc -eq 0 ] || failed=1
}

have=$($PY -c 'import nautobot; print(nautobot.__version__)')
echo "nautobot=$have (want $want) sha=$(git rev-parse HEAD 2>/dev/null || echo unknown)"
step nautobot-version test "$have" = "$want"
$PY -m pip list 2>/dev/null | grep -iE '^(nautobot|nautobot-ssot|forward-sdk|diffsync|django) ' || true
# The image must carry exactly the forward-sdk pyproject pins; otherwise the suite proves the
# wrong SDK.
sdk_pin=$($PY -c 'import tomllib; print(tomllib.load(open("pyproject.toml","rb"))["tool"]["poetry"]["dependencies"]["forward-sdk"].lstrip("="))')
sdk_have=$($PY -c 'import importlib.metadata as m; print(m.version("forward-sdk"))')
echo "forward-sdk=$sdk_have (pinned $sdk_pin)"
step forward-sdk-pin test "$sdk_have" = "$sdk_pin"

# Repo gates that need no database.
step sensitive-content $PY scripts/check_sensitive_content.py --all-history
step repo-harness $PY scripts/check_harness.py
step release-state $PY scripts/check_release_state.py
step query-contracts $PY scripts/check_query_contracts.py
step lint ruff check .
step format ruff format --check .

# Database: wait for the sidecar, then migrate.
for _ in $(seq 1 60); do
  $PY -c "import psycopg,os; psycopg.connect(host=os.environ['NAUTOBOT_DB_HOST'], port=os.environ['NAUTOBOT_DB_PORT'], user=os.environ['NAUTOBOT_DB_USER'], password=os.environ['NAUTOBOT_DB_PASSWORD'], dbname=os.environ['NAUTOBOT_DB_NAME']).close()" 2>/dev/null && break
  sleep 2
done
step migrate nautobot-server migrate --no-input

# Unit suite against the migrated database: no test may skip.
step pytest $PY -m pytest -q -rs -m "not integration" -p no:django

# Real-database proofs.
expect_pass hand-made-objects scripts/check_hand_made_objects.py "HAND-MADE OBJECTS"
expect_pass override-history scripts/check_override_history.py "OVERRIDE HISTORY"
expect_pass managed-ownership scripts/check_managed_ownership.py "OWNERSHIP"
expect_pass datum-export scripts/check_datum_export.py "DATUM EXPORT"

# Build and check the distributions.
rm -rf dist
# No isolation: the CI fence has no PyPI, so the backend (poetry-core) comes from the image.
step build $PY -m build --no-isolation
step wheel-contents $PY scripts/check_wheel_contents.py
step sdist-contents $PY scripts/check_sdist_contents.py
step twine-check sh -c "$PY -m twine check dist/*"

# Source-absent acceptance: install only the built wheel into its own directory, then run the
# probe from outside the checkout against a fresh database, with that directory as the only
# addition to the path (the job's Nautobot stays importable; the checkout does not).
probe() (
  set -e
  site=/tmp/wheel-probe/site-packages work=/tmp/wheel-probe/run
  rm -rf /tmp/wheel-probe; mkdir -p "$site" "$work"
  $PY -m pip install --no-deps --no-index -q --target "$site" dist/*.whl
  cp nautobot_config.py development/installed_wheel_probe.py "$work/"
  $PY -c "import psycopg,os; c=psycopg.connect(host=os.environ['NAUTOBOT_DB_HOST'], port=os.environ['NAUTOBOT_DB_PORT'], user=os.environ['NAUTOBOT_DB_USER'], password=os.environ['NAUTOBOT_DB_PASSWORD'], dbname=os.environ['NAUTOBOT_DB_NAME'], autocommit=True); c.execute('DROP DATABASE IF EXISTS wheelprobe'); c.execute('CREATE DATABASE wheelprobe')"
  repo="$PWD"
  cd "$work"
  export PYTHONPATH="$site" NAUTOBOT_CONFIG="$work/nautobot_config.py" NAUTOBOT_DB_NAME=wheelprobe
  found=$($PY -c 'import forward_nautobot,sys; print(forward_nautobot.__file__)')
  echo "plugin resolves from: $found"
  case "$found" in "$repo"/*) echo "plugin resolved from the checkout"; exit 1;; esac
  case "$found" in "$site"/*) ;; *) echo "plugin did not resolve from the installed wheel"; exit 1;; esac
  nautobot-server migrate --no-input >/dev/null
  $PY installed_wheel_probe.py
)
step installed-wheel probe

echo "RESULT nautobot=$have failed=$failed"
exit $failed

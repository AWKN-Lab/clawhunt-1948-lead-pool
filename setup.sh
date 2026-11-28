#!/usr/bin/env bash
# #1948 sample: one-command self-test (setup.sh)
#
# Steps: 1/4 pytest; 2/4 mutation self-proof; 3/4 dead-letter guard
# check; 4/4 MANIFEST check.
# The setup output log (evidence/setup-*.log) is deliberately NOT in
# MANIFEST: it is this script's own output, so listing it would make
# every repeat run fail the MANIFEST check (M19).
# Any failing step exits non-zero. venv is created inside the repo
# (home directory), never under /tmp.
set -u
cd "$(dirname "$0")"

CANDIDATES=".venv/bin/python python3.12 python3.11 python3 python"

exists() { [ -x "$1" ] || command -v "$1" >/dev/null 2>&1; }

pick_py() {
  for c in $CANDIDATES; do
    if exists "$c"; then
      if "$c" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)" 2>/dev/null; then
        echo "$c"
        return 0
      fi
    fi
  done
  return 1
}

pick_test_py() {
  for c in $CANDIDATES; do
    if exists "$c"; then
      if "$c" -c "import pytest" 2>/dev/null; then
        echo "$c"
        return 0
      fi
    fi
  done
  return 1
}

PY="$(pick_py)" || { echo "SELFTEST: FAIL (no Python >= 3.11)"; exit 1; }
TEST_PY="$(pick_test_py || true)"
if [ -z "$TEST_PY" ]; then
  echo "no interpreter with pytest; creating .venv and installing..."
  mkdir -p .tmp-pip
  export TMPDIR="$PWD/.tmp-pip"
  "$PY" -m venv .venv || { echo "SELFTEST: FAIL (venv create failed)"; exit 1; }
  .venv/bin/pip install -q --no-cache-dir -r requirements.txt || { echo "SELFTEST: FAIL (pip install failed)"; exit 1; }
  TEST_PY="$(pick_test_py || true)"
fi
[ -n "$TEST_PY" ] || { echo "SELFTEST: FAIL (no test interpreter with pytest)"; exit 1; }

echo "== 1/4 pytest =="
"$TEST_PY" -m pytest -q tests/ || { echo "SELFTEST: FAIL (pytest)"; exit 1; }

echo "== 2/4 mutation check =="
"$TEST_PY" scripts/mutation_check.py || { echo "SELFTEST: FAIL (mutation check)"; exit 1; }

echo "== 3/4 dead-letter guard check =="
"$TEST_PY" scripts/check_deadletter.py || { echo "SELFTEST: FAIL (dead-letter check)"; exit 1; }

echo "== 4/4 MANIFEST check =="
[ -f MANIFEST ] || { echo "SELFTEST: FAIL (MANIFEST missing)"; exit 1; }
(cd "$(pwd)" && sha256sum -c MANIFEST) || { echo "SELFTEST: FAIL (MANIFEST mismatch)"; exit 1; }

echo "SELFTEST: PASS"

#!/bin/sh
# Lance tous les tests (chacun démarre ses propres instances isolées) : sh tests/run_all.sh [python]
set -eu
PY="${1:-python3}"
cd "$(dirname "$0")/.."
for t in tests/test_monitors.py tests/test_security.py tests/test_omada.py tests/test_opnsense.py \
         tests/test_engine.py tests/test_hardening.py tests/test_backup.py tests/test_accounts.py \
         tests/test_deploy.py; do
  echo "=== $t"
  "$PY" "$t"
done

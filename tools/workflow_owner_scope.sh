#!/usr/bin/env bash
# REPO-15: run workflow_owner_scope.py with a YAML reader, installing the
# hash-locked one into a throwaway environment where the runner has none.
# Every interpreter runs isolated (-I), so a file in the checkout being judged
# cannot stand in for a module.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if python3 -I -c 'import yaml' >/dev/null 2>&1; then
  exec python3 -I "$HERE/workflow_owner_scope.py" "$@"
fi

venv="$(mktemp -d)"
trap 'rm -rf "$venv"' EXIT
python3 -I -m venv "$venv"
"$venv/bin/python" -I -m pip install --quiet --disable-pip-version-check --require-hashes \
  -r "$HERE/workflow_owner_scope.requirements.txt"
"$venv/bin/python" -I "$HERE/workflow_owner_scope.py" "$@"

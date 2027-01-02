#!/usr/bin/env bash
# REPO-13 (H4): the scripts that hold the apply App's token run under `python3 -P`,
# so a file named like a standard-library module beside them is never imported in
# place of the library. Shadows of json and subprocess sit in the copy's root (the
# working directory of `python3 -c`) and in its tools/ directory. Each owned script's
# self-test, and the audit and the drift issue run for real with a stub gh, must
# never import one: every import writes a marker. Usage: check_shadow_stdlib.sh [tools-dir]
set -uo pipefail

TOOLS="$(cd "${1:-$(dirname "${BASH_SOURCE[0]}")/..}" && pwd)"
ROOT="$(dirname "$TOOLS")"

tmp="$(mktemp -d)" || { echo "cannot create a scratch directory"; exit 1; }
trap 'rm -rf "$tmp"' EXIT

repo="$tmp/repo"
mkdir -p "$repo" || exit 1
cp -R "$TOOLS" "$repo/tools" || exit 1
for d in templates docs; do
  cp -R "$ROOT/$d" "$repo/$d" || { echo "missing $ROOT/$d"; exit 1; }
done

# Every standard-library module the owned scripts import, so a front-of-path insert is
# caught whichever module the script imports after it. A shadow imports nothing.
marker="$tmp/SHADOW_IMPORTED"
for dir in "$repo" "$repo/tools"; do
  for mod in json subprocess argparse tempfile typing copy re; do
    printf "open('%s', 'a').close()\nraise SystemExit(87)\n" "$marker" > "$dir/$mod.py"
  done
done

stub="$tmp/stub"
mkdir -p "$stub" || exit 1
printf '#!/usr/bin/env bash\nexit 1\n' > "$stub/gh"
chmod +x "$stub/gh"

rc=0
report() { # name: a marker means a shadow was imported
  if [ -e "$marker" ]; then
    echo "  FAIL $1: a shadow module was imported"; rc=1
    rm -f "$marker"
  else
    echo "  ok   $1"
  fi
}

cd "$repo" || exit 1

for script in ruleset_sync.py workflow_approval.py ruleset_normalize.py \
              ruleset_code_owner.py ruleset_register.py ruleset_drift_issue.py; do
  out="$(python3 -P "tools/$script" --self-test 2>&1)" || { echo "  FAIL $script --self-test: $out"; rc=1; }
  report "$script --self-test under python3 -P"
done
out="$(bash tools/ruleset-audit.sh --self-test 2>&1)" || { echo "  FAIL ruleset-audit.sh --self-test: $out"; rc=1; }
report "ruleset-audit.sh --self-test"

# The real paths, with a gh that fails: the audit runs its python3 calls, and the
# drift issue runs the register by its own interpreter. Exit codes are not judged
# here, only whether a shadow was imported.
env PATH="$stub:$PATH" bash tools/ruleset-audit.sh standards >/dev/null 2>&1
report "ruleset-audit.sh runs its python3 calls with -P"
env PATH="$stub:$PATH" RULESET_DRIFT_TRACKER=example-org/example-tracker python3 -P tools/ruleset_drift_issue.py >/dev/null 2>&1
report "ruleset_drift_issue.py runs its register with -P"

if [ "$rc" -eq 0 ]; then
  echo "check_shadow_stdlib.sh: no owned script imported a shadow module"
fi
exit "$rc"

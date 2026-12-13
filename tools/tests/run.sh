#!/usr/bin/env bash
# Drives every gate's --self-test plus the fixture matrix. Run after touching
# tools/: a matcher that silently stops matching reports a clean run, worse than
# a failure. The self-tests make a green gate mean something.

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TOOLS="$HERE/.."

pass=0 fail=0

run() {
  # Runs the test once and keeps its output, so a failure shows the run that failed.
  local name="$1" out rc=0; shift
  out=$("$@" 2>&1) || rc=$?
  if [ "$rc" -eq 0 ]; then
    printf '  ok    %s\n' "$name"; pass=$((pass + 1))
  else
    printf '  FAIL  %s (exit %s)\n' "$name" "$rc"; fail=$((fail + 1))
    printf '%s\n' "$out" | sed 's/^/        /'
  fi
}

echo "self-tests:"
run "ratchet.sh"           bash "$TOOLS/lib/ratchet.sh" --self-test
run "check-tsconfig.sh"    bash "$TOOLS/check-tsconfig.sh" --self-test
run "check-workflows.sh"   bash "$TOOLS/check-workflows.sh" --self-test
run "check-pulumi.sh"      bash "$TOOLS/check-pulumi.sh" --self-test
run "check-pulumi-secrets.sh" bash "$TOOLS/check-pulumi-secrets.sh" --self-test
run "standards-sync.sh"    bash "$TOOLS/standards-sync.sh" --self-test
run "check-raw-sql.sh"     bash "$TOOLS/check-raw-sql.sh" --self-test
run "check-comment-blocks.sh" bash "$TOOLS/check-comment-blocks.sh" --self-test
run "standards-audit.sh"   bash "$TOOLS/standards-audit.sh" --self-test
run "ruleset_code_owner.py" python3 "$TOOLS/ruleset_code_owner.py" --self-test
run "check-clause-index.sh" bash "$TOOLS/check-clause-index.sh" --self-test
run "clauses-in-scope.sh"  bash "$TOOLS/clauses-in-scope.sh" --self-test
run "ruleset-apply.sh"     bash "$TOOLS/ruleset-apply.sh" --self-test
run "ruleset-audit.sh"     bash "$TOOLS/ruleset-audit.sh" --self-test
run "ruleset_normalize.py"  python3 "$TOOLS/ruleset_normalize.py" --self-test
run "ruleset_generate.py"   python3 "$TOOLS/ruleset_generate.py" --self-test
# REPO-11: the committed payloads are what the standard file generates.
run "ruleset payloads match the standard file" python3 "$TOOLS/ruleset_generate.py"
run "ruleset_register.py"   python3 "$TOOLS/ruleset_register.py" --self-test
# REPO-12 (offline half): the managed list equals the payload directories.
run "ruleset register matches the payload directories" python3 "$TOOLS/ruleset_register.py"
run "ruleset_sync.py"       python3 "$TOOLS/ruleset_sync.py" --self-test
# REPO-14: the declared Actions setting is false, and the audit and apply judge and set it.
run "workflow_approval.py"  python3 "$TOOLS/workflow_approval.py" --self-test
run "ruleset_drift_issue.py" python3 "$TOOLS/ruleset_drift_issue.py" --self-test
run "check-caller-drift.sh" bash "$TOOLS/check-caller-drift.sh" --self-test
run "check-shield-licence.py" python3 "$TOOLS/check-shield-licence.py" --self-test
run "key_inventory.py" python3 "$TOOLS/key_inventory.py" --self-test
# key_inventory: the fixtures cover every key type and refuse a private key.
run "key_inventory tests" python3 -m unittest discover -s "$TOOLS/tests" -p "test_key_inventory.py"
run "check-docs-site.sh"   bash "$TOOLS/check-docs-site.sh" --self-test
# check-coverage.sh: self-tested like every other gate, but deliberately
# absent from GATES in standards-audit.sh and from
# .github/workflows/standards.yml — see standards-audit.sh's ADVISORY_GATES
# comment.
run "check-coverage.sh"    bash "$TOOLS/check-coverage.sh" --self-test
# CODEOWNERS: the sample paths it owns and releases, red on the old file and
# green on the real one, so a release line cannot silently un-own a rule.
run "codeowners_ownership.py" python3 "$TOOLS/tests/codeowners_ownership.py" --self-test
run "CODEOWNERS owns what it should" python3 "$TOOLS/tests/codeowners_ownership.py"
run "token-holding scripts ignore shadow stdlib modules" bash "$TOOLS/tests/check_shadow_stdlib.sh" "$TOOLS"
# guardrails/: the tripwire's rule examples, runner protocol, line and rule budget
# and package manifest. Its mypy test runs where mypy is installed and says so
# where it is not.
run "guardrails tripwire tests" python3 -I -m unittest discover -s "$TOOLS/../guardrails/tests"
# Release-tags payloads (ghost-platform signing tags, shared-infra host tags):
# red when a pattern or REPO-3 rule is removed or a bypass is added or unreadable.
run "release_tag_patterns.py" python3 "$TOOLS/tests/release_tag_patterns.py" --self-test
run "ghost-platform release tags cover every signing tag family" python3 "$TOOLS/tests/release_tag_patterns.py" --profile ghost-platform
run "shared-infra host release tags are creation-, update- and deletion-proof, bypassed by the host-tagger App only" python3 "$TOOLS/tests/release_tag_patterns.py" --profile shared-infra --payload "$TOOLS/../templates/rulesets/shared-infra/release-tags.json"

# ruleset-apply.sh must stop loudly when a live read hides bypass_actors (a
# token without admin read). A stub gh stands in for the API: the listing finds
# the ruleset, the read returns it with or without the key, and any write is
# recorded so the test can show none happened.
apply_stub_gh() { # dir has_bypass_key; live is the committed payload, so only the key differs
  local dir="$1" live
  live="$(python3 -c '
import json, sys
d = json.load(open(sys.argv[1]))
d["id"] = 1
if sys.argv[2] != "yes":
    del d["bypass_actors"]
print(json.dumps(d))' "$TOOLS/../templates/rulesets/standards/main.json" "$2")" || return 1
  printf '%s\n' "$live" > "$dir/live.json"
  cat > "$dir/gh" <<STUB
#!/usr/bin/env bash
case "\$*" in
  *"--method"*) echo "\$*" >> "$dir/writes"; echo "updated 1" ;;
  *"/actions/permissions/workflow") echo '{"default_workflow_permissions":"read","can_approve_pull_request_reviews":false}' ;;
  *"/rulesets/1") cat "$dir/live.json" ;;
  *"/rulesets") echo '[{"id": 1, "name": "Protect default branch"}]' ;;
esac
STUB
  chmod +x "$dir/gh"
}
apply_stops_when_bypass_hidden() {
  local d out rc=0 flags
  d="$(mktemp -d)" || return 1
  apply_stub_gh "$d" no
  for flags in "" "--dry-run" "--allow-weakening"; do
    # shellcheck disable=SC2086  # flags is one optional bare word
    out="$(PATH="$d:$PATH" bash "$TOOLS/ruleset-apply.sh" $flags standards 2>&1)" && { echo "exit 0 with ${flags:-no flags}"; rc=1; }
    case "$out" in *"cannot verify: token lacks admin read"*) ;; *) echo "no loud message with ${flags:-no flags}: $out"; rc=1 ;; esac
  done
  [ ! -e "$d/writes" ] || { echo "a write was attempted"; rc=1; }
  rm -rf "${d:?}"
  return "$rc"
}
apply_proceeds_when_bypass_visible() {
  local d out rc=0
  d="$(mktemp -d)" || return 1
  apply_stub_gh "$d" yes
  out="$(PATH="$d:$PATH" bash "$TOOLS/ruleset-apply.sh" --dry-run standards 2>&1)" || rc=1
  case "$out" in *"cannot verify"*) echo "refused although bypass_actors was present: $out"; rc=1 ;; esac
  rm -rf "${d:?}"
  return "$rc"
}
# The same stop for a null value, and the second half of "fail loudly": a failing
# API call names its command on stderr and exits non-zero, and the guard's
# findings reach stderr rather than vanishing.
apply_stops_when_bypass_null() {
  local d out rc=0
  d="$(mktemp -d)" || return 1
  apply_stub_gh "$d" yes
  sed -i.bak 's/"bypass_actors": \[[^]]*\]/"bypass_actors": null/' "$d/live.json"
  grep -q '"bypass_actors": null' "$d/live.json" || { echo "stub edit matched nothing"; rm -rf "${d:?}"; return 1; }
  out="$(PATH="$d:$PATH" bash "$TOOLS/ruleset-apply.sh" --allow-weakening standards 2>&1)" && { echo "exit 0 on a null bypass_actors"; rc=1; }
  case "$out" in *"cannot verify: token lacks admin read"*) ;; *) echo "no loud message: $out"; rc=1 ;; esac
  [ ! -e "$d/writes" ] || { echo "a write was attempted"; rc=1; }
  rm -rf "${d:?}"
  return "$rc"
}
apply_stops_when_api_fails() { # which: listing | read
  local d out rc=0 want
  d="$(mktemp -d)" || return 1
  apply_stub_gh "$d" yes
  if [ "$1" = listing ]; then
    want='api repos/branchLeft/standards/rulesets`'
    sed -i.bak 's|\*"/rulesets") echo.*|*"/rulesets") echo "HTTP 502 bad gateway" >\&2; exit 1 ;;|' "$d/gh"
  else
    want='api repos/branchLeft/standards/rulesets/1`'
    sed -i.bak 's|\*"/rulesets/1") cat.*|*"/rulesets/1") echo "HTTP 502 bad gateway" >\&2; exit 1 ;;|' "$d/gh"
  fi
  if cmp -s "$d/gh" "$d/gh.bak"; then echo "stub edit matched nothing"; rm -rf "${d:?}"; return 1; fi
  out="$(PATH="$d:$PATH" bash "$TOOLS/ruleset-apply.sh" standards 2>&1 >/dev/null)" && { echo "exit 0 when the API call fails ($1)"; rc=1; }
  case "$out" in *"$want"*"502"*) ;; *) echo "stderr does not name the failing command ($1): $out"; rc=1 ;; esac
  [ ! -e "$d/writes" ] || { echo "a write was attempted"; rc=1; }
  rm -rf "${d:?}"
  return "$rc"
}
apply_findings_reach_stderr() {
  local d out rc=0
  d="$(mktemp -d)" || return 1
  apply_stub_gh "$d" yes
  sed -i.bak 's/"rules": \[/"rules": [{"type": "creation"}, /' "$d/live.json"
  grep -q '"type": "creation"' "$d/live.json" || { echo "stub edit matched nothing"; rm -rf "${d:?}"; return 1; }
  # live carries a rule the payload lacks: a reduction to report.
  out="$(PATH="$d:$PATH" bash "$TOOLS/ruleset-apply.sh" --dry-run standards 2>&1 >/dev/null)" && { echo "exit 0 on a reduction"; rc=1; }
  case "$out" in *"payload drops the whole \`creation\` rule"*) ;; *) echo "the finding did not reach stderr: $out"; rc=1 ;; esac
  rm -rf "${d:?}"
  return "$rc"
}
# REPO-2: no ruleset payload carries a bypass actor. The two recorded exceptions
# are one App each on one payload: the image-digest App on ghost-platform's
# default branch, held to digest lines by a second ruleset that has no bypass at
# all, and the host-tagger App on shared-infra's host release tags. Each is
# allowed only in its own file, with its own id and mode, and nothing else.
no_bypass_actor_in_templates() {
  local root="${1:-$TOOLS/..}" f actors rc=0 allowed
  while IFS= read -r f; do
    actors="$(jq -cS '.bypass_actors // []' "$f")" || { echo "unreadable: $f"; rc=1; continue; }
    [ "$actors" = "[]" ] && continue
    allowed=""
    case "$f" in
      */templates/rulesets/ghost-platform/main.json)
        allowed='[{"actor_id":5705579,"actor_type":"Integration","bypass_mode":"pull_request"}]' ;;
      */templates/rulesets/shared-infra/release-tags.json)
        allowed='[{"actor_id":6125341,"actor_type":"Integration","bypass_mode":"always"}]' ;;
    esac
    [ -n "$allowed" ] && [ "$actors" = "$allowed" ] && continue
    echo "bypass actor in $f: $actors"; rc=1
  done < <(find "$root/templates/rulesets" "$root/templates/org-rulesets" -name '*.json' | sort)
  return "$rc"
}
run "no bypass actor in any template" no_bypass_actor_in_templates
# Each way past the exceptions is red on a copy of the templates: a second actor
# beside the host-tagger App, another App id in its place, the App on a branch
# ruleset (a non-tag use), and an actor on a ruleset that has none.
bypass_exceptions_are_narrow() {
  local d rc=0 name edit target
  d="$(mktemp -d)" || return 1
  for name in second_actor other_id branch_use new_actor; do
    mkdir -p "$d/$name"
    cp -R "$TOOLS/../templates" "$d/$name/templates"
    case "$name" in
      second_actor) target=shared-infra/release-tags.json
        edit='.bypass_actors += [{"actor_id":1,"actor_type":"OrganizationAdmin","bypass_mode":"always"}]' ;;
      other_id) target=shared-infra/release-tags.json
        edit='.bypass_actors[0].actor_id = 6125342' ;;
      branch_use) target=shared-infra/main.json
        edit='.bypass_actors = [{"actor_id":6125341,"actor_type":"Integration","bypass_mode":"always"}]' ;;
      new_actor) target=standards/release-tags.json
        edit='.bypass_actors = [{"actor_id":5705579,"actor_type":"Integration","bypass_mode":"pull_request"}]' ;;
    esac
    jq "$edit" "$d/$name/templates/rulesets/$target" > "$d/$name/edit.json" \
      && mv "$d/$name/edit.json" "$d/$name/templates/rulesets/$target"
    no_bypass_actor_in_templates "$d/$name" >/dev/null 2>&1 && { echo "$name: the sabotaged copy passed"; rc=1; }
  done
  no_bypass_actor_in_templates "$TOOLS/.." >/dev/null 2>&1 || { echo "the real templates failed"; rc=1; }
  rm -rf "${d:?}"
  return "$rc"
}
run "the bypass exceptions are one App each, on their own payload" bypass_exceptions_are_narrow
# REPO-1/REPO-4 (owner ruling of 2 Dec 2026: a gate is cut unless it prevents
# irreversible harm): no template requires resolved conversations or an
# up-to-date branch, and none requires the docs-lint check.
no_relaxed_gate_in_templates() {
  local f hits rc=0
  while IFS= read -r f; do
    hits="$(jq -r '
      .rules[]? | .parameters? // empty
      | (if .required_review_thread_resolution == true then "required_review_thread_resolution is true" else empty end),
        (if .strict_required_status_checks_policy == true then "strict_required_status_checks_policy is true" else empty end),
        (.required_status_checks[]?.context | select(startswith("docs-lint")) | "requires \(.)")
    ' "$f")" || { echo "unreadable: $f"; rc=1; continue; }
    [ -z "$hits" ] || { echo "$f: $hits"; rc=1; }
  done < <(find "$TOOLS/../templates/rulesets" "$TOOLS/../templates/org-rulesets" -name '*.json' | sort)
  return "$rc"
}
run "no template requires thread resolution, strict checks or docs-lint" no_relaxed_gate_in_templates
run "ruleset-apply.sh stops when bypass_actors is hidden" apply_stops_when_bypass_hidden
run "ruleset-apply.sh stops when bypass_actors is null" apply_stops_when_bypass_null
run "ruleset-apply.sh fails loudly when the listing call fails" apply_stops_when_api_fails listing
run "ruleset-apply.sh fails loudly when the live read fails" apply_stops_when_api_fails read
run "ruleset-apply.sh prints guard findings to stderr" apply_findings_reach_stderr
run "ruleset-apply.sh proceeds when bypass_actors is readable" apply_proceeds_when_bypass_visible

# The publish workflow signs what it publishes and holds exactly the two extra
# permissions for it. The self-test is the sabotage: it must see the real
# workflow green and each of fourteen broken copies red.
echo "publish attestation:"
run "publish.yml attests every tarball it publishes" python3 -I "$TOOLS/tests/check_publish_attests.py"
run "check_publish_attests.py self-test (sabotage red, real green)" python3 -I "$TOOLS/tests/check_publish_attests.py" --self-test

# The release workflow opens its pull request with the release App token and
# nothing else holds it. The self-test is the sabotage: it must see the real
# workflow green and each of its broken copies red, and each of fifteen rules held by one.
echo "release wiring:"
run "release.yml holds the release App token to its wiring" python3 -I "$TOOLS/tests/check_release_wiring.py"
run "check_release_wiring.py self-test (sabotage red, real green)" python3 -I "$TOOLS/tests/check_release_wiring.py" --self-test

echo "docs:"
run "clause index agrees"  bash "$TOOLS/check-clause-index.sh"

# A pipe into grep -q takes SIGPIPE on large output and reports a false result
# under pipefail. The lint refuses new such pipes; its baseline names the rest.
# The fixtures show a pipe red and a here-string green; the regression covers 300 KiB.
pipefail_lint_fixtures() {
  local d rc=0 pipe='|' lint="$TOOLS/tests/check_pipefail_grep.sh" out
  d="$(mktemp -d)" || return 1
  mkdir -p "$d/red" "$d/green"
  cat > "$d/red/red.sh" <<EOF
set -uo pipefail
printf %s "\$x" $pipe grep -q a
EOF
  cat > "$d/green/green.sh" <<'EOF'
set -uo pipefail
grep -q a <<< "$x"
EOF
  cat > "$d/green/plain.sh" <<EOF
printf %s "\$x" $pipe grep -q a
EOF
  printf 'red.sh 1\n' > "$d/one"
  printf 'red.sh 2\n' > "$d/two"
  out=$(bash "$lint" "$d/red" /dev/null 2>&1) && { echo "red: a pipe into grep -q passed the lint"; rc=1; }
  grep -q 'red.sh' <<< "$out" || { echo "red: the lint did not name the file"; rc=1; }
  bash "$lint" "$d/green" /dev/null >/dev/null 2>&1 \
    || { echo "green: a here-string, or a pipe outside a pipefail script, was refused"; rc=1; }
  bash "$lint" "$d/red" "$d/one" >/dev/null 2>&1 \
    || { echo "ratchet: a baseline equal to the count was refused"; rc=1; }
  bash "$lint" "$d/red" "$d/two" >/dev/null 2>&1 \
    && { echo "ratchet: a baseline above the count passed"; rc=1; }
  rm -rf "${d:?}"
  return "$rc"
}
echo "pipefail grep -q:"
run "no new grep -q pipe in a pipefail script" bash "$TOOLS/tests/check_pipefail_grep.sh"
run "lint refuses a pipe, passes a here-string, enforces the baseline" pipefail_lint_fixtures
run "assertion holds on 200 KiB output with an early match" bash "$TOOLS/tests/pipefail_big_output.sh"

# The gate list and the reusable workflow are two lists in two files; nothing tied them
# together, so a gate could run in no consumer while every signal stayed green. Both
# positions are asserted, since a gate run without self-testing first is untrusted.
echo "workflow:"
REAL_STANDARDS_WORKFLOW="$TOOLS/../.github/workflows/standards.yml"

# Gates the workflow runs that standards-audit.sh's GATES list deliberately
# omits (that list is mirrored in tools/ts, so adding to it drags a parity
# set along). Add any such gate here, and only here: the workflow is then
# asserted to run it, and a workflow gate in neither list fails the check.
WORKFLOW_ONLY_GATES=(check-docs-site.sh)

# The workflow file is asserted to self-test and to run each named gate.
# Comment lines are dropped first, so a comment naming a gate cannot stand in
# for the line that runs it.
workflow_runs_gates() { # workflow_file gate...
  local wf="$1" live g pattern hits rc=0
  shift
  [ -f "$wf" ] || { echo "no workflow at $wf"; return 1; }
  live=$(grep -v '^[[:space:]]*#' "$wf")
  for g in "$@"; do
    pattern="tools/${g//./\\.}"
    grep -qE "${pattern}[[:space:]]+--self-test" <<< "$live" \
      || { echo "standards.yml does not self-test $g"; rc=1; }
    hits=$(grep -E "$pattern" <<< "$live")
    if [ -z "$hits" ] || ! grep -qv -- '--self-test' <<< "$hits"; then
      echo "standards.yml does not run $g"; rc=1
    fi
  done
  return "$rc"
}

# The reverse direction: every tools/*.sh the workflow calls is a gate this
# file knows about, so a gate added to the workflow alone is not unasserted.
workflow_calls_only_listed_gates() { # workflow_file gate...
  local wf="$1" called g k known rc=0
  shift
  called=$(grep -v '^[[:space:]]*#' "$wf" \
    | grep -oE '\.standards/tools/[A-Za-z0-9_.-]+\.sh' | sed 's|.*/||' | sort -u)
  [ -n "$called" ] || { echo "found no gate calls in $wf"; return 1; }
  for g in $called; do
    known=0
    for k in "$@"; do [ "$k" = "$g" ] && known=1; done
    [ "$known" -eq 1 ] || { echo "standards.yml calls $g, which neither GATES nor WORKFLOW_ONLY_GATES lists"; rc=1; }
  done
  return "$rc"
}

workflow_runs_every_gate() {
  local gates
  gates=$(sed -n 's/^GATES=(\(.*\))$/\1/p' "$TOOLS/standards-audit.sh")
  [ -n "$gates" ] || { echo "could not read GATES from standards-audit.sh"; return 1; }
  # shellcheck disable=SC2086  # GATES is a space-separated list of bare words
  workflow_runs_gates "$REAL_STANDARDS_WORKFLOW" $gates "${WORKFLOW_ONLY_GATES[@]}" || return 1
  # shellcheck disable=SC2086
  workflow_calls_only_listed_gates "$REAL_STANDARDS_WORKFLOW" $gates "${WORKFLOW_ONLY_GATES[@]}"
}
run "reusable workflow runs every gate" workflow_runs_every_gate

# The job takes its runner from the caller's runs-on input, defaulting to
# GitHub-hosted ubuntu-latest so a caller that passes nothing runs as before.
# Exact-line text checks, since this repo carries no YAML parser for workflows.
workflow_takes_its_runner_from_input() {
  local wf="${1:-$TOOLS/../.github/workflows/standards.yml}" block n rc=0
  block=$(grep -A4 -x -e '      runs-on:' "$wf")
  grep -qxF -e "        default: '[\"ubuntu-latest\"]'" <<< "$block" \
    || { echo "runs-on input does not default to ubuntu-latest"; rc=1; }
  grep -qxF -e '        type: string' <<< "$block" \
    || { echo "runs-on input is not a string"; rc=1; }
  # shellcheck disable=SC2016  # the expression is literal workflow text to match, not a shell expansion
  n=$(grep -cxF -e '    runs-on: ${{ fromJSON(inputs.runs-on) }}' "$wf")
  [ "$n" -eq 1 ] || { echo "job does not take its runner from the input: $n matching lines"; rc=1; }
  n=$(grep -c -e '^    runs-on:' "$wf")
  [ "$n" -eq 1 ] || { echo "expected one job-level runs-on, found $n"; rc=1; }
  return "$rc"
}
run "reusable workflow takes its runner from the runs-on input" workflow_takes_its_runner_from_input

# REPO-6: the schedule, manual trigger and audit step are asserted here; the rest of the audit
# shape is asserted by check_audit_shape.sh, which refuses anything it cannot positively
# recognise. Both run against mutated copies below, so each refusal is shown by name.
echo "scheduled audit:"
REAL_WORKFLOW="$TOOLS/../.github/workflows/repo-settings-audit.yml"
REAL_AUDIT="$TOOLS/ruleset-audit.sh"
scheduled_audit_guarded() {
  local wf="${1:-$REAL_WORKFLOW}" audit="${2:-$REAL_AUDIT}" f rc=0
  for f in "$audit" "$TOOLS/ruleset-apply.sh" "$wf"; do
    [ -f "$f" ] || { echo "missing: $f"; rc=1; }
  done
  [ -f "$wf" ] || return 1
  grep -qE '^[[:space:]]*schedule:[[:space:]]*$' "$wf" \
    || { echo "$wf has no schedule trigger"; rc=1; }
  grep -qE "^[[:space:]]*-[[:space:]]+cron:[[:space:]]+'[^']+'" "$wf" \
    || { echo "$wf has no cron entry"; rc=1; }
  grep -qE '^[[:space:]]*workflow_dispatch:[[:space:]]*$' "$wf" \
    || { echo "$wf has no workflow_dispatch trigger"; rc=1; }
  grep -qE '^[[:space:]]*run:[[:space:]]+tools/ruleset-audit\.sh[[:space:]]*$' "$wf" \
    || { echo "$wf does not run tools/ruleset-audit.sh"; rc=1; }
  stripped="$(grep -v '^[[:space:]]*#' "$wf")"
  grep -q 'ruleset-apply' <<< "$stripped" \
    && { echo "$wf invokes the apply script, which must stay manual"; rc=1; }
  bash "$TOOLS/tests/check_audit_shape.sh" "$wf" "$audit" || rc=1
  return "$rc"
}
run "repo settings audit is scheduled and read-only" scheduled_audit_guarded

fixture_dir="$(mktemp -d)" || { echo "cannot create a scratch directory"; exit 1; }
trap 'rm -rf "${fixture_dir:?}"' EXIT

# An edit that changes nothing is a failure: the fixture would otherwise pass
# for the wrong reason, so every sed script must really match something.
edited_copy() { # source sed_script destination
  sed -e "$2" "$1" > "$3" && ! cmp -s "$1" "$3"
}

fixture_copies() { # workflow_sed audit_sed; an empty script keeps the real file
  copy_wf="$fixture_dir/repo-settings-audit.yml"
  copy_audit="$fixture_dir/ruleset-audit.sh"
  if [ -n "$1" ]; then edited_copy "$REAL_WORKFLOW" "$1" "$copy_wf" || return 1
  else cp "$REAL_WORKFLOW" "$copy_wf"; fi
  if [ -n "$2" ]; then edited_copy "$REAL_AUDIT" "$2" "$copy_audit" || return 1
  else cp "$REAL_AUDIT" "$copy_audit"; fi
}

refused_with() { # expected_message workflow_sed audit_sed
  local output
  fixture_copies "$2" "$3" || return 1
  output="$(scheduled_audit_guarded "$copy_wf" "$copy_audit" 2>&1)" && return 1
  case "$output" in *"$1"*) return 0 ;; esac
  return 1
}

accepted_shape() { # workflow_sed audit_sed
  fixture_copies "$1" "$2" || return 1
  scheduled_audit_guarded "$copy_wf" "$copy_audit" >/dev/null 2>&1
}

# Bounds a command to N seconds: GNU `timeout`/`gtimeout` when present, else a perl
# `alarm` that kills the whole process group. A bound hit exits non-zero (124 or 137),
# so the caller's exit-status assertion still fails.
bounded() { # seconds command...
  local secs="$1"
  shift
  if command -v timeout >/dev/null 2>&1; then timeout "$secs" "$@"
  elif command -v gtimeout >/dev/null 2>&1; then gtimeout "$secs" "$@"
  else perl -e 'my $s = shift; setpgrp(0, 0); my $pid = fork; if (!$pid) { exec @ARGV or exit 127 } $SIG{ALRM} = sub { kill "KILL", -$$ }; alarm $s; waitpid $pid, 0; exit($? & 127 ? 128 + ($? & 127) : $? >> 8)' "$secs" "$@"
  fi
}

HANG_GUARD_SECONDS=120

# Runs the checker on arguments the caller chooses, with a timeout so a checker
# that blocks on a FIFO fails the fixture instead of hanging the run.
refused_directly() { # expected_exit expected_message args...
  local expected_exit="$1" expected_message="$2" output rc
  shift 2
  output="$(bounded "$HANG_GUARD_SECONDS" bash "${SHAPE_CHECKER:-$TOOLS/tests/check_audit_shape.sh}" "$@" 2>&1)"
  rc=$?
  [ "$rc" -eq "$expected_exit" ] || return 1
  case "$output" in *"$expected_message"*) return 0 ;; esac
  return 1
}

unchanged_edit_is_rejected() {
  ! fixture_copies 's/no such line in the workflow//' ''
}

# Sed scripts that add one step after the audit step, or one line to the audit script.
probe_step() { # command
  printf 's|run: tools/ruleset-audit.sh$|&\\n      - name: Probe\\n        run: %s|' "$1"
}

audit_probe() { # command
  printf 's|^exit |%s\\nexit |' "$1"
}

# As probe_step, but the command goes in a block scalar so quotes stay valid YAML.
probe_script_step() { # command
  printf 's#run: tools/ruleset-audit.sh$#&\\n      - name: Probe\\n        run: |\\n          %s#' "$1"
}

R1_WORKFLOW='audit workflow runs gh api with a non-GET method or a request-body flag'
R1_AUDIT='audit script runs gh api with a non-GET method or a request-body flag'
R2_WIDE='audit workflow grants a write permission or more than contents: read'
R2_MISSING='audit workflow has no top-level permissions block'
R3_TRIGGER='audit workflow has a trigger besides schedule and workflow_dispatch'
R3_MISSING='audit workflow has no top-level on: block'
R4_GUARD='audit workflow lacks a guard step that exits 1 when RULESET_AUDIT_TOKEN is empty before the audit step'
R4_NO_AUDIT='audit workflow has no step running tools/ruleset-audit.sh'
R5_CONTINUE='audit workflow sets continue-on-error to something other than false'
R_IF='audit workflow puts an if: condition on the token guard, the audit step or its job'

echo "scheduled audit shape:"
run "audit workflow: gh api -X PUT is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 -X PUT')" ''
run "audit workflow: gh api -XPUT is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 -XPUT')" ''
run "audit workflow: gh api --method PATCH is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 --method PATCH')" ''
run "audit workflow: gh api --method=POST is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 --method=POST')" ''
run "audit workflow: gh api -X delete in lower case is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 -X delete')" ''
run "audit workflow: gh api -f field is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 -f name=x')" ''
run "audit workflow: gh api --input file is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 --input file.json')" ''
run "audit workflow: gh api -F field is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 -F name=x')" ''
run "audit workflow: gh api -fname attached field is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 -fname=x')" ''
run "audit workflow: gh api -Fname attached field is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 -Fname=x')" ''
run "audit workflow: gh api --field name is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 --field name=x')" ''
run "audit workflow: gh api --field=name is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 --field=name=x')" ''
run "audit workflow: gh api --raw-field name is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 --raw-field name=x')" ''
run "audit workflow: gh api --raw-field=name is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 --raw-field=name=x')" ''
run "audit workflow: gh api --input=file is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_step 'gh api repos/x/y/rulesets/1 --input=file.json')" ''
run "audit workflow: gh api --jq query is allowed" \
  accepted_shape "$(probe_step 'gh api repos/x/y/rulesets/1 --jq .name')" ''
run "audit workflow: gh api -H header is allowed" \
  accepted_shape "$(probe_step "gh api repos/x/y/rulesets/1 -H 'Accept: application/json'")" ''
run "audit workflow: gh api -X GET is allowed" \
  accepted_shape "$(probe_step 'gh api repos/x/y/rulesets/1 -X GET')" ''
run "audit workflow: gh api -XGET is allowed" \
  accepted_shape "$(probe_step 'gh api repos/x/y/rulesets/1 -XGET')" ''
run "audit workflow: gh api --method GET is allowed" \
  accepted_shape "$(probe_step 'gh api repos/x/y/rulesets/1 --method GET')" ''
run "audit workflow: gh api --method=GET is allowed" \
  accepted_shape "$(probe_step 'gh api repos/x/y/rulesets/1 --method=GET')" ''

run 'audit workflow: "gh" api -X PUT is refused' \
  refused_with "$R1_WORKFLOW" "$(probe_script_step '"gh" api repos/example/example/rulesets/1 -X PUT')" ''
run "audit workflow: 'gh' api --method POST is refused" \
  refused_with "$R1_WORKFLOW" "$(probe_script_step "'gh' api repos/example/example/rulesets/1 --method POST")" ''
run 'audit workflow: gh --hostname github.com api -X DELETE is refused' \
  refused_with "$R1_WORKFLOW" "$(probe_script_step 'gh --hostname github.com api repos/example/example/rulesets/1 -X DELETE')" ''
run 'audit workflow: "gh" api repos/example/example/rulesets is allowed' \
  accepted_shape "$(probe_script_step '"gh" api repos/example/example/rulesets')" ''

run "audit script: gh api --method PUT is refused" \
  refused_with "$R1_AUDIT" '' "$(audit_probe 'gh api repos/x/y --method PUT')"
run "audit script: gh api -XPOST is refused" \
  refused_with "$R1_AUDIT" '' "$(audit_probe 'gh api repos/x/y -XPOST')"
run "audit script: a GET with -f field is refused" \
  refused_with "$R1_AUDIT" '' "$(audit_probe 'gh api repos/x/y -f x=y')"
run "audit script: a GET with --field name is refused" \
  refused_with "$R1_AUDIT" '' "$(audit_probe 'gh api repos/x/y --field name=x')"
run "audit script: gh api -X GET is allowed" \
  accepted_shape '' "$(audit_probe 'gh api repos/x/y -X GET')"
run "audit script: gh api -XGET is allowed" \
  accepted_shape '' "$(audit_probe 'gh api repos/x/y -XGET')"
run "audit script: gh api --method GET is allowed" \
  accepted_shape '' "$(audit_probe 'gh api repos/x/y --method GET')"
run "audit script: gh api --method=GET is allowed" \
  accepted_shape '' "$(audit_probe 'gh api repos/x/y --method=GET')"
run "audit script: a comment naming -X PUT does not count" \
  accepted_shape '' 's|^# Report drift|# gh api repos/x/y -X PUT, named in a comment only\n&|'
run 'audit script: "gh" api -X PUT is refused' \
  refused_with "$R1_AUDIT" '' "$(audit_probe '"gh" api repos/example/example/rulesets/1 -X PUT')"
run "audit script: 'gh' api --method POST is refused" \
  refused_with "$R1_AUDIT" '' "$(audit_probe "'gh' api repos/example/example/rulesets/1 --method POST")"
run 'audit script: gh --hostname github.com api -X DELETE is refused' \
  refused_with "$R1_AUDIT" '' "$(audit_probe 'gh --hostname github.com api repos/example/example/rulesets/1 -X DELETE')"

run "audit workflow: contents widened to write is refused" \
  refused_with "$R2_WIDE" 's/^  contents: read$/  contents: write/' ''
run "audit workflow: an added issues entry is refused" \
  refused_with "$R2_WIDE" 's/^  contents: read$/&\n  issues: read/' ''
run "audit workflow: permissions write-all is refused" \
  refused_with "$R2_WIDE" 's/^permissions:$/permissions: write-all/' ''
run "audit workflow: permissions read-all is refused" \
  refused_with "$R2_WIDE" 's/^permissions:$/permissions: read-all/' ''
run "audit workflow: a job-level permissions block is refused" \
  refused_with "$R2_WIDE" 's/^    runs-on: ubuntu-latest$/    permissions:\n      contents: read\n&/' ''
run "audit workflow: a missing top-level permissions block is refused" \
  refused_with "$R2_MISSING" '/^permissions:$/,/^  contents: read$/d' ''

run "audit workflow: an extra push trigger is refused" \
  refused_with "$R3_TRIGGER" 's/^  workflow_dispatch:$/  push:\n&/' ''
run "audit workflow: an extra pull_request trigger is refused" \
  refused_with "$R3_TRIGGER" 's/^  workflow_dispatch:$/  pull_request:\n&/' ''
run "audit workflow: an extra pull_request_target trigger is refused" \
  refused_with "$R3_TRIGGER" 's/^  workflow_dispatch:$/  pull_request_target:\n&/' ''
run "audit workflow: an extra workflow_run trigger is refused" \
  refused_with "$R3_TRIGGER" 's/^  workflow_dispatch:$/  workflow_run:\n&/' ''
run "audit workflow: flow-style triggers are refused" \
  refused_with "$R3_TRIGGER" 's/^on:$/on: [push, schedule]/' ''
run "audit workflow: an inline single trigger is refused" \
  refused_with "$R3_TRIGGER" 's/^on:$/on: push/' ''
run "audit workflow: a missing on block is refused" \
  refused_with "$R3_MISSING" '/^on:$/,/^permissions:$/{/^permissions:$/!d
}' ''

run "audit workflow: a guard step that is deleted is refused" \
  refused_with "$R4_GUARD" '/Fail visibly when the audit token is absent/,/Audit the live rulesets/{/Audit the live rulesets/!d
}' ''
run "audit workflow: a guard that exits 0 is refused" \
  refused_with "$R4_GUARD" 's/exit 1$/exit 0/' ''
run "audit workflow: a guard without exit 1 is refused" \
  refused_with "$R4_GUARD" 's/exit 1$/true/' ''
run "audit workflow: a guard moved after the audit step is refused" \
  refused_with "$R4_GUARD" "s/^      # The default token cannot read.*\$/      - name: Audit the live rulesets\\n        env:\\n          GH_TOKEN: \${{ secrets.RULESET_AUDIT_TOKEN }}\\n        run: tools\\/ruleset-audit.sh\\n&/;/^      - name: Audit the live rulesets\$/,\$d" ''
run "audit workflow: a guard testing another variable is refused" \
  refused_with "$R4_GUARD" 's/AUDIT_TOKEN" \]/OTHER_TOKEN" ]/' ''
run "audit workflow: no audit step is refused" \
  refused_with "$R4_NO_AUDIT" 's/run: tools\/ruleset-audit.sh$/run: echo skipped/' ''

run "audit workflow: continue-on-error true on the audit step is refused" \
  refused_with "$R5_CONTINUE" 's/^        run: tools\/ruleset-audit.sh$/&\n        continue-on-error: true/' ''
run "audit workflow: continue-on-error true on the job is refused" \
  refused_with "$R5_CONTINUE" 's/^    timeout-minutes: 10$/&\n    continue-on-error: true/' ''
run "audit workflow: a continue-on-error expression is refused" \
  refused_with "$R5_CONTINUE" "s/^    timeout-minutes: 10\$/&\\n    continue-on-error: \${{ false }}/" ''
run "audit workflow: continue-on-error false is allowed" \
  accepted_shape 's/^    timeout-minutes: 10$/&\n    continue-on-error: false/' ''

run "audit workflow: if: false on the token guard step is refused" \
  refused_with "$R_IF" 's/^      - name: Fail visibly when the audit token is absent$/&\n        if: false/' ''
run "audit workflow: if: \${{ false }} on the token guard step is refused" \
  refused_with "$R_IF" "s/^      - name: Fail visibly when the audit token is absent\$/&\\n        if: \${{ false }}/" ''
run "audit workflow: if: on the audit step is refused" \
  refused_with "$R_IF" "s/^      - name: Audit the live rulesets\$/&\\n        if: github.event_name == 'schedule'/" ''
run "audit workflow: if: false on the job is refused" \
  refused_with "$R_IF" 's/^    timeout-minutes: 10$/&\n    if: false/' ''
run "audit workflow: if: always() on a step after the audit step is allowed" \
  accepted_shape 's|run: tools/ruleset-audit.sh$|&\n      - name: Probe\n        if: always()\n        run: echo probe|' ''

run "audit workflow: a comment naming ruleset-apply is allowed" \
  accepted_shape 's|^name: Repo settings audit$|# tools/ruleset-apply.sh is never run from this workflow\n&|' ''
run "audit workflow: a run step invoking ruleset-apply is refused" \
  refused_with 'invokes the apply script' "$(probe_step 'tools/ruleset-apply.sh')" ''
run "a fixture edit that matches nothing is rejected" unchanged_edit_is_rejected

run "shape check: no arguments is refused" \
  refused_directly 2 'usage: check_audit_shape.sh'
run "shape check: one argument is refused" \
  refused_directly 2 'usage: check_audit_shape.sh' "$REAL_WORKFLOW"

missing_file_is_refused() {
  local path="$fixture_dir/no-such-workflow.yml"
  refused_directly 1 "cannot read $path" "$path" "$REAL_AUDIT"
}
run "shape check: a missing workflow file is refused" missing_file_is_refused

unreadable_file_is_refused() {
  local path="$fixture_dir/unreadable-workflow.yml" rc=0
  rm -f "$path"
  cp "$REAL_WORKFLOW" "$path" && chmod 000 "$path" || return 1
  refused_directly 1 "cannot read $path" "$path" "$REAL_AUDIT" || rc=1
  chmod 600 "$path"
  return "$rc"
}
# chmod 000 does not stop root from reading, so the fixture cannot prove anything there.
if [ "$(id -u)" -eq 0 ]; then
  printf '  note  unreadable-file fixture skipped: running as root\n'
else
  run "shape check: an unreadable workflow file is refused" unreadable_file_is_refused
fi

directory_is_refused() {
  local path="$fixture_dir/a-directory"
  rm -rf "$path" && mkdir "$path" && refused_directly 1 "not a regular file: $path" "$REAL_WORKFLOW" "$path"
}
run "shape check: a directory given as the audit script is refused" directory_is_refused

fifo_is_refused() {
  local path="$fixture_dir/a-fifo"
  rm -f "$path" && mkfifo "$path" && refused_directly 1 "not a regular file: $path" "$path" "$REAL_AUDIT"
}
run "shape check: a FIFO given as the workflow is refused without blocking" fifo_is_refused

slow_checker_is_refused() {
  local wrapper="$fixture_dir/slow-check-audit-shape.sh"
  printf '#!/usr/bin/env bash\nsleep 11\nexec bash "%s" "$@"\n' "$TOOLS/tests/check_audit_shape.sh" > "$wrapper" || return 1
  SHAPE_CHECKER="$wrapper" refused_directly 2 'usage: check_audit_shape.sh'
}
run "shape check: a checker that starts 11 seconds late is still judged on its exit" slow_checker_is_refused

# Wiring sabotage: each fixture is an edited copy of the real standards.yml
# (edited_copy rejects a sed that matches nothing), so the wiring test is
# shown red with a line deleted and green with it restored.
wiring_copy() { # sed_script; an empty script keeps the real file
  copy_standards_wf="$fixture_dir/standards.yml"
  if [ -n "$1" ]; then edited_copy "$REAL_STANDARDS_WORKFLOW" "$1" "$copy_standards_wf"
  else cp "$REAL_STANDARDS_WORKFLOW" "$copy_standards_wf"; fi
}

wiring_refused() { # expected_message gate sed_script
  local output
  wiring_copy "$3" || return 1
  output="$(workflow_runs_gates "$copy_standards_wf" "$2" 2>&1)" && return 1
  case "$output" in *"$1"*) return 0 ;; esac
  return 1
}

wiring_accepted() { # gate sed_script
  wiring_copy "$2" && workflow_runs_gates "$copy_standards_wf" "$1" >/dev/null 2>&1
}

unlisted_gate_refused() { # sed_script
  local output gates
  gates=$(sed -n 's/^GATES=(\(.*\))$/\1/p' "$TOOLS/standards-audit.sh")
  wiring_copy "$1" || return 1
  # shellcheck disable=SC2086  # GATES is a space-separated list of bare words
  output="$(workflow_calls_only_listed_gates "$copy_standards_wf" $gates "${WORKFLOW_ONLY_GATES[@]}" 2>&1)" && return 1
  case "$output" in *"neither GATES nor WORKFLOW_ONLY_GATES lists"*) return 0 ;; esac
  return 1
}

DOCS_SELF='check-docs-site\.sh'
DOCS_SELF_LINE="/${DOCS_SELF} --self-test/d"
DOCS_RUN_LINE="/${DOCS_SELF} .*|| rc=1/d"

echo "workflow wiring sabotage:"
run "wiring: the unmodified workflow runs check-docs-site.sh (green control)" \
  wiring_accepted check-docs-site.sh ''
run "wiring: deleting the check-docs-site.sh self-test line is refused (red)" \
  wiring_refused "does not self-test check-docs-site.sh" check-docs-site.sh "$DOCS_SELF_LINE"
run "wiring: deleting the check-docs-site.sh run line is refused (red)" \
  wiring_refused "does not run check-docs-site.sh" check-docs-site.sh "$DOCS_RUN_LINE"
run "wiring: commenting out the check-docs-site.sh run line is refused (red)" \
  wiring_refused "does not run check-docs-site.sh" check-docs-site.sh \
  "s@^\\( *\\)\\(\\.standards/tools/${DOCS_SELF} .*|| rc=1\\)\$@\\1# \\2@"
run "wiring: commenting out the check-docs-site.sh self-test line is refused (red)" \
  wiring_refused "does not self-test check-docs-site.sh" check-docs-site.sh \
  "s@^\\( *\\)\\(\\.standards/tools/${DOCS_SELF} --self-test\\)\$@\\1# \\2@"
run "wiring: deleting a GATES gate's run line is still refused (generality control)" \
  wiring_refused "does not run check-raw-sql.sh" check-raw-sql.sh '/check-raw-sql\.sh .*|| rc=1/d'
run "wiring: deleting a GATES gate's self-test line is still refused (generality control)" \
  wiring_refused "does not self-test check-raw-sql.sh" check-raw-sql.sh '/check-raw-sql\.sh --self-test/d'
run "wiring: the workflow restored passes again" \
  wiring_accepted check-docs-site.sh ''
run "wiring: a gate added to the workflow but to neither list is refused" \
  unlisted_gate_refused 's|^\( *\)\.standards/tools/check-docs-site\.sh --self-test$|&\n\1.standards/tools/check-unlisted.sh --self-test|'

# Gate mutations: the gate's own self-test must turn red when the mechanism
# it proves is broken. The copy sits in a mirror of the tools/ layout so the
# only difference from the real gate is the edit.
mutated_gate_copy() { # sed_script; an empty script keeps the real gate
  local mut="$fixture_dir/mutated-gate"
  rm -rf "${mut:?}" && mkdir -p "$mut/tools/lib" "$mut/docs" || return 1
  cp "$TOOLS/lib/ratchet.sh" "$mut/tools/lib/ratchet.sh" || return 1
  cp "$TOOLS/docs-site-tiers.tsv" "$mut/tools/docs-site-tiers.tsv" || return 1
  cp "$TOOLS/../docs/documentation.md" "$mut/docs/documentation.md" || return 1
  if [ -n "$1" ]; then edited_copy "$TOOLS/check-docs-site.sh" "$1" "$mut/tools/check-docs-site.sh"
  else cp "$TOOLS/check-docs-site.sh" "$mut/tools/check-docs-site.sh"; fi
}

mutated_gate_passes() {
  mutated_gate_copy '' && bash "$fixture_dir/mutated-gate/tools/check-docs-site.sh" --self-test >/dev/null 2>&1
}

mutated_gate_goes_red() { # expected_message sed_script
  local output
  mutated_gate_copy "$2" || return 1
  output="$(bash "$fixture_dir/mutated-gate/tools/check-docs-site.sh" --self-test 2>&1)" && return 1
  case "$output" in *"$1"*) return 0 ;; esac
  return 1
}

# The sed scripts are literal text matched against the gate's source.
# shellcheck disable=SC2016
M_ENFORCE_CANNOT_FAIL='s/RATCHET_FAILURES=\$((RATCHET_FAILURES + 1))/RATCHET_WARNINGS=\$((RATCHET_WARNINGS + 1))/'
# shellcheck disable=SC2016
M_ENFORCE_VIA_RATCHET_FINDING='s/^    finding_enforce "\$1" "\$2" "\$3"$/    ratchet_finding "$CLAUSE" "$1" "$2" "$3"/'
# shellcheck disable=SC2016
M_WARN_CAN_FAIL='s/^  GATE_LEVEL="\$mode"$/  GATE_LEVEL=enforce/'
# shellcheck disable=SC2016
M_NO_SYMLINK_CHECK='s/^  \[ -e "\$p" \] || \[ -L "\$p" \] || return 1$/  return 1/'
# shellcheck disable=SC2016
M_IGNORE_TRACKED_OUTPUT='s/\[ "\$count" -gt 0 \]/[ "$count" -gt 999999 ]/'
M_NO_EMPTY_REGISTER_REFUSAL='s/^  register_usable || return 2$/  :/'

echo "docs-site gate mutations:"
run "gate mutation: the unmodified copy's self-test passes (green control)" mutated_gate_passes
run "gate mutation: an enforce path that cannot fail turns the self-test red" \
  mutated_gate_goes_red "expected a failure" "$M_ENFORCE_CANNOT_FAIL"
run "gate mutation: enforce through ratchet_finding (fail-open on a missing file) turns it red" \
  mutated_gate_goes_red "expected a failure" "$M_ENFORCE_VIA_RATCHET_FINDING"
run "gate mutation: a warn-mode repo that can fail turns the self-test red" \
  mutated_gate_goes_red "a warn-mode repo must never fail" "$M_WARN_CAN_FAIL"
run "gate mutation: no symlink containment turns the self-test red" \
  mutated_gate_goes_red "symlink out of the tree" "$M_NO_SYMLINK_CHECK"
run "gate mutation: ignoring tracked output turns the self-test red" \
  mutated_gate_goes_red "RED: a built file is tracked" "$M_IGNORE_TRACKED_OUTPUT"
run "gate mutation: dropping the empty tier list refusal turns the self-test red" \
  mutated_gate_goes_red "expected 2" "$M_NO_EMPTY_REGISTER_REFUSAL"

# REPO-1's code-owner field. The audit reads the table, each committed payload and
# each live default-branch ruleset. Every case is a scratch tree with a stub gh, so
# no live call is made.
co_stub() {
  cat > "$1" <<'STUB'
#!/usr/bin/env bash
# Stub gh: answers the audit's two GET calls from STUB_LIVE_DIR.
case "$*" in
  *"/rulesets/"*) cat "$STUB_LIVE_DIR/detail.json" ;;
  *"/actions/permissions/workflow"*) echo '{"default_workflow_permissions":"read","can_approve_pull_request_reviews":false}' ;;
  *"/rulesets"*) cat "$STUB_LIVE_DIR/list.json" ;;
  *) echo "stub gh: unexpected call: $*" >&2; exit 1 ;;
esac
STUB
  chmod +x "$1"
}

co_ruleset() { # file field_json (empty means the field is absent)
  local params='{}'
  [ -n "$2" ] && params="{\"require_code_owner_review\":$2}"
  printf '%s\n' "{\"name\":\"Protect default branch\",\"target\":\"branch\",\"enforcement\":\"active\",\"conditions\":{\"ref_name\":{\"include\":[\"~DEFAULT_BRANCH\"],\"exclude\":[]}},\"rules\":[{\"type\":\"pull_request\",\"parameters\":${params}}],\"bypass_actors\":[]}" > "$1"
}

co_case() { # name table_repo table_value payload_repo payload_field live_field|blocked
  local d="$fixture_dir/co/$1"
  mkdir -p "$d/bin" "$d/live" "$d/payloads/$4"
  co_stub "$d/bin/gh"
  printf "## REPO-1 — shape\n\n| \`require_code_owner_review\` | Repos |\n| --- | --- |\n| %s | \`%s\` |\n\n## REPO-2 — next\n" "$3" "$2" > "$d/repo-settings.md"
  co_ruleset "$d/payloads/$4/main.json" "$5"
  cp "$d/payloads/$4/main.json" "$d/live/detail.json"
  if [ "$6" = blocked ]; then
    printf '%s\n' '{"message":"Upgrade to GitHub Pro"}' > "$d/live/list.json"
  else
    printf '[{"id":7,"name":"Protect default branch"}]\n' > "$d/live/list.json"
    co_ruleset "$d/live/detail.json" "$6"
  fi
}

co_run() { # case name: the audit's output on stdout, its exit status returned
  local d="$fixture_dir/co/$1"
  PATH="$d/bin:$PATH" STUB_LIVE_DIR="$d/live" \
    RULESET_AUDIT_PAYLOADS="$d/payloads" RULESET_AUDIT_DOC="$d/repo-settings.md" \
    bash "$REAL_AUDIT" 2>&1
}

co_expect() { # ok|fail expected_text case_name
  local out rc=0
  out="$(co_run "$3")" || rc=$?
  case "$1" in
    ok) [ "$rc" -eq 0 ] || return 1 ;;
    fail) [ "$rc" -ne 0 ] || return 1 ;;
  esac
  case "$out" in *"$2"*) return 0 ;; esac
  return 1
}

co_estate() { # the committed payloads against the real table, live blocked
  local d="$fixture_dir/co/estate" rc=0
  mkdir -p "$d/bin" "$d/live"
  co_stub "$d/bin/gh"
  printf '%s\n' '{"message":"Upgrade to GitHub Pro"}' > "$d/live/list.json"
  PATH="$d/bin:$PATH" STUB_LIVE_DIR="$d/live" bash "$REAL_AUDIT" > "$d/out.txt" 2>&1 || rc=$?
  [ "$rc" -eq 0 ] && grep -q 'code owner (committed): OK:' "$d/out.txt" \
    && ! grep -qE 'DISAGREE|OUTSIDE|ERROR' "$d/out.txt"
}

co_case clean fixture-a true fixture-a true true
co_case committed-opposite fixture-a true fixture-a false false
co_case live-opposite fixture-a true fixture-a true false
co_case outside fixture-other true fixture-b true true
co_case outside-absent fixture-other true fixture-d '' blocked
co_case not-audited fixture-c 'NOT AUDITED' fixture-c true blocked
co_case absent-in-row fixture-a true fixture-a '' blocked
co_case live-unreadable fixture-a true fixture-a true true
printf 'not json\n' > "$fixture_dir/co/live-unreadable/live/detail.json"

echo "code owner (REPO-1 table):"
run "code owner: a payload and live ruleset that agree with the table pass" co_expect ok "OK:" clean
run "code owner: a payload opposite to its table row fails" co_expect fail "DISAGREE" committed-opposite
run "code owner: a live ruleset opposite to its table row fails" co_expect fail "DISAGREE" live-opposite
run "code owner: a repo outside the table that sets the field fails" co_expect fail "OUTSIDE" outside
run "code owner: a repo outside the table that sets no field passes" co_expect ok "OK:" outside-absent
run "code owner: a private repo in the NOT AUDITED row is reported, not judged" co_expect ok "NOT AUDITED:" not-audited
run "code owner: a table row for true with no field fails" co_expect fail "DISAGREE" absent-in-row
run "code owner: a live ruleset that cannot be read fails" co_expect fail "code owner (live): ERROR" live-unreadable
run "code owner: the committed estate reads clean against the real table" co_estate

# The OPS-2, REPO-8 and LINT-2/4 gates are TypeScript, so their fixtures are
# vitest cases in tools/ts/src. Each case below runs only the tests whose name
# matches the pattern and requires at least one to pass, so a renamed or
# deleted fixture reads as a failure rather than as a clean run.
echo "gate heuristics:"
GATE_TEST_FILES=(tools/ts/src/deployRolloutGate.test.ts tools/ts/src/commitSigningGate.test.ts tools/ts/src/lintCoverageGate.test.ts)
gate_fixture_passes() {
  local pattern="$1" out
  [ -x "$TOOLS/../node_modules/.bin/vitest" ] \
    || { echo "vitest is not installed: run pnpm install"; return 1; }
  # FORCE_COLOR=0: CI forces colour, and escape codes inside "Tests  N passed"
  # would stop the summary line from matching.
  out=$(cd "$TOOLS/.." && FORCE_COLOR=0 NO_COLOR=1 ./node_modules/.bin/vitest --run "${GATE_TEST_FILES[@]}" -t "$pattern" 2>&1) \
    || { printf '%s\n' "$out"; return 1; }
  grep -qE 'Tests +[0-9]+ passed' <<< "$out" \
    || { echo "no fixture matched: $pattern"; printf '%s\n' "$out"; return 1; }
}
run "OPS-2: a read-only plan job is not a deploy job" gate_fixture_passes 'read-only plan job'
run "OPS-2: a step carrying only the health-check name is refused" gate_fixture_passes 'placebo step|empty block body|only echoes'
run "REPO-8: env-config and gitconfig edits that disable signing are reported" gate_fixture_passes 'env-config and gitconfig|tracked gitconfig file'
run "LINT-2: an unknown tracked source type is reported, not skipped" gate_fixture_passes 'unknown tracked source type'

echo "shell hygiene:"
if command -v shellcheck >/dev/null 2>&1; then
  while IFS= read -r f; do
    run "shellcheck $(basename "$f")" shellcheck -x "$f"
  done < <(find "$TOOLS" -name '*.sh' | sort)
else
  printf '  skip  shellcheck not installed\n'
fi

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]

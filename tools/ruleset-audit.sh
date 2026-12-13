#!/usr/bin/env bash
# Report drift between committed ruleset payloads and live state. A 403 on a private
# free repo is "blocked". Exit 1 on missing or drifted, 2 on unreadable listings.
# This is where REPO-1, REPO-2, REPO-3 and REPO-6 are decided. Usage: ruleset-audit.sh [repo ...] | --self-test
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RULESETS="${RULESET_AUDIT_PAYLOADS:-$HERE/../templates/rulesets}"
DOC="${RULESET_AUDIT_DOC:-$HERE/../docs/repo-settings.md}"
NORMALIZE="$HERE/ruleset_normalize.py"
CODE_OWNER="$HERE/ruleset_code_owner.py"
WORKFLOW_APPROVAL="$HERE/workflow_approval.py"
WORKFLOW_CONFIG="$HERE/../templates/ruleset-config/workflow-approval.json"
WF_FALSE='{"default_workflow_permissions":"read","can_approve_pull_request_reviews":false}'
WF_TRUE='{"default_workflow_permissions":"read","can_approve_pull_request_reviews":true}'

# Runs a copy of this script against a stubbed API client: a listing that cannot
# be read must be an ERROR for its repo, never a traceback that ends the audit
# before the repos after it are looked at.
stubbed_audit_self_test() {
  local tmp rc=0 out code deep d
  tmp="$(mktemp -d)" || return 1
  mkdir -p "$tmp/tools" "$tmp/bin" "$tmp/stub"
  cp "${BASH_SOURCE[0]}" "$tmp/tools/ruleset-audit.sh"
  cp "$NORMALIZE" "$tmp/tools/ruleset_normalize.py"
  cp "$CODE_OWNER" "$tmp/tools/ruleset_code_owner.py"
  cp "$WORKFLOW_APPROVAL" "$tmp/tools/workflow_approval.py"
  mkdir -p "$tmp/templates/ruleset-config" && cp "$WORKFLOW_CONFIG" "$tmp/templates/ruleset-config/"
  mkdir -p "$tmp/docs" && cp "$DOC" "$tmp/docs/repo-settings.md"
  for d in bad ok; do
    mkdir -p "$tmp/templates/rulesets/$d"
    cat > "$tmp/templates/rulesets/$d/main.json" <<'JSON'
{"name":"demo","target":"branch","enforcement":"active",
 "conditions":{"ref_name":{"include":["~DEFAULT_BRANCH"],"exclude":[]}},
 "rules":[{"type":"deletion"}],
 "bypass_actors":[{"actor_type":"OrganizationAdmin","actor_id":null,"bypass_mode":"pull_request"}]}
JSON
  done
  cat > "$tmp/stub/live.json" <<'JSON'
{"id":7,"name":"demo","target":"branch","enforcement":"active","conditions":{"ref_name":{"include":["~DEFAULT_BRANCH"],"exclude":[]}},"rules":[{"type":"deletion"}],"bypass_actors":[{"actor_type":"OrganizationAdmin","actor_id":null,"bypass_mode":"pull_request"}]}
JSON
  cat > "$tmp/bin/gh" <<'STUB'
#!/usr/bin/env bash
case "$2" in
  repos/branchLeft/bad/rulesets) cat "$STUB_DIR/bad.out" ;;
  repos/branchLeft/bad/rulesets/7) cat "$STUB_DIR/live.json" ;;
  repos/branchLeft/ok/rulesets) echo '[{"id":7,"name":"demo"}]' ;;
  repos/branchLeft/ok/rulesets/7) cat "$STUB_DIR/live.json" ;;
  repos/branchLeft/bad/actions/permissions/workflow) cat "$STUB_DIR/wf_bad.out" ;;
  repos/branchLeft/ok/actions/permissions/workflow) cat "$STUB_DIR/wf_ok.out" ;;
  *) exit 99 ;;
esac
STUB
  chmod +x "$tmp/bin/gh"
  deep="$(python3 -P -c 'print("[" * 200000)')"

  # check NAME BAD_LISTING WANT_CODE TEXT: the repo "bad" is audited first and
  # "ok" after it; TEXT must be in the output.
  check() {
    local name="$1" body="$2" want="$3" text="$4"
    printf '%s' "$body" > "$tmp/stub/bad.out"
    printf '%s' "${WF_BAD_BODY:-$WF_FALSE}" > "$tmp/stub/wf_bad.out"
    printf '%s' "$WF_FALSE" > "$tmp/stub/wf_ok.out"
    code=0
    out=$(STUB_DIR="$tmp/stub" PATH="$tmp/bin:$PATH" bash "$tmp/tools/ruleset-audit.sh" bad ok 2>&1) || code=$?
    if [ "$code" -ne "$want" ]; then
      echo "  FAIL $name: expected exit $want, got $code: $out"; rc=1
    fi
    if ! grep -qF -- "$text" <<< "$out"; then
      echo "  FAIL $name: expected '$text' in: $out"; rc=1
    fi
    if ! grep -qF -- "ok: demo (7)" <<< "$out"; then
      echo "  FAIL $name: the repo after the unreadable listing was not audited: $out"; rc=1
    fi
  }

  check "a healthy listing is clean" '[{"id":7,"name":"demo"}]' 0 "ok: demo (7)"
  check "a listing that is not JSON is an ERROR" 'not json' 2 \
    "ERROR: could not read the ruleset listing for bad"
  check "a listing that is JSON but not a list of rulesets is an ERROR" '{"message":"Not Found"}' 2 \
    "ERROR: could not read the ruleset listing for bad"
  check "a listing nested past the recursion limit is an ERROR" "$deep" 2 \
    "ERROR: could not read the ruleset listing for bad"

  # REPO-14: a repository whose Actions setting reads true is DRIFT, and the run fails.
  # A setting that cannot be read is ERROR (exit 2), never a quiet pass.
  WF_BAD_BODY="$WF_TRUE" check "a workflow setting that reads true is DRIFT" \
    '[{"id":7,"name":"demo"}]' 1 \
    "DRIFT: can_approve_pull_request_reviews is true live, declared false"
  WF_BAD_BODY='HTTP 403: Resource not accessible' check \
    "a workflow setting that cannot be read is an ERROR" \
    '[{"id":7,"name":"demo"}]' 2 \
    "ERROR: could not read can_approve_pull_request_reviews for bad"

  rm -rf "$tmp"
  return $rc
}

if [ "${1:-}" = "--self-test" ]; then
  stubbed_audit_self_test || exit 1
  echo "ruleset-audit.sh: self-test passed"
  exit 0
fi

# Every repo with a committed payload: adding a directory under templates/rulesets/ brings it under audit.
# Uses find, not a `*/` glob, because a glob skips the org's dot-directory `.github` repo, which
# would then be silently never audited.
repos=()
while IFS= read -r d; do
  repos+=("$(basename "$d")")
done < <(find "$RULESETS" -mindepth 1 -maxdepth 1 -type d | sort)
if [ $# -gt 0 ]; then
  repos=("$@")
fi

status=0
unreadable=0

# REPO-1: judge one require_code_owner_review value (committed or live) against
# the table in $DOC. A disagreement, or a field set outside the table, fails the
# run; a repo whose row says NOT AUDITED is reported and not judged.
code_owner_check() { # committed|live repo value
  local out rc=0
  out=$(python3 -P "$CODE_OWNER" judge --doc "$DOC" --repo "$2" --value "$3") || rc=$?
  printf '  code owner (%s): %s\n' "$1" "$out"
  [ "$rc" -eq 0 ] || status=1
  return 0
}

# Reads the field from a ruleset body on stdin and judges it. A body that cannot
# be read fails the run; a ruleset without a pull_request rule (a tag ruleset)
# has no field to judge.
code_owner_of() { # committed|live repo (body on stdin)
  local value rc=0
  value=$(python3 -P "$CODE_OWNER" field) || rc=$?
  if [ "$rc" -ne 0 ]; then
    printf '  code owner (%s): %s\n' "$1" "$value"
    status=1
    return 0
  fi
  [ "$value" = no-pr-rule ] || code_owner_check "$1" "$2" "$value"
  return 0
}

# REPO-14: judge one repo's Actions setting that lets a workflow approve a pull request,
# read live and judged against the declaration. Its lines start DRIFT or ERROR, which
# ruleset_drift_issue.py carries into the issue. Exit 0 ok, 1 drift, 2 unreadable.
workflow_setting_check() { # repo
  local rc=0
  python3 -P "$WORKFLOW_APPROVAL" --config "$WORKFLOW_CONFIG" audit "$1" || rc=$?
  case "$rc" in
    0) ;;
    1) status=1 ;;
    *) unreadable=1 ;;
  esac
  return 0
}

for repo in "${repos[@]}"; do
  echo "== ${repo} =="
  workflow_setting_check "$repo"
  live=$(gh api "repos/branchLeft/${repo}/rulesets" 2>&1) || true
  if grep -q "Upgrade to GitHub Pro" <<< "$live"; then
    echo "  live: blocked (GitHub Free) — payloads not applied"
    for payload in "$RULESETS/${repo}"/*.json; do
      [ -e "$payload" ] || continue
      code_owner_of committed "$repo" < "$payload"
    done
    continue
  fi

  for payload in "$RULESETS/${repo}"/*.json; do
    [ -e "$payload" ] || continue
    want_name=$(python3 -P -c 'import json,sys; print(json.load(open(sys.argv[1]))["name"])' "$payload")
    # An unreadable listing is this repo's ERROR, not a crash. The `|| id_rc`
    # catches the parser's non-zero exit; without it `set -e` ends the audit and
    # the later repos are never checked. The listing is shown, not the traceback.
    id_rc=0
    id=$(printf '%s' "$live" | python3 -P -c '
import json, sys
want = sys.argv[1]
print(next((r["id"] for r in json.load(sys.stdin) if r["name"] == want), ""))' "$want_name" 2>/dev/null) || id_rc=$?
    if [ "$id_rc" -ne 0 ]; then
      echo "  ERROR: could not read the ruleset listing for ${repo} as a JSON list of rulesets"
      unreadable=1
      continue
    fi

    if [ -z "$id" ]; then
      echo "  MISSING: ${want_name}"
      status=1
      continue
    fi

    code_owner_of committed "$repo" < "$payload"

    live_one=$(gh api "repos/branchLeft/${repo}/rulesets/${id}") || true
    printf '%s\n' "$live_one" | code_owner_of live "$repo"

    drift=$(diff <(python3 -P "$NORMALIZE" < "$payload") \
                 <(printf '%s\n' "$live_one" | python3 -P "$NORMALIZE" --live) || true)
    if [ -z "$drift" ]; then
      echo "  ok: ${want_name} (${id})"
    else
      echo "  DRIFT: ${want_name} (${id})"
      printf '%s\n' "$drift" | sed 's/^/    /'
      status=1
    fi
  done
done

if [ "$unreadable" -ne 0 ]; then
  exit 2
fi
exit "$status"

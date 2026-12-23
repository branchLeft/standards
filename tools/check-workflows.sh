#!/usr/bin/env bash
# CI-1, CI-2, CI-3, CI-4, CI-5, CI-9, CI-10 — GitHub Actions workflow hygiene.
# CI-6 needs `gh api` to read live ruleset state, so it runs in the audit.
# Usage: check-workflows.sh [--mode warn|enforce] [--json] [--self-test]

# shellcheck disable=SC2016  # the '${{' patterns are literal YAML text to match on, not shell expansions
# shellcheck disable=SC2094  # findings go to stdout; $f is only ever read

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR
# shellcheck source=lib/ratchet.sh
. "$HERE/lib/ratchet.sh"

# Leading spaces of $1 into REPLY: the same count as awk's RLENGTH of /^[ ]*/.
# Bash, not a subshell and awk per line: exact under any locale, since only
# ASCII spaces are counted.
leading_spaces() {
  local s="$1" t
  t="${s#"${s%%[! ]*}"}"
  REPLY=$(( ${#s} - ${#t} ))
}

# A pinned action: uses: owner/repo@<40 hex> followed by a `# vX` comment.
# Local (./...) and same-repo reusable calls have no SHA to pin.
scan_workflow() {
  local f="$1" ln=0 line in_run=0 run_indent=0 indent trimmed key_line ci4_scope

  while IFS= read -r line; do
    ln=$((ln + 1))
    trimmed="${line#"${line%%[![:space:]]*}"}"
    leading_spaces "$line"; indent=$REPLY

    # Close the run: block before anything reads $in_run, so a comment sitting
    # inside a body is still recognised as part of it.
    if [ "$in_run" -eq 1 ] && [ -n "$trimmed" ] && [ "$indent" -le "$run_indent" ]; then
      in_run=0
    fi

    # CI-9: an empty expression is a startup failure (no jobs run, no log), so it is reported
    # in the positions Actions evaluates: `run:` scalars, not YAML comments, which the parser
    # strips before expressions are read.
    if [ "$in_run" -eq 1 ] || [ "${trimmed:0:1}" != "#" ]; then
      # The literal "${{" is checked first: it is ASCII, so no line that lacks it can
      # match the regex under any locale, and grep runs only on the few lines that have it.
      if [[ $line == *'${{'* ]] && grep -qE '\$\{\{[[:space:]]*\}\}' <<< "$line"; then
        ratchet_finding "CI-9" "$f" "$ln" \
          "empty \${{ }} expression in an evaluated position — it fails the run at startup with no log"
      fi
    fi

    # A comment is never code. Skipping these is not cosmetic: a shell comment
    # documenting the CI-2 rule contains both an expression and the text `run:`,
    # so without this the gate fires on its own documentation — twice.
    case "$trimmed" in \#*) continue ;; esac

    # An empty expression is CI-9's finding, not CI-2's. Strip it so one defect
    # is not reported under two clauses.
    # sed runs only where its pattern's literal "${{" is present; elsewhere it is a no-op.
    if [[ $line == *'${{'* ]]; then
      line=$(printf '%s' "$line" | sed 's/\${{[[:space:]]*}}//g')
    fi

    # The line as a YAML key: indentation and an optional list dash removed.
    # `run:` is the key only when it starts here. A substring match also reads
    # `dry-run:`, `pre-run:` and `rerun:` (with: inputs) as a run: body.
    key_line=$trimmed
    if [[ $key_line == -* ]]; then
      key_line=${key_line#-}
      key_line=${key_line#"${key_line%%[![:space:]]*}"}
    fi

    # CI-1 — SHA pin with a version comment.
    case "$line" in
      *uses:*)
        local ref
        ref=$(printf '%s' "$line" | sed -n 's/.*uses:[[:space:]]*\([^[:space:]]*\).*/\1/p')
        case "$ref" in
          ./*|'') ;;                                   # local call, nothing to pin
          *@*)
            local sha="${ref##*@}" repo="${ref%@*}"
            if grep -q '/\.github/workflows/' <<< "$repo"; then
              # CI-5 — reusable workflow: exact tag, never a branch.
              # Accepted: an exact tag vX.Y.Z, or a full 40-character commit with
              # its version beside it as '# vX.Y.Z'. A branch, a short commit,
              # a major tag or a commit with no version comment is a finding.
              # The comment is not checked against the commit (that needs the
              # network; the pin is read from this file alone).
              if grep -qE '^v[0-9]+\.[0-9]+\.[0-9]+$' <<< "$sha"; then
                :
              elif grep -qE '^[0-9a-f]{40}$' <<< "$sha"; then
                grep -qE '#[[:space:]]*v[0-9]+\.[0-9]+\.[0-9]+([^0-9]|$)' <<< "$line" ||
                  ratchet_finding "CI-5" "$f" "$ln" "reusable workflow pinned to commit '$sha' with no '# vX.Y.Z' comment beside it"
              else
                ratchet_finding "CI-5" "$f" "$ln" "reusable workflow pinned to '$sha' — pin an exact tag vX.Y.Z, or a full commit SHA with '# vX.Y.Z' beside it"
              fi
            elif ! grep -qE '^[0-9a-f]{40}$' <<< "$sha"; then
              ratchet_finding "CI-1" "$f" "$ln" "action '$repo' is pinned to '$sha', not a 40-character commit SHA"
            elif ! grep -qE '#[[:space:]]*v?[0-9]' <<< "$line"; then
              ratchet_finding "CI-1" "$f" "$ln" "action '$repo' is SHA-pinned but has no '# vX.Y.Z' comment"
            fi
            ;;
        esac
        ;;
    esac

    # CI-2 — a ${{ }} inside a run: body is expanded before the shell sees it.
    # The block is tracked by indentation, closed above, so an expression in
    # `env:` or `if:` is not reported.
    if [ "$in_run" -eq 1 ]; then
      case "$line" in
        *'${{'*) ratchet_finding "CI-2" "$f" "$ln" "\${{ }} interpolated into a run: body — bind it to an env var instead" ;;
      esac
    fi
    case "$key_line" in
      run:\ \|*|run:\ \>*|run:\|*|run:\>*)
        in_run=1; run_indent="$indent"
        case "$line" in
          *'${{'*) ratchet_finding "CI-2" "$f" "$ln" "\${{ }} interpolated into a run: body — bind it to an env var instead" ;;
        esac
        ;;
      run:*) # single-line run
        case "$line" in
          *'${{'*) ratchet_finding "CI-2" "$f" "$ln" "\${{ }} interpolated into a run: body — bind it to an env var instead" ;;
        esac
        ;;
    esac

    # CI-4 — CI reports, it does not rewrite.
    ci4_scope=0
    case "$key_line" in run:*) ci4_scope=1 ;; esac
    case "$line" in *'  '*) ci4_scope=1 ;; esac
    if [ "$ci4_scope" -eq 1 ]; then
      case "$line" in
        *'--fix'*|*'prettier --write'*|*'--write .'*)
          ratchet_finding "CI-4" "$f" "$ln" "mutating command in CI — use the non-mutating form (lint:check / format:check)" ;;
      esac
    fi
  done < "$f"

  # CI-3 — a gate running on pull_request also runs on push to main.
  if grep -qE '^[[:space:]]*pull_request:' "$f" && ! grep -qE '^[[:space:]]*push:' "$f"; then
    ratchet_finding "CI-3" "$f" 1 "runs on pull_request but not on push to main — a regression that lands another way is never caught"
  fi
}

# CI-10 — every job sets timeout-minutes, a separate pass with its own
# "inside which job" tracking. Indent-fixing, the reusable-workflow
# exemption and why: check-workflows.md.
_ci10_close_job() {
  [ -n "$job" ] || return 0
  if [ "$job_is_call" -eq 1 ]; then
    [ "$job_has_timeout" -eq 1 ] && ratchet_finding "CI-10" "$f" "$job_line" \
      "job '$job' calls a reusable workflow and sets timeout-minutes -- GitHub rejects that key on a uses: job, and the whole file then runs nothing"
    return 0
  fi
  [ "$job_has_timeout" -eq 0 ] && ratchet_finding "CI-10" "$f" "$job_line" \
    "job '$job' has no timeout-minutes -- it inherits GitHub's 360-minute default"
  return 0
}

# A merge key (`<<: *name`) can carry in a bounding timeout without setting
# the field directly; why this needs its own whole-file pass: check-workflows.md.
_ci10_anchors_with_timeout() {
  local f="$1" line trimmed indent name key
  local anchor="" anchor_indent=-1 anchor_child_indent=-1 anchor_has_tm=0

  while IFS= read -r line; do
    trimmed="${line#"${line%%[![:space:]]*}"}"
    [ -n "$trimmed" ] || continue
    case "$trimmed" in \#*) continue ;; esac
    leading_spaces "$line"; indent=$REPLY

    if [ -n "$anchor" ] && [ "$indent" -le "$anchor_indent" ]; then
      [ "$anchor_has_tm" -eq 1 ] && printf '%s\n' "$anchor"
      anchor=""; anchor_indent=-1; anchor_child_indent=-1; anchor_has_tm=0
    fi

    # sed matches only a line that holds '&'; on any other line it prints nothing.
    name=""
    if [[ $trimmed == *'&'* ]]; then
      name=$(printf '%s' "$trimmed" | sed -n 's/.*&\([A-Za-z0-9_.-]*\)[[:space:]]*$/\1/p')
    fi
    if [ -n "$name" ]; then
      [ -n "$anchor" ] && [ "$anchor_has_tm" -eq 1 ] && printf '%s\n' "$anchor"
      anchor="$name"; anchor_indent="$indent"; anchor_child_indent=-1; anchor_has_tm=0
      continue
    fi

    if [ -n "$anchor" ]; then
      [ "$anchor_child_indent" -eq -1 ] && anchor_child_indent="$indent"
      if [ "$indent" -eq "$anchor_child_indent" ]; then
        key="${trimmed%%:*}"
        key="${key#[\"\']}"
        key="${key%[\"\']}"
        [ "$key" = "timeout-minutes" ] && anchor_has_tm=1
      fi
    fi
  done < "$f"
  [ -n "$anchor" ] && [ "$anchor_has_tm" -eq 1 ] && printf '%s\n' "$anchor"
}

scan_timeouts() {
  local f="$1" ln=0 line indent trimmed key
  local in_jobs=0 jobs_indent=-1
  local job="" job_indent=-1 job_line=0 job_child_indent=-1 job_has_timeout=0 job_is_call=0
  local anchors_with_timeout
  anchors_with_timeout=" $(_ci10_anchors_with_timeout "$f" | tr '\n' ' ')"

  while IFS= read -r line; do
    ln=$((ln + 1))
    trimmed="${line#"${line%%[![:space:]]*}"}"
    [ -n "$trimmed" ] || continue                 # blank lines never close a block
    case "$trimmed" in \#*) continue ;; esac       # nor do comments
    leading_spaces "$line"; indent=$REPLY

    # De-dented back out of the jobs: map entirely — close whichever job was
    # still open and stop tracking.
    if [ "$in_jobs" -eq 1 ] && [ "$indent" -le "$jobs_indent" ]; then
      _ci10_close_job
      job=""; job_indent=-1; job_child_indent=-1; job_has_timeout=0; job_is_call=0
      in_jobs=0
    fi

    if [ "$in_jobs" -eq 0 ]; then
      case "$trimmed" in
        jobs:) in_jobs=1; jobs_indent="$indent" ;;
      esac
      continue
    fi

    # A new job entry: same indent as (or shallower than) the current job
    # name, i.e. the next key in the jobs: map. Close the previous job first.
    if [ "$job_indent" -eq -1 ] || [ "$indent" -le "$job_indent" ]; then
      _ci10_close_job
      job=$(printf '%s' "$trimmed" | sed -n 's/^\([A-Za-z0-9_.-]*\):.*/\1/p')
      job_indent="$indent"
      job_line="$ln"
      job_child_indent=-1
      job_is_call=0
      job_has_timeout=0
      continue
    fi

    # The first line inside the job's map fixes the indent its direct keys
    # sit at, so a step nested under steps: — always at least one level
    # deeper — is never read at that indent.
    [ "$job_child_indent" -eq -1 ] && job_child_indent="$indent"

    if [ "$indent" -eq "$job_child_indent" ]; then
      # A YAML key may be quoted (`"uses":` is the same key as `uses:`). Matching
      # the literal spelling misreads a quoted caller, and a quoted caller that
      # sets timeout-minutes then draws no finding, the dangerous miss. The same
      # holds for `"timeout-minutes":`.
      key="${trimmed%%:*}"
      key="${key#[\"\']}"
      key="${key%[\"\']}"
      case "$key" in
        timeout-minutes) job_has_timeout=1 ;;
        uses) job_is_call=1 ;;
        '<<')
          # `<<: *name` or `<<: [*a, *b]` -- every alias referenced is
          # checked, so a job is bounded if any merged-in mapping sets the
          # key, matching how YAML merge itself unions the source mappings.
          local ref alias
          for ref in $(printf '%s' "$trimmed" | grep -oE '\*[A-Za-z0-9_.-]+'); do
            alias="${ref#\*}"
            case "$anchors_with_timeout" in
              *" $alias "*) job_has_timeout=1 ;;
            esac
          done
          ;;
      esac
    fi
  done < "$f"

  _ci10_close_job
}

main() {
  ratchet_init "$@" || exit 2
  local f
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    scan_workflow "$f"
    scan_timeouts "$f"
  done < <(ratchet_scope_files '^\.github/workflows/.*\.ya?ml$')
  ratchet_summary
}

self_test() {
  local tmp rc=0
  tmp=$(mktemp -d) || return 2
  (
    cd "$tmp" || exit 2
    ratchet_scratch_repo_init || exit 2
    mkdir -p .github/workflows

    cat > .github/workflows/bad.yml <<'EOF'
name: Bad
on:
  pull_request:
jobs:
  a:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@820762786026740c76f36085b0efc47a31fe5020
      - run: echo "${{ github.event.head_commit.message }}"
      - run: pnpm lint --fix
      - uses: other/repo/.github/workflows/x.yml@main
      - uses: other/repo/.github/workflows/x.yml@v2
      - uses: other/repo/.github/workflows/x.yml@0454f27
      - uses: other/repo/.github/workflows/x.yml@0454f27d2b6b1a30f11890487d3e518afdcb95bc
      - name: A comment documenting the rule must not trip CI-2
        run: |
          # Bound, never interpolated: an expression in run: becomes shell source.
          echo ok
      - name: An empty expression is a startup failure
        run: echo "${{ }}"
      - name: A run: body is substituted whole, shell comments included
        run: |
          # Even here, an empty ${{ }} is a syntax error.
          echo ok
EOF
    git add -A && git commit -qm init
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)

    for c in CI-1 CI-2 CI-3 CI-4 CI-5 CI-9 CI-10; do
      grep -q "$c" <<< "$out" || { echo "FAIL: $c not caught"; echo "$out"; exit 1; }
    done
    # Four CI-5 findings: @main, a major tag, a short commit, and a full commit
    # with no version comment. The exact tag and the commit-with-version pass.
    [ "$(printf '%s' "$out" | grep -c 'CI-5 ')" -eq 4 ] || {
      echo "FAIL: expected 4 CI-5 findings"; echo "$out"; exit 1; }
    # Two CI-1 findings: an unpinned tag, and a SHA with no version comment.
    # Trailing space, not a bare "CI-1": CI-10 also contains "CI-1" as a
    # substring, and would otherwise inflate this count.
    [ "$(printf '%s' "$out" | grep -c 'CI-1 ')" -eq 2 ] || {
      echo "FAIL: expected 2 CI-1 findings"; echo "$out"; exit 1; }
    # Exactly one CI-2: the real interpolation, not the comment describing it.
    [ "$(printf '%s' "$out" | grep -c 'CI-2 ')" -eq 1 ] || {
      echo "FAIL: CI-2 fired on a comment"; echo "$out"; exit 1; }
    # Two CI-9: the evaluated value, and the shell comment inside a run: body.
    [ "$(printf '%s' "$out" | grep -c 'CI-9 ')" -eq 2 ] || {
      echo "FAIL: CI-9 missed an empty expression inside a run: body"; echo "$out"; exit 1; }
    # One CI-10: the file's single job, which sets no timeout-minutes.
    [ "$(printf '%s' "$out" | grep -c 'CI-10 ')" -eq 1 ] || {
      echo "FAIL: expected 1 CI-10 finding"; echo "$out"; exit 1; }

    cat > .github/workflows/bad.yml <<'EOF'
name: Good
on:
  pull_request:
  push:
    branches: [main]
jobs:
  a:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      # A YAML comment is removed before expressions are read, so the ${{ }}
      # written out here is inert and must not be reported.
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
      - name: Safe
        env:
          MSG: ${{ github.event.head_commit.message }}
        run: echo "$MSG"
      - run: pnpm lint:check
      - uses: other/repo/.github/workflows/x.yml@v1.2.3
      - uses: other/repo/.github/workflows/x.yml@0454f27d2b6b1a30f11890487d3e518afdcb95bc # v2.3.1
EOF
    git add -A && git commit -qm good
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    grep -qE 'CI-[0-9]' <<< "$out" && { echo "FAIL: clean workflow reported"; echo "$out"; exit 1; }

    # CI-10 sharper cases: a workflow-level timeout-minutes (a key GitHub
    # does not even read there) must not excuse any job; a step's own
    # timeout-minutes must not excuse its job; one bounded job must not mask
    # an unbounded sibling in the same file.
    rm -f .github/workflows/bad.yml
    cat > .github/workflows/mixed.yml <<'EOF'
name: Mixed
timeout-minutes: 999
on:
  pull_request:
  push:
    branches: [main]
jobs:
  bounded:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - run: echo ok
  unbounded:
    runs-on: ubuntu-latest
    steps:
      - name: a step timeout does not cover its siblings, or the job
        timeout-minutes: 5
        run: echo ok
      - run: echo also ok
EOF
    git add -A && git commit -qm mixed
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    [ "$(printf '%s' "$out" | grep -c 'CI-10')" -eq 1 ] || {
      echo "FAIL: expected exactly 1 CI-10 finding in mixed.yml"; echo "$out"; exit 1; }
    grep -q "job 'unbounded' has no timeout-minutes" <<< "$out" || {
      echo "FAIL: CI-10 did not name the unbounded job"; echo "$out"; exit 1; }
    grep -q "job 'bounded'" <<< "$out" && {
      echo "FAIL: CI-10 fired on a job that sets its own timeout-minutes"; echo "$out"; exit 1; }

    # A reusable-workflow caller takes neither branch of the omission rule: GitHub
    # rejects timeout-minutes on a `uses:` job, so `invalid` must be reported. The
    # exemption sits beside an unbounded steps job and must not suppress its finding,
    # nor leak to jobs that merely contain a step with their own `uses:`.
    rm -f .github/workflows/mixed.yml
    cat > .github/workflows/calls.yml <<'EOF'
name: Calls
on:
  pull_request:
  push:
    branches: [main]
jobs:
  exempt:
    uses: ./.github/workflows/standards.yml
  invalid:
    uses: ./.github/workflows/standards.yml
    timeout-minutes: 5
  stepsjob:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
EOF
    git add -A && git commit -qm calls
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    [ "$(printf '%s' "$out" | grep -c 'CI-10')" -eq 2 ] || {
      echo "FAIL: expected exactly 2 CI-10 findings in calls.yml"; echo "$out"; exit 1; }
    grep -q "job 'invalid' calls a reusable workflow and sets timeout-minutes" <<< "$out" || {
      echo "FAIL: CI-10 did not report timeout-minutes on a caller job"; echo "$out"; exit 1; }
    grep -q "job 'stepsjob' has no timeout-minutes" <<< "$out" || {
      echo "FAIL: a caller job suppressed a real finding on its sibling"; echo "$out"; exit 1; }
    grep -q "job 'exempt'" <<< "$out" && {
      echo "FAIL: CI-10 fired on a reusable-workflow caller that correctly omits the key"; echo "$out"; exit 1; }

    # Quoted keys: `"uses":` is the same YAML key as `uses:`. Matching the unquoted
    # spelling misreads a quoted caller, so an invalid combination draws no finding
    # and a correct form is reported unbounded, telling the author to add a key
    # that invalidates the file.
    rm -f .github/workflows/calls.yml
    cat > .github/workflows/quoted.yml <<'EOF'
name: Quoted
on:
  pull_request:
  push:
    branches: [main]
jobs:
  quotedinvalid:
    "uses": ./.github/workflows/standards.yml
    timeout-minutes: 5
  quotedcaller:
    "uses": ./.github/workflows/standards.yml
  quotedbound:
    runs-on: ubuntu-latest
    "timeout-minutes": 10
    steps:
      - run: echo ok
  singlequoted:
    'uses': ./.github/workflows/standards.yml
EOF
    git add -A && git commit -qm quoted
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    [ "$(printf '%s' "$out" | grep -c 'CI-10')" -eq 1 ] || {
      echo "FAIL: expected exactly 1 CI-10 finding in quoted.yml"; echo "$out"; exit 1; }
    grep -q "job 'quotedinvalid' calls a reusable workflow and sets timeout-minutes" <<< "$out" || {
      echo "FAIL: a quoted uses: key hid the invalid caller combination"; echo "$out"; exit 1; }
    for j in quotedcaller quotedbound singlequoted; do
      grep -q "job '$j'" <<< "$out" && {
        echo "FAIL: CI-10 fired on '$j' — a quoted key was read as a missing one"; echo "$out"; exit 1; }
    done

    # Merge-key fixtures (merged/partialmerge/plainunbounded): what each
    # proves is in check-workflows.md's "Self-test: merge-key fixtures".
    rm -f .github/workflows/quoted.yml
    cat > .github/workflows/merge.yml <<'EOF'
name: Merge
on:
  pull_request:
  push:
    branches: [main]
x-defaults: &defaults
  timeout-minutes: 10
x-partial: &partial
  runs-on: ubuntu-latest
jobs:
  merged:
    runs-on: ubuntu-latest
    <<: *defaults
    steps:
      - run: echo ok
  partialmerge:
    <<: *partial
    steps:
      - run: echo ok
  plainunbounded:
    runs-on: ubuntu-latest
    steps:
      - run: echo ok
EOF
    git add -A && git commit -qm merge
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    [ "$(printf '%s' "$out" | grep -c 'CI-10')" -eq 2 ] || {
      echo "FAIL: expected exactly 2 CI-10 findings in merge.yml"; echo "$out"; exit 1; }
    grep -q "job 'merged'" <<< "$out" && {
      echo "FAIL: CI-10 fired on a job bounded via a merge key"; echo "$out"; exit 1; }
    grep -q "job 'partialmerge' has no timeout-minutes" <<< "$out" || {
      echo "FAIL: CI-10 missed a job whose merge key does not supply timeout-minutes"; echo "$out"; exit 1; }
    grep -q "job 'plainunbounded' has no timeout-minutes" <<< "$out" || {
      echo "FAIL: CI-10 missed an ordinary unbounded job in a file that also uses merge keys"; echo "$out"; exit 1; }

    # CI-2 and CI-4 read run: as a whole YAML key, not as a substring. A with:
    # input whose name merely ends in run (dry-run, pre-run, rerun) is not a
    # run: body, and a block-scalar input such as note-run: | must not open
    # one either. Both must pass; the real single-line run: must still fail.
    rm -f .github/workflows/merge.yml
    cat > .github/workflows/dryrun.yml <<'EOF'
name: Dryrun
on:
  pull_request:
  push:
    branches: [main]
jobs:
  apply:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: ./.github/workflows/gated.yml
        with:
          dry-run: ${{ inputs.dry-run }}
          pre-run: ${{ inputs.pre-run }}
          rerun: ${{ inputs.rerun }}
          note-run: |
            ${{ inputs.note }}
EOF
    git add -A && git commit -qm dryrun
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    grep -q 'CI-2' <<< "$out" && {
      echo "FAIL: CI-2 read a with: input ending in run: as a run: body"; echo "$out"; exit 1; }

    rm -f .github/workflows/dryrun.yml
    cat > .github/workflows/runsha.yml <<'EOF'
name: Runsha
on:
  pull_request:
  push:
    branches: [main]
jobs:
  a:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - run: echo ${{ github.sha }}
EOF
    git add -A && git commit -qm runsha
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    [ "$(printf '%s' "$out" | grep -c 'CI-2 ')" -eq 1 ] || {
      echo "FAIL: CI-2 missed a real single-line run: body interpolating an expression"; echo "$out"; exit 1; }

    # Raw-text cases. A byte sequence that is not valid UTF-8 can end a line after an
    # empty expression, and the checks that read a raw line must not depend on the
    # locale for it: grep -E decides, as it did before. Each planted line is flagged under
    # LC_ALL=C and under a UTF-8 locale alike, so this block is the same in both.
    # The first file is the exact case that a bash-only regex missed under UTF-8.
    printf 'jobs:\n  b:\n    runs-on: x\n    timeout-minutes: 5\n    steps:\n      - run: echo ${{ }} \xc3\n' \
      > .github/workflows/invalid-tail.yml
    git add -A && git commit -qm invalid-tail
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    [ "$(printf '%s' "$out" | grep -c 'CI-9 ')" -eq 1 ] && grep -q 'line=6::CI-9' <<< "$out" || {
      echo "FAIL: CI-9 missed an empty expression followed by an invalid byte"; echo "$out"; exit 1; }
    rm -f .github/workflows/*.yml

    # One file, one planted line per raw-text check, each with a non-ASCII byte or name:
    # three CI-9 (invalid bytes after the expression, in three forms), two CI-2 (an
    # accented run: body; a key with two spaces before run:), two CI-1 (an accented action
    # name with no version comment; a tag pin).
    {
      printf 'name: Raw\non:\n  pull_request:\n  push:\n    branches: [main]\njobs:\n  a:\n'
      printf '    runs-on: x\n    timeout-minutes: 5\n    steps:\n'
      printf '      - run: echo ${{ }} \xc3\n'
      printf '      - run: echo ${{ }} \xff\n'
      printf '      - run: echo ${{ }} \xe2\x82\n'
      printf '      - run: echo caf\xc3\xa9 ${{ github.x }}\n'
      printf '      -  run: echo ${{ x }}\n'
      printf '      - uses: caf\xc3\xa9/repo@0454f27d2b6b1a30f11890487d3e518afdcb95bc\n'
      printf '      - uses: actions/checkout@v4\n'
    } > .github/workflows/raw.yml
    git add -A && git commit -qm raw-text
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    [ "$(printf '%s' "$out" | grep -c 'CI-9 ')" -eq 3 ] || {
      echo "FAIL: expected 3 CI-9 findings from invalid bytes after an expression"; echo "$out"; exit 1; }
    [ "$(printf '%s' "$out" | grep -c 'CI-2 ')" -eq 2 ] || {
      echo "FAIL: expected 2 CI-2 findings from raw run: and key lines"; echo "$out"; exit 1; }
    [ "$(printf '%s' "$out" | grep -c 'CI-1 ')" -eq 2 ] || {
      echo "FAIL: expected 2 CI-1 findings from an accented action name and a tag pin"; echo "$out"; exit 1; }
    exit 0
  ) || rc=$?
  rm -rf "$tmp"
  [ "$rc" -eq 0 ] && echo "check-workflows.sh: self-test passed"
  return "$rc"
}

CHECK_SCRIPT="$HERE/check-workflows.sh"

case "${1:-}" in
  --self-test) self_test; exit $? ;;
  *) main "$@" ;;
esac

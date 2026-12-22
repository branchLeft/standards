#!/usr/bin/env bash
# PUL-12 — a committed Pulumi stack config never carries an encryptionsalt.
# Bypasses ratchet_finding on purpose (no warn mode, no exemption): why, and
# scope details, are in check-pulumi-secrets.md.
# Usage: check-pulumi-secrets.sh [--mode warn|enforce] [--json] [--self-test]

set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source-path=SCRIPTDIR
# shellcheck source=lib/ratchet.sh
. "$HERE/lib/ratchet.sh"

# A UTF-8 BOM at byte zero shifts the key off column zero. Pulumi's YAML parser
# strips it and reads the salt normally, so a column-zero check must strip it too,
# or a BOM-prefixed salt reads as clean.
BOM=$'\xef\xbb\xbf'
strip_bom() {
  if [ "$(head -c 3 -- "$1" 2>/dev/null)" = "$BOM" ]; then
    tail -c +4 -- "$1"
  else
    cat -- "$1"
  fi
}

# Bypasses ratchet_finding on purpose. Exemptions and warn mode are right for
# every other clause but wrong here: this clause exists to close an exemption.
# The salt is injected at deploy and never committed; a committed salt is a
# permanent public-secret exposure once the repo is public.
pul12_finding() {
  local file="$1" line="$2" msg="$3"
  RATCHET_FAILURES=$((RATCHET_FAILURES + 1))
  if [ "$RATCHET_JSON" -eq 1 ]; then
    ratchet__json "PUL-12" "$file" "$line" "error" "$msg"
  else
    printf '::error file=%s,line=%s::PUL-12 %s\n' "$file" "$line" "$msg"
  fi
}

scan_stack_config() {
  local f="$1" ln

  # The salt is matched case-insensitively and is an offline oracle whatever
  # wraps the key, so a leftover from a half-done migration still counts. PUL-12
  # checks only the salt; the provider a stack config names is not a decision.
  # The key is matched at any indentation and with or without JSON quotes, so a
  # stack file in .json form ("encryptionsalt": ...) and an indented key are both
  # the same salt to Pulumi's parser and to an offline attacker.
  local key_re="^[[:space:]]*[\"']?encryptionsalt[\"']?[[:space:]]*:"
  while IFS=: read -r ln _; do
    [ -n "$ln" ] && pul12_finding "$f" "$ln" \
      "committed encryptionsalt — an offline passphrase oracle once this file is public; inject it at deploy time from a GitHub Actions secret instead"
  done < <(strip_bom "$f" | grep -inE "$key_re")
}

main() {
  ratchet_init "$@" || exit 2
  local f
  while IFS= read -r f; do
    [ -n "$f" ] || continue
    scan_stack_config "$f"
  done < <(ratchet_scope_files '(^|/)Pulumi\.[A-Za-z0-9_-]+\.(yaml|yml|json)$')
  ratchet_summary
}

self_test() {
  local tmp rc=0
  tmp=$(mktemp -d) || return 2
  (
    cd "$tmp" || exit 2
    ratchet_scratch_repo_init || exit 2

    # A committed salt — the primary finding.
    cat > Pulumi.production.yaml <<'EOF'
secretsprovider: passphrase
encryptionsalt: v1:9x0abc123==:v1:def456==
config:
  aws:region: eu-west-2
EOF
    git add -A && git commit -qm salt
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    grep -q 'PUL-12' <<< "$out" \
      || { echo "FAIL: committed encryptionsalt not caught"; echo "$out"; exit 1; }
    grep -q 'encryptionsalt' <<< "$out" \
      || { echo "FAIL: message does not name the salt"; echo "$out"; exit 1; }

    # No secretsprovider at all, no salt — PASS. The provider a stack config
    # names or omits is not itself a security decision; only a committed salt
    # is an offline oracle, and there is none here.
    cat > Pulumi.production.yaml <<'EOF'
config:
  aws:region: eu-west-2
EOF
    git add -A && git commit -qm no-provider-no-salt
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    grep -q 'PUL-12' <<< "$out" \
      && { echo "FAIL: absent secretsprovider with no salt was reported"; echo "$out"; exit 1; }

    # Explicit passphrase provider, no salt — PASS. This is one `pulumi
    # config set --secret` away from writing a salt back into the file, but
    # that write is what PUL-12 catches, not the provider declaration itself.
    cat > Pulumi.production.yaml <<'EOF'
secretsprovider: passphrase
config:
  aws:region: eu-west-2
EOF
    git add -A && git commit -qm explicit-passphrase-no-salt
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    grep -q 'PUL-12' <<< "$out" \
      && { echo "FAIL: explicit passphrase provider with no salt was reported"; echo "$out"; exit 1; }

    # secretsprovider: (blank), no salt — PASS, same reasoning.
    cat > Pulumi.production.yaml <<'EOF'
secretsprovider:
config:
  aws:region: eu-west-2
EOF
    git add -A && git commit -qm blank-provider-no-salt
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    grep -q 'PUL-12' <<< "$out" \
      && { echo "FAIL: blank secretsprovider with no salt was reported"; echo "$out"; exit 1; }

    # The escape hatch: no secretsprovider or encryptionsalt, but a real `secure:` ciphertext.
    # That is the shape docs/stacks/pulumi.md's injected-at-deploy salt commits: CI writes the
    # keys at deploy and never commits them. A ciphertext without its salt is not crackable,
    # so this must PASS or the gate forbids the pattern it mandates.
    cat > Pulumi.production.yaml <<'EOF'
config:
  proj:pw:
    secure: v1:9x0abc123==:v1:def456==
EOF
    git add -A && git commit -qm injection-pattern
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    grep -q 'PUL-12' <<< "$out" \
      && { echo "FAIL: salt-injected-at-deploy shape (no salt, no provider, ciphertext present) was reported"; echo "$out"; exit 1; }

    # The pass path: a real KMS provider, no salt.
    cat > Pulumi.production.yaml <<'EOF'
secretsprovider: gcpkms://projects/p/locations/global/keyRings/r/cryptoKeys/k
config:
  aws:region: eu-west-2
EOF
    git add -A && git commit -qm gcpkms
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    grep -q 'PUL-12' <<< "$out" \
      && { echo "FAIL: gcpkms provider reported"; echo "$out"; exit 1; }

    # A comment mentioning the banned key must not itself be read as the key —
    # the anchor is column zero, and a `#`-prefixed line never starts there.
    cat > Pulumi.production.yaml <<'EOF'
secretsprovider: gcpkms://projects/p/locations/global/keyRings/r/cryptoKeys/k
# never add an encryptionsalt: line below — PUL-12 bans it
config:
  aws:region: eu-west-2
EOF
    git add -A && git commit -qm commented-mention
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    grep -q 'PUL-12' <<< "$out" \
      && { echo "FAIL: commented mention of encryptionsalt reported as a finding"; echo "$out"; exit 1; }

    # The project file Pulumi.yaml is never in scope, even with a salt-shaped
    # line inside it — a stack config's key never legitimately appears there.
    cat > Pulumi.yaml <<'EOF'
name: demo
runtime: nodejs
description: not a stack config
EOF
    printf '# encryptionsalt: this file has no such key in real Pulumi output\n' >> Pulumi.yaml
    git add -A && git commit -qm project-file
    out=$("$CHECK_SCRIPT" --mode enforce -- Pulumi.yaml 2>&1)
    grep -q 'PUL-12' <<< "$out" \
      && { echo "FAIL: project Pulumi.yaml was scanned"; echo "$out"; exit 1; }
    rm Pulumi.yaml
    git add -A && git commit -qm rm-project-file

    # Finding 1: a BOM shifts encryptionsalt off column zero. Pulumi strips it and
    # reads the salt normally, so a check that does not reads a live oracle as
    # clean. The BOM occurs only at byte zero, so the salt must be line one here.
    printf '\xef\xbb\xbfencryptionsalt: v1:9x0abc123==:v1:def456==\n' > Pulumi.production.yaml
    printf 'secretsprovider: gcpkms://projects/p/locations/global/keyRings/r/cryptoKeys/k\n' >> Pulumi.production.yaml
    git add -A && git commit -qm bom-salt
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    grep -q 'PUL-12' <<< "$out" \
      || { echo "FAIL: BOM-prefixed encryptionsalt not caught"; echo "$out"; exit 1; }

    # Finding 3 — a case-mangled key. Pulumi itself would not parse this exact
    # line, but the raw salt bytes are just as crackable offline as a lower-
    # case one, so the check must not require an exact-case match to reject it.
    cat > Pulumi.production.yaml <<'EOF'
secretsprovider: gcpkms://projects/p/locations/global/keyRings/r/cryptoKeys/k
EncryptionSalt: v1:9x0abc123==:v1:def456==
EOF
    git add -A && git commit -qm case-mangled-salt
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    grep -q 'PUL-12' <<< "$out" \
      || { echo "FAIL: case-mangled EncryptionSalt not caught"; echo "$out"; exit 1; }

    # Finding 2 — warn mode must not launder a committed salt into advisory.
    # The salt lands as an already-committed, untouched-by-this-branch file —
    # exactly the "legacy tree" that warn mode treats leniently for every
    # other clause — and PUL-12 must still fail the run.
    cat > Pulumi.production.yaml <<'EOF'
secretsprovider: passphrase
encryptionsalt: v1:9x0abc123==:v1:def456==
EOF
    git add -A && git commit -qm legacy-salt
    echo warn > .standards.mode
    git add -A && git commit -qm enter-warn-mode
    out=$("$CHECK_SCRIPT" 2>&1)
    rc_warn=$?
    grep -q 'PUL-12' <<< "$out" \
      || { echo "FAIL: warn mode silenced a committed salt"; echo "$out"; exit 1; }
    [ "$rc_warn" -ne 0 ] \
      || { echo "FAIL: warn mode exited 0 with a committed salt present"; echo "$out"; exit 1; }
    rm .standards.mode
    git add -A && git commit -qm exit-warn-mode

    # Finding 5 — .standardsignore must not silence PUL-12. The sanctioned
    # escape hatch is the deploy-time injection pattern, not an exemption
    # line, so this clause is not routed through ratchet_finding at all.
    printf 'Pulumi.production.yaml\tPUL-12\t# reviewed, keeping the salt\n' > .standardsignore
    git add -A && git commit -qm ignore-attempt
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    rc_ignore=$?
    grep -q 'PUL-12' <<< "$out" \
      || { echo "FAIL: .standardsignore silenced a committed salt"; echo "$out"; exit 1; }
    [ "$rc_ignore" -ne 0 ] \
      || { echo "FAIL: .standardsignore made a committed-salt run exit 0"; echo "$out"; exit 1; }
    rm .standardsignore
    git add -A && git commit -qm rm-ignore-attempt

    # Scope widened to .yml and .json stacks. Clear the legacy-salt file from above
    # so the cases below see only their own file.
    git rm -qf Pulumi.production.yaml && git commit -qm rm-legacy-salt

    # A .yml stack config with a committed salt — must fail.
    cat > Pulumi.staging.yml <<'EOF'
secretsprovider: passphrase
encryptionsalt: v1:9x0abc123==:v1:def456==
EOF
    git add -A && git commit -qm yml-salt
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    grep -q 'PUL-12' <<< "$out" \
      || { echo "FAIL: committed encryptionsalt in a .yml stack not caught"; echo "$out"; exit 1; }
    git rm -qf Pulumi.staging.yml && git commit -qm rm-yml-salt

    # A .json stack config with a quoted "encryptionsalt" key — must fail.
    cat > Pulumi.prod.json <<'EOF'
{
  "secretsprovider": "passphrase",
  "encryptionsalt": "v1:9x0abc123==:v1:def456==",
  "config": {}
}
EOF
    git add -A && git commit -qm json-salt
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    grep -q 'PUL-12' <<< "$out" \
      || { echo "FAIL: quoted encryptionsalt in a .json stack not caught"; echo "$out"; exit 1; }
    git rm -qf Pulumi.prod.json && git commit -qm rm-json-salt

    # A .json stack config with no salt — must pass.
    cat > Pulumi.prod.json <<'EOF'
{
  "secretsprovider": "passphrase",
  "config": {
    "aws:region": "eu-west-2"
  }
}
EOF
    git add -A && git commit -qm json-no-salt
    out=$("$CHECK_SCRIPT" --mode enforce 2>&1)
    grep -q 'PUL-12' <<< "$out" \
      && { echo "FAIL: .json stack with no salt was reported"; echo "$out"; exit 1; }

    exit 0
  ) || rc=$?
  rm -rf "$tmp"
  [ "$rc" -eq 0 ] && echo "check-pulumi-secrets.sh: self-test passed"
  return "$rc"
}

CHECK_SCRIPT="$HERE/check-pulumi-secrets.sh"

case "${1:-}" in
  --self-test) self_test; exit $? ;;
  *) main "$@" ;;
esac

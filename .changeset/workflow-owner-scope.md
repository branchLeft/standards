---
'@branchleft/eslint-config': patch
'@branchleft/prettier-config': patch
'@branchleft/tsconfig': patch
'@branchleft/vitest-config': patch
---

New standards gate (REPO-15): every file under .github/actions/ and .github/scripts/, and every workflow that is not ordinary (one that names a secret or an environment, lacks a top-level read-only permissions block, triggers on pull_request_target or workflow_run, calls an unlisted reusable workflow or runs the standards gates), must have an owner in CODEOWNERS. It fails regardless of .standards.mode. A repository moving its pin to this release needs an owner line for each file the gate names.

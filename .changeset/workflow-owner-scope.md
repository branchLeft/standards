---
'@branchleft/eslint-config': patch
'@branchleft/prettier-config': patch
'@branchleft/tsconfig': patch
'@branchleft/vitest-config': patch
---

New standards gate (REPO-15): a workflow, composite action or CI script that uses a secret, names an environment, holds a write permission, triggers on pull_request_target or workflow_run, or runs a check on the owner's paths must have an owner in CODEOWNERS. It fails regardless of .standards.mode. A repository moving its pin to this release needs an owner line for each file the gate names.

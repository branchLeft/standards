# `content-safety` ruleset payloads

`main.json` is the REPO-1/REPO-2 shape, modelled on
`templates/rulesets/ghost-platform/main.json`. `release-tags.json` is the
REPO-3 tag ruleset, copied verbatim.

## Required checks and their scope (REPO-4)

`standards / Standards gates` is the one required context. It runs on every
pull request with no path filter, and had reported on a real pull request
before this payload named it (REPO-4 rule 1). It runs in `enforce` mode: the
repo has no `.standards.mode`. `docs-lint / docs-lint` is not required (owner
ruling of 2 Dec 2026).

`strict_required_status_checks_policy` is `false`: a pull request does not
have to be up to date with `main` before it merges, and
`required_review_thread_resolution` is `false` (owner ruling of 2 Dec 2026, as
on every default-branch ruleset).

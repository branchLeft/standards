# Repository settings

Repo settings are code: committed as payloads under `templates/rulesets/<repo>/<name>.json`, applied by CI when a payload lands on `main` (`REPO-13`; repo and ruleset settings are never delegated under `PRIN-2`, so the owner's review of the pull request is the decision and no agent holds the credential) and checked by `tools/ruleset-audit.sh`, so drift is a diff rather than a discovery.

## REPO-1 — the default-branch ruleset shape

The default branch allows no deletion and no force-push, requires linear history and signed commits, and requires a pull request with one approving review, stale-review dismissal, last-push approval, an extra approval for unattributed changes and squash-only merge, with code-owner review required per repo as the table below says. It does not require resolved conversations (`required_review_thread_resolution` is `false`) or an up-to-date branch (`strict_required_status_checks_policy` is `false`), and `docs-lint` is not a required check: the owner's ruling of 2 Dec 2026 is that a gate is cut unless it prevents irreversible harm, and none of these three does.

**Why:** the ruleset is the only control between a push and a production deploy (`PRIN-2`), and `require_extra_approval_for_unattributed_changes` was adopted by choice so a payload that omits it reads as a deliberate reduction. On `ghost-platform` the owner's ruling of 25 Oct 2026 set this flag to `false` (live wins), so its payload records `false` rather than the default above.

**Check:** `templates/rulesets/` payloads and `tools/ruleset-audit.sh`, which reads `.rules[] | select(.type == "pull_request") | .parameters.require_code_owner_review` live and committed and fails a public repo that differs from its row or sits outside the rows. The comparison is `tools/ruleset_code_owner.py`, which parses the rows below; the audit runs it on each committed payload and each live default-branch ruleset, and a private repo in the NOT AUDITED row is reported and not judged.

| `require_code_owner_review` | Repos                                                                                                                                                                                                                                                      |
| --------------------------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `true`                      | `components`, `website`, `github-workflows`, `shared-infra`, `speckify`, `pdq-ts`, `.github`, `ghost-platform`, `standards` (live, per the owner's ruling of 25 Oct 2026; see below), `ghost-platform-tenant-template`, `control-plane`, `content-safety`. |
| `false`                     | `ghost-tenant-blog` (the only tenant repository, until it is archived).                                                                                                                                                                                    |
| NOT AUDITED                 | Private repos, including `ghost-platform-docs`: the rulesets endpoint returns 403 on this plan, so no live value can be read and a payload value carries no force (ACCEPTED-RISKS).                                                                        |

The owner's recorded reason for `false` on the tenant repos, verbatim: "contributing still requires org members, which is only me and my agents today."

No new tenant repositories are created; a tenant is a record in the portal database. Only the blog's repository and the template carry these rules, until they are archived.

## REPO-2 — no bypass actor

No ruleset has a bypass actor: no `OrganizationAdmin`, no team, no agent App. Agents act through the author and reviewer Apps, and whether a pull request may merge is GitHub's answer alone (owner ruling, 1 Dec 2026). There are two exceptions, each one App on one ruleset. The first is the image-digest App on `ghost-platform`, in `pull_request` mode; a second ruleset there, with no bypass at all, requires its `Digest-only line scope` check, so that exemption covers digest lines and nothing else. The second is the host-tagger App (`branchleft-host-tagger`, id 6125341, `contents: write` and `metadata: read`, subscribed to no events, installed on `shared-infra` only) on that repository's `host release tags` ruleset, in `always` mode because a tag has no pull request. It is the only actor that can create, move or delete a tag shaped `<host>/<version>`: not a person, not an owner or administrator role, not the workflow token. Its key is held only by the release-cut environment, whose deployment branch policy is `main`. It is not a bypass on any branch ruleset.

**Why:** a bypass on the owner's credential leaves the merge rules to whatever stands in front of that credential on a workstation. With none, breaking glass means disabling a ruleset in Settings, which GitHub records.

**Check:** `templates/rulesets/` payloads, `tools/tests/run.sh` (`no bypass actor in any template`, which allows each exception only in its own payload, with its own id and mode) and `tools/ruleset-audit.sh`.

## REPO-3 — release tags are immutable

On `refs/tags/v*.*.*` the ruleset blocks `deletion`, `update` and `non_fast_forward`, requires `required_signatures` and has no bypass actor at all, so every change ships as a new tag and every caller takes a one-line bump ([`ci-cd.md`](ci-cd.md) CI-5). Every tag family a workflow signs or publishes on is named in the ruleset's patterns, because a family the patterns omit is unprotected: a repo that triggers a bundle or publish on `<package>-v*.*.*` lists that family beside `v*.*.*`.

A tag that is read as an instruction rather than as a version is protected the same way, and further: on `shared-infra` the host release tags, `<host>/<version>`, decide which commits a host is delivered, so a forged one is a deploy. Its ruleset on `refs/tags/*/*` blocks `creation`, `update` and `deletion`, and its one bypass actor is the host-tagger App recorded in `REPO-2`. GitHub's `*` does not cross `/`, so the pattern is every name with exactly one slash, `release/` included. No workflow token and no person can mint, move or remove such a tag; any further actor needs its own recorded exception to `REPO-2`, and until one is recorded nothing else creates one.

Whatever reads a payload or a live ruleset to prove the rule counts `bypass_actors` as empty only when the key is present and is an empty list. An absent key, `null` or anything that is not a list is unreadable, as a read without admin rights returns it, and is unknown rather than none.

**Why:** `update` is the one people leave out, and without it a tag can be moved, so a consumer pinning `@v1.0.3` has pinned a name rather than a revision. `creation` is the one a tag that triggers or steers a deploy cannot do without: `update` and `deletion` protect the tags that exist, and only `creation` stops a new name from being minted. A bypass list that cannot be read and is taken as empty reports a protection nobody has seen.

**Check:** `templates/rulesets/` payloads, `tools/tests/release_tag_patterns.py` (each profile's patterns and rules, exactly the bypass actors the profile names, which is none for `ghost-platform` and the one App for `shared-infra`, and a bypass list that is absent, null or not a list is red) and `tools/ruleset-audit.sh`.

## REPO-4 — required checks

Never require a context before a real run has produced it; a required check on a `warn`-mode gate is partial coverage (it gates new and changed code, not the tree, see [`ratchet.md`](ratchet.md)) and the payload records that scope next to the check list; required contexts match the job names the workflow actually emits; a repo whose rulesets cannot be read (GitHub Free returns 403 for a private repo) carries a payload with no status checks.

**Why:** a required context that never reports blocks every merge permanently, and renaming a job silently orphans the requirement.

`docs-lint` is in no payload's required list (owner ruling of 2 Dec 2026); the workflow still runs on every pull request.

**Check:** review, with `tools/ruleset-audit.sh` reading live state.

## REPO-5 — CODEOWNERS covers the escape hatches

`CODEOWNERS` covers `.standardsignore`, `.standards.mode`, `.docs-lint*`, `.standards-db-tooling`, `.github/CODEOWNERS` and the two workflow callers every repo runs as a required check, `.github/workflows/standards.yml` and `.github/workflows/docs-lint.yml`. It does not own `.github/` as a whole: a workflow is the owner's only when it enforces a required check or gates a deploy, and a repo names its own such workflows, and the local actions they call, above the shared lines.

**Why:** an exemption or a scope declaration is a review decision, and if the files that grant one are not owned a PR can widen one quietly. A workflow that enforces a required check or gates a deploy is the same kind of file: weakening it lets a merge or a deploy through. Owning every workflow, action and Dependabot setting as well sends the owner changes that guard nothing.

**Check:** `SYNC-1` holds the shared lines to `templates/codeowners`.

## REPO-6 — every repo's payload is committed and audited

Every repo's ruleset payload is committed under `templates/rulesets/<repo>/` (enumerated with `find`, because a `*/` glob skips the `.github` repo's dot-directory), captured from the hand-configured live state rather than written from the standard, and audited.

**Why:** capturing live state first means the first audit shows where a repo already differs, instead of the first apply changing it.

**Check:** `tools/ruleset-audit.sh` reports each payload `ok`, `MISSING` or `DRIFT` with a diff, exits 1 on either, reports a 403 repo as blocked, and reports a repo whose ruleset listing cannot be read as a list of rulesets (not JSON, or nested past the parser's limit) as an `ERROR` for that repo only, goes on to the repos after it and exits 2.

`.github/workflows/ruleset-watch.yml` runs the audit daily and after every apply, with the register check (`REPO-12`), and `tools/ruleset_drift_issue.py` opens, rewrites or closes one issue in the tracker, so drift reaches someone without a workflow run being read. The watch mints a short-lived App token, so no long-lived audit secret is needed. The audit is read-only and never runs `ruleset-apply.sh`. `tools/tests/check_audit_shape.sh`, called from `run.sh`, refuses an audit script that could write: a `gh api` call that is not a plain read (a non-GET method or any request body). `run.sh` proves each refusal with a generated fixture.

## REPO-7 — an apply never reduces live protection

`ruleset-apply.sh` reads live before every update and refuses a payload that would drop a rule, a required status check, a protective flag or a protected ref, downgrade enforcement, widen a bypass actor, lower the review count or permit a merge method live forbids, treating unrecognised structure as a reduction, and `--allow-weakening` takes exactly one repo and cannot cover a finding the guard could not classify.

**Why:** a PUT replaces rather than merges, so a payload that has fallen behind silently removes whatever protection it stopped carrying, and this is a separate control from `REPO-6`'s audit, which reports drift both ways and is read by a person.

**Check:** `tools/ruleset-apply.sh` and `tools/ruleset_guard.py` (see `tools/ruleset-apply.md` for `--dry-run` and exit codes).

## REPO-8 — commits are signed, always

Every commit is signed, and signing is never switched off to get a commit past a block.

**Why:** an unsigned commit turns a failed control into an administrator's bypass of branch protection.

**Check:** `REPO-1`'s ruleset requires signatures; a grep of scripts and docs for commands that disable signing.

## REPO-9 — secret scanning on every public repo

Every public repo has GitHub secret scanning and push protection switched on.

**Why:** push protection stops a secret before it is published, at no cost on a public repo.

**Check:** none yet. Planned: `tools/ruleset-audit.sh` reading each repo's security and analysis settings. Until then the clause is review only.

## REPO-10 — agent work says so

Every commit an agent writes carries a co-author trailer naming the model, and every pull request an agent raises says it was generated. The rule is kept: the owner's rewrite of the agent rules on 12 Nov 2026 left it in force.

**Why:** people reading the history are owed an accurate account of who wrote what.

**Check:** a CI check that every commit in a PR raised by an agent identity carries the trailer.

## REPO-11 — payloads are generated from one standard

Every payload under `templates/rulesets/` is one of the standard shapes in `templates/ruleset-config/standard.json` plus that repository's overlay in the same file: its required checks and any field set to another value. A payload that is no variation of a shape is listed there as `literal` and kept by hand.

**Why:** two dozen hand-kept copies agree only while everyone remembers to edit all of them, and a repository's difference from the standard should be a line someone can read, not something found by diffing files.

**Check:** `tools/ruleset_generate.py` fails when a committed payload is not what its shape and overlay generate, or when a payload is not listed. `--write` regenerates them.

## REPO-12 — every public repository is on the register

`templates/ruleset-config/register.json` lists each public repository in the org once, as `managed` (it has payloads), `fork` or `not_managed`. Private repositories are outside it: GitHub Free gives them no rulesets.

**Why:** an audit that enumerates only the repositories it already knows cannot see the one created last week.

**Check:** `tools/ruleset_register.py` holds `managed` equal to the payload directories; with `--live`, run daily by `.github/workflows/ruleset-watch.yml`, it fails on a public, unarchived repository that is on no list.

## REPO-13 — a merged payload is applied by CI

When a pull request that changes a payload, the register or the declared reductions lands on `main`, `.github/workflows/ruleset-apply.yml` runs `tools/ruleset_sync.py`, which applies every payload of every managed repository and then runs the audit. `REPO-7` holds inside it: a reduction is applied only where `templates/ruleset-config/reductions.json` declares that exact finding for that repository and ruleset, a finding the guard cannot classify is never applied, and one refused payload stops every write of the run. A declaration stays in the file after it is applied, so that a later run puts back a live ruleset someone strengthened by hand.

The credential is an installation token of a GitHub App that holds `Administration: write` on the managed repositories and `Issues: write` on the tracker, minted per run from the `rulesets` environment, which is limited to `main`. The App's key exists only as that environment's secret.

**Why:** an apply that waits for someone to run a script does not happen, and live then stays weeks behind `main` in both directions. Making the pull request the decision puts the reduction in front of the reviewer, where a flag typed at a terminal put it in front of nobody.

**Check:** `tools/ruleset_sync.py --self-test`, and the audit step that follows every apply.

## REPO-14 — no workflow can approve a pull request

Every repository on the register's `managed` list has GitHub's Actions setting `can_approve_pull_request_reviews` set to `false`. The value is declared once, in `templates/ruleset-config/workflow-approval.json`, for every such repository, and no repository has an exception.

**Why:** with the setting on, a workflow's own token can approve a pull request, so a change to a workflow could approve itself, and that approval would count on every path CODEOWNERS does not give to the owner. With it off, `GITHUB_TOKEN` cannot open a pull request either, so a workflow that opens one must use an App token.

**Check:** `tools/ruleset-audit.sh` reads `GET repos/branchLeft/<repo>/actions/permissions/workflow` for each repository and reports a `true` value as `DRIFT`, the same way it reports a ruleset. A value it cannot read is reported as `ERROR` and exits 2, never as fine. `tools/ruleset-apply.sh` sets the value with `PUT` on the same endpoint and writes `default_workflow_permissions` back exactly as it read it. `tools/workflow_approval.py --self-test` proves both, and `tools/tests/run.sh` runs it.

The CI apply on merge (`REPO-13`, `tools/ruleset_sync.py`) sets it too. In the same planning pass as the payloads, it reads each managed repository's value and refuses the run if one cannot be read, before any write. A repository whose value differs is set with `PUT` and read back, and a value that does not read back as false fails the run. A repository already false is not written. The by-hand `tools/ruleset-apply.sh` is the way back if CI cannot run.

Scope: the managed repositories, public and private. Forks and the `not_managed` repositories are not covered. `workspace` and `ops-docs` are not on the register, so they are a known limit until the register names them.

## REPO-15 — CI that can weaken a barrier has a code owner

These have an owner in CODEOWNERS:

- every file under `.github/actions/` and `.github/scripts/`, whatever it holds;
- every workflow under `.github/workflows/` that is not ordinary.

A workflow is ordinary only when all of these hold:

- it parses as YAML (an anchor that holds itself does not);
- it names no secret but the default token: no other `secrets.NAME`, no `secrets` passed whole, no `secrets: inherit` and no `secrets` key on a job;
- no job names an `environment`;
- it has a top-level `permissions` block, and no block in it, top level or job, grants more than `read` or `none`;
- it does not trigger on `pull_request_target` or `workflow_run`;
- each reusable workflow a job calls is an ordinary one in the same repository, or one the gate lists (`ORDINARY_CALLEES`, at a release tag or full commit);
- no local workflow that is not ordinary calls it;
- it does not run the standards gates or `.claude/hooks/run_tests.sh`.

A step's actions and `run:` lines do not otherwise change the answer. A file that cannot be judged (unreadable YAML, a merge key, a symbolic link) is not ordinary; its calls cannot be trusted either, so every other workflow in that repository counts as called by it and needs an owner too. Documents (`.md`) under `.github/workflows/` are not workflows.

**Why:** the owner reviews only what can weaken a barrier or break a working rule. Without this gate, an unowned workflow could be edited into using a secret and would merge without the owner. Actions and scripts are owned by folder because they run inside jobs that hold secrets, and which job runs which cannot be read reliably from text.

**Check:** `tools/workflow_owner_scope.sh`, run by the standards gates. It ignores `.standards.mode` and `.standardsignore`. It reads one repository, so the list of ordinary reusable workflows is kept by hand in the gate, which the owner merges.

**Not covered:** a script outside `.github/` that a secret-bearing job runs needs no owner under this clause; a required check reported by an ordinary workflow can be changed without the owner, as any test can.

## Live settings win (owner ruling, 25 Oct 2026)

On 25 Oct 2026 the owner ruled that, where GitHub's live settings differ from
the committed payloads after hand edits, **the live settings win** for
`shared-infra`, `ghost-platform` and `standards`. The differences that matter are recorded in REPO-1 above.

Three exclusions from that ruling, each by the owner's own decision:

- `wedding-platform` is permanently outside these rules.
- The tag bypass on `github-workflows` was the owner's own settings change; the
  owner's ruling of 1 Dec 2026 (REPO-2) removes it, so the payload, which has
  none, is applied as it stands.
- `ghost-tenant-blog` stays as it is.

## Organization-level rulesets

A payload targeting a repository name pattern across the org lives in [`templates/org-rulesets/`](../templates/org-rulesets/), not under `templates/rulesets/<repo>/`, because neither script enumerates it and its directory name would be read as a repo; that directory's README holds the current payload and why applying it is blocked.

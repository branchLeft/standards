# Releasing

All four packages version **in lockstep** from one tag. A no-op bump for three
packages when one changes is trivial next to debugging a repo running
`eslint-config@2` against `tsconfig@1`.

## Cutting a release

Versions are bumped by [Changesets](https://github.com/changesets/changesets), with the four packages in one `fixed` group so they always move together.

1. In the change PR, run `pnpm changeset` and pick the bump, or `pnpm changeset --empty` if nothing is released. Commit the `.changeset/*.md` file. The CI changeset gate fails a PR that changes a package without one.
2. PR, review, merge.
3. `pnpm version-packages` consumes the pending changesets and bumps all four `package.json` files to one version. This runs in the release pull request that the release workflow opens and keeps up to date on `main`. The release workflow opens it as the `branchleft-release` GitHub App (a dedicated App, not the agents' `branchleft-agent`), so CI runs on it. Merging it is an **owner merge**: `.github/CODEOWNERS` owns `packages/*/CHANGELOG.md`, which only a release pull request writes. The App's id and key come from the `release-pr` environment (limited to `main`, no reviewer) as the variable `RELEASE_APP_ID` and the secret `RELEASE_APP_PRIVATE_KEY`; the owner places them.
4. **The tag is cut by the workflow, never by hand.** When the release pull request has merged, the `cut-tag` job of `release.yml` runs on that merge commit, in its own per-commit concurrency group and never running `version-packages`. It checks that the commit is that pull request and that no changeset is pending (`tools/release_tag.py detect`). If it is, it cuts `vX.Y.Z` on that commit (`tools/release_tag.py cut`) with the `branchleft-release` App token. A tag pushed with `GITHUB_TOKEN` starts no workflow; an App-token tag starts `publish.yml`. The tag is refused unless every `packages/*/package.json` carries that one version, the version is plain `X.Y.Z`, and the tag does not already exist. Tags are never moved or cut twice. Do not run `git tag` or `git push` for a release.

   **Open decision (owner):** the tag object the workflow creates is annotated but **not signed**, because the API cannot sign it. `publish.yml` checks the tag object's own verification and refuses an unsigned one before it builds or publishes anything, so a tag cut by the workflow stops that release until this is settled. Options: the release App is made a bypass actor on the tag ruleset and `publish.yml`'s check is changed to accept this App's tags, or the tag is signed by a key the workflow can hold (a secret: owner-only). The ruleset's `required_signatures` rule is the same question. Until it is settled, a cut tag is a stopped release, not a published one; a stopped version cannot be re-tagged, so the next release takes a new version.

   The tag ruleset must let the release App create tags. Check it with `gh api repos/branchLeft/standards/rulesets` and read each tag ruleset's `required_signatures` rule and `bypass_actors`.

5. `publish.yml` fires on `v*.*.*` (a tag pushed by the App token) and publishes all four to GitHub Packages.
   Never `npm publish` locally.

   The workflow packs each package once, signs that tarball with a GitHub
   artifact attestation (SLSA build provenance), proves the attestation, and
   only then publishes the same file. All four are attested before any is
   published. A package that cannot be attested stops the release.

## Gates are versioned by the tag, not by semver

Consumers pin the reusable workflow at an exact tag (`@v0.4.0`), never `@main`.
Tags are immutable, so there is no moving `@v1` to inherit fixes: every change,
including a fix, ships as a new tag and every caller needs a one-line bump.

That cost is the reason for the single-caller design — one `standards.yml` per
repo running all gates, so the gate set can grow without adding caller files.
It is also why caller drift needs watching: Dependabot's `github-actions`
ecosystem does not update reusable-workflow refs the way it updates action pins,
so nothing catches this on its own.

## Changing a gate is not the same as raising a floor

A gate change ships in a release. A **floor** change is a one-line edit to
`FLOOR_TIER` in `tools/check-tsconfig.sh` that turns affected repos amber all at once.

Never do both in one release, and never raise a floor and fix a repo in the same
PR. See [`docs/ratchet.md`](docs/ratchet.md).

## Pre-1.0

Breaking changes are expected while the clause families are still being
authored. Once `docs/index.md` has no pending families (the families in its `## Pending — blocked on authorship` table, not clauses merely gated `pending`), the version goes to
1.0.0 and a clause removal or a floor raise becomes a minor bump with a note.

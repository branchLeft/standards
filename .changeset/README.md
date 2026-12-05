# Changesets

The four `@branchleft/*` packages in `packages/` version in lockstep (`fixed` in `config.json`): one changeset bumps all of them together.

Run `pnpm changeset` after a change that should bump the published version, then answer its prompts (bump type and a short changelog summary). Use `pnpm changeset --empty` when a change releases nothing.

The CI changeset gate fails a pull request that changes a released package without adding a `.changeset/*.md` file. See [RELEASING.md](../RELEASING.md) for the rest of the release flow.

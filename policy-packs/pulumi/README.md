# @branchleft/pulumi-policy-pack

The branchLeft Pulumi policy pack. It runs inside `pulumi preview`, so a
resource that breaks a clause is refused before anything is applied.

| Policy                     | Clause | Refuses                                                                      |
| -------------------------- | ------ | ---------------------------------------------------------------------------- |
| `nam-5-host-named-by-role` | NAM-5  | A server whose `name` is not `<role><n>`, such as `worker1`                  |
| `nam-6-owner-labels`       | NAM-6  | A resource that accepts labels but lacks a non-empty `repo` or `stack` label |

A violation reads `NAM-5: server bad has "Worker"; ...`: the clause first, so a
reader can look it up in [`docs/index.md`](../../docs/index.md).

## What the checks decide

- **Server names (NAM-5).** The name is lower-case role words joined by hyphens,
  then a number with no leading zero: `worker1` and `mail-relay12` pass;
  `worker`, `Worker1`, `worker01` and `web-1` do not. Only the types in
  `SERVER_TYPES` are read (`hcloud:index/server:Server` today).
- **Owner labels (NAM-6).** A resource is labellable when its type is in
  `LABELLABLE_TYPES` (the Hetzner Cloud types that take labels) or when its
  inputs carry a `labels` property. One violation is reported per missing label.
  A resource of another type that takes labels but is never given any is not
  seen, because a preview cannot ask a provider what a type accepts; add the type
  to `LABELLABLE_TYPES` when a fleet starts using one.
- **Unknown values.** A name or label that is only known after apply is not
  guessed at. The policy SDK defers the policy for that resource.

A finding has the one shape every branchLeft gate emits, `{clause, file, line,
level, message}`. A preview has no source position, so `file` is the resource
URN and `line` is `0`.

## Each policy is proven by a violating program (PUL-13)

`src/selfTest.ts` holds, for every policy, a violating program (resources the
policy must refuse) and a clean one (resources it must pass). `runSelfTest()`
fails when a policy has no violating program, when one lets its violating program
through, and when one refuses its clean program. The unit tests run it, so adding
a policy to `STANDARDS_POLICIES` without a fixture turns the run red.

This stands in for a violating `pulumi preview` of a real program. That
preview is run from a consumer repo, not from here.

## Adopting it in a consumer repo

The pack is a directory `pulumi preview` loads with `--policy-pack`. Its
`PulumiPolicy.yaml` and `main` (`dist/index.js`) are what the engine reads.

1. Pin the standards release the repo already pins for its other gates, and
   build the pack from that tag in the preview workflow, before `pulumi preview`:

   ```yaml
   - name: Build the policy pack at the pinned standards tag
     run: |
       git clone --depth 1 --branch v0.9.0 https://github.com/branchLeft/standards.git "$RUNNER_TEMP/standards"
       cd "$RUNNER_TEMP/standards"
       pnpm install --frozen-lockfile --filter "@branchleft/pulumi-policy-pack..."
       pnpm --filter "@branchleft/pulumi-policy-pack" build
   - name: Preview
     run: pulumi preview --policy-pack "$RUNNER_TEMP/standards/policy-packs/pulumi" --policy-pack-config .pulumi/policy-pack-config.json
   ```

2. Start in advisory mode, so the first preview reports what a consumer would
   fail without failing it. Commit `.pulumi/policy-pack-config.json`:

   ```json
   {
     "nam-5-host-named-by-role": { "enforcementLevel": "advisory" },
     "nam-6-owner-labels": { "enforcementLevel": "advisory" }
   }
   ```

3. Fix what the advisory run names, then delete the config file. The pack's own
   default is `mandatory`, so with no config a violation fails the preview.

4. Add the `repo` and `stack` labels to every labellable resource, and rename
   servers to `<role><n>`. Renaming a server replaces it on most providers; plan
   that change before turning enforcement on.

The tag in step 1 is an example; use the tag the repo's standards workflow pins.

## Running it here

```bash
pnpm build
pnpm exec vitest --run policy-packs/pulumi
```

This is a pack, not a published package: it sits beside `packages/`, outside
the lockstep release of the four shared-config packages, and a consumer takes it
from a standards tag as above. Publishing it is a separate, later decision.

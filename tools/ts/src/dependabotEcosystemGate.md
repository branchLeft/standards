# dependabotEcosystemGate.ts

For people maintaining or extending this gate.

The ecosystem table is fixed, not read from `tools/thresholds.tsv` — unlike a
config filename, Dependabot's ecosystem vocabulary is not something a repo
gets to invent, so there is nothing legitimate to override. Only the
dependabot file's own path is configurable (`DEP-8 dependabot_config_file`),
the same shape `pythonConfigGate.ts` uses for its config filenames.

A repo with no file matching any rule reports nothing: DEP-8 has nothing to
say about a repo with no dependency manifest of any kind.

`docker` and `docker-compose` share one ecosystem value on purpose — see the
comment on `ECOSYSTEM_RULES`. A repo that already lists `docker` in
`dependabot.yml` satisfies both a Dockerfile and a Compose file finding.

## Fixture directories

DEP-8 asks for Dependabot on what a repo "uses". A manifest or lockfile inside
a directory named `fixtures` is test input that a self-test feeds to a tool; it
is never installed or built, so a bump to it proves nothing and a Dependabot
entry for it only raises noise. The gate therefore skips a tracked path that
has a `fixtures` directory segment and either starts with `.github/` or sits
under a `test`, `tests`, `__tests__`, `spec`, `specs` or `e2e` directory
(`isFixturePath`). The rule is by path shape, never per repo: a `fixtures`
directory at the repo root or under `src/` still counts, and a lockfile outside
any fixtures directory is always required. A repo that wants a real fixture
lockfile tracked lists it in its own `dependabot.yml`; that still satisfies the
gate.

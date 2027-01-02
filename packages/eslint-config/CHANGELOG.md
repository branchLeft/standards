# @branchleft/eslint-config

## 0.10.2

### Patch Changes

- 6f16cc9: Peer ranges now name only the majors this repo tests: vitest 5 for `@branchleft/vitest-config`, eslint 10 for `@branchleft/eslint-config`.

## 0.10.1

### Patch Changes

- 37a00db: Bump the lint dependencies: eslint-plugin-jsdoc 65.8.0, eslint-plugin-unicorn 81.0.1, globals 17.15.0, typescript-eslint 8.75.0 and eslint-config-prettier 10.2.0. TypeScript stays at 5.9.3, since typescript-eslint does not yet support TypeScript 7.
- 3bfb22c: The workflow gate (check-workflows) and the raw-SQL gate (check-raw-sql) now run in seconds instead of minutes on large repositories. On ghost-platform, check-workflows went from about 192 seconds to 8 seconds and check-raw-sql from 78 seconds to 5 seconds.

  Under the C locale every finding, exemption and exit code is unchanged. Under a UTF-8 locale a run line with an invalid byte and a mutating command (such as --write) can add one CI-4 finding. Two gaps existed before and remain: accented file names are skipped by the raw-SQL gate, and under a UTF-8 locale an invalid byte can hide some workflow findings.

- ceec3e7: New standards gate (REPO-15): every file under .github/actions/ and .github/scripts/, and every workflow that is not ordinary (one that names a secret or an environment, lacks a top-level read-only permissions block, triggers on pull_request_target or workflow_run, calls an unlisted reusable workflow or runs the standards gates), must have an owner in CODEOWNERS. It fails regardless of .standards.mode. A repository moving its pin to this release needs an owner line for each file the gate names.

## 0.10.0

### Minor Changes

- b9e731b: Moving to this release changes what a repository meets.

  - **Inline exemption markers (STD-005):** a pull request that adds a line with an inline exemption marker, such as a lint or type suppression comment, now fails the standards gates. Remove the marker, or have the owner add a `.standardsignore` entry for the file. Markers already on the main branch do not fail a branch that leaves them alone.
  - **Workflow approval (REPO-14):** on a repository the standards manage, workflows can no longer approve pull requests. A workflow that opens a pull request needs an app token, not the default token.
  - **Lint config:** `@branchleft/eslint-config` moves to newer typescript-eslint, eslint-plugin-jsdoc and eslint-config-prettier, and needs `eslint-plugin-sonarjs` 4.2.3 installed as a devDependency. Install that version and run lint once after the bump. A new finding must be fixed, not suppressed.

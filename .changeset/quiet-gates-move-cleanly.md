---
'@branchleft/eslint-config': minor
'@branchleft/prettier-config': minor
'@branchleft/tsconfig': minor
'@branchleft/vitest-config': minor
---

Moving to this release changes what a repository meets.

- **Inline exemption markers (STD-005):** a pull request that adds a line with an inline exemption marker, such as a lint or type suppression comment, now fails the standards gates. Remove the marker, or have the owner add a `.standardsignore` entry for the file. Markers already on the main branch do not fail a branch that leaves them alone.
- **Workflow approval (REPO-14):** on a repository the standards manage, workflows can no longer approve pull requests. A workflow that opens a pull request needs an app token, not the default token.
- **Lint config:** `@branchleft/eslint-config` moves to newer typescript-eslint, eslint-plugin-jsdoc and eslint-config-prettier, and needs `eslint-plugin-sonarjs` 4.2.3 installed as a devDependency. Install that version and run lint once after the bump. A new finding must be fixed, not suppressed.

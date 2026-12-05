# check_release_wiring.py

Asserts that `.github/workflows/release.yml` opens the release pull request with the dedicated release App token, and that nothing else can hold that token. It reads workflow text only; it cannot mint a token, push or run a workflow. Whole-line comments are ignored, so a rule written only in a comment does not count.

It requires:

- the job that mints the token runs in the `release-pr` environment (the one limited to `main`);
- every `actions/checkout` step sets `persist-credentials: false`;
- `actions/create-github-app-token` is pinned to a 40-character commit SHA with a `# vX.Y.Z` comment;
- the minted token is read only by a `git push` step and a `gh pr` step, both after the mint step, and neither runs repository code (`pnpm`, `node`, `python`, `./script` and the like);
- the token is not set at the workflow or job level, and the App private key is read only by the mint step;
- at least one push step and one `gh pr` step use the token, so the wiring cannot go dead unseen.

`--self-test` runs the check on the real `release.yml` (green) and then on a copy broken twenty-two ways, each of which must go red for the expected reason: no, another or a commented environment; `persist-credentials` missing, true or commented; the token read by the version, install or checkout step before it exists, by a later plain step or third-party action, or at job or workflow level; repository code in the push step; the private key read by another step; the push or `gh pr` step no longer using the token; the action pinned to a tag, a branch or a short SHA, or with no version comment; and the mint step removed. A mutation that changes nothing fails the self-test, so a sabotage that stops matching cannot report a pass.

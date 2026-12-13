# check_release_wiring.py

Asserts that `.github/workflows/release.yml` opens the release pull request with the dedicated release App token, and that nothing else can hold that token. It is a line parser over the workflow text, not a YAML parse, and it fails closed: a line, expression or shell construct it cannot read is reported, never skipped. It cannot mint a token, push or run a workflow. Whole-line comments are ignored, so a rule written only in a comment does not count.

It requires:

- the job that mints the token runs in the `release-pr` environment (the one limited to `main`);
- every `actions/checkout` step sets `persist-credentials: false`;
- `actions/create-github-app-token` is pinned to a 40-character commit SHA with a `# vX.Y.Z` comment;
- the minted token is read only by a step that runs `python3 tools/release_commit.py` (the one program that writes the release branch, through the Git Data API, so GitHub signs the commit) and a `gh pr` step, after the mint step. A step counts as reading it through `steps.<id>`, `steps['<id>']`, any case, `toJSON(steps)`, a computed `steps[...]` index or any `needs` expression;
- a step that reads the token runs only `git` (the subcommands status, checkout, switch, add, commit, push, diff and rev-parse, with `-c` limited to `user.name` and `user.email`), `gh pr`, `python3 tools/release_commit.py` (that exact path; its arguments are not read), and `echo`, `printf`, `exit`, `true`, `set`, `test`, `[` and `if/then/else/fi`. Each statement's first word, and every `$( )` inside, is read against that allow-list; backticks, here-documents and lines shlex cannot read are refused. Anything else is refused, whatever interpreter it is;
- no step in the release job runs `git commit` or `git push`, so a local commit, which GitHub does not sign and the ruleset refuses, never writes the release branch;
- the token is not set at the workflow or job level, and the App private key (by name, by computed index or through `toJSON(secrets)`) is read only by the mint step;
- at least one release-commit step and one `gh pr` step use the token, so the wiring cannot go dead unseen.

`--self-test` runs the check on the real `release.yml` (green) and then on copies broken in each of these ways, every one of which must go red for the expected reason. The shapes are: no, another or a commented environment; `persist-credentials` missing, true or commented; the token read before it exists, by a later plain step, by a third-party action, or at job or workflow level, in each spelling above; the private key at workflow level, at job level or in the release step; each interpreter and shell escape in the release step; a local `git commit` or `git push` in the release step or in a step that holds no token; the release or `gh pr` step no longer using the token; the action pinned to a tag, a branch or a short SHA, or with no version comment; and the mint step removed. A mutation that changes nothing fails the self-test, so a sabotage that stops matching cannot report a pass.

Each of the sixteen rules is also named in code and switched off in turn. The self-test fails if switching any one off leaves it green, so a rule that no sabotage holds cannot stay in the check.

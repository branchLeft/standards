# guardrails

A small tripwire for agent sessions: a Claude Code `PreToolUse` hook, `tripwire.py`, and the rule table it reads, `rules.json`. This directory holds the code and its tests. Nothing here runs in a session until a separate change points a settings file at an installed copy.

## What a tripwire is, and is not

A tripwire catches an honest mistake early and tells the agent the right route. It reads one raw command string (or, for the file tools, one file path), matches it against a regular expression, and refuses with a message that holds the route to take instead.

It is **not** a barrier, and it is allowed to be passed by rephrasing. It does not parse shell, follow quoting, wrappers, aliases or encodings, or look inside `bash -c`, `eval` or an interpreter. Chasing those is how a guard grows to thousands of lines and still leaks. The authority is a permission the session does not hold; natural language, a refusal message included, is never the authority.

Two small pieces of reading are done, because without them honest text is refused. Before matching a Bash command, heredoc bodies and the quoted text of `-m`, `--message`, `--body`, `-b` and `--title` are dropped, so a commit message or pull request body that mentions `pulumi up` is not a command. And a command rule is anchored with `{start}` (the start of the text, or after `;`, `&`, `|`, `(`, a backtick or a newline), so `echo "sudo"` is not `sudo`.

The stripping has limits, and the principle is that when it is unsure whether text is a message or a command, it treats it as a command, because a false refusal names the route and a miss does not:

- A double-quoted argument holding `$(` or a backtick is not stripped, since the shell runs what is inside. A single-quoted argument is stripped, since the shell does not.
- A heredoc body is kept when its opener line names `bash`, `sh`, `zsh`, `dash`, `ksh`, `eval`, `source` or `graphql` (including after a pipe on that line), since a shell runs it, or `gh api graphql` sends it as the request. A file name such as `run.sh` does not count. A body fed to anything else, such as `python3 -`, is stripped, and a command in it passes.
- A heredoc with an unquoted delimiter (`<<EOF`) is kept when its body holds `$(` or a backtick, since the shell expands those. The cure is to quote the delimiter (`<<'EOF'`), and a refusal that sees an unquoted delimiter says so.
- A `<<` inside quotes or in `$((1<<2))` opens no heredoc. A heredoc with no closing line is not stripped.
- Any other quoting or shell form is not understood, and passes by design: `bash -c "..."`, a command built in an interpreter, an interpreter heredoc (`python3`, `perl`, `node`), a shell the list does not name (`. /dev/stdin`, `rbash`, `fish`), a here-string (`<<<`), and an opener inside a comment or a multi-line quote.

Known gaps, left out because no pattern can be both cheap and precise: a bare `git push --force` pushes the current branch, which the command does not name, so the default-branch rule cannot tell it from a push of a feature branch; the pre-push shim and the rulesets stand behind it. A secret read through an interpreter, a symlink with an innocent name, or a variable that expands to a credential path also passes.

## The four layers

1. **Barriers** are permissions the session does not hold: repository rulesets, App token scopes, a root-owned wrapper. They are the only layer that stops anything.
2. **Tripwires** (this directory) turn a likely mistake into a refusal that names the correct route, so the agent loses one turn instead of an hour.
3. **Context** is what the session is told up front: instructions, skills and briefs. It lowers how often a tripwire fires.
4. **The ledger** is a nightly check of what actually happened. It finds what passed the tripwires, and each finding is fixed at the credential or the barrier, never by making a rule cleverer.

Every rule in the table names the barrier behind it, or says plainly `none yet:` and what makes the action possible. A `none yet` is a finding to fix at the credential.

## Adding a rule

A rule is one object in `rules.json`:

| Field         | Meaning                                                                                                                                                     |
| ------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `id`          | Short kebab-case name; it is what the fire log counts.                                                                                                      |
| `tools`       | `Bash` (matched against the command), or `Write`, `Edit`, `MultiEdit`, `Read` (matched against the file path).                                              |
| `pattern`     | One regular expression, searched in the raw text. Fragments named in the table header (`{start}`, `{cred}`) are expanded. Bound open-ended runs, `{0,300}`. |
| `unless`      | Optional. One expression that clears the match, such as `--help` or `--dry-run`.                                                                            |
| `message`     | What was refused in one sentence, then `Route:` and the concrete command or step. Under 400 characters.                                                     |
| `barrier`     | The real barrier behind the rule, or `none yet: <what makes it possible>`.                                                                                  |
| `class`       | One of `route-lesson`, `irreversible`, `live-system`, `secret`, `self-modification`.                                                                        |
| `enabled`     | Optional, default true. Set false to switch a rule off without deleting it (the merge rule does this when its route changes).                               |
| `worktree_ok` | Optional, file tools only. A path inside a linked worktree is not refused.                                                                                  |

Anchor a command rule with `{start}`. Then add to `tests/test_tripwire.py` a refused example and an allowed near-miss, add the command to `tests/corpus/must-refuse.txt`, and run the tests. The table is validated on load, and the tests fail on a rule with no example.

Leave a thing out rather than make a pattern clever. Not covered, on purpose: command shape, package-manager hygiene, bookkeeping, and `git commit` while on the default branch, which cannot be seen from the command alone and stays with the pre-push shim and the repository rulesets.

## The corpus

`tests/corpus/must-pass.txt` holds ordinary commands and paths that must never be refused; `tests/corpus/must-refuse.txt` holds plainly spelt dangerous ones, each naming the rule that must refuse it. Both are run on every test run, and the counts are printed, so the false-refusal rate is a number in CI. A refusal an agent reports as wrong becomes a line in `must-pass.txt` first, then a narrower pattern.

## Editing the guarded files

`self-mod-files` refuses a Write, Edit or MultiEdit of a settings file that wires hooks, or of `.git/hooks`, in a **main checkout**, and of the installed guardrails directory and the user-level settings anywhere. It does not refuse the same file in a **linked worktree**, so an agent can build the pull request that changes it. The test is on the real path (symlinks resolved): the nearest `.git` above the file is a directory for a main checkout and a file for a worktree. No home path is written down. Bash commands that write a guarded path are refused wherever they run; use the Edit tool in a worktree instead.

## The budget, and why

`tripwire.py` is at most 250 lines including its docstring (a test also asks for headroom, 240), and `prose.py`, which reads quoted text and heredocs, at most 80, the table at most 30 rules, standard library only, no shell tokenising, no recursion into other commands, Python 3.9. A test holds each limit. The limits are the design: a guard that tries to be completely sabotage-proof grows without end. A limit that fails the build forces the question "is this a barrier?" before a rule is added. A further test holds speed: a 200,000-character token, 10,000 newlines and other hostile text must each be answered within a second.

## Fail open, loudly

If the payload is unreadable, or the table is missing, unreadable or invalid, nothing was checked. The program then allows the call, prints one line on stderr, and exits 1, which the harness reports as a non-blocking hook error. It never exits 2, which would block every tool call. The reasoning: a tripwire that crashed must not stop all work, but a corrupt table must not look like a clean run. A missing `prose.py` is the same: a Bash call fails open with the same one line. A log that cannot be written is silent and changes nothing else.

Not verified: whether the agent, and not only the user, sees that stderr line. Until that is measured, treat the line as visible to the user's transcript only.

## Protocol

The `PreToolUse` JSON arrives on stdin. A refusal is `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": ...}}` on stdout with exit 0; an allow is an empty stdout with exit 0. This is the shape the existing dispatcher uses.

## What the later wiring must contain

This directory wires nothing. The settings change that does must have:

- a `PreToolUse` matcher of `Bash|Write|Edit|MultiEdit|Read`, so the file rules run (a matcher of `Bash` alone never runs them);
- the command in the form `/usr/bin/python3 <installed>/tripwire.py || exit 1`, where `<installed>` is the root-owned install. The `|| exit 1` is load-bearing: Python exits 2 when it cannot open its script, and exit 2 blocks the tool call, so `|| exit 1` keeps that failure non-blocking;
- a timeout, so a slow call fails open instead of hanging the session.

## Fire log

Set `BRANCHLEFT_HOOK_FIRES_FILE` to a file path to append one JSON row per refusal, with the same fields as the existing fire log (`ts`, `key`, `module`, `verdict`, `rule`, `how`, `cmd_sha256`, `cmd_len`, plus `class`, `tool`, `session_id`, `agent_id`). The row holds a digest and a length, never the command. Unset or empty turns it off.

## Packaging

`install/build_manifest.py --out DIR` copies the three run-time files (`tripwire.py`, `prose.py`, `rules.json`) into `DIR` and writes `DIR/MANIFEST.sha256` in `sha256sum` shape; `--check DIR` verifies a package. Installing the package into a root-owned directory, and pointing a settings file at it, are separate owner steps.

## Tests and the type check

```bash
python3 -I -m unittest discover -s guardrails/tests
```

The tests run in `tools/tests/run.sh` (`pnpm selftest`), and the suite includes `mypy --strict --disallow-any-explicit` over the code and the tests. CI installs mypy from `typecheck-requirements.txt` (hash-locked) and points the test at it with `GUARDRAILS_MYPY_PYTHON`; there the test fails rather than skips when mypy is missing. Locally, with no mypy, it skips and says so. This mypy cannot target Python 3.9, so it checks as 3.10; the 3.9 syntax floor is held by parsing the program with `feature_version=(3, 9)` and by running the suite on `/usr/bin/python3`.

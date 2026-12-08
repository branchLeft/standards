# guardrails

A small tripwire for agent sessions: a Claude Code `PreToolUse` hook, `tripwire.py`, and the rule table it reads, `rules.json`. This directory only holds the code and its tests. Nothing here is wired into a session until a separate change points a settings file at an installed copy.

## What a tripwire is, and is not

A tripwire catches an honest mistake early and tells the agent the right route. It reads one raw command string (or, for Write and Edit, one file path), matches it against a regular expression, and refuses with a message that holds the route to take instead.

It is **not** a barrier, and it is allowed to be passed by rephrasing. It does not parse shell, follow quoting, wrappers, aliases or encodings, or look inside `bash -c`, `eval` or an interpreter. Chasing those is how a guard grows to thousands of lines and still leaks. The authority is a permission the session does not hold; natural language, a refusal message included, is never the authority.

## The four layers

1. **Barriers** are permissions the session does not hold: repository rulesets, App token scopes, a root-owned wrapper. They are the only layer that stops anything.
2. **Tripwires** (this directory) turn a likely mistake into a refusal that names the correct route, so the agent loses one turn instead of an hour.
3. **Context** is what the session is told up front: instructions, skills and briefs. It lowers how often a tripwire fires.
4. **The ledger** is a nightly check of what actually happened. It finds what passed the tripwires, and each finding is fixed at the credential or the barrier, never by making a rule cleverer.

Every rule in the table names the barrier behind it, or says plainly `none yet:` and what makes the action possible. A `none yet` is a finding to fix at the credential.

## Adding a rule

A rule is one object in `rules.json`:

| Field     | Meaning                                                                                                                       |
| --------- | ----------------------------------------------------------------------------------------------------------------------------- |
| `id`      | Short kebab-case name; it is what the fire log counts.                                                                        |
| `tools`   | `Bash` (matched against the command), or `Write`, `Edit`, `MultiEdit` (matched against the file path).                        |
| `pattern` | One regular expression, searched in the raw text. Fragments named in the table header (`{start}`, `{cred}`) are expanded.     |
| `unless`  | Optional. One expression that clears the match, such as `--help` or `--dry-run`.                                              |
| `message` | What was refused in one sentence, then `Route:` and the concrete command or step. Under 400 characters.                       |
| `barrier` | The real barrier behind the rule, or `none yet: <what makes it possible>`.                                                    |
| `class`   | One of `route-lesson`, `irreversible`, `live-system`, `secret`, `self-modification`.                                          |
| `enabled` | Optional, default true. Set false to switch a rule off without deleting it (the merge rule does this when its route changes). |

Anchor a command rule with `{start}` so that text which only mentions a command (an `echo`, a commit message) is not refused. Then add to `tests/test_tripwire.py` at least one refused example and one allowed near-miss, and run the tests. The table is validated on load, and the tests fail on a rule with no example.

Leave a thing out rather than make a pattern clever. Not covered, on purpose: command shape, package-manager hygiene, bookkeeping, and `git commit` while on the default branch, which cannot be seen from the command alone and stays with the pre-push shim and the repository rulesets.

## The budget, and why

`tripwire.py` is at most 250 lines including its docstring, the table at most 30 rules, standard library only, no shell tokenising, no recursion into other commands, Python 3.9. A test holds each limit. The limits are the design: the previous guards tried to be completely sabotage-proof and grew past eleven thousand lines. A limit that fails the build forces the question "is this a barrier?" before a rule is added.

## Fail open, loudly

If the payload is unreadable, or the table is missing, unreadable or invalid, nothing was checked. The program then allows the call, prints one line on stderr, and exits 1, which the harness reports as a non-blocking hook error. It never exits 2, which would block every tool call. The reasoning: a tripwire that crashed must not stop all work, but a corrupt table must not look like a clean run. A log that cannot be written is silent and changes nothing else.

## Fire log

Set `BRANCHLEFT_HOOK_FIRES_FILE` to a file path to append one JSON row per refusal, with the same fields as the existing fire log (`ts`, `key`, `module`, `verdict`, `rule`, `how`, `cmd_sha256`, `cmd_len`, plus `class`, `tool`, `session_id`, `agent_id`). The row holds a digest and a length, never the command. Unset or empty turns it off.

## Packaging

`install/build_manifest.py --out DIR` copies the two run-time files into `DIR` and writes `DIR/MANIFEST.sha256` in `sha256sum` shape; `--check DIR` verifies a package. Installing the package into a root-owned directory, and pointing a settings file at it, are separate owner steps.

## Tests

```bash
python3 -I -m unittest discover -s guardrails/tests
python3 -m mypy --strict --disallow-any-explicit --python-version 3.10 guardrails/tripwire.py
```

The tests run in `tools/tests/run.sh` (`pnpm selftest`). The mypy test inside them runs where mypy is installed and is skipped, with its reason, where it is not.

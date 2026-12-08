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
- the command in the form `<interpreter> -I -B <installed>/tripwire.py || exit 1`, where `<interpreter>` is the real path `install.py plan` printed (never a symbolic link to it: the installer refuses a link, and a link in the hook's command could be repointed) and `<installed>` is the root-owned install. The `|| exit 1` is load-bearing: Python exits 2 when it cannot open its script, and exit 2 blocks the tool call, so `|| exit 1` keeps that failure non-blocking;
- a timeout, so a slow call fails open instead of hanging the session.

The whole line, with the observe mode and the fire log a soak wants (drop `BRANCHLEFT_TRIPWIRE_MODE=observe` to enforce):

```json
{
  "matcher": "Bash|Write|Edit|MultiEdit|Read",
  "hooks": [
    {
      "type": "command",
      "command": "BRANCHLEFT_TRIPWIRE_MODE=observe BRANCHLEFT_HOOK_FIRES_FILE=\"$CLAUDE_PROJECT_DIR/.claude/.hook-fires.jsonl\" /Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3.9 -I -B /usr/local/libexec/branchleft-guardrails/tripwire.py || exit 1",
      "timeout": 10
    }
  ]
}
```

## Modes and the log

`BRANCHLEFT_TRIPWIRE_MODE` is read from the hook command's environment on every call.

- Unset or `enforce`: a matched rule denies the call (the protocol above). This is the default.
- `observe`: a matched rule is logged and the call is allowed, with empty stdout and exit 0, so a tripwire can run beside another hook and be compared without blocking anything.
- Any other value, an empty one included, is a mistake in the wiring: the program allows the call, prints the one stderr line from "Fail open, loudly", and exits 1. A typo therefore never looks like a clean run. This is deliberate and stays: an unknown mode could be read as either enforce or observe, and a guess in either direction is worse than failing open loudly. The cost is that anyone who can set a hook command's environment can switch the tripwire off by setting a bad value; the same hand could remove the hook, so the mode adds no new reach, and the hook command lives in a settings file the wiring change owns.

Set `BRANCHLEFT_HOOK_FIRES_FILE` to a file path to append one JSON row per match, with the same fields as the existing fire log (`ts`, `key`, `module`, `verdict`, `rule`, `how`, `cmd_sha256`, `cmd_len`, plus `class`, `tool`, `session_id`, `agent_id`). In observe mode the row is the same and adds `"mode": "observe"`; its `verdict` still says what enforce would have done. Unset or empty turns the log off.

Set `BRANCHLEFT_TRIPWIRE_LOG_ALLOWS=1` (exactly `1`) to also log each call that was allowed, as one row: `ts`, `key`, `module`, `how`, `tool`, `cmd_sha256`, `cmd_len`, `allowed: true`, the session and agent ids, and `mode` in observe mode. Off by default. A call with nothing to read (a tool the rules do not cover, an empty path) logs no row. Joined on `cmd_sha256`, the two row kinds let a soak compare this hook with another on the same calls.

Neither kind of row ever holds the command, the path or any file content: only the first 12 hex digits of its sha256 and its length. A command line that carries a token is not written to the log. The digest is a join key, not a secret: it is unsalted, so anyone who can read the log can test a guess for a short or predictable command against it offline. Keep the log as private as the commands themselves, and do not rely on the digest to hide a short command.

## Packaging

`install/build_manifest.py --out DIR` copies the three run-time files (`tripwire.py`, `prose.py`, `rules.json`) into `DIR` and writes `DIR/MANIFEST.sha256` in `sha256sum` shape; `--check DIR` verifies a package. `install/install.py` (below) builds the same manifest itself and installs it.

## Install

`install/install.py` puts the three files and their `MANIFEST.sha256` into `/usr/local/libexec/branchleft-guardrails`, owned by root, directory `0755`, files `0644`, and nothing else in the folder. It is one file of standard-library Python 3.9 that imports nothing from the checkout, because root runs it. It changes no settings file: until a separate change points one at the install, no session reads it.

Run it with the Command Line Tools Python, by its real path, as `<interpreter> -I -B install.py <command>`; it refuses to start without `-I` (no environment variables, no user site, no working-directory imports) and without `-B` (no bytecode written beside its source). `/usr/bin/python3` is not used: on a Mac it resolves into Xcode.app, which the session user owns, so that user could rewrite the interpreter's standard library under a root-owned tripwire. The installer refuses, with the path named, if the interpreter it would record, or any directory above it, or any file under its prefix, is owned by anyone but root or writable by anyone but root (a group-writable entry counts unless the group is `wheel`, the person who ran `sudo` is not in it, and its only member is root: macOS ships `/Library/Developer` and `/Library/Developer/CommandLineTools` as `root:wheel` mode `0775`, and root's own groups never count as the person's; a group-writable entry in any other group, such as `admin`, is refused, and so is any entry that is writable by everyone or not owned by root). It also refuses an interpreter path that is, or passes through, a symbolic link, because a link can be pointed elsewhere after the check and the hook would follow it. It records nothing on disk: `plan`, `apply` and `verify` pick the same interpreter by the same rule, and the wiring line above must name the real path `plan` prints, never a link to it.

Root never runs or reads anything in place from the checkout. The checkout is writable by the session user, so a check on a file there followed by running that file is a race the user can win: a swapper that renames a different file over the checked one between the digest check and the start of Python was measured to win about one try in four. The procedure below therefore makes, inside the same root shell, a folder only root can reach, copies the installer and the package files into it, checks the digests of the copies, and runs the copy. A swap after the copy changes nothing root uses. The installer enforces this itself: as root, `apply` and `rollback` refuse unless the installer file, every folder above it, the `--source` folder and each file in it are root's alone, so the old form (run `install.py` from the checkout) is refused with the offending path named.

1. `plan` (no privileges) reads the checkout it sits in, prints the interpreter and why, the destination, the commit the checkout names (its own claim), each file with its sha256, the manifest's sha256 and the installer's own sha256, and what ownership and modes it will set. It changes nothing. Compare the digests with the ones published with the commit you pinned; the pinned commit and the digests are what make the install the code that was reviewed.
2. `apply`, as root, in one line (the owner's card carries it with the values filled in):

   ```bash
   sudo /bin/sh -c 'c=$1 && py=$2 && sums=$3 && shift 3 && t=$(/usr/bin/mktemp -d /private/var/root/branchleft-guardrails-install.XXXXXX) && trap "/bin/rm -rf $t" EXIT INT TERM HUP && /bin/mkdir $t/install && /bin/cp $c/tripwire.py $c/prose.py $c/rules.json $t/ && /bin/cp $c/install/install.py $t/install/ && cd $t && printf "%s\n" "$sums" | /usr/bin/shasum -a 256 -c - && "$py" -I -B $t/install/install.py "$@" --source $t' sh <checkout>/guardrails <interpreter> "$(printf '%s  %s\n' <sha256> tripwire.py <sha256> prose.py <sha256> rules.json <sha256> install/install.py)" apply --expect-manifest-sha256 <the manifest sha256 from plan>
   ```

   Each clause, in order: `mktemp -d` under `/private/var/root` makes a folder inside root's home, which is `root:wheel` mode `0700`, so no other user can reach the folder or anything in it (`/tmp` and the checkout are not root-only, so they would not do); `trap` removes it however the shell ends; the two `cp` commands copy the installer and the three package files into it, after which a swap in the checkout cannot reach them; `shasum -a 256 -c` checks the digests of the copies against the digests you were given, and stops the chain on any mismatch; the last command runs the copy with `-I -B`, handing it the copied folder as `--source`. `apply` then runs as root and refuses unless the manifest of the files it reads from that folder has the digest you gave with `--expect-manifest-sha256` (a second, independent binding), reads each file once through a descriptor that refuses links, devices and FIFOs, and refuses if any existing component of the destination path is a link, is not owned by root, or is writable by anyone else. It writes the files into a root-owned directory beside the destination, checks owners, modes, names and digests there, and only then renames it into place. A copy that fails the check is never installed. An install already there becomes `<dest>.previous`, replacing an older one.

3. `verify` (no privileges) checks the installed folder: owners and modes, exactly the expected names (a `__pycache__` or any other stray fails), the digests against the installed manifest, the interpreter, and then runs three probes through the installed tripwire with that interpreter in the exact `PreToolUse` JSON shape. It prints `REFUSED` for a command the tripwire must refuse, `ALLOWED` for an ordinary one, and `ALLOWED` for the refused one again with observe mode set, and exits 0 only if all hold. Run as a user other than root, it also tries to open `rules.json` for writing and expects permission denied.
4. `rollback` (root) takes the same form, copying and checking only the installer (one digest line, `install/install.py`) and ending in `rollback` with no `--source`. It first runs the installer's own checks on `<dest>.previous` (a real directory owned by `root:wheel`, mode `0755`, exactly the expected names, owners and modes, digests equal to its manifest) and refuses, changing nothing, if any fails, because a folder anyone planted there would otherwise be put under the hook. If it passes, it is swapped in (in one step where the system can) and the replaced install is removed. With no `.previous` it removes the install. A session wired to a missing folder prints one error line per checked call and runs unchecked, because the hook exits 1, which does not block; a restored folder is read as normal.

To update, run the same steps from a checkout at the new commit: `plan`, then `apply` with the new manifest digest. `apply` over an existing install exchanges the staged and installed directories in one atomic step (`renamex_np`, on macOS), so no call ever finds no folder, and then moves the old install to `<dest>.previous`; `apply` prints `swap:` and which it did. A system without that call renames twice (the old install aside, the new one in), and for an instant a call finds no folder and runs unchecked; if the second rename fails the first is undone. A plain `rename` cannot replace a non-empty directory, which is why the exchange exists; a symlink swap was not used because a link in the hook's path would have to be followed by every ownership check. An `apply` that was killed can leave a `.branchleft-guardrails-staging-*` folder beside the destination; it is not read by anything, and removing it is safe.

What this leaves open, stated plainly. The race on the checkout is closed: what root runs and reads is a copy that only root can reach, and the digests are checked on the copy, so there is no window between the check and the use. The copy is made by `cp` reading the checkout once; a swap during that read can only make the copy differ from the card's digests, which stops the chain. What is not closed is trust in the digests themselves: they must come from the pinned commit's published values, not from `plan` run in a checkout you have not reviewed. A user who can already run code as root through a different route is outside this. A FIFO planted in the checkout can make that one `cp` wait, which costs the owner a cancelled command and nothing else. `--self-test` installs into a temporary directory, with the current user standing in for root, and shows that a changed file, a stray folder and a writable file are each reported; sudo is never called.

## Tests and the type check

```bash
python3 -I -m unittest discover -s guardrails/tests
```

The tests run in `tools/tests/run.sh` (`pnpm selftest`), and the suite includes `mypy --strict --disallow-any-explicit` over the code and the tests. CI installs mypy from `typecheck-requirements.txt` (hash-locked) and points the test at it with `GUARDRAILS_MYPY_PYTHON`; there the test fails rather than skips when mypy is missing. Locally, with no mypy, it skips and says so. This mypy cannot target Python 3.9, so it checks as 3.10; the 3.9 syntax floor is held by parsing the program with `feature_version=(3, 9)` and by running the suite on `/usr/bin/python3`.

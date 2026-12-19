# guardrails

A small tripwire for agent sessions: a Claude Code `PreToolUse` hook, `tripwire.py`, and the rule table it reads, `rules.json`. This directory holds the code and its tests, and the package that installs it root-owned together with the rtk program and the managed settings file that wires both (see "Install"). A session runs the tripwire only from that installed copy.

## What a tripwire is, and is not

A tripwire catches an honest mistake early and tells the agent the right route. It reads one raw command string (or, for the file tools, one file path), matches it against a regular expression, and refuses with a message that holds the route to take instead.

It is **not** a barrier, and it is allowed to be passed by rephrasing. It does not parse shell, follow quoting, wrappers, aliases or encodings, or look inside `eval` or an interpreter. A shell's `-c` string is read, as described below. Chasing those is how a guard grows to thousands of lines and still leaks. The authority is a permission the session does not hold; natural language, a refusal message included, is never the authority.

Two small pieces of reading are done, because without them honest text is refused. A third: an `rtk` call at a command's start (`rtk git status`, `rtk run 'git status'`, `rtk proxy sh -c '...'`) is judged both as written and as the text it runs, and a refusal in either counts: `rtk run 'pulumi up'` is refused as `pulumi up`. `rtk read` and `rtk smart` are judged as `cat`, `rtk json` as `jq` and `rtk log` as `tail`; `rtk grep` and `rtk diff` as the bare `grep` and `diff` are, which the rules do not catch. `rtk` by a literal path (`/opt/homebrew/bin/rtk proxy ...`) is read like plain `rtk`; `rtk` through a variable is not read. An `rtk` call after an assignment or a wrapper word (`time`, `env`, `timeout`, `then`, `xargs` and the rest of the `{start}` words) is read, and so is one inside a shell's `-c` string. A shell's `-c` string (`sh`, `bash`, `zsh`, `ksh`, `su`, with any flag group that holds `c`, such as `-lc` or `-ic`) is also read as a command, and so is a shell inside it: the reading repeats three times, which covers a shell in a shell (the two quote characters alternate, so a deeper nesting needs escapes the reading does not follow). It is also read inside `{ ...; }` and `$( ... )`. Before matching a Bash command, heredoc bodies and the quoted text of `-m`, `--message`, `--body`, `-b` and `--title` are dropped, so a commit message or pull request body that mentions `pulumi up` is not a command. And a command rule is anchored with `{start}` (the start of the text, or after `;`, `&`, `|`, `(`, a backtick or a newline), so `echo "sudo"` is not `sudo`. `{start}` then steps over what commonly sits in front of a program: variable assignments, including a value that is a `$( ... )` (one level of nesting), a backtick, or a quoted string, so `GH_TOKEN=$(python3 .claude/hooks/agent_token.py token) git push origin main` is read as `git push origin main`; the words `then`, `do`, `else`, `elif`, `if`, `while`, `until`, `time`, `exec`, `nohup`, `command`, `builtin`, `!`, a `{` group opener, `env` (by name or path, with its flags), `timeout` (with `-k`/`-s` and a value, then a duration), `xargs` (with flags), `nice` (with `-n 5` or another flag) and `caffeinate` (with its flags); and a path to the program (`/usr/bin/ssh`). A `{` is a start word because `prose.py` already cuts the git credential helper's `{ echo password=$TOKEN; }` out of the text before any rule runs; the same echo in a function body (`g() { echo password=$TOKEN; }`) is read, and refused. A rule that ends on the end of a command (the `cp` onto an owner file, `skopeo copy` to a registry, a bare `env`) uses the shared `{end}` fragment, or its own tail, so that a redirect (`2>&1`, `> f`), a `#` comment or a backtick after it does not hide it. Global git flags before the verb (`git --no-pager push`, `git -C x -c k=v push`) are the shared `{gitg}`. The program name is the command's own: `ansible` and `ansible-playbook` are read by their bare name only, because the checkouts' virtualenv path is how a local run is typed. The shared `{gflags}` fragment lets up to four global flags (with their values) sit between a tool and its verb: `pulumi -C infra up`, `hcloud -c ctx server delete`, `docker --context x push`.

The stripping has limits, and the principle is that when it is unsure whether text is a message or a command, it treats it as a command, because a false refusal names the route and a miss does not:

- A double-quoted argument holding `$(` or a backtick is not stripped, since the shell runs what is inside. A single-quoted argument is stripped, since the shell does not.
- A heredoc body is kept when its opener line names `bash`, `sh`, `zsh`, `dash`, `ksh`, `eval`, `source` or `graphql` (including after a pipe on that line), since a shell runs it, or `gh api graphql` sends it as the request. A file name such as `run.sh` does not count. A body fed to anything else, such as `python3 -`, is stripped, and a command in it passes.
- A heredoc with an unquoted delimiter (`<<EOF`) is kept when its body holds `$(` or a backtick, since the shell expands those. The cure is to quote the delimiter (`<<'EOF'`), and a refusal that sees an unquoted delimiter says so.
- A `<<` inside quotes or in `$((1<<2))` opens no heredoc. A heredoc with no closing line is not stripped.
- Any other quoting or shell form is not understood, and passes by design: a `-c` string nested inside another quote, a command built in an interpreter, an interpreter heredoc (`python3`, `perl`, `node`), a shell the list does not name (`. /dev/stdin`, `rbash`, `fish`), a here-string (`<<<`), and an opener inside a comment or a multi-line quote.

Known gaps, left out because no pattern can be both cheap and precise: a bare `git push --force` pushes the current branch, which the command does not name, so the default-branch rule cannot tell it from a push of a feature branch; the pre-push shim and the rulesets stand behind it. A secret read through an interpreter, a symlink with an innocent name, or a variable that expands to a credential path also passes. The hooks-path key in `git-hook-bypass` matches in any letter case, because git ignores case there.

## The four layers

1. **Barriers** are permissions the session does not hold: repository rulesets, App token scopes, a root-owned wrapper. They are the only layer that stops anything.
2. **Tripwires** (this directory) turn a likely mistake into a refusal that names the correct route, so the agent loses one turn instead of an hour.
3. **Context** is what the session is told up front: instructions, skills and briefs. It lowers how often a tripwire fires.
4. **The ledger** is a nightly check of what actually happened. It finds what passed the tripwires, and each finding is fixed at the credential or the barrier, never by making a rule cleverer.

Every rule in the table names the barrier behind it, or says plainly `none yet:` and what makes the action possible. A `none yet` is a finding to fix at the credential.

## Adding a rule

A rule is one object in `rules.json`:

| Field         | Meaning                                                                                                                                                                                           |
| ------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `id`          | Short kebab-case name; it is what the fire log counts.                                                                                                                                            |
| `tools`       | `Bash` (matched against the command), or `Write`, `Edit`, `MultiEdit`, `Read` (matched against the file path).                                                                                    |
| `pattern`     | One regular expression, searched in the raw text. Fragments named in the table header (`{start}`, `{cred}`) are expanded. Bound open-ended runs, `{0,300}`.                                       |
| `unless`      | Optional. One expression that clears the match, such as `--help` or `--dry-run`.                                                                                                                  |
| `message`     | What was refused in one sentence, then `Route:` and the concrete command or step, then a last line `Instead: <exact command>` (or `Instead: none — <who opens this gate>`). Under 520 characters. |
| `barrier`     | The real barrier behind the rule, or `none yet: <what makes it possible>`.                                                                                                                        |
| `class`       | One of `route-lesson`, `irreversible`, `live-system`, `secret`, `self-modification`.                                                                                                              |
| `enabled`     | Optional, default true. Set false to switch a rule off without deleting it.                                                                                                                       |
| `worktree_ok` | Optional, file tools only. A path inside a linked worktree is not refused.                                                                                                                        |

Anchor a command rule with `{start}`. Then add to `tests/test_tripwire.py` a refused example and an allowed near-miss, add the command to `tests/corpus/must-refuse.txt`, and run the tests. The table is validated on load, and the tests fail on a rule with no example.

Merging is not refused, except with `--admin`: a plain `gh pr merge` is the route, and GitHub alone decides whether a pull request lands. `merge-admin` refuses `--admin` in any position, because that flag skips GitHub's own checks, and its refusal names the route.

Leave a thing out rather than make a pattern clever. Not covered, on purpose: command shape, package-manager hygiene, bookkeeping, and `git commit` while on the default branch, which cannot be seen from the command alone and stays with the pre-push shim and the repository rulesets.

## The corpus

`tests/corpus/must-pass.txt` holds ordinary commands and paths that must never be refused; `tests/corpus/must-refuse.txt` holds plainly spelt dangerous ones, each naming the rule that must refuse it. Both are run on every test run, and the counts are printed, so the false-refusal rate is a number in CI. A refusal an agent reports as wrong becomes a line in `must-pass.txt` first, then a narrower pattern.

## Editing the guarded files

`self-mod-files` refuses a Write, Edit or MultiEdit of a settings file that wires hooks, or of `.git/hooks`, in a **main checkout**, and of the installed guardrails directory and the user-level settings anywhere. It does not refuse the same file in a **linked worktree**, so an agent can build the pull request that changes it. The test is on the real path (symlinks resolved): the nearest `.git` above the file is a directory for a main checkout and a file for a worktree. No home path is written down. Bash commands that write a guarded path are refused wherever they run; use the Edit tool in a worktree instead. The owner-only files, `AUTHORISATIONS.md` (the owner's page) and `secret_run_grant.json` (the grant file), are refused in every checkout: a Write, Edit or MultiEdit of either, and a shell write to either (a redirect, `tee`, `sed -i`, `rm`, `mv`, `touch`, `chmod`, or `cp`, `install`, `ln`, `rsync` with it last). Reading either is fine. Route: put the exact change on a card for the owner, and they make it. Their names are the `ownerfile` fragment of `rules.json`, so the list of owner-only names is data. A `git checkout` or `git restore` of either file is not refused: it restores a committed version.

## The budget, and why

`tripwire.py` is at most 250 lines including its docstring (a test also asks for headroom, 240), and `prose.py`, which reads quoted text and heredocs, at most 80, the table at most 30 rules, standard library only, no shell tokenising, no recursion into other commands, Python 3.9. A test holds each limit. The limits are the design: a guard that tries to be completely sabotage-proof grows without end. A limit that fails the build forces the question "is this a barrier?" before a rule is added. A further test holds speed: a 200,000-character token, 10,000 newlines and other hostile text must each be answered within a second.

## Fail open, loudly

If the payload is unreadable, or the table is missing, unreadable or invalid, nothing was checked. The program then allows the call, prints one line on stderr, and exits 1, which the harness reports as a non-blocking hook error. It never exits 2, which would block every tool call. The reasoning: a tripwire that crashed must not stop all work, but a corrupt table must not look like a clean run. A missing `prose.py` is the same: a Bash call fails open with the same one line. A log that cannot be written is silent and changes nothing else.

Not verified: whether the agent, and not only the user, sees that stderr line. Until that is measured, treat the line as visible to the user's transcript only.

## Protocol

The `PreToolUse` JSON arrives on stdin. A refusal is `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": ...}}` on stdout with exit 0; an allow is an empty stdout with exit 0. This is the shape the existing dispatcher uses.

## What the wiring must contain

The managed settings file (`managed-settings.json`, below) is the wiring. Any settings file that wires the tripwire too must have:

- a `PreToolUse` matcher of `Bash|Write|Edit|MultiEdit|Read`, so the file rules run (a matcher of `Bash` alone never runs them);
- the command in the form `<interpreter> -I -B <installed>/tripwire.py || exit 1`, where `<interpreter>` is the real path `install.py plan` printed (never a symbolic link to it: the installer refuses a link, and a link in the hook's command could be repointed) and `<installed>` is the root-owned install. The `|| exit 1` is load-bearing: Python exits 2 when it cannot open its script, and exit 2 blocks the tool call, so `|| exit 1` keeps that failure non-blocking;
- a timeout, so a slow call fails open instead of hanging the session.

The whole line, as the managed file has it: no mode variable, so the tripwire enforces (the default), with the fire log:

```json
{
  "matcher": "Bash|Write|Edit|MultiEdit|Read",
  "hooks": [
    {
      "type": "command",
      "command": "BRANCHLEFT_HOOK_FIRES_FILE=\"$CLAUDE_PROJECT_DIR/.claude/.hook-fires.jsonl\" /Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3.9 -I -B /usr/local/libexec/branchleft-guardrails/tripwire.py || exit 1",
      "timeout": 10
    }
  ]
}
```

## Modes and the log

`BRANCHLEFT_TRIPWIRE_MODE` is read from the hook command's environment on every call.

- Unset or `enforce`: a matched rule denies the call (the protocol above). This is the default, and the managed settings file relies on it: it sets no mode, so a matched rule refuses on every session where the file is installed. Before this change it set `observe`.
- `observe`: a matched rule is logged and the call is allowed, with empty stdout and exit 0, so a tripwire can run beside another hook and be compared without blocking anything.
- A rule that names `enforce_for_repos` (today the `git-push-default-branch` rule, for pushes to main) denies in observe mode too when the push's repository is one of those, so the private repositories are blocked while the rest stay observed. The repository is read from the command: a URL the push names, else the directory it runs in (the last `cd` before the push, then `git -C`, then the payload's cwd), whose origin is read from git's config files by `target_repo.py`, beside the tripwire and imported as `prose.py` is. Nothing it cannot read is taken as private, and it runs no subprocess and no network call.
- Any other value, an empty one included, is a mistake in the wiring: the program allows the call, prints the one stderr line from "Fail open, loudly", and exits 1. A typo therefore never looks like a clean run. This is deliberate and stays: an unknown mode could be read as either enforce or observe, and a guess in either direction is worse than failing open loudly. The cost is that anyone who can set a hook command's environment can switch the tripwire off by setting a bad value; the same hand could remove the hook, so the mode adds no new reach, and the hook command lives in a settings file the wiring change owns.

Set `BRANCHLEFT_HOOK_FIRES_FILE` to a file path to append one JSON row per match, with the same fields as the existing fire log (`ts`, `key`, `module`, `verdict`, `rule`, `how`, `cmd_sha256`, `cmd_len`, plus `class`, `tool`, `session_id`, `agent_id`). In observe mode the row is the same and adds `"mode": "observe"`; its `verdict` still says what enforce would have done. Unset or empty turns the log off.

Set `BRANCHLEFT_TRIPWIRE_LOG_ALLOWS=1` (exactly `1`) to also log each call that was allowed, as one row: `ts`, `key`, `module`, `how`, `tool`, `cmd_sha256`, `cmd_len`, `allowed: true`, the session and agent ids, and `mode` in observe mode. Off by default. A call with nothing to read (a tool the rules do not cover, an empty path) logs no row. Joined on `cmd_sha256`, the two row kinds let a soak compare this hook with another on the same calls.

Neither kind of row ever holds the command, the path or any file content: only the first 12 hex digits of its sha256 and its length. A command line that carries a token is not written to the log. The digest is a join key, not a secret: it is unsalted, so anyone who can read the log can test a guess for a short or predictable command against it offline. Keep the log as private as the commands themselves, and do not rely on the digest to hide a short command.

## Packaging

Nothing is built or published ahead of the install. The installer builds the package on the owner's Mac, from the tree of one commit of `main`: `install.py assemble --tree DIR --archive FILE --out DIR` reads nine files of that tree (`guardrails/desk_bell.py`, `guardrails/install/install.py`, `guardrails/tripwire.py`, `guardrails/prose.py`, `guardrails/rules.json`, `guardrails/target_repo.py`, `guardrails/managed-settings.json`, `guardrails/rtk.lock` and `guardrails/package-serial`), fetches the rtk release and its licence from upstream, checks each against the digest `rtk.lock` pins before opening it (see "The rtk program" below), and lays out the package: those seven files, `bin/rtk` with `bin/LICENSE-rtk` and `bin/rtk-source.txt` (its source and version), `commit.txt` (the commit's sha and the package serial) and `MANIFEST.sha256`, the `sha256sum` lines of the files. `plan` and `apply` read that package as before.

The workflow `.github/workflows/guardrails-package.yml` rehearses the owner command on a real macOS machine as real root, on every pull request and on every push to `main`. It publishes nothing: no release, no tag, no artifact the owner runs, and no secret.

## The managed settings file

`managed-settings.json` is installed as `/Library/Application Support/ClaudeCode/managed-settings.json`, which Claude Code reads on every session and which no user, project or local settings file can override. It holds the two hooks (the tripwire, enforcing, then the rtk rewrite) and an `env` block, `RTK_DB_PATH=/dev/null` and `RTK_TEE=0`, that stops rtk keeping a history database or tee files. It sets neither `allowManagedHooksOnly` nor `disableBypassPermissionsMode`: the first is left off on purpose because the checkouts still carry hooks they need and `.claude/settings.json` is merged by the owner; the second is a later tightening. A golden copy sits at `tests/golden/managed-settings.json`, and a test fails on any difference, so a change to the file is a change to the golden in the same pull request.

While the checkout's own `.claude/settings.json` still wires the tripwire in observe mode, a session runs two different tripwire commands on each call: the managed one, which enforces, and the checkout's, which only logs. The two commands differ, so Claude Code does not run them once. Each refused call therefore leaves two rows in the fire log, one from each run, and the enforcing run's denial is the one the agent sees. Removing the observe line from the checkout's settings ends the second row.

The file is installed as a real copy, `root:wheel`, mode `0644`, never a link. Claude Code skips an unreadable managed file without a word, so `verify` opens it as an account that is not root.

## Install

**What the owner trusts.** The head of `main` of `branchLeft/standards`, and nothing else. `/guardrails/` and the workflow that rehearses it are owned in `.github/CODEOWNERS` by `@branchLeft/branchleft-admin`; the ruleset on `main` requires a code owner's review, lists no actor that may bypass it, and blocks force-push and deletion, so those files change only by a pull request the owner approved. A release or a tag is not such a root: anyone who can write to the repository, including an agent's App, can create one under any name and attach any file to it, and GitHub then shows a digest for that file. The owner command therefore uses no release and takes no typed value. Each run downloads the archive of the branch `main` and runs the installer from it.

The owner runs one fixed command (`install/owner-command.txt` holds the script; the command below wraps it) as the administrator account, which has no `gh`, and types nothing into it. It starts a root shell that inherits nothing that changes what it does: it sets its own `PATH`, `HOME` (root's, so the invoking account's `~/.curlrc` is not found), `LC_ALL` and `umask`, unsets `IFS`, `CURL_HOME`, `ENV`, `BASH_ENV`, `CDPATH`, the proxy variables and the certificate-location variables, runs `curl` with `-q` (so no curl configuration file is read, whatever `HOME` is), and calls every program by its absolute path. Then, inside a folder under `/private/var/root` (`root:wheel`, `0700`):

1. It downloads the source archive of `main` from `https://codeload.github.com/branchLeft/standards/tar.gz/refs/heads/main` (https only, a cap on redirects, time and size). That is the only request: there is no call to GitHub's API, no login, and no separate step that names a commit, so nothing can change between naming a commit and fetching it. GitHub names the top folder of that archive `standards-main`; the command stops unless the first entry is that folder.
2. It unpacks nine named files and nothing else (`--strip-components 1 --no-same-owner --no-same-permissions`: run as root, `tar` would otherwise keep the archive's file modes, which are group-writable, instead of the command's `umask 077`; a name missing from the archive stops it), so nothing outside `guardrails/` is ever opened, let alone run.
3. It runs `assemble` from the unpacked installer. The installer reads the commit from the archive itself: a git archive carries the commit's id in the comment of its global header (what `git get-tar-commit-id` prints), which the pinned Python's `tarfile` reads, and it stops unless that is exactly 40 lowercase hex digits. It refuses unless the unpacked folder and the nine files are root's alone, with no link, no extra file and no other folder; it fetches rtk and the licence from upstream and refuses any digest that is not the pinned one, before opening the archive; and it writes the package. It refuses unless the serial in `package-serial` is in step with the other files (below). It prints the commit's id, the serial and the date (the date is taken from the file times in the archive, for information only).
4. It runs `plan`, then `apply` with the manifest digest it computes from the package it just laid out, which binds `apply` to the files `plan` showed.

```bash
sudo /bin/sh -c 'set -eu
PATH=/usr/bin:/bin:/usr/sbin:/sbin
HOME=/var/root
LC_ALL=C
export PATH HOME LC_ALL
unset IFS CURL_HOME CURL_CA_BUNDLE SSL_CERT_FILE SSL_CERT_DIR ENV BASH_ENV CDPATH http_proxy https_proxy all_proxy no_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY
umask 077
ref=refs/heads/main
extra=${1:-}
py=/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3.9
bad() { echo "STOP: $1 is not in the expected shape" >&2; exit 1; }
case "$extra" in "" | --adopt) ;; *) echo "STOP: only --adopt may follow" >&2; exit 1 ;; esac
t=$(/usr/bin/mktemp -d /private/var/root/branchleft-guardrails-install.XXXXXX)
trap "/bin/rm -rf \"$t\"" EXIT INT TERM HUP
get() { /usr/bin/curl -q --proto =https --proto-redir =https --tlsv1.2 --fail --silent --show-error --location --max-redirs 5 --max-time 300 "$@"; }
get --max-filesize 60000000 --output "$t/tree.tgz" "https://codeload.github.com/branchLeft/standards/tar.gz/$ref"
top=standards-${ref#refs/heads/}
/usr/bin/tar -tzf "$t/tree.tgz" > "$t/list"
[ "$(/usr/bin/head -n 1 "$t/list")" = "$top/" ] || bad "the folder name in the download"
/bin/mkdir "$t/tree"
/usr/bin/tar -xzf "$t/tree.tgz" -C "$t/tree" --strip-components 1 --no-same-owner --no-same-permissions "$top/guardrails/desk_bell.py" "$top/guardrails/install/install.py" "$top/guardrails/managed-settings.json" "$top/guardrails/package-serial" "$top/guardrails/prose.py" "$top/guardrails/rtk.lock" "$top/guardrails/rules.json" "$top/guardrails/target_repo.py" "$top/guardrails/tripwire.py"
"$py" -I -B "$t/tree/guardrails/install/install.py" assemble --tree "$t/tree" --archive "$t/tree.tgz" --out "$t/package"
"$py" -I -B "$t/package/install.py" plan --source "$t/package"
"$py" -I -B "$t/package/install.py" apply --source "$t/package" --expect-manifest-sha256 "$(/usr/bin/shasum -a 256 < "$t/package/MANIFEST.sha256" | /usr/bin/cut -d " " -f 1)" $extra' sh
```

The script is also kept as `install/owner-command.txt`; a test holds this README to carry it character for character, and the rehearsal job runs that file with exactly one line changed: `ref=refs/heads/main` becomes the pull request's own head sha, so the rehearsal asks for, downloads and installs the tree under test. If `plan` or `apply` stops because a managed settings file is there that the installer did not put there, it changes nothing and says so. The same command with `--adopt` after the closing quote (`... ' sh --adopt`) shows a diff of the two files, asks for the word `adopt` to be typed, keeps the old file as `managed-settings.json.previous`, and installs.

**An older archive.** GitHub's cache may serve an archive of `main` that is a commit behind. That commit is still on `main`, so it passed the same review, but installing it would put back an older tripwire. The package therefore has a serial, kept in the tree in `guardrails/package-serial` as `serial <number>` and `inputs <sha256>`, where the digest covers the five files and `rtk.lock` that make the package. A change to any of them must bring a higher serial: `install.py serial --repo . --write` raises it and rewrites the digest; a unit test fails when the digest does not match the files, `assemble` refuses a tree whose digest does not match its files, and the rehearsal job fails a pull request whose inputs differ from `main`'s unless its serial is higher than `main`'s. `commit.txt` records the commit and the serial in the install folder (it is in the manifest, so `verify` checks it), and `plan` and `apply` refuse a package with a lower serial than the one installed, naming `rollback`; the same serial again, or a higher one, is accepted. `rollback` is the deliberate way back and does not pass through that check.

**What root reads or runs, and who owns it.** Every path below that is in the repository is owned by `@branchLeft/branchleft-admin` through the `/guardrails/` line of `.github/CODEOWNERS`; a test (`tools/tests/codeowners_ownership.py`) holds each of them to that.

| Path                                                                                                          | What root does with it                                                  | Owned by                                                                                                                           |
| ------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------------------- |
| `guardrails/install/install.py`                                                                               | runs it (`assemble`, then a copy for `plan`, `apply`)                   | CODEOWNERS `/guardrails/`                                                                                                          |
| `guardrails/rtk.lock`                                                                                         | parses it as JSON                                                       | CODEOWNERS `/guardrails/`                                                                                                          |
| `guardrails/package-serial`                                                                                   | two lines, a number and a digest that must match the files              | CODEOWNERS `/guardrails/`                                                                                                          |
| `guardrails/tripwire.py`, `prose.py`, `rules.json`, `target_repo.py`, `managed-settings.json`, `desk_bell.py` | reads the bytes and copies them; a session, not root, runs the tripwire | CODEOWNERS `/guardrails/`                                                                                                          |
| `guardrails/install/owner-command.txt` and this README                                                        | the text the owner pastes, kept equal by a test                         | CODEOWNERS `/guardrails/`                                                                                                          |
| the rest of the archive                                                                                       | never unpacked, never read                                              | not applicable                                                                                                                     |
| the rtk program                                                                                               | copied as bytes; run only by the `nobody` check and by sessions         | upstream asset, digest pinned in `rtk.lock`                                                                                        |
| the Command Line Tools Python and its standard library                                                        | runs the installer                                                      | root, outside the repository; `assemble` and `plan` refuse unless its whole prefix is root's alone and not writable by anyone else |
| `curl`, `tar`, `head`, `cat`, `mkdir`, `mktemp`, `rm`, `shasum`, `cut`                                        | run by absolute path                                                    | macOS system volume                                                                                                                |

`install.py` is one file of standard-library Python 3.9 that imports nothing from the checkout, because root runs it. It is run with the Command Line Tools Python, by its real path, as `<interpreter> -I -B install.py <command>`, and refuses to start without `-I` (no environment variables, no user site, no working-directory imports) and without `-B` (no bytecode written beside its source). `/usr/bin/python3` is not used: on a Mac it resolves into Xcode.app, which the session user owns, so that user could rewrite the interpreter's standard library under a root-owned tripwire. The installer refuses, with the path named, if the interpreter it would record, or any directory above it, or any file under its prefix, is owned by anyone but root or writable by anyone but root (a group-writable entry counts unless the group is `wheel`, the person who ran `sudo` is not in it, and its only member is root: macOS ships `/Library/Developer` and `/Library/Developer/CommandLineTools` as `root:wheel` mode `0775`, and root's own groups never count as the person's; a group-writable entry in any other group, such as `admin`, is refused, and so is any entry that is writable by everyone or not owned by root). It also refuses an interpreter path that is, or passes through, a symbolic link.

Two places are written, and nothing else: `/usr/local/libexec/branchleft-guardrails` (the files above, owned by `root:wheel`, directories `0755`, files `0644`, `bin/rtk` `0755`, and nothing else in the folder) and the managed settings file. `apply`, as root:

- refuses unless the installer file, every folder above it, the `--source` folder and each file in it are root's alone and hold only the package's files, so running it from a checkout is refused with the offending path named;
- refuses a manifest that lists any path other than the package's eleven, a folder or file the package does not hold, a link, a `commit.txt` that is not a commit record, a package built from an older commit than the one installed, and a manifest that does not say what the files say;
- refuses unless the manifest of the files it reads has the digest given with `--expect-manifest-sha256` (a binding of `apply` to the files `plan` showed, computed in the same root shell from the same file; the commit sha binds the download), reading each file once through a descriptor that refuses links, devices and FIFOs;
- refuses if any existing component of the destination path is a link, is not owned by root, or is writable by anyone else, and likewise every folder above the managed settings file up to `/`: each must be root's and not writable by a group or by everyone. macOS ships `/Library/Application Support` as `root:admin` mode `0755`, which passes; a Mac that has it at `0775` is refused with the line to run (`sudo /bin/chmod go-w "/Library/Application Support"`), because the admin group could otherwise rename `ClaudeCode` away and put its own folder there;
- sets Claude Code's own folder, `/Library/Application Support/ClaudeCode`, to `root:wheel` `0755` (`plan` says so when it is anything else; a folder owned by anyone but root is refused), and refuses a `managed-settings.d` folder inside it that holds any file, is a link or a file, or is writable by anyone but root, listing what is there: Claude Code merges those files after the managed file, so a value in one replaces ours. Other files in that folder are listed by `plan` and `verify` and never touched;
- refuses a managed settings path that is a symbolic link (it is never written through, and `--adopt` does not change that), and a managed settings file the installer did not put there unless `--adopt` is given, the diff shown and the word typed;
- writes the install folder and a staged managed file beside their destinations, checks owners, modes, names and digests of both, renames the folder into place (an atomic exchange where the system has one, so no call ever finds no folder), keeps the old folder as `<dest>.previous` and the old managed file as `managed-settings.json.previous`, and puts the new managed file in place; if that last step fails the folder is put back; and
- finishes by running `verify` as `nobody`, so the read and write checks mean something.

`verify` needs no privileges and prints one line per file, `OK` or `STOP`, the commit the install was built from, re-checks everything above about the managed folder (a drop-in that appears later makes it say `NOT VERIFIED`), then runs the probes: the installed tripwire refuses `pulumi up --yes`, allows `git status`, and in observe mode allows `pulumi up --yes`; the installed rtk program rewrites `git status` to `rtk git status`, and, given the managed `env`, leaves neither a history record nor, after a noisy failing command run through `rtk err`, a tee log. A clean run ends with one line, `VERIFIED <folder> manifest sha256 <hex>`, whose digest is the one `plan` printed as `manifest sha256 for apply`. Run as a user other than root it also tries to open the files for writing and expects permission denied. It reads the installed copy of `install.py`, so it runs from the install folder: `/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/Versions/3.9/bin/python3.9 -I -B /usr/local/libexec/branchleft-guardrails/install.py verify`.

`rollback`, as root, runs from the installed copy: `sudo <interpreter> -I -B /usr/local/libexec/branchleft-guardrails/install.py rollback`. It first runs the installer's own checks on `<dest>.previous` and refuses, changing nothing, if any fails, because a folder anyone planted there would otherwise be put under the hook. It refuses to touch a managed file that is not the one the installer put there. If the checks pass it swaps the previous folder in and restores `managed-settings.json.previous`; with no previous install it removes the folder and the managed file. A session wired to a missing folder prints one error line per checked call and runs unchecked, because the hook exits 1, which does not block.

To update, run the same command: it takes the current head of `main`. An install made before the rtk program existed (three files and a manifest) is recognised, replaced and restored by rollback. `--self-test` installs into a temporary directory, with the current user standing in for root, and shows that a changed file, a stray folder, a writable file and an unreadable managed file are each reported; sudo is never called.

## The Desk bell server

`desk_bell.py` is a stdio MCP server the owner's admin account runs, so that a Desk answer rings the lead's bell. The package installs a root-owned copy beside `tripwire.py`, digest-checked by `verify` like the rest. The installed copy serves `ring` only: it appends one line `{card_id, kind, at}` to the shared bell file, and its other tools (`journey`, `runlog`, `metrics`, `ruling`) read files of the checkout beside the source, which the installed folder does not hold, so they answer with an error result. Nothing about the installed copy can change what `ring` writes.

Config, once, as the admin account: `/usr/local/libexec/branchleft-guardrails/desk_bell.py --print-config --installed` prints the `mcpServers` entry (the verified interpreter, `-I -B`, the installed script); paste it into that account's Claude desktop MCP config.

## The rtk program

`rtk.lock` pins the upstream release asset (`rtk-aarch64-apple-darwin.tar.gz` of the version it names) and the sha256 GitHub publishes for it. `install.py assemble` downloads it over https on the owner's Mac, refuses unless the digest matches, and only then opens the archive, which must hold exactly one regular file named `rtk`. The asset has no upstream attestation and its release is not immutable, so the pinned digest is what binds the program, and moving to a newer release is a change to the lock in a pull request that the owner merges. The program is installed as-is; there is no build from source. rtk is Apache-2.0 and its archive holds only the program, so `assemble` also fetches the licence text from the same tag, checks it against `licence_sha256` in the lock (and that it reads as the Apache License, Version 2.0) and writes it beside the program as `LICENSE-rtk`, with `rtk-source.txt` naming the repository, version and digests; it stops, laying out nothing, if either is missing or differs. Upstream ships no NOTICE file at this version.

## What CI cannot prove

The macOS job runs the installer as real root against the real default paths of a throwaway runner, but it cannot show: that Claude Code reads and honours the managed settings file on the owner's Mac (a session's `/status` source line, or its absence, is the check); that a bare `rtk` on a session's `PATH` resolves to anything (the managed hook calls the installed program by its full path, and a rewritten command such as `rtk git status` still needs `rtk` on the `PATH` of that session); that an organisation-level managed source does not outrank the file; or a `sudo` password prompt. It also cannot show the settings of the live ruleset on `main`: a read without admin rights omits the bypass list (`current_user_can_bypass` says `never` for each agent App), so the list is held by the committed ruleset payload and the scheduled audit of live rulesets, not by this job. And the rehearsal installs a pull request's own head commit, not the head of `main`, so the one line it swaps (`ref=main`) is the one line it does not run as shipped. Those are the owner's first look after the install.

## Tests and the type check

```bash
python3 -I -m unittest discover -s guardrails/tests
```

The tests run in `tools/tests/run.sh` (`pnpm selftest`), and the suite includes `mypy --strict --disallow-any-explicit` over the code and the tests. CI installs mypy from `typecheck-requirements.txt` (hash-locked) and points the test at it with `GUARDRAILS_MYPY_PYTHON`; there the test fails rather than skips when mypy is missing. Locally, with no mypy, it skips and says so. This mypy cannot target Python 3.9, so it checks as 3.10; the 3.9 syntax floor is held by parsing the program with `feature_version=(3, 9)` and by running the suite on `/usr/bin/python3`.

#!/usr/bin/env python3
"""The release workflow opens its pull request with a scoped App token and nothing else holds it.
Usage: check_release_wiring.py [WORKFLOW] | --self-test. Rules: check_release_wiring.md.
"""

from __future__ import annotations

import re
import shlex
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REAL = ROOT / ".github" / "workflows" / "release.yml"

ENVIRONMENT = "release-pr"
MINT = re.compile(r"uses:\s*actions/create-github-app-token@(\S+)(?:\s+#\s*(\S+))?\s*$")
CHECKOUT = re.compile(r"uses:\s*actions/checkout@")
PINNED = re.compile(r"[0-9a-f]{40}")
TAG = re.compile(r"v\d+\.\d+\.\d+")
EXPRESSION = re.compile(r"\$\{\{(.*?)\}\}")
IF_VALUE = re.compile(r"\s*(?:- )?if:\s*(.*)$")
SUBSTITUTION = re.compile(r"\$\(([^()]*)\)")
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
PUNCTUATION = frozenset("();<>|&")
SEPARATORS = frozenset({";", "&&", "||", "|", "&", "("})
# What a step that holds the release token may run: git, gh pr and shell
# plumbing, nothing else. Anything not on this list is refused, not looked up.
SHELL_WORDS = frozenset({"echo", "printf", "exit", "true", "set", "test", "[", "[["})
SHELL_KEYWORDS = frozenset({"if", "then", "else", "elif", "fi"})
GIT_SUBCOMMANDS = frozenset({"status", "checkout", "switch", "add", "commit", "push", "diff", "rev-parse"})
GIT_CONFIG_KEYS = ("user.name=", "user.email=")
PERSIST_FALSE = re.compile(r"\s+persist-credentials:\s*false\s*$")
# The one program that writes the release branch. It builds the commit through
# the Git Data API, so GitHub signs it; a local commit or push is unsigned and
# the ruleset refuses it. Its name is the whole allowance: no argument is read.
RELEASE_COMMIT = ("python3", "tools/release_commit.py")
# The one program that cuts the release tag on the merge commit, through the API
# with the same token. Its arguments are read by the program, not here.
RELEASE_TAG = ("python3", "tools/release_tag.py")


@dataclass(frozen=True)
class Step:
    lines: tuple[str, ...]

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    @property
    def name(self) -> str:
        for line in self.lines:
            match = re.match(r"\s*(?:- )?name:\s*(.*\S)", line)
            if match:
                return match.group(1)
        return self.lines[0].strip().removeprefix("- ")

    @property
    def step_id(self) -> str | None:
        for line in self.lines:
            match = re.match(r"\s*(?:- )?id:\s*(\S+)\s*$", line)
            if match:
                return match.group(1)
        return None

    @property
    def run_body(self) -> str:
        """The command text of the step's `run:`, or empty for an action step."""
        for number, line in enumerate(self.lines):
            match = re.match(r"(\s*)(?:- )?run:\s*(.*)$", line)
            if match is None:
                continue
            indent, rest = len(match.group(1)), match.group(2)
            if rest and rest[0] not in "|>":
                return rest
            body: list[str] = []
            for child in self.lines[number + 1 :]:
                if child.strip() and len(child) - len(child.lstrip()) <= indent + 1:
                    break
                body.append(child)
            return "\n".join(body)
        return ""


@dataclass(frozen=True)
class Job:
    name: str
    head: tuple[str, ...]
    steps: tuple[Step, ...]


def live_lines(text: str) -> list[str]:
    """Every line that is not a whole-line comment: a comment is never code."""
    return [line for line in text.splitlines() if not line.lstrip().startswith("#")]


def split_workflow(lines: list[str]) -> tuple[list[str], list[Job]]:
    """The lines above `jobs:` and each job, with its non-step lines and its steps."""
    start = next((i for i, line in enumerate(lines) if line.rstrip() == "jobs:"), None)
    if start is None:
        return lines, []
    raw: dict[str, list[str]] = {}
    name: str | None = None
    for line in lines[start + 1 :]:
        match = re.fullmatch(r"  ([A-Za-z0-9_-]+):\s*", line)
        if match:
            name = match.group(1)
            raw[name] = []
        elif name is not None:
            raw[name].append(line)
    jobs: list[Job] = []
    for job_name, body in raw.items():
        head: list[str] = []
        steps: list[list[str]] = []
        for line in body:
            if re.match(r"      - ", line):
                steps.append([line])
            elif steps and (line.startswith("        ") or not line.strip()):
                steps[-1].append(line)
            elif not steps:
                head.append(line)
        jobs.append(Job(job_name, tuple(head), tuple(Step(tuple(s)) for s in steps)))
    return lines[:start], jobs


def expressions(line: str) -> list[str]:
    """The expression text a line evaluates: every ${{ }} and the value of an `if:`."""
    found = EXPRESSION.findall(line)
    match = IF_VALUE.match(line)
    if match:
        found.append(match.group(1))
    return found


def reads_token(line: str, ids: set[str]) -> bool:
    """Whether a line can read the release token, by any spelling, failing closed.

    Reads the mint step by `.id` or `['id']`, takes the whole `steps` context
    (toJSON(steps), a computed index) or any `needs` context, which could carry it.
    """
    for expr in expressions(line):
        if re.search(r"\bneeds\b", expr, re.I):
            return True
        if re.search(r"\bsteps\b(?!\s*\.)(?!\s*\[\s*['\"][^'\"]*['\"]\s*\])", expr, re.I):
            return True
        for step_id in ids:
            if re.search(r"\bsteps\s*(?:\.\s*%s\b|\[\s*['\"]%s['\"]\s*\])" % (re.escape(step_id), re.escape(step_id)), expr, re.I):
                return True
    return False


def reads_key(line: str) -> bool:
    """Whether a line can read the App private key: the named secret, a computed index, or all secrets."""
    for expr in expressions(line):
        if re.search(r"\bsecrets\s*\.\s*[A-Za-z0-9_]*PRIVATE_KEY", expr, re.I):
            return True
        if re.search(r"\bsecrets\b(?!\s*\.)(?!\s*\[\s*['\"][^'\"]*['\"]\s*\])", expr, re.I):
            return True
        if re.search(r"\bsecrets\s*\[\s*['\"][^'\"]*PRIVATE_KEY[^'\"]*['\"]\s*\]", expr, re.I):
            return True
    return False


def shell_commands(script: str) -> tuple[list[tuple[str, str]], list[str]]:
    """The commands a run script starts, as (word, subcommand), and each thing it may not run.

    A line parser, not a shell: it joins continued lines, splits each line with
    shlex, reads the first word of every statement against an allow-list, and
    looks inside $( ) for more. A line it cannot read is refused.
    """
    seen: list[tuple[str, str]] = []
    refused: list[str] = []
    for line in script.replace("\\\n", " ").splitlines():
        if line.strip():
            _shell_line(line, seen, refused)
    return seen, refused


def _shell_line(line: str, seen: list[tuple[str, str]], refused: list[str]) -> None:
    lexer = shlex.shlex(line, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        refused.append(f"a line it cannot read: {line.strip()!r}")
        return
    start, target = True, False
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token and all(char in PUNCTUATION for char in token):
            if "<<" in token:
                refused.append("a here-document")
            if "<" in token or ">" in token:
                target = True
            start = token in SEPARATORS
            continue
        if "`" in token:
            refused.append("a backtick substitution")
        rest = token
        while True:
            inner = SUBSTITUTION.search(rest)
            if inner is None:
                break
            _shell_line(inner.group(1), seen, refused)
            rest = rest[: inner.start()] + "x" + rest[inner.end() :]
        if "$(" in rest:
            refused.append(f"a substitution it cannot read: {token!r}")
        if target:
            target = False
            continue
        if not start:
            continue
        if ASSIGNMENT.match(token):
            continue
        if token in SHELL_KEYWORDS:
            continue
        start = False
        if token in SHELL_WORDS:
            seen.append((token, ""))
        elif token == "git":
            index = _git(tokens, index, seen, refused)
        elif token == "gh":
            sub = tokens[index] if index < len(tokens) else ""
            seen.append(("gh", sub))
            if sub != "pr":
                refused.append(f"gh {sub}".strip())
        elif (token, tokens[index] if index < len(tokens) else "") in (RELEASE_COMMIT, RELEASE_TAG):
            seen.append((token, tokens[index]))
            index += 1
        else:
            refused.append(token)


def _git(tokens: list[str], index: int, seen: list[tuple[str, str]], refused: list[str]) -> int:
    """Read git's options and subcommand from `index`; return where its arguments start."""
    while index < len(tokens):
        word = tokens[index]
        if word == "-c" and index + 1 < len(tokens):
            if not tokens[index + 1].startswith(GIT_CONFIG_KEYS):
                refused.append(f"git -c {tokens[index + 1]}")
            index += 2
        elif word.startswith("-"):
            refused.append(f"git {word}")
            index += 1
        else:
            seen.append(("git", word))
            if word not in GIT_SUBCOMMANDS:
                refused.append(f"git {word}")
            return index + 1
    refused.append("git with no subcommand")
    return index


RULES = (
    "minted",
    "token-workflow",
    "key-workflow",
    "environment",
    "token-job",
    "key-job",
    "persist-credentials",
    "pin-sha",
    "pin-version",
    "key-step",
    "before-minted",
    "push-or-pr",
    "allow-list",
    "signed-commit",
    "uses-push",
    "uses-pr",
    "uses-tag",
)


def check_text(text: str, off: frozenset[str] = frozenset()) -> list[str]:
    """Every way `text` departs from the release wiring, one line each.

    `off` names rules to skip; only the self-test uses it, to prove each rule is
    held by a sabotage.
    """
    problems: list[str] = []

    def flag(rule: str, message: str) -> None:
        if rule not in off:
            problems.append(message)

    above, jobs = split_workflow(live_lines(text))
    mints = [(job, i) for job in jobs for i, step in enumerate(job.steps) if any(MINT.search(line) for line in step.lines)]
    if not mints:
        flag("minted", "no create-github-app-token step: the release token is minted nowhere")
    ids = {step_id for job, i in mints if (step_id := job.steps[i].step_id) is not None}

    if any(reads_token(line, ids) for line in above):
        flag("token-workflow", "the release token is set outside a step, at the workflow level")
    if any(reads_key(line) for line in above):
        flag("key-workflow", "the App private key is read outside the token step, at the workflow level")

    for job in jobs:
        where = f"job {job.name}"
        minting = [i for i, step in enumerate(job.steps) if any(MINT.search(line) for line in step.lines)]
        if minting and not any(re.fullmatch(r"    environment:\s*%s\s*" % ENVIRONMENT, line) for line in job.head):
            flag("environment", f"{where}: the job that mints the release token does not run in the {ENVIRONMENT} environment")
        if any(reads_token(line, ids) for line in job.head):
            flag("token-job", f"{where}: the release token is set outside a step, at the job level")
        if any(reads_key(line) for line in job.head):
            flag("key-job", f"{where}: the App private key is read outside the token step, at the job level")

        pushes = pulls = tags = 0
        for i, step in enumerate(job.steps):
            label = f"{where} step {step.name!r}"
            if any(CHECKOUT.search(line) for line in step.lines) and not any(PERSIST_FALSE.fullmatch(line) for line in step.lines):
                flag("persist-credentials", f"{label}: a checkout does not set persist-credentials: false")
            # A local commit or push writes the release branch unsigned, and the ruleset refuses it.
            writes = shell_commands(step.run_body)[0]
            if ("git", "commit") in writes or ("git", "push") in writes:
                flag("signed-commit", f"{label}: a local git commit or push writes the release branch unsigned, which the ruleset refuses; the branch is written by {' '.join(RELEASE_COMMIT)} through the API")
            for line in step.lines:
                use = MINT.search(line)
                if use is None:
                    continue
                pin, tag = use.group(1), use.group(2)
                if not PINNED.fullmatch(pin):
                    flag("pin-sha", f"{label}: create-github-app-token is pinned to {pin!r}, not a 40-character commit SHA")
                if tag is None or not TAG.fullmatch(tag):
                    flag("pin-version", f"{label}: create-github-app-token pin carries no vX.Y.Z comment")
            if i not in minting and any(reads_key(line) for line in step.lines):
                flag("key-step", f"{label}: the App private key is read outside the token step")
            if not minting and any(reads_token(line, ids) for line in step.lines):
                flag("before-minted", f"{label}: the release token is read in a job that mints none")
            if i in minting or not any(reads_token(line, ids) for line in step.lines):
                continue
            commands, refused = shell_commands(step.run_body)
            is_push, is_pull = RELEASE_COMMIT in commands, ("gh", "pr") in commands
            is_tag = RELEASE_TAG in commands
            if minting and i < minting[0]:
                flag("before-minted", f"{label}: the release token is read before it is minted")
            if not (is_push or is_pull or is_tag):
                flag("push-or-pr", f"{label}: the release token reaches a step that is neither a release commit, a release tag nor a gh pr step")
            elif refused:
                flag("allow-list", f"{label}: the release token reaches a step that runs {refused[0]}, which is not on the git and gh allow-list")
            pushes += is_push
            pulls += is_pull
            tags += is_tag
        # release-pr opens the release pull request; cut-tag cuts the tag. Each
        # must use the token in its own way, and no other minting job may exist.
        if minting and job.name not in ("release-pr", "cut-tag"):
            flag("uses-push", f"{where}: a job other than release-pr or cut-tag mints the release token")
        if minting and job.name == "release-pr" and pushes == 0:
            flag("uses-push", f"{where}: no release commit step uses the release token")
        if minting and job.name == "release-pr" and pulls == 0:
            flag("uses-pr", f"{where}: no gh pr step uses the release token")
        if minting and job.name == "cut-tag" and tags == 0:
            flag("uses-tag", f"{where}: no release tag step uses the release token")
    return problems


@dataclass(frozen=True)
class Sabotage:
    name: str
    mutate: Callable[[str], str]
    expect: str


def sabotages() -> list[Sabotage]:
    token = "${{ steps.token.outputs.token }}"
    key = "${{ secrets.RELEASE_APP_PRIVATE_KEY }}"
    mint_line = "actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc # v3.4.0"
    rebuild = "      # Rebuilds the release branch from main every run"
    later = "outside a step, at the job level"

    def later_step(value: str) -> Callable[[str], str]:
        new = "      - name: Test\n        run: echo hi\n        env:\n          T: " + value + "\n\n"
        return lambda t: t.replace(rebuild, new + rebuild, 1)

    def in_push_step(command: str) -> Callable[[str], str]:
        anchor = "          python3 tools/release_commit.py --repo"
        return lambda t: t.replace(anchor, "          " + command + "\n" + anchor, 1)

    def job_env(value: str) -> Callable[[str], str]:
        return lambda t: t.replace("      RELEASE_BRANCH: changeset-release/main\n", "      RELEASE_BRANCH: changeset-release/main\n      T: " + value + "\n", 1)

    def top_env(value: str) -> Callable[[str], str]:
        return lambda t: t.replace("concurrency:\n", "env:\n  T: " + value + "\n\nconcurrency:\n", 1)

    return [
        Sabotage("no environment", lambda t: t.replace("    environment: release-pr\n", "", 1), "does not run in the release-pr environment"),
        Sabotage("another environment", lambda t: t.replace("environment: release-pr", "environment: release", 1), "does not run in the release-pr environment"),
        Sabotage("environment only in a comment", lambda t: t.replace("    environment: release-pr", "    # environment: release-pr", 1), "does not run in the release-pr environment"),
        Sabotage("persist-credentials missing", lambda t: t.replace("        with:\n          persist-credentials: false\n", "", 1), "persist-credentials: false"),
        Sabotage("persist-credentials true", lambda t: t.replace("persist-credentials: false", "persist-credentials: true", 1), "persist-credentials: false"),
        Sabotage("persist-credentials only in a comment", lambda t: t.replace("          persist-credentials: false", "          # persist-credentials: false", 1), "persist-credentials: false"),
        Sabotage(
            "token in the earlier version-packages step",
            lambda t: t.replace("        run: pnpm version-packages", "        env:\n          GH_TOKEN: " + token + "\n        run: pnpm version-packages", 1),
            "read before it is minted",
        ),
        Sabotage(
            "token in the earlier install step",
            lambda t: t.replace("      - run: pnpm install --frozen-lockfile", "      - run: pnpm install --frozen-lockfile\n        env:\n          T: " + token, 1),
            "read before it is minted",
        ),
        Sabotage(
            "token in the earlier checkout step",
            lambda t: t.replace("        with:\n          persist-credentials: false", "        with:\n          token: " + token + "\n          persist-credentials: false", 1),
            "read before it is minted",
        ),
        Sabotage("token in a later step that is neither push nor pr", later_step(token), "neither a release commit, a release tag nor a gh pr step"),
        Sabotage("token read by a later step as steps['token']", later_step("${{ steps['token'].outputs.token }}"), "neither a release commit, a release tag nor a gh pr step"),
        Sabotage("token read by a later step as steps.token.outputs['token']", later_step("${{ steps.token.outputs['token'] }}"), "neither a release commit, a release tag nor a gh pr step"),
        Sabotage("token read by a later step as Steps.Token", later_step("${{ Steps.Token.Outputs.Token }}"), "neither a release commit, a release tag nor a gh pr step"),
        Sabotage("token read by a later step through toJSON(steps)", later_step("${{ toJSON(steps) }}"), "neither a release commit, a release tag nor a gh pr step"),
        Sabotage("token read by a later step through a computed index", later_step("${{ steps[format('{0}', 'token')].outputs.token }}"), "neither a release commit, a release tag nor a gh pr step"),
        Sabotage("token read by a later step through needs", later_step("${{ needs.mint.outputs.token }}"), "neither a release commit, a release tag nor a gh pr step"),
        Sabotage(
            "token in a later third-party action",
            lambda t: t.replace(rebuild, "      - uses: example/some-action@v1\n        with:\n          token: " + token + "\n\n" + rebuild, 1),
            "neither a release commit, a release tag nor a gh pr step",
        ),
        Sabotage("token at job level", job_env(token), later),
        Sabotage("token at job level as steps['token']", job_env("${{ steps['token'].outputs.token }}"), later),
        Sabotage("token at job level through toJSON(steps)", job_env("${{ toJSON(steps) }}"), later),
        Sabotage("token at workflow level", top_env(token), "outside a step, at the workflow level"),
        Sabotage("token at workflow level through needs", top_env("${{ toJSON(needs) }}"), "outside a step, at the workflow level"),
        Sabotage("private key at workflow level", top_env(key), "private key is read outside the token step, at the workflow level"),
        Sabotage("private key at workflow level through toJSON(secrets)", top_env("${{ toJSON(secrets) }}"), "private key is read outside the token step, at the workflow level"),
        Sabotage("private key at job level", job_env(key), "private key is read outside the token step, at the job level"),
        Sabotage("private key at job level as secrets['...']", job_env("${{ secrets['RELEASE_APP_PRIVATE_KEY'] }}"), "private key is read outside the token step, at the job level"),
        Sabotage(
            "private key read by the push step",
            lambda t: t.replace("          REPOSITORY: ", "          K: " + key + "\n          REPOSITORY: ", 1),
            "private key is read outside the token step",
        ),
        Sabotage(
            "local git commit in the release step",
            in_push_step("git commit -m 'chore: version packages'"),
            "unsigned",
        ),
        Sabotage(
            "local git push of the release branch",
            in_push_step("git push --force origin HEAD:changeset-release/main"),
            "unsigned",
        ),
        Sabotage(
            "local git commit in a step that holds no token",
            lambda t: t.replace(rebuild, "      - name: Test\n        run: git commit --allow-empty -m x\n\n" + rebuild, 1),
            "unsigned",
        ),
        Sabotage("push step runs pnpm", in_push_step("pnpm run build"), "which is not on the git and gh allow-list"),
        Sabotage("push step runs node", in_push_step("node x.js"), "which is not on the git and gh allow-list"),
        Sabotage("push step runs a script", in_push_step("./build.sh"), "which is not on the git and gh allow-list"),
        Sabotage("push step runs perl", in_push_step("perl -e 1"), "which is not on the git and gh allow-list"),
        Sabotage("push step runs ruby", in_push_step("ruby x.rb"), "which is not on the git and gh allow-list"),
        Sabotage("push step runs bun", in_push_step("bun run x"), "which is not on the git and gh allow-list"),
        Sabotage("push step runs deno", in_push_step("deno run x.ts"), "which is not on the git and gh allow-list"),
        Sabotage("push step runs corepack", in_push_step("corepack pnpm install"), "which is not on the git and gh allow-list"),
        Sabotage("push step sources a file", in_push_step("source ./x.sh"), "which is not on the git and gh allow-list"),
        Sabotage("push step evals", in_push_step('eval "$X"'), "which is not on the git and gh allow-list"),
        Sabotage("push step pipes to a shell", in_push_step("echo x | sh"), "which is not on the git and gh allow-list"),
        Sabotage("push step runs a command after &&", in_push_step("true && make"), "which is not on the git and gh allow-list"),
        Sabotage("push step substitutes a command", in_push_step('echo "$(pnpm x)"'), "which is not on the git and gh allow-list"),
        Sabotage("push step substitutes a command by backtick", in_push_step("echo `pnpm x`"), "a backtick substitution"),
        Sabotage("push step starts a here-document", in_push_step("cat <<EOF"), "which is not on the git and gh allow-list"),
        Sabotage("push step runs another git subcommand", in_push_step("git submodule update"), "git submodule"),
        Sabotage("push step sets a git alias", in_push_step("git -c alias.x=!pnpm status"), "git -c alias.x=!pnpm"),
        Sabotage("pr step runs another gh command", lambda t: t.replace("          existing=$(gh pr list", "          gh api /user\n          existing=$(gh pr list", 1), "gh api"),
        Sabotage("push step has a line it cannot read", in_push_step('echo "unterminated'), "a line it cannot read"),
        Sabotage("push step no longer uses the token", lambda t: t.replace("          GH_TOKEN: " + token + "\n          REPOSITORY:", "          GH_TOKEN: ${{ github.token }}\n          REPOSITORY:", 1), "no release commit step uses the release token"),
        Sabotage("pr step no longer uses the token", lambda t: t.replace("          GH_TOKEN: " + token + "\n        run: |", "          GH_TOKEN: ${{ github.token }}\n        run: |", 1), "no gh pr step uses the release token"),
        Sabotage("token action pinned to a tag", lambda t: t.replace(mint_line, "actions/create-github-app-token@v3.4.0", 1), "not a 40-character commit SHA"),
        Sabotage("token action pinned to a branch", lambda t: t.replace(mint_line, "actions/create-github-app-token@main", 1), "not a 40-character commit SHA"),
        Sabotage("token action pinned to a short SHA", lambda t: t.replace(mint_line, "actions/create-github-app-token@f418cff # v3.4.0", 1), "not a 40-character commit SHA"),
        Sabotage("token action pin without a version comment", lambda t: t.replace(mint_line, mint_line.split(" #")[0], 1), "carries no vX.Y.Z comment"),
        Sabotage(
            "tag step runs pnpm before the cut",
            lambda t: t.replace("        run: python3 tools/release_tag.py cut", "        run: pnpm run x; python3 tools/release_tag.py cut", 1),
            "which is not on the git and gh allow-list",
        ),
        Sabotage(
            "detect step reads the release token before it is minted",
            lambda t: t.replace("          GH_TOKEN: ${{ secrets.GITHUB_TOKEN }}\n          REPOSITORY: ${{ github.repository }}\n          SHA:", "          GH_TOKEN: ${{ steps.token.outputs.token }}\n          REPOSITORY: ${{ github.repository }}\n          SHA:", 1),
            "read before it is minted",
        ),
        Sabotage("token step removed", lambda t: re.sub(r"      - name: Mint the release token\n.*?\n\n", "", t, count=1, flags=re.S), "mints none"),
        Sabotage("every token step removed", lambda t: re.sub(r"      - name: Mint the release token\n.*?\n\n", "", t, flags=re.S), "minted nowhere"),
        Sabotage(
            "tag step no longer uses the token",
            lambda t: t.replace("          GH_TOKEN: " + token + "\n          REPOSITORY: ${{ github.repository }}\n          SHA: ${{ github.sha }}\n        run: python3 tools/release_tag.py cut", "          GH_TOKEN: ${{ github.token }}\n          REPOSITORY: ${{ github.repository }}\n          SHA: ${{ github.sha }}\n        run: python3 tools/release_tag.py cut", 1),
            "no release tag step uses the release token",
        ),
    ]


def evaluate(text: str, cases: list[Sabotage], off: frozenset[str]) -> list[str]:
    """What is wrong with the check itself when the rules in `off` are skipped."""
    failures: list[str] = []
    for problem in check_text(text, off):
        failures.append(f"the real workflow is red: {problem}")
    for case in cases:
        mutated = case.mutate(text)
        if mutated == text:
            failures.append(f"{case.name}: the mutation changed nothing, so it proves nothing")
            continue
        found = check_text(mutated, off)
        if not any(case.expect in line for line in found):
            failures.append(f"{case.name}: not reported ({case.expect!r}); got {found}")
    return failures


def self_test() -> int:
    text = REAL.read_text()
    cases = sabotages()
    failures = evaluate(text, cases, frozenset())
    for rule in RULES:
        if not evaluate(text, cases, frozenset({rule})):
            failures.append(f"rule {rule!r} can be turned off and the self-test stays green")
    for failure in failures:
        print(f"FAIL: {failure}", file=sys.stderr)
    if not failures:
        print(f"check_release_wiring.py: self-test passed ({len(cases)} sabotages red, real workflow green, each of {len(RULES)} rules held by a sabotage)")
    return 1 if failures else 0


def main(argv: list[str]) -> int:
    if argv == ["--self-test"]:
        return self_test()
    path = Path(argv[0]) if argv else REAL
    problems = check_text(path.read_text())
    for problem in problems:
        print(f"FAIL: {path.name}: {problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

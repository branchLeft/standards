#!/usr/bin/env python3
"""Prove what .github/CODEOWNERS owns, path by path, the way GitHub reads it.

GitHub applies the LAST matching pattern; an ownerless pattern releases the path.
Checks a fixed sample table. Usage: codeowners_ownership.py [--codeowners PATH]
[--tree-ref REF] [--count] [--self-test].
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REAL_CODEOWNERS = ROOT / ".github" / "CODEOWNERS"
FIXTURES = ROOT / "tools" / "tests" / "fixtures"
OLD_CODEOWNERS = FIXTURES / "codeowners-before.txt"
SHARED_TEMPLATE = ROOT / "templates" / "codeowners"
OWNER_TEAM = "@branchLeft/branchleft-admin"

# The shapes that own the whole tree. None is allowed.
CATCH_ALLS = frozenset({"*", "/*", "**", "/**", "**/*", "/**/*"})

# The shapes that own every workflow, action and Dependabot file. The shared
# template may name single files under .github/ but never the directory: the
# owner reviews a workflow only when it enforces a required check or gates a
# deploy, and a directory line would hand every repo the whole tree again.
WHOLE_GITHUB_DIRECTORY = frozenset(
    {
        "/.github",
        "/.github/",
        ".github",
        ".github/",
        "/.github/*",
        "/.github/**",
        "/.github/workflows",
        "/.github/workflows/",
        "/.github/workflows/*",
        "/.github/actions",
        "/.github/actions/",
        "**/.github/",
        "**/.github/workflows/",
        "**/.github/actions/",
    }
)

class UnsupportedSyntax(ValueError):
    """A pattern GitHub does not support; the merge route refuses these too."""


@dataclass(frozen=True)
class Rule:
    pattern: str
    owners: tuple[str, ...]
    regex: re.Pattern[str]


def _translate(pattern: str) -> re.Pattern[str]:
    """Translate one CODEOWNERS pattern to a regex over a repo-relative path."""
    anchored = pattern.startswith("/") or "/" in pattern.rstrip("/")
    dir_only = pattern.endswith("/")
    body = pattern.strip("/")
    out: list[str] = []
    i = 0
    while i < len(body):
        if body.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif body.startswith("**", i):
            out.append(".*")
            i += 2
        elif body[i] == "*":
            out.append("[^/]*")
            i += 1
        elif body[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(body[i]))
            i += 1
    prefix = "" if anchored else "(?:.*/)?"
    # A pattern that names a directory owns everything under it; one that names
    # a file or glob owns that and, if it matched a directory, its contents.
    tail = "/.*" if dir_only else "(?:/.*)?"
    return re.compile("^" + prefix + "".join(out) + tail + "$")


def parse(text: str) -> list[Rule]:
    """Parse CODEOWNERS text into rules, refusing unsupported syntax."""
    rules: list[Rule] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        tokens = line.split()
        pattern = tokens[0]
        if pattern.startswith("!") or any(c in pattern for c in "[]\\"):
            raise UnsupportedSyntax(f"line {number}: unsupported syntax in '{pattern}'")
        owners: list[str] = []
        for token in tokens[1:]:
            if token.startswith("#"):
                break
            owners.append(token)
        rules.append(Rule(pattern, tuple(owners), _translate(pattern)))
    return rules


def owners_of(rules: list[Rule], path: str) -> tuple[str, ...]:
    """The owners of a path: the last matching rule wins, even when it names none."""
    owners: tuple[str, ...] = ()
    for rule in rules:
        if rule.regex.match(path):
            owners = rule.owners
    return owners


def is_owned(rules: list[Rule], path: str) -> bool:
    return bool(owners_of(rules, path))


@dataclass(frozen=True)
class Sample:
    path: str
    owned: bool
    why: str


# One sample per kept class and per dropped class. The kept classes are the
# owner's: the workflows that enforce a required check or publish a release,
# CODEOWNERS and ruleset payloads, trust roots (licence files), scan and
# standards exemptions, agent instructions, and the owner's prose. Everything
# else is agent review plus CI. No `.github` line was added or removed: a path
# under `.github` that had no owner before has none now.
SAMPLES: tuple[Sample, ...] = (
    # kept: workflows that enforce a required check or publish a release
    Sample(".github/workflows/ci.yml", True, "1 required check"),
    Sample(".github/workflows/publish.yml", True, "1 release workflow"),
    Sample(".github/workflows/standards.yml", True, "1 required check, shared line"),
    Sample(".github/workflows/docs-lint.yml", True, "1 required check, shared line"),
    Sample(".github/dependabot.yml", False, "released: update settings, never owned"),
    Sample(".github/actions/x/action.yml", False, "released: no action here is a gate"),
    # kept: CODEOWNERS and ruleset payloads
    Sample(".github/CODEOWNERS", True, "2 CODEOWNERS file"),
    Sample("docs/CODEOWNERS", True, "2 any CODEOWNERS file"),
    Sample("templates/codeowners", True, "2 CODEOWNERS template"),
    Sample("templates/rulesets/standards/main.json", True, "2 ruleset payload"),
    Sample("templates/org-rulesets/ghost-tenant-default-branch.json", True, "2 ruleset payload"),
    Sample("templates/rulesets/website/README.md", False, "released: document in a kept directory"),
    Sample("templates/org-rulesets/README.md", False, "released: document in a kept directory"),
    # kept: the release pull request, which an ordinary pull request never touches
    Sample("packages/tsconfig/CHANGELOG.md", True, "7 release pull request"),
    Sample("packages/eslint-config/CHANGELOG.md", True, "7 release pull request"),
    Sample(".github/workflows/release.yml", True, "1 opens the release pull request"),
    Sample("tools/release_commit.py", True, "1 writes the release branch with the App token"),
    Sample("tools/workflow_owner_scope.py", True, "1 the gate on unowned secret-bearing workflows"),
    Sample("tools/workflow_owner_scope.sh", True, "1 runs that gate"),
    Sample("tools/workflow_owner_scope.requirements.txt", True, "1 what that gate runs on"),
    Sample("tools/tests/test_workflow_owner_scope.py", True, "1 proves that gate"),
    # kept: trust roots
    Sample("LICENSE", True, "3 licence file"),
    Sample("LICENSE-DOCS", True, "3 licence file"),
    Sample("NOTICE", True, "3 licence file"),
    # kept: scan and standards exemptions
    Sample(".standardsignore", True, "4 exemption file"),
    Sample(".standards.mode", True, "4 mode file"),
    Sample(".standards-db-tooling", True, "4 exemption file"),
    Sample(".docs-lint.yml", True, "4 exemption file"),
    # kept: agent instructions
    Sample("CLAUDE.md", True, "5 agent instructions"),
    Sample("tools/CLAUDE.md", True, "5 agent instructions at any depth"),
    # kept: the owner's prose
    Sample("README.md", True, "6 the owner's prose"),
    # kept: the guardrails the owner installs, at any depth
    Sample("guardrails/tripwire.py", True, "8 guardrails program"),
    Sample("guardrails/rules.json", True, "8 guardrails rule table"),
    Sample("guardrails/README.md", True, "8 guardrails document, not released by a markdown line"),
    Sample("guardrails/tests/test_tripwire.py", True, "8 guardrails test"),
    Sample("guardrails/managed-settings.json", True, "8 guardrails managed settings, installed root-owned"),
    Sample("guardrails/rtk.lock", True, "8 guardrails pin of the rtk program that is installed"),
    Sample("guardrails/install/owner-command.txt", True, "8 guardrails command the owner runs as root"),
    Sample("guardrails/install/install.py", True, "8 guardrails installer, read from the tree and run as root"),
    Sample("guardrails/prose.py", True, "8 guardrails text reader, installed root-owned"),
    Sample("guardrails/target_repo.py", True, "8 guardrails push target reader, installed root-owned"),
    Sample("guardrails/package-serial", True, "8 guardrails package serial, read as root and refused if lower"),
    Sample("guardrails/tests/make_archive.py", True, "8 guardrails rehearsal helper, run as root in the rehearsal"),
    Sample(".github/workflows/guardrails-package.yml", True, "8 guardrails package workflow, rehearses the install as root"),
    # dropped: gate code, floors and their tests, which CI runs
    Sample("tools/thresholds.tsv", False, "dropped: floor"),
    Sample("tools/ts-promoted.tsv", False, "dropped: which gates fail a build"),
    Sample("tools/docs-site-tiers.tsv", False, "dropped: floor"),
    Sample("tools/floors.tsv", False, "dropped: floor file, the name other repos use"),
    Sample("tools/check-tsconfig.sh", False, "dropped: gate code"),
    Sample("tools/ruleset_guard.py", True, "9 imported by ruleset_sync.py, which the apply App runs"),
    # kept: code that can write repository settings. The apply App's token runs it, and the
    # owner rules that agents do not loosen barriers by themselves.
    Sample("tools/ruleset_sync.py", True, "9 writes repository settings with the apply App's token"),
    Sample("tools/workflow_approval.py", True, "9 writes the Actions setting with the apply App's token"),
    Sample("tools/ruleset-audit.sh", True, "9 the apply job's audit step, run with the apply App's token"),
    Sample("tools/ruleset_normalize.py", True, "9 run by ruleset-audit.sh with the apply App's token"),
    Sample("tools/ruleset_code_owner.py", True, "9 run by ruleset-audit.sh with the apply App's token"),
    Sample(".github/workflows/ruleset-apply.yml", True, "9 the apply workflow, holds the App's key"),
    Sample(".github/workflows/ruleset-watch.yml", True, "9 the watch workflow, holds the App token"),
    Sample("tools/ruleset_drift_issue.py", True, "9 the watch job runs it with the App's administration write"),
    Sample("tools/ruleset_register.py", True, "9 run by ruleset_drift_issue.py with the App token"),
    Sample("tools/ruleset_generate.py", False, "released: no step runs it with the apply token"),
    Sample("tools/ruleset-apply.sh", False, "released: the owner's manual run, not run in CI"),
    Sample("tools/ts/src/commentRatioGate.ts", False, "dropped: gate code"),
    Sample("tools/ts/src/commentRatioGate.test.ts", False, "dropped: test of a gate"),
    Sample("tools/tests/run.sh", False, "dropped: runs the gates' self-tests"),
    Sample("tools/tests/codeowners_ownership.py", False, "dropped: test of CODEOWNERS"),
    Sample("tools/clause-paths.tsv", False, "dropped: discovery file"),
    Sample("tools/check-clause-index.md", False, "dropped: engineering document"),
    # dropped: lint, type, test and format configuration, and package files
    Sample("packages/tsconfig/strict-1.json", False, "dropped: tsconfig"),
    Sample("tsconfig.json", False, "dropped: tsconfig"),
    Sample("eslint.config.js", False, "dropped: lint configuration"),
    Sample("vitest.config.ts", False, "dropped: test configuration"),
    Sample(".pre-commit-config.yaml", False, "dropped: pre-commit configuration"),
    Sample(".gitignore", False, "dropped: ignore file"),
    Sample("package.json", False, "dropped: package file"),
    Sample("packages/eslint-config/package.json", False, "dropped: package file"),
    Sample("packages/eslint-config/README.md", False, "dropped: package document"),
    Sample("packages/eslint-config/src/CHANGELOG.md", False, "dropped: only the package root's"),
    Sample("packages/eslint-config/src/base.ts", False, "dropped: shared style config"),
    Sample("pnpm-workspace.yaml", False, "dropped: install settings"),
    Sample("pnpm-lock.yaml", False, "dropped: lockfile"),
    Sample(".npmrc", False, "dropped: registry settings"),
    Sample(".pnpmfile.cjs", False, "dropped: install hook"),
    # dropped: templates other than CODEOWNERS and rulesets
    Sample("templates/manifest.tsv", False, "dropped: registry of how templates are compared"),
    Sample("templates/workflows/standards.yml", False, "dropped: workflow template"),
    Sample("templates/mypy.ini", False, "dropped: drift-compared config"),
    # dropped: engineering documents and contributor pages
    Sample("docs/principles.md", False, "dropped: document"),
    Sample("docs/index.md", False, "dropped: document"),
    Sample("docs/stacks/ansible.md", False, "dropped: document"),
    Sample("CONTRIBUTING.md", False, "dropped: contributor page, arguable"),
    Sample("ADOPTION.md", False, "dropped: engineering prose"),
    Sample("RELEASING.md", False, "dropped: engineering prose"),
)

# Samples whose answer differs between the old file and the new one. The red
# run must name exactly these, so a fixture or a table edited to hide a change
# cannot pass the self-test.
RED_ON_OLD: frozenset[str] = frozenset(
    {
        ".github/workflows/guardrails-package.yml",
        ".github/workflows/release.yml",
        "CONTRIBUTING.md",
        "guardrails/README.md",
        "guardrails/install/install.py",
        "guardrails/install/owner-command.txt",
        "guardrails/managed-settings.json",
        "guardrails/package-serial",
        "guardrails/prose.py",
        "guardrails/rtk.lock",
        "guardrails/rules.json",
        "guardrails/target_repo.py",
        "guardrails/tests/make_archive.py",
        "guardrails/tests/test_tripwire.py",
        "guardrails/tripwire.py",
        "package.json",
        "packages/eslint-config/CHANGELOG.md",
        "packages/tsconfig/CHANGELOG.md",
        "packages/tsconfig/strict-1.json",
        "templates/manifest.tsv",
        "templates/workflows/standards.yml",
        "tools/check-tsconfig.sh",
        "tools/docs-site-tiers.tsv",
        "tools/floors.tsv",
        ".github/workflows/ruleset-apply.yml",
        ".github/workflows/ruleset-watch.yml",
        "tools/ruleset-apply.sh",
        "tools/ruleset_generate.py",
        "tools/tests/codeowners_ownership.py",
        "tools/tests/run.sh",
        "tools/thresholds.tsv",
        "tools/ts-promoted.tsv",
        "tools/ts/src/commentRatioGate.test.ts",
        "tools/ts/src/commentRatioGate.ts",
    }
)

# The one owner-less line allowed: it releases engineering documents inside the
# owned template directories, as they were released before the trim.
STANDARDS_RELEASED: frozenset[str] = frozenset({"/templates/**/*.md"})


@dataclass(frozen=True)
class RepoProof:
    """One repo's selection: its sample table, its owner-less lines, and a copy
    of its CODEOWNERS that the self-test sabotages (the real file for standards)."""

    name: str
    samples: tuple[Sample, ...]
    released_lines: frozenset[str]
    fixture: Path


REPOS: dict[str, RepoProof] = {
    "standards": RepoProof("standards", SAMPLES, STANDARDS_RELEASED, REAL_CODEOWNERS),
}


def check_samples(rules: list[Rule], samples: tuple[Sample, ...] = SAMPLES) -> list[str]:
    """One line per sample whose answer is not the expected one."""
    problems: list[str] = []
    for sample in samples:
        got = is_owned(rules, sample.path)
        if got != sample.owned:
            want = "owned" if sample.owned else "unowned"
            problems.append(f"{sample.path}: expected {want} ({sample.why}), got the opposite")
    return problems


def template_problems(text: str) -> list[str]:
    """What is wrong with a shared template, whatever repo reads it."""
    problems: list[str] = []
    for line in content_lines(text):
        pattern = line.split()[0]
        if pattern in CATCH_ALLS:
            problems.append(f"the shared template owns the whole tree: '{pattern}'")
        if pattern in WHOLE_GITHUB_DIRECTORY:
            problems.append(f"the shared template owns a whole .github directory: '{pattern}'")
    return problems


def content_lines(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]


def hold_reasons(text: str, is_action: bool) -> list[str]:
    """Why a workflow or action file stays owned, read from its own text.
    It stays owned when it names a secret other than GITHUB_TOKEN, carries an environment,
    grants any write permission, has no permissions block, or declares workflow_call secrets.
    """
    out: list[str] = []
    if (
        re.search(r"(?<![\w-])secrets\.(?!GITHUB_TOKEN\b)[A-Za-z_]", text)
        or re.search(r"(?<![\w-])secrets\[", text)
        or re.search(r"secrets:\s*inherit", text)
    ):
        out.append("secrets")
    if re.search(r"^\s+environment:", text, re.M):
        out.append("environment")
    if re.search(r"^\s+[a-z-]+:\s*write\s*(#.*)?$", text, re.M) or re.search(
        r"permissions:\s*write-all", text
    ):
        out.append("write permission")
    if re.search(r"workflow_call:", text) and re.search(r"^\s{4}secrets:\s*$", text, re.M):
        out.append("workflow_call secrets")
    if not is_action and not re.search(r"^permissions:", text, re.M):
        start = re.search(r"^jobs:\s*$", text, re.M)
        body = text[start.end() :] if start else ""
        pattern = r"^  (?=[A-Za-z0-9_.-]+:\s*(?:#.*)?$)"
        jobs = re.split(pattern, body, flags=re.M)[1:]
        if not jobs or any(not re.search(r"^    permissions:", job, re.M) for job in jobs):
            out.append("no permissions block")
    return out


def workflow_problems(rules: list[Rule], root: Path = ROOT) -> list[str]:
    """One line per workflow or action of this repo that matches the hold rule
    and is not owned, so a new workflow cannot be released by accident."""
    files = sorted(
        [*(root / ".github" / "workflows").glob("*.y*ml")]
        + [*(root / ".github" / "actions").glob("*/action.y*ml")]
    )
    problems: list[str] = []
    for file in files:
        rel = file.relative_to(root).as_posix()
        reasons = hold_reasons(file.read_text(encoding="utf-8"), "/actions/" in rel)
        if reasons and not is_owned(rules, rel):
            problems.append(f"{rel} matches the hold rule ({', '.join(reasons)}) but is not owned")
    return problems


# REPO-13 (H3, H4): a job that holds the apply App's token runs only paths CODEOWNERS gives
# to the owner, every python3 it runs is `python3 -P`, and the two jobs share no files (no
# artifact or cache) so an unowned job cannot change what the token job runs.
TOKEN_WORKFLOWS = ("ruleset-apply.yml", "ruleset-watch.yml")
TOKEN_MARKERS = ("create-github-app-token", "GH_TOKEN")
SHARED_FILES = ("download-artifact", "upload-artifact", "actions/cache")
JOB_HEADER = re.compile(r"^  ([A-Za-z0-9_-]+):\s*$")
RUN_KEY = re.compile(r"^\s*(?:-\s+)?run:\s*(.*)$")
LOCAL_USES = re.compile(r"\buses:\s*\./(\S+)")
TOOL_PATH = re.compile(r"(?<![\w./-])(?:\./)?(tools/[\w./-]+)")
PYTHON_WITHOUT_P = re.compile(r"\bpython3\b(?!\s+-P\b)")


def job_bodies(text: str) -> dict[str, str]:
    """The text of each job under the top-level `jobs:` key, by job name."""
    bodies: dict[str, list[str]] = {}
    current: str | None = None
    in_jobs = False
    for line in text.splitlines():
        if line.strip() and not line.startswith(" "):
            in_jobs, current = line.rstrip() == "jobs:", None
            continue
        if not in_jobs:
            continue
        header = JOB_HEADER.match(line)
        if header:
            current = header.group(1)
            bodies[current] = []
        elif current is not None:
            bodies[current].append(line)
    return {name: "\n".join(lines) for name, lines in bodies.items()}


def run_blocks(body: str) -> list[str]:
    """The script of each `run:` key: its inline text and the lines indented past it."""
    lines = body.splitlines()
    blocks: list[str] = []
    for i, line in enumerate(lines):
        match = RUN_KEY.match(line)
        if not match:
            continue
        column = line.index("run:")
        block = [match.group(1)]
        for follow in lines[i + 1:]:
            if follow.strip() and len(follow) - len(follow.lstrip()) <= column:
                break
            block.append(follow)
        blocks.append("\n".join(block))
    return blocks


def token_problems(rules: list[Rule], name: str, text: str) -> list[str]:
    """One line per token-job step that runs an unowned path or a python3 without -P."""
    problems: list[str] = []
    for job, body in job_bodies(text).items():
        if not any(marker in body for marker in TOKEN_MARKERS):
            continue
        for block in run_blocks(body):
            for path in TOOL_PATH.findall(block):
                if OWNER_TEAM not in owners_of(rules, path):
                    problems.append(f"{name}: job {job} runs {path}, which CODEOWNERS does not give to the owner")
            if PYTHON_WITHOUT_P.search(block):
                problems.append(f"{name}: job {job} runs python3 without -P")
        for path in LOCAL_USES.findall(body):
            if OWNER_TEAM not in owners_of(rules, path):
                problems.append(f"{name}: job {job} uses the local action {path}, which CODEOWNERS does not give to the owner")
    for word in SHARED_FILES:
        if word in text:
            problems.append(f"{name} shares files between jobs ({word})")
    return problems


def audit_python_problems(name: str, text: str) -> list[str]:
    """Every python3 call in the audit script that the token holds is `-P`."""
    return [
        f"{name}: line {n} runs python3 without -P"
        for n, line in enumerate(text.splitlines(), start=1)
        if not line.lstrip().startswith("#") and PYTHON_WITHOUT_P.search(line)
    ]


def token_workflow_problems(rules: list[Rule], root: Path = ROOT) -> list[str]:
    problems: list[str] = []
    for name in TOKEN_WORKFLOWS:
        text = (root / ".github" / "workflows" / name).read_text(encoding="utf-8")
        problems.extend(token_problems(rules, name, text))
    audit = (root / "tools" / "ruleset-audit.sh").read_text(encoding="utf-8")
    problems.extend(audit_python_problems("tools/ruleset-audit.sh", audit))
    return problems


def check_structure(rules: list[Rule], text: str, repo: RepoProof | None = None) -> list[str]:
    """Rules that hold whatever the sample table says."""
    repo = repo or REPOS["standards"]
    problems: list[str] = []
    for rule in rules:
        if rule.pattern in CATCH_ALLS:
            problems.append(f"catch-all pattern '{rule.pattern}'")
        for owner in rule.owners:
            if owner != OWNER_TEAM:
                problems.append(f"'{rule.pattern}' names owner {owner}, not {OWNER_TEAM}")
    # Owner-less lines release a path; only the repo's named release lines may do so.
    released = {rule.pattern for rule in rules if not rule.owners}
    if released != set(repo.released_lines):
        problems.append(
            f"owner-less lines are {sorted(released)}, expected {sorted(repo.released_lines)}"
        )
    if re.search(r"#\d+", text):
        problems.append("a work-item reference (#<digits>) appears in the file")
    problems.extend(template_problems(SHARED_TEMPLATE.read_text(encoding="utf-8")))
    shared = content_lines(SHARED_TEMPLATE.read_text(encoding="utf-8"))
    own = content_lines(text)
    if own[-len(shared) :] != shared:
        problems.append("templates/codeowners lines are not the file's final lines, in order")
    problems.extend(workflow_problems(rules))
    return problems


def problems_in_text(text: str, repo: RepoProof | None = None) -> list[str]:
    repo = repo or REPOS["standards"]
    try:
        rules = parse(text)
    except UnsupportedSyntax as err:
        return [str(err)]
    return check_samples(rules, repo.samples) + check_structure(rules, text, repo)


def run_checks(codeowners: Path, repo: RepoProof | None = None) -> list[str]:
    return problems_in_text(codeowners.read_text(encoding="utf-8"), repo)


def repo_self_test(repo: RepoProof) -> list[str]:
    """The repo's copy is green; shadowing any kept sample path with a released
    line is red on that path's own assertion; a catch-all is red."""
    failures = [f"{repo.name} green: {p}" for p in run_checks(repo.fixture, repo)]
    lines = repo.fixture.read_text(encoding="utf-8").splitlines()
    tail = len(content_lines(SHARED_TEMPLATE.read_text(encoding="utf-8")))
    start = len(lines) - tail
    for sample in repo.samples:
        if not sample.owned:
            continue
        # Appended last, so it is the last match: the path goes unowned whichever
        # line owned it before, including the shared lines that own .github/.
        shadowed = "\n".join([*lines, f"/{sample.path}"]) + "\n"
        found = problems_in_text(shadowed, repo)
        if not any(p.startswith(f"{sample.path}:") for p in found):
            failures.append(f"{repo.name} sabotage stayed green: {sample.path} shadowed")
    catch_all = "\n".join([*lines[:start], f"*  {OWNER_TEAM}", *lines[start:]]) + "\n"
    if not problems_in_text(catch_all, repo):
        failures.append(f"{repo.name} sabotage stayed green: a catch-all")
    return failures


def tree_files(ref: str) -> list[str]:
    result = subprocess.run(
        ["git", "-C", str(ROOT), "ls-tree", "-r", "--name-only", ref],
        check=True,
        capture_output=True,
        text=True,
    )
    return [line for line in result.stdout.splitlines() if line]


def count(codeowners: Path, ref: str) -> int:
    files = tree_files(ref)
    before = parse(OLD_CODEOWNERS.read_text(encoding="utf-8"))
    after = parse(codeowners.read_text(encoding="utf-8"))
    owned_before = {f for f in files if is_owned(before, f)}
    owned_after = {f for f in files if is_owned(after, f)}
    print(f"files in {ref}: {len(files)}")
    print(f"owned before: {len(owned_before)}")
    print(f"owned after: {len(owned_after)}")
    print(f"newly owned: {len(owned_after - owned_before)}")
    print(f"no longer owned: {len(owned_before - owned_after)}")
    for path in sorted(owned_before - owned_after):
        print(f"  released: {path}")
    # Added paths are tallied by directory, since a kept directory adds many.
    added: dict[str, int] = {}
    for path in owned_after - owned_before:
        directory = path.rsplit("/", 1)[0] if "/" in path else "(root)"
        added[directory] = added.get(directory, 0) + 1
    for directory in sorted(added):
        print(f"  added in {directory}: {added[directory]}")
    # The invariant of the trim: a path with no owner before has none after.
    return 1 if owned_after - owned_before else 0


def self_test() -> int:
    failures: list[str] = []

    # The matcher itself, on a tiny file: last match wins, an owner-less line
    # releases, a trailing slash needs a directory, ** crosses directories.
    rules = parse(
        "/a/ @t\n"
        "/a/**/*.md\n"
        "/a/keep.md @t\n"
        "*.lock @t\n"
        "/b/*.txt @t\n"
        "docs/ @t\n"
    )
    cases = {
        "a/x.py": True,
        "a/x.md": False,
        "a/deep/er/x.md": False,
        "a/keep.md": True,
        "a": False,
        "z.lock": True,
        "z/y.lock": True,
        "b/x.txt": True,
        "b/c/x.txt": False,
        "docs/x": True,
        "n/docs/x": True,
    }
    for path, want in cases.items():
        if is_owned(rules, path) != want:
            failures.append(f"matcher: {path} expected {want}")
    for bad in ("!a/ @t", "[ab]/ @t", "a\\ b @t"):
        try:
            parse(bad)
        except UnsupportedSyntax:
            continue
        failures.append(f"matcher: '{bad}' was not refused")

    # Red: the old file gets the table wrong at exactly the changed paths.
    red = run_checks(OLD_CODEOWNERS)
    named = {p.split(":")[0] for p in red if ": expected " in p}
    if named != RED_ON_OLD:
        failures.append(
            "red: the old file's mismatches are not the expected set; "
            f"missing {sorted(RED_ON_OLD - named)}, unexpected {sorted(named - RED_ON_OLD)}"
        )

    # Green: the real file passes everything.
    failures.extend(f"green: {p}" for p in run_checks(REAL_CODEOWNERS))

    # Sabotage the real file in memory: each kept line dropped on its own is red.
    real_text = REAL_CODEOWNERS.read_text(encoding="utf-8")
    for keep in ("/LICENSE", "/README.md", "CLAUDE.md", "/.github/workflows/ci.yml"):
        kept_text = "\n".join(
            ln for ln in real_text.splitlines() if ln.split()[:1] != [keep]
        )
        if kept_text == real_text:
            failures.append(f"sabotage: the line '{keep}' is not in the real file")
        elif not check_samples(parse(kept_text)):
            failures.append(f"sabotage: removing the '{keep}' line was not caught")
    # A line that releases a kept path after the owned lines, and a catch-all.
    released = real_text.rstrip("\n") + "\n/README.md\n"
    if not check_samples(parse(released)):
        failures.append("sabotage: releasing README.md was not caught")
    catch_all = real_text.replace("/templates/rulesets/ ", "* ", 1)
    if not any("catch-all" in p for p in check_structure(parse(catch_all), catch_all)):
        failures.append("sabotage: a catch-all was not caught")

    # The hold rule reads every workflow of this repo: the real file is green, and
    # dropping the line that owns a matching workflow is red on that workflow.
    if workflow_problems(parse(real_text)):
        failures.append("green: a workflow that matches the hold rule is not owned")
    watch_line = ["/.github/workflows/ruleset-watch.yml"]
    watch_dropped = "\n".join(ln for ln in real_text.splitlines() if ln.split()[:1] != watch_line)
    if not any("ruleset-watch.yml" in p for p in workflow_problems(parse(watch_dropped))):
        failures.append("sabotage: releasing ruleset-watch.yml was not caught")
    reads = {
        "a secret": ("env:\n  T: ${{ secrets.TOKEN }}\n", "secrets"),
        "an environment": ("jobs:\n  a:\n    environment: prod\n", "environment"),
        "a write": ("permissions:\n  contents: write\n", "write permission"),
        "no block": ("on: push\njobs:\n  a:\n    runs-on: x\n", "no permissions block"),
    }
    for name, (snippet, reason) in reads.items():
        if reason not in hold_reasons(snippet, False):
            failures.append(f"hold rule: {name} was not read")
    if hold_reasons("env:\n  T: ${{ secrets.GITHUB_TOKEN }}\npermissions: {}\n", False):
        failures.append("hold rule: GITHUB_TOKEN alone must not match")

    # REPO-13 (H3, H4): the real token jobs are green, and each sabotage of a copy is red.
    if token_workflow_problems(parse(real_text)):
        failures.append("green: a token job runs an unowned path, or python3 without -P")
    wf_dir = ROOT / ".github" / "workflows"
    apply_text = (wf_dir / "ruleset-apply.yml").read_text(encoding="utf-8")
    watch_text = (wf_dir / "ruleset-watch.yml").read_text(encoding="utf-8")
    audit_text = (ROOT / "tools" / "ruleset-audit.sh").read_text(encoding="utf-8")
    generate_step = (
        "      - name: Generate\n        env:\n          GH_TOKEN: x\n"
        "        run: python3 -P tools/ruleset_generate.py\n"
    )
    probe_step = "      - name: Probe\n        run: python3 -P tools/ruleset_unowned.py\n"
    sabotaged = [
        ("the apply job runs python3 without -P", "ruleset-apply.yml",
         apply_text.replace("python3 -P tools/ruleset_sync.py", "python3 tools/ruleset_sync.py"),
         apply_text),
        ("the apply job runs an unowned generate step", "ruleset-apply.yml",
         apply_text.replace("      - name: Apply\n", generate_step + "      - name: Apply\n", 1),
         apply_text),
        ("the watch job runs an unowned probe", "ruleset-watch.yml",
         watch_text.rstrip("\n") + "\n" + probe_step, watch_text),
        ("the audit script runs python3 -c without -P", "tools/ruleset-audit.sh",
         audit_text.replace("python3 -P -c", "python3 -c", 1), audit_text),
    ]
    for label, name, text, original in sabotaged:
        if text == original:
            failures.append(f"sabotage not applied: {label}")
            continue
        if name.endswith(".sh"):
            caught = audit_python_problems(name, text)
        else:
            caught = token_problems(parse(real_text), name, text)
        if not caught:
            failures.append(f"sabotage: {label} was not caught")

    # The shared template must not own a whole .github directory again.
    template_text = SHARED_TEMPLATE.read_text(encoding="utf-8")
    if template_problems(template_text):
        failures.append("green: the shared template owns a whole directory")
    for line in ("/.github/", "/.github/workflows/", "**/.github/actions/", "*"):
        if not template_problems(f"{template_text}{line}  {OWNER_TEAM}\n"):
            failures.append(f"sabotage: the template line '{line}' was not caught")

    # Every repo's table: its copy is green, and no kept sample can be shadowed.
    for repo in REPOS.values():
        failures.extend(repo_self_test(repo))

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print("codeowners_ownership.py: self-test passed")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Prove what CODEOWNERS owns.")
    parser.add_argument("--codeowners", type=Path, default=REAL_CODEOWNERS)
    parser.add_argument("--tree-ref", default="origin/main")
    parser.add_argument("--count", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)

    if args.self_test:
        return self_test()
    repo = REPOS["standards"]
    if args.count:
        return count(args.codeowners, args.tree_ref)
    problems = run_checks(args.codeowners, repo)
    problems += token_workflow_problems(parse(args.codeowners.read_text(encoding="utf-8")))
    for problem in problems:
        print(f"FAIL: {problem}")
    if problems:
        return 1
    print(f"codeowners_ownership.py [{repo.name}]: {len(repo.samples)} sample paths and the structural rules hold")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

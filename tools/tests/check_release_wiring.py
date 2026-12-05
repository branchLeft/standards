#!/usr/bin/env python3
"""The release workflow opens its pull request with a scoped App token and nothing else holds it.
Usage: check_release_wiring.py [WORKFLOW] | --self-test. Rules: check_release_wiring.md.
"""

from __future__ import annotations

import re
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
PRIVATE_KEY = re.compile(r"secrets\.[A-Za-z0-9_]*PRIVATE_KEY")
PUSH = re.compile(r"\bgit\s+push\b")
PULL_REQUEST = re.compile(r"\bgh\s+pr\b")
REPOSITORY_CODE = re.compile(r"\b(?:pnpm|npm|npx|yarn|node|python3?|make|bash|sh)\b|(?:^|\s)\./")
PERSIST_FALSE = re.compile(r"\s+persist-credentials:\s*false\s*$")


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


def check_text(text: str) -> list[str]:
    """Every way `text` departs from the release wiring, one line each."""
    problems: list[str] = []
    above, jobs = split_workflow(live_lines(text))
    mints = [(job, i) for job in jobs for i, step in enumerate(job.steps) if any(MINT.search(line) for line in step.lines)]
    if not mints:
        problems.append("no create-github-app-token step: the release token is minted nowhere")
    ids = {job.steps[i].step_id for job, i in mints}
    ids.discard(None)
    token_ref = re.compile(r"\$\{\{\s*steps\.(?:%s)\.outputs\.token\s*\}\}" % "|".join(re.escape(str(x)) for x in sorted(ids, key=str)) if ids else r"(?!)")

    if any(token_ref.search(line) for line in above):
        problems.append("the release token is set outside a step, at the workflow level")
    if any(PRIVATE_KEY.search(line) for line in above):
        problems.append("the App private key is read outside the token step, at the workflow level")

    for job in jobs:
        where = f"job {job.name}"
        minting = [i for i, step in enumerate(job.steps) if any(MINT.search(line) for line in step.lines)]
        if minting and not any(re.fullmatch(r"    environment:\s*%s\s*" % ENVIRONMENT, line) for line in job.head):
            problems.append(f"{where}: the job that mints the release token does not run in the {ENVIRONMENT} environment")
        if any(token_ref.search(line) for line in job.head):
            problems.append(f"{where}: the release token is set outside a step, at the job level")
        if any(PRIVATE_KEY.search(line) for line in job.head):
            problems.append(f"{where}: the App private key is read outside the token step, at the job level")

        pushes = pulls = 0
        for i, step in enumerate(job.steps):
            label = f"{where} step {step.name!r}"
            if any(CHECKOUT.search(line) for line in step.lines) and not any(PERSIST_FALSE.fullmatch(line) for line in step.lines):
                problems.append(f"{label}: a checkout does not set persist-credentials: false")
            for line in step.lines:
                use = MINT.search(line)
                if use is None:
                    continue
                pin, tag = use.group(1), use.group(2)
                if not PINNED.fullmatch(pin):
                    problems.append(f"{label}: create-github-app-token is pinned to {pin!r}, not a 40-character commit SHA")
                if tag is None or not TAG.fullmatch(tag):
                    problems.append(f"{label}: create-github-app-token pin carries no vX.Y.Z comment")
            if i not in minting and any(PRIVATE_KEY.search(line) for line in step.lines):
                problems.append(f"{label}: the App private key is read outside the token step")
            if i in minting or not any(token_ref.search(line) for line in step.lines):
                continue
            run = step.run_body
            is_push, is_pull = bool(PUSH.search(run)), bool(PULL_REQUEST.search(run))
            if minting and i < minting[0]:
                problems.append(f"{label}: the release token is read before it is minted")
            if not (is_push or is_pull):
                problems.append(f"{label}: the release token reaches a step that is neither a git push nor a gh pr step")
            elif REPOSITORY_CODE.search(run):
                problems.append(f"{label}: the release token reaches a step that runs repository code")
            pushes += is_push
            pulls += is_pull
        if minting and pushes == 0:
            problems.append(f"{where}: no git push step uses the release token")
        if minting and pulls == 0:
            problems.append(f"{where}: no gh pr step uses the release token")
    return problems


@dataclass(frozen=True)
class Sabotage:
    name: str
    mutate: Callable[[str], str]
    expect: str


def sabotages() -> list[Sabotage]:
    token = "${{ steps.token.outputs.token }}"
    mint_line = "actions/create-github-app-token@f418cff399f7aef4c2f0ad47e25ca7a6abbdd6fc # v3.4.0"
    new_step = "      - name: Test\n        run: echo hi\n        env:\n          T: " + token + "\n\n"
    rebuild = "      # Rebuilds the release branch from main every run"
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
        Sabotage("token in a later step that is neither push nor pr", lambda t: t.replace(rebuild, new_step + rebuild, 1), "neither a git push nor a gh pr step"),
        Sabotage(
            "token in a later third-party action",
            lambda t: t.replace(rebuild, "      - uses: example/some-action@v1\n        with:\n          token: " + token + "\n\n" + rebuild, 1),
            "neither a git push nor a gh pr step",
        ),
        Sabotage(
            "token at job level",
            lambda t: t.replace("      RELEASE_BRANCH: changeset-release/main\n", "      RELEASE_BRANCH: changeset-release/main\n      T: " + token + "\n", 1),
            "outside a step, at the job level",
        ),
        Sabotage("token at workflow level", lambda t: t.replace("concurrency:\n", "env:\n  T: " + token + "\n\nconcurrency:\n", 1), "outside a step, at the workflow level"),
        Sabotage(
            "push step runs repository code",
            lambda t: t.replace("          git checkout -B changeset-release/main\n", "          pnpm run build\n          git checkout -B changeset-release/main\n", 1),
            "runs repository code",
        ),
        Sabotage(
            "private key read by the push step",
            lambda t: t.replace("          APP_TOKEN: " + token, "          APP_TOKEN: " + token + "\n          K: ${{ secrets.RELEASE_APP_PRIVATE_KEY }}", 1),
            "private key is read outside the token step",
        ),
        Sabotage("push step no longer uses the token", lambda t: t.replace("APP_TOKEN: " + token, "APP_TOKEN: ${{ github.token }}", 1), "no git push step uses the release token"),
        Sabotage("pr step no longer uses the token", lambda t: t.replace("GH_TOKEN: " + token, "GH_TOKEN: ${{ github.token }}", 1), "no gh pr step uses the release token"),
        Sabotage("token action pinned to a tag", lambda t: t.replace(mint_line, "actions/create-github-app-token@v3.4.0", 1), "not a 40-character commit SHA"),
        Sabotage("token action pinned to a branch", lambda t: t.replace(mint_line, "actions/create-github-app-token@main", 1), "not a 40-character commit SHA"),
        Sabotage("token action pinned to a short SHA", lambda t: t.replace(mint_line, "actions/create-github-app-token@f418cff # v3.4.0", 1), "not a 40-character commit SHA"),
        Sabotage("token action pin without a version comment", lambda t: t.replace(mint_line, mint_line.split(" #")[0], 1), "carries no vX.Y.Z comment"),
        Sabotage("token step removed", lambda t: re.sub(r"      - name: Mint the release token\n.*?\n\n", "", t, count=1, flags=re.S), "minted nowhere"),
    ]


def self_test() -> int:
    failures: list[str] = []
    text = REAL.read_text()
    for problem in check_text(text):
        failures.append(f"the real workflow is red: {problem}")
    cases = sabotages()
    for case in cases:
        mutated = case.mutate(text)
        if mutated == text:
            failures.append(f"{case.name}: the mutation changed nothing, so it proves nothing")
            continue
        found = check_text(mutated)
        if not any(case.expect in line for line in found):
            failures.append(f"{case.name}: not reported ({case.expect!r}); got {found}")
    for failure in failures:
        print(f"FAIL: {failure}", file=sys.stderr)
    if not failures:
        print(f"check_release_wiring.py: self-test passed ({len(cases)} sabotages red, real workflow green)")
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

#!/usr/bin/env python3
"""REPO-15: CI that can weaken a barrier has a code owner.

Fails when one of these has no owner in CODEOWNERS:

* any file under .github/actions/ or .github/scripts/, whatever it holds;
* any file under .github/workflows/ that is not an ordinary workflow.

An ordinary workflow parses as YAML, names no secret but the default token,
names no environment, has a top-level `permissions` block with no block in it
granting more than read, does not trigger on `pull_request_target` or
`workflow_run`, calls only ordinary reusable workflows, is called by no local
workflow that is not ordinary, and runs no standards gate. Documents (`.md`)
under .github/workflows/ are not workflows and are not judged.

It does not follow `.standards.mode` or `.standardsignore`: a control that an
advisory setting can switch off is not one.

    workflow_owner_scope.py [ROOT]     judge the repository at ROOT (default .)
    workflow_owner_scope.py --self-test
"""

from __future__ import annotations

import argparse
import importlib
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Set, Tuple

# Every file in these has an owner: what a job runs from them is not read from text.
OWNED_FOLDERS = (".github/actions", ".github/scripts")
WORKFLOWS = ".github/workflows"
CODEOWNERS_LOCATIONS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
YAML_SUFFIXES = (".yml", ".yaml")

# Characters YAML 1.1 reads as line breaks and YAML 1.2 does not, so the two
# readers could see different documents.
AMBIGUOUS_BREAKS = ("\x85", "\u2028", "\u2029")

SECRET_CONTEXT = re.compile(
    r"(?<![\w.-])secrets\b(?!\s*(?:\.\s*GITHUB_TOKEN\b|\[\s*'GITHUB_TOKEN'\s*\]))",
    re.IGNORECASE,
)
GATE_PATHS = re.compile(r"\.standards/tools\b|\.claude/hooks/run_tests\.sh", re.IGNORECASE)
# Other repositories' reusable workflows that hold no named secret, environment or
# write permission. Every other one a job calls makes the caller the owner's: this
# gate reads one repository, so it cannot look. A release tag or full commit only,
# since a branch can be rewritten under the caller.
ORDINARY_CALLEES = ("docs-lint", "image-scan", "nightly-image-rescan", "opv-lint")
ORDINARY_CALL = re.compile(
    r"^branchLeft/github-workflows/\.github/workflows/(?:%s)\.yml@(?:v\d+\.\d+\.\d+|[0-9a-f]{40})$"
    % "|".join(ORDINARY_CALLEES)
)
SELF_REFERENCE = re.compile(r"^(?P<repo>[\w.-]+/[\w.-]+)/(?P<path>\.github/workflows/[^@]+)@")
OWNER = re.compile(r"^(?:@[\w.-]+(?:/[\w.-]+)?|[^\s@]+@[^\s@]+\.[^\s@]+)$")


@dataclass
class Workflow:
    """Why one workflow is not ordinary (nothing: it is), and what it calls here."""

    reasons: List[str] = field(default_factory=list)
    calls: List[str] = field(default_factory=list)

    def add(self, reason: str) -> None:
        if reason not in self.reasons:
            self.reasons.append(reason)


def load_yaml(text: str) -> object:
    """Parse with every scalar kept as text, so `on` stays `on`."""
    yaml = importlib.import_module("yaml")
    loaded: object = yaml.load(text, Loader=yaml.BaseLoader)
    return loaded


def children(node: object) -> List[object]:
    if isinstance(node, dict):
        return [*node.keys(), *node.values()]
    if isinstance(node, list):
        return list(node)
    return []


def has_cycle(document: object) -> bool:
    """An anchor that holds itself."""
    above: Set[int] = set()
    done: Set[int] = set()
    stack: List[Tuple[object, bool]] = [(document, False)]
    while stack:
        node, leaving = stack.pop()
        if not isinstance(node, (dict, list)):
            continue
        if leaving:
            above.discard(id(node))
            done.add(id(node))
        elif id(node) in above:
            return True
        elif id(node) not in done:
            above.add(id(node))
            stack.append((node, True))
            stack.extend((child, False) for child in children(node))
    return False


def walk(document: object) -> Iterator[Tuple[Optional[str], object]]:
    """Every (lower-cased key or None, value) pair and item, each container once."""
    stack: List[object] = [document]
    seen: Set[int] = set()
    while stack:
        node = stack.pop()
        if id(node) in seen:
            continue
        if isinstance(node, (dict, list)):
            seen.add(id(node))
        if isinstance(node, dict):
            for key, value in node.items():
                yield str(key).lower(), value
        for child in children(node):
            yield None, child
            stack.append(child)


def values_of(mapping: object, name: str) -> List[object]:
    """Every value under this key, whatever its case."""
    if not isinstance(mapping, dict):
        return []
    return [value for key, value in mapping.items() if str(key).lower() == name]


def references_secret(expression_text: str) -> bool:
    return SECRET_CONTEXT.search(expression_text) is not None


def names_a_secret(key: Optional[str], value: object) -> bool:
    if not isinstance(value, str):
        return False
    if key == "if":
        return references_secret(value)
    return "${{" in value and references_secret(value.split("${{", 1)[1])


def runs_a_gate(text: str) -> bool:
    lines = (line for line in text.split("\n") if not line.lstrip().startswith("#"))
    return GATE_PATHS.search("\n".join(lines)) is not None


def grants_write(permissions: object) -> bool:
    """Anything other than an explicit read or none is treated as a write."""
    if isinstance(permissions, str):
        return permissions.strip().lower() != "read-all"
    if isinstance(permissions, dict):
        return any(str(v).strip().lower() not in ("read", "none") for v in permissions.values())
    return True


def trigger_names(triggers: object) -> List[str]:
    if isinstance(triggers, str):
        return [triggers]
    if isinstance(triggers, list):
        return [str(item) for item in triggers]
    if isinstance(triggers, dict):
        return [str(key) for key in triggers]
    return []


def unread(reason: str, workflows: Sequence[str]) -> Workflow:
    """Calls that cannot be read may be any call, so all of them are assumed."""
    return Workflow(reasons=[reason], calls=list(workflows))


def judge_call(result: Workflow, called: object, workflows: Sequence[str], repository: str) -> None:
    """A job handing itself to a reusable workflow."""
    reference = called.strip() if isinstance(called, str) else ""
    if ORDINARY_CALL.match(reference):
        return
    if reference.startswith("./") and reference[2:] in workflows:
        result.calls.append(reference[2:])
        return
    result.add("calls a reusable workflow not known to be ordinary")
    match = SELF_REFERENCE.match(reference)
    if match and repository and match.group("repo").lower() == repository.lower():
        if match.group("path") in workflows:
            result.calls.append(match.group("path"))


def judge_document(document: object, workflows: Sequence[str], repository: str) -> Workflow:
    result = Workflow()
    for key, value in walk(document):
        if key == "<<":
            result.add("has a merge key, which cannot be judged")
            result.calls.extend(workflows)
        if names_a_secret(key, value):
            result.add("names a secret")
        if isinstance(value, str) and runs_a_gate(value):
            result.add("runs a standards gate")

    if not values_of(document, "permissions"):
        result.add("has no top-level permissions block")
    blocks = values_of(document, "permissions")
    for triggers in values_of(document, "on"):
        for name in trigger_names(triggers):
            if name.lower() in ("pull_request_target", "workflow_run"):
                result.add("triggers on %s" % name.lower())
        for reusable in values_of(triggers, "workflow_call"):
            if values_of(reusable, "secrets"):
                result.add("names a secret")
    for jobs in values_of(document, "jobs"):
        if not isinstance(jobs, dict):
            result.add("`jobs` is not a mapping, so it cannot be judged")
            result.calls.extend(workflows)
            continue
        for job in jobs.values():
            if not isinstance(job, dict):
                result.add("a job is not a mapping, so it cannot be judged")
                result.calls.extend(workflows)
                continue
            if values_of(job, "secrets"):
                result.add("a job has a `secrets` key")
            if values_of(job, "environment"):
                result.add("a job names an environment")
            blocks += values_of(job, "permissions")
            for called in values_of(job, "uses"):
                judge_call(result, called, workflows, repository)
    if any(grants_write(block) for block in blocks):
        result.add("permissions grant more than read")
    return result


def judge_workflow(root: Path, name: str, workflows: Sequence[str], repository: str) -> Workflow:
    """What one file's own text makes it. Anything unreadable is not ordinary."""
    if (root / name).is_symlink():
        return unread("is a symbolic link, which cannot be judged", workflows)
    if not name.lower().endswith(YAML_SUFFIXES):
        return Workflow(reasons=["is not a YAML workflow"])
    try:
        text = (root / name).read_text(encoding="utf-8-sig")
        if any(mark in text for mark in AMBIGUOUS_BREAKS):
            return unread("holds a line-break character YAML readers disagree on", workflows)
        document = load_yaml(text)
        if has_cycle(document):
            return unread("has an anchor that holds itself", workflows)
        return judge_document(document, workflows, repository)
    except Exception as problem:  # whatever stops the reading, the file cannot be judged
        return unread("not readable as YAML (%s)" % type(problem).__name__, workflows)


def files_under(root: Path, directory: str) -> List[str]:
    """Every file, and every link to a folder, under one directory."""
    found: List[str] = []
    for current, folders, files in os.walk(root / directory, followlinks=False):
        links = [f for f in folders if (Path(current) / f).is_symlink()]
        found += [(Path(current) / name).relative_to(root).as_posix() for name in files + links]
    return sorted(found)


def spread(judged: Dict[str, Workflow]) -> None:
    """Carry "not ordinary" both ways along local calls until nothing changes.

    Down, because a callee of such a workflow runs with what its caller holds;
    up, because a caller of one is not ordinary itself.
    """
    changed = True
    while changed:
        changed = False
        for name, workflow in judged.items():
            for called in workflow.calls:
                if workflow.reasons and not judged[called].reasons:
                    judged[called].add("is called by %s, which is not ordinary" % name)
                    changed = True
                elif judged[called].reasons and not workflow.reasons:
                    workflow.add("calls %s, which is not ordinary" % called)
                    changed = True


def judge(root: Path, repository: str = "") -> Dict[str, List[str]]:
    """Every file that needs an owner, with why."""
    needs: Dict[str, List[str]] = {}
    for directory in OWNED_FOLDERS:
        for name in files_under(root, directory):
            needs[name] = ["is under %s/" % directory]
    workflows = [f for f in files_under(root, WORKFLOWS) if not f.lower().endswith(".md")]
    judged = {name: judge_workflow(root, name, workflows, repository) for name in workflows}
    spread(judged)
    needs.update({name: workflow.reasons for name, workflow in judged.items() if workflow.reasons})
    return needs


def translate(pattern: str) -> "re.Pattern[str]":
    """One CODEOWNERS pattern as GitHub reads it, over a repository-relative path."""
    directory_only = pattern.endswith("/")
    body = pattern.strip("/")
    anchored = pattern.startswith("/") or "/" in body
    out: List[str] = []
    index = 0
    while index < len(body):
        if body.startswith("**/", index):
            out.append("(?:.*/)?")
            index += 3
        elif body.startswith("**", index):
            out.append(".*")
            index += 2
        elif body[index] == "*":
            out.append("[^/]*")
            index += 1
        elif body[index] == "?":
            out.append("[^/]")
            index += 1
        else:
            out.append(re.escape(body[index]))
            index += 1
    prefix = "^" if anchored else "^(?:.*/)?"
    if directory_only:
        tail = "/.*"
    elif body.endswith("/*"):
        tail = ""  # `docs/*` does not reach into sub-folders
    else:
        tail = "(?:/.*)?"
    return re.compile(prefix + "".join(out) + tail + "$")


def owners_of(codeowners: str, path: str) -> List[str]:
    """The last matching line wins, including one that names no owner."""
    owners: List[str] = []
    for raw in codeowners.split("\n"):
        line = re.sub(r"(^|\s)#.*$", "", raw).strip()
        if not line:
            continue
        pattern, *tokens = line.split()
        # GitHub skips a line with syntax it does not support.
        if pattern.startswith("!") or any(c in pattern for c in "[]\\"):
            continue
        if translate(pattern).match(path):
            owners = [t for t in tokens if OWNER.match(t)]
    return owners


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def codeowners_text(root: Path) -> str:
    for location in CODEOWNERS_LOCATIONS:
        if (root / location).is_file():
            return read_text(root / location)
    return ""


def unowned(root: Path, repository: str = "") -> Dict[str, List[str]]:
    text = codeowners_text(root)
    return {n: why for n, why in judge(root, repository).items() if not owners_of(text, n)}


def check(root: Path, repository: str) -> int:
    findings = unowned(root, repository)
    for name, why in findings.items():
        print(
            "::error file=%s::REPO-15 %s needs a code owner (%s) and has none in CODEOWNERS. "
            "Add an owner line for it, which the owner merges." % (name, name, "; ".join(why))
        )
    total = len(judge(root, repository))
    print("workflow owner scope: %d need an owner, %d have none" % (total, len(findings)))
    return 1 if findings else 0


def self_test() -> int:
    """A workflow using a secret with no owner fails, and passes once owned."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / ".github" / "workflows").mkdir(parents=True)
        (root / ".github" / "workflows" / "deploy.yml").write_text(
            "on: push\npermissions: {}\njobs:\n  a:\n    steps:\n      - run: x\n        env:\n"
            "          K: ${{ secrets.DEPLOY_KEY }}\n",
            encoding="utf-8",
        )
        red = list(unowned(root))
        (root / ".github" / "CODEOWNERS").write_text("/.github/workflows/deploy.yml @o\n", encoding="utf-8")
        green = list(unowned(root))
    if red != [".github/workflows/deploy.yml"] or green:
        print("  FAIL workflow_owner_scope.py: red=%s green=%s" % (red, green))
        return 1
    print("workflow_owner_scope.py: self-test passed")
    return 0


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0] if __doc__ else None)
    parser.add_argument("root", nargs="?", default=".")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(list(argv))
    if args.self_test:
        return self_test()
    try:
        importlib.import_module("yaml")
    except ImportError:
        print("ERROR: PyYAML is not importable, so nothing was judged", file=sys.stderr)
        return 2
    root = Path(args.root).resolve()
    repository = os.environ.get("GITHUB_REPOSITORY", "")
    return check(root, repository)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

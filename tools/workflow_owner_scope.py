#!/usr/bin/env python3
"""REPO-15: every secret-bearing workflow, action and script has a code owner.

Reads every file under .github/workflows/, .github/actions/ and .github/scripts/,
decides which are secret-bearing, and fails when one has no owner in CODEOWNERS.
A file that cannot be read with confidence is treated as secret-bearing.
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

SCOPE_DIRECTORIES = (".github/workflows", ".github/actions", ".github/scripts")
CODEOWNERS_LOCATIONS = (".github/CODEOWNERS", "CODEOWNERS", "docs/CODEOWNERS")
YAML_SUFFIXES = (".yml", ".yaml")
MANIFESTS = ("action.yml", "action.yaml")
# Documents nothing runs.
PROSE_SUFFIXES = (".md",)

# Characters YAML 1.1 reads as line breaks and YAML 1.2 does not, so the two
# readers could see different documents.
AMBIGUOUS_BREAKS = ("\x85", "\u2028", "\u2029")

SECRET_CONTEXT = re.compile(
    r"(?<![\w.-])secrets\b(?!\s*(?:\.\s*GITHUB_TOKEN\b|\[\s*'GITHUB_TOKEN'\s*\]))",
    re.IGNORECASE,
)
ENFORCEMENT = re.compile(
    r"codeowners|standards/\.github/workflows/(?:standards|docs-lint)\.ya?ml"
    r"|^\./\.github/workflows/(?:standards|docs-lint)\.ya?ml|\.standards/tools/"
    r"|tools/tests/run\.sh|standards-audit|workflow_owner_scope",
    re.IGNORECASE | re.MULTILINE,
)
# Other repositories' reusable workflows that hold no named secret, environment or
# write permission. Every other one a job calls is taken to be secret-bearing: this
# gate reads one repository, so it cannot look. A release tag or full commit only,
# since a branch can be rewritten under the caller.
ORDINARY_CALLEES = ("docs-lint", "image-scan", "nightly-image-rescan", "opv-lint")
ORDINARY_CALL = re.compile(
    r"^branchLeft/github-workflows/\.github/workflows/(?:%s)\.yml@(?:v\d+\.\d+\.\d+|[0-9a-f]{40})$"
    % "|".join(ORDINARY_CALLEES)
)
SELF_REFERENCE = re.compile(r"^(?P<repo>[\w.-]+/[\w.-]+)/(?P<path>\.github/[^@]+)@")
SCRIPTS_DIRECTORY_USE = re.compile(r"\.github/scripts(?!/[\w./-]*\w\.\w+)")
OWNER = re.compile(r"^(?:@[\w.-]+(?:/[\w.-]+)?|[^\s@]+@[^\s@]+\.[^\s@]+)$")


@dataclass
class Analysis:
    """What one file says about itself, and what it pulls in."""

    reasons: List[str] = field(default_factory=list)
    # Text that can name another file or a check: `uses`, `run` and script bodies.
    strings: List[str] = field(default_factory=list)
    uses: List[str] = field(default_factory=list)

    def add(self, reason: str) -> None:
        if reason not in self.reasons:
            self.reasons.append(reason)


def load_yaml(text: str) -> object:
    """Parse with every scalar kept as text, so `on` stays `on`."""
    yaml = importlib.import_module("yaml")
    loaded: object = yaml.load(text, Loader=yaml.BaseLoader)
    return loaded


def walk(node: object) -> Iterator[Tuple[Optional[str], object]]:
    """Every (lower-cased key or None, value) pair and item, each container once."""
    stack: List[object] = [node]
    seen: Set[int] = set()
    while stack:
        current = stack.pop()
        if isinstance(current, (dict, list)):
            if id(current) in seen:
                continue
            seen.add(id(current))
        if isinstance(current, dict):
            for key, value in current.items():
                yield str(key).lower(), value
                yield None, key
                stack.append(key)
                stack.append(value)
        elif isinstance(current, list):
            for value in current:
                yield None, value
                stack.append(value)


def lowered(mapping: object) -> Dict[str, object]:
    if not isinstance(mapping, dict):
        return {}
    return {str(key).lower(): value for key, value in mapping.items()}


def without_comment_lines(text: str) -> str:
    return "\n".join(line for line in text.split("\n") if not line.lstrip().startswith("#"))


def references_secret(expression_text: str) -> bool:
    return SECRET_CONTEXT.search(expression_text) is not None


def grants_write(permissions: object) -> bool:
    """Anything other than an explicit read or none is treated as a write."""
    if isinstance(permissions, str):
        return permissions.strip().lower() not in ("read-all", "")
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


def calls_unknown_workflow(job: Dict[str, object]) -> bool:
    """A job handing itself to a reusable workflow this gate cannot read."""
    called = job.get("uses")
    if called is None:
        return False
    if not isinstance(called, str):
        return True
    reference = called.strip()
    return not (reference.startswith("./") or ORDINARY_CALL.match(reference))


def analyse_yaml(text: str) -> Analysis:
    result = Analysis()
    if any(mark in text for mark in AMBIGUOUS_BREAKS):
        result.add("secret: holds a line-break character YAML readers disagree on")
    try:
        document = load_yaml(text)
    except Exception as problem:  # any parser failure means the file cannot be judged
        result.add("secret: not readable as YAML (%s)" % type(problem).__name__)
        result.strings.append(text)
        return result

    for key, value in walk(document):
        if key == "secrets":
            result.add("secret: has a `secrets` key")
        if key == "<<":
            result.add("secret: has a merge key, which cannot be judged")
        if key == "permissions" and grants_write(value):
            result.add("write: permissions grant write")
        if key == "if" and isinstance(value, str) and references_secret(value):
            result.add("secret: references a secret")
        if isinstance(value, str) and "${{" in value and references_secret(value.split("${{", 1)[1]):
            result.add("secret: references a secret")
        if key == "uses" and isinstance(value, str):
            result.uses.append(value.strip())
            result.strings.append(value.strip())
        if key == "run" and isinstance(value, str):
            result.strings.append(without_comment_lines(value))
        if key in ("working-directory", "script", "shell", "entrypoint", "args") and isinstance(value, str):
            result.strings.append(value)
        if key in ("main", "pre", "post") and isinstance(value, str):
            result.strings.append(value)
        # A path handed over as a variable is still a path the step can run.
        if key in ("env", "with") and isinstance(value, dict):
            result.strings.extend(v for v in value.values() if isinstance(v, str) and ".github/" in v)

    top = lowered(document)
    names = {name.lower() for name in trigger_names(top.get("on"))}
    for trigger in ("pull_request_target", "workflow_run"):
        if trigger in names:
            result.add("trigger: triggers on %s" % trigger)
    jobs = top.get("jobs")
    if isinstance(jobs, dict):
        for job in jobs.values():
            if "environment" in lowered(job):
                result.add("environment: a job names an environment")
            if calls_unknown_workflow(lowered(job)):
                result.add("calls: calls a reusable workflow not known to be ordinary")
    elif jobs is not None:
        result.add("secret: `jobs` is not a mapping, so it cannot be judged")
    return result


def scoped_files(root: Path) -> List[str]:
    found: List[str] = []
    for directory in SCOPE_DIRECTORIES:
        for current, _dirs, files in os.walk(root / directory, followlinks=False):
            for name in list(files) + [d for d in _dirs if (Path(current) / d).is_symlink()]:
                found.append((Path(current) / name).relative_to(root).as_posix())
    return sorted(found)


def read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return ""


def local_targets(root: Path, reference: str, repository: str) -> List[str]:
    """The files here a `uses:` can name.

    A path under a checkout folder (`./src/.github/actions/a`) is also read from
    its `.github/` part.
    """
    match = SELF_REFERENCE.match(reference)
    if match and repository and match.group("repo").lower() == repository.lower():
        relative = match.group("path")
    elif reference.startswith("./"):
        relative = reference[2:]
    else:
        return []
    relative = relative.split("@")[0]
    candidates = [relative]
    if ".github/" in relative:
        candidates.append(relative[relative.index(".github/"):])
    found: List[str] = []
    for candidate in candidates:
        path = os.path.normpath(candidate)
        if path.startswith(".."):
            continue
        for name in ("", "action.yml", "action.yaml"):
            target = Path(path) / name
            if (root / target).is_file():
                found.append(target.as_posix())
                break
    return sorted(set(found))


def script_references(strings: Sequence[str], scripts: Sequence[str]) -> List[str]:
    """The .github/scripts/ files these strings run, or every one when they name the folder."""
    text = "\n".join(strings)
    if SCRIPTS_DIRECTORY_USE.search(text):
        return list(scripts)
    found: List[str] = []
    for script in scripts:
        name = script.rsplit("/", 1)[-1]
        patterns = [r"(?<![\w.-])%s(?![\w-])" % re.escape(name)]
        if name.endswith(".py"):
            stem = re.escape(name[:-3])
            # `import a, stem`, `from .stem`, `import scripts.stem`, `-m scripts.stem`.
            patterns.append(
                r"(?:\bimport\s+(?:[\w.]+\s*,\s*)*|\bfrom\s+|-m\s+)(?:\.+|(?:\w+\.)*)%s\b" % stem
            )
        if any(re.search(pattern, text) for pattern in patterns):
            found.append(script)
    return found


def analyse(root: Path, name: str) -> Analysis:
    """What one file's own text makes it."""
    if (root / name).is_symlink():
        return Analysis(reasons=["secret: is a symbolic link, which cannot be judged"])
    if name.endswith(PROSE_SUFFIXES):
        return Analysis()
    text = read_text(root / name)
    if name.lower().endswith(YAML_SUFFIXES) and not name.startswith(".github/scripts/"):
        analysis = analyse_yaml(text)
    else:
        analysis = Analysis(strings=[without_comment_lines(text)])
    if ENFORCEMENT.search("\n".join(analysis.strings)):
        analysis.add("owner check: runs a standards gate or a check on the owner's paths")
    return analysis


def action_references(strings: Sequence[str], files: Sequence[str]) -> List[str]:
    """Files under .github/actions/ named by path, or by the folder that holds them."""
    text = "\n".join(strings)
    candidates = [
        f for f in files
        if f.startswith(".github/actions/") and not f.endswith(PROSE_SUFFIXES)
    ]
    found: List[str] = []
    for path in re.findall(r"\.github/actions/[\w./-]+", text):
        path = path.rstrip("./")
        found += [f for f in candidates if f == path or f.startswith(path + "/")]
    return sorted(set(found))


def neighbours(name: str, files: Sequence[str], action_dirs: Sequence[str]) -> List[str]:
    """The files one script can import or source without naming them in a way text shows.

    All of .github/scripts/ for a script there; the rest of its folder for a file
    of an action other than the manifest.
    """
    folder, _, base = name.rpartition("/")
    if name.startswith(".github/scripts/"):
        folder = ".github/scripts"
    elif name.startswith(".github/actions/") and base not in MANIFESTS:
        folder = max((d for d in action_dirs if name.startswith(d + "/")), key=len, default=folder)
    else:
        return []
    return [
        f for f in files
        if f.startswith(folder + "/") and f != name
        and not f.endswith(PROSE_SUFFIXES) and f.rsplit("/", 1)[-1] not in MANIFESTS
    ]


def judge(root: Path, repository: str = "") -> Dict[str, List[str]]:
    """Every secret-bearing file under the three folders, with why."""
    files = scoped_files(root)
    scripts = [f for f in files if f.startswith(".github/scripts/")]
    action_dirs = [
        f.rsplit("/", 1)[0]
        for f in files
        if f.startswith(".github/actions/") and f.rsplit("/", 1)[-1] in MANIFESTS
    ]

    analyses: Dict[str, Analysis] = {}
    calls: Dict[str, List[str]] = {}
    uses: Dict[str, List[str]] = {}
    queue = list(files)
    while queue:
        name = queue.pop()
        if name in analyses:
            continue
        analysis = analyse(root, name)
        analyses[name] = analysis
        called: List[str] = []
        for reference in analysis.uses:
            targets = local_targets(root, reference, repository)
            if reference.startswith("./") and not targets:
                analysis.add("calls: calls a local path that is not a file in this repository")
            called.extend(targets)
        uses[name] = called
        ran = [s for s in analysis.strings if s not in analysis.uses]
        named = script_references(ran, scripts) + action_references(ran, files)
        calls[name] = called + [n for n in named if n != name]
        queue.extend(calls[name])

    checks = {n for n, a in analyses.items() if any(r.startswith("owner check") for r in a.reasons)}
    # The files beside an action.yml are part of the action.
    members: Dict[str, List[str]] = {}
    for manifest, analysis in list(analyses.items()):
        directory, _, base = manifest.rpartition("/")
        if base not in MANIFESTS or directory not in action_dirs:
            continue
        members[manifest] = [
            f for f in files
            if f.startswith(directory + "/") and f != manifest and not f.endswith(PROSE_SUFFIXES)
        ]
        # A member the manifest names is one the action runs.
        calls[manifest] += script_references(analysis.strings, members[manifest])

    bearing: Dict[str, List[str]] = {n: list(a.reasons) for n, a in analyses.items() if a.reasons}
    changed = True
    while changed:
        changed = False
        for parent in analyses:
            for child in calls[parent]:
                # Up: calling a bearing action or workflow, or running a
                # script that is itself a check.
                is_call = child in uses.get(parent, [])
                if parent not in bearing and child in bearing and (is_call or child in checks):
                    if child in checks:
                        checks.add(parent)
                    bearing[parent] = ["calls: calls %s" % child]
                    changed = True
            # Down: what a bearing file runs receives its token and secrets.
            if parent in bearing:
                beside = neighbours(parent, files, action_dirs)
                for child in calls[parent] + members.get(parent, []) + beside:
                    if child not in bearing:
                        bearing[child] = ["run or importable by the secret-bearing %s" % parent]
                        changed = True
    return {name: bearing[name] for name in files if name in bearing}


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
            "::error file=%s::REPO-15 %s is secret-bearing (%s) and has no owner in CODEOWNERS. "
            "Add an owner line for it, which the owner merges." % (name, name, "; ".join(why))
        )
    total = len(judge(root, repository))
    print("workflow owner scope: %d secret-bearing, %d without an owner" % (total, len(findings)))
    return 1 if findings else 0


def self_test() -> int:
    """A workflow using a secret with no owner fails, and passes once owned."""
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / ".github" / "workflows").mkdir(parents=True)
        (root / ".github" / "workflows" / "deploy.yml").write_text(
            "on: push\njobs:\n  a:\n    steps:\n      - run: x\n        env:\n"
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

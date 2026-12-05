#!/usr/bin/env python3
"""Fail a PR that changes a released package with no changeset (`pnpm changeset --empty` opts out).
Usage: changeset_gate.py [--base REF] [--head-ref NAME --author LOGIN]
       (REF defaults to origin/main; NAME and LOGIN are the PR's head branch and author)
       changeset_gate.py --self-test    (proves the matcher still matches)

The one exemption is changesets' own release pull request: head branch
`changeset-release/main`, opened by the release workflow, whose diff only bumps
`version` in packages/*/package.json, writes package CHANGELOGs and deletes
.changeset/*.md. Anything else on that branch is gated like any other PR.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path, PurePosixPath

RELEASE_BRANCH = "changeset-release/main"
# The login the release workflow opens its pull request as: the branchleft-release
# GitHub App. Not github-actions[bot]: a pull request opened with GITHUB_TOKEN
# triggers no CI, so the release workflow uses the App token instead. Not
# branchleft-agent[bot] either: the release App is its own identity, so the
# exemption is not shared with the agents' App.
RELEASE_AUTHOR = "branchleft-release[bot]"
VERSION_PATTERN = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?")


def released_package_dirs(root: Path) -> dict[str, str]:
    """Map each released package's directory (packages/x) to its name."""
    released: dict[str, str] = {}
    for manifest in sorted((root / "packages").glob("*/package.json")):
        data = json.loads(manifest.read_text(encoding="utf-8"))
        if data.get("private") is True:
            continue
        released[manifest.parent.relative_to(root).as_posix()] = data["name"]
    return released


def changed_released_packages(
    changed_files: list[str], released: dict[str, str]
) -> dict[str, str]:
    """Return the released packages that a changed file falls under."""
    touched: dict[str, str] = {}
    for path in changed_files:
        parts = PurePosixPath(path).parts
        for directory, name in released.items():
            dir_parts = PurePosixPath(directory).parts
            # Whole path segments, so packages/tsconfig-extra is not packages/tsconfig.
            if len(parts) > len(dir_parts) and parts[: len(dir_parts)] == dir_parts:
                touched[directory] = name
    return touched


def is_changeset(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return (
        len(parts) == 2
        and parts[0] == ".changeset"
        and parts[1].endswith(".md")
        and parts[1] != "README.md"
    )


def _is_package_file(path: str, filename: str) -> bool:
    parts = PurePosixPath(path).parts
    return len(parts) == 3 and parts[0] == "packages" and parts[2] == filename


def only_version_differs(before: str, after: str) -> bool:
    """True when two package.json texts differ in nothing but a plain semver `version`."""
    try:
        old, new = json.loads(before), json.loads(after)
    except ValueError:
        return False
    if not isinstance(old, dict) or not isinstance(new, dict):
        return False
    version = new.get("version")
    if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version):
        return False
    old.pop("version", None)
    new.pop("version", None)
    return old == new


def is_release_pull_request(
    head_ref: str | None,
    author: str | None,
    changes: list[tuple[str, str]],
    version_only: Callable[[str], bool],
    symlinks: frozenset[str] = frozenset(),
) -> bool:
    """True only for changesets' release PR, judged by branch, author and diff.

    `changes` holds (status, path) with status A, M or D, renames not detected.
    `version_only(path)` says whether that package.json differs only in version.
    `symlinks` holds the changed paths whose new content is a symlink; any of
    them refuses the exemption, whatever the path is.
    """
    if head_ref != RELEASE_BRANCH or author != RELEASE_AUTHOR or not changes:
        return False
    for status, path in changes:
        if path in symlinks:
            return False
        if _is_package_file(path, "package.json"):
            allowed = status == "M" and version_only(path)
        elif _is_package_file(path, "CHANGELOG.md"):
            allowed = status in ("A", "M")
        elif is_changeset(path):
            allowed = status == "D"
        else:
            allowed = False
        if not allowed:
            return False
    return True


def missing_changeset_message(
    changed_files: list[str], added_files: list[str], released: dict[str, str]
) -> str | None:
    """Return the failure message, or None when the diff is acceptable."""
    touched = changed_released_packages(changed_files, released)
    if not touched:
        return None
    if any(is_changeset(path) for path in added_files):
        return None
    names = ", ".join(sorted(touched.values()))
    return (
        f"Changed released package(s) {names} with no changeset added. "
        "Run `pnpm changeset` (or `pnpm changeset --empty` for no release) "
        "and commit the .changeset/*.md file in this PR."
    )


def _git_text(args: list[str], root: Path) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout


def _raw_changes(
    diff: str, root: Path
) -> tuple[list[tuple[str, str]], frozenset[str]]:
    """(status letter, path) per changed file, and the paths now holding a symlink.

    `--raw -z` gives the new file mode (120000 for a symlink) and NUL-terminated
    paths, so git never quotes a non-ASCII path. Renames are a delete and an add.
    """
    tokens = _git_text(["diff", "--raw", "-z", "--no-renames", diff], root).split("\0")
    changes: list[tuple[str, str]] = []
    symlinks: set[str] = set()
    index = 0
    while index + 1 < len(tokens) and tokens[index]:
        # Metadata is ":oldmode newmode oldsha newsha STATUS", then the path.
        fields = tokens[index].split()
        path = tokens[index + 1]
        changes.append((fields[-1], path))
        if fields[1] == "120000":
            symlinks.add(path)
        index += 2
    return changes, frozenset(symlinks)


def self_test() -> int:
    """Prove the matcher still fails a bare release and passes the two opt-ins."""
    released = {"packages/a": "@branchleft/a"}
    failures = []
    if missing_changeset_message(["packages/a/x.ts"], [], released) is None:
        failures.append("released change with no changeset passed")
    if missing_changeset_message(
        ["packages/a/x.ts", ".changeset/c.md"], [".changeset/c.md"], released
    ) is not None:
        failures.append("released change with an added changeset failed")
    if missing_changeset_message(["docs/x.md"], [], released) is not None:
        failures.append("non-package change failed")
    if missing_changeset_message(["packages/a-extra/x.ts"], [], released) is not None:
        failures.append("sibling directory matched a package")
    if is_release_pull_request(
        "feature/x", RELEASE_AUTHOR, [("D", ".changeset/c.md")], lambda _: True
    ):
        failures.append("non-release branch was exempted")
    if is_release_pull_request(
        RELEASE_BRANCH, "someone", [("D", ".changeset/c.md")], lambda _: True
    ):
        failures.append("non-release author was exempted")
    if is_release_pull_request(
        RELEASE_BRANCH, "github-actions[bot]", [("D", ".changeset/c.md")], lambda _: True
    ):
        failures.append("the GITHUB_TOKEN identity was exempted")
    if is_release_pull_request(
        RELEASE_BRANCH, "branchleft-agent[bot]", [("D", ".changeset/c.md")], lambda _: True
    ):
        failures.append("the agents' App identity was exempted")
    if not is_release_pull_request(
        RELEASE_BRANCH, RELEASE_AUTHOR, [("D", ".changeset/c.md")], lambda _: True
    ):
        failures.append("genuine release pull request was not exempted")
    for failure in failures:
        print(f"self-test: {failure}", file=sys.stderr)
    if failures:
        return 1
    print("changeset gate self-test: ok")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", default="origin/main")
    parser.add_argument("--head-ref", default=None, help="the PR's head branch name")
    parser.add_argument("--author", default=None, help="the PR author's login")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    root = Path(__file__).resolve().parent.parent
    diff = f"{args.base}...HEAD"
    changes, symlinks = _raw_changes(diff, root)
    changed = [path for _, path in changes]
    # Added only: editing a changeset that already exists opts nothing out.
    added = [path for status, path in changes if status == "A"]
    merge_base = _git_text(["merge-base", args.base, "HEAD"], root).strip()

    def version_only(path: str) -> bool:
        before = _git_text(["show", f"{merge_base}:{path}"], root)
        return only_version_differs(before, _git_text(["show", f"HEAD:{path}"], root))

    if is_release_pull_request(
        args.head_ref, args.author, changes, version_only, symlinks
    ):
        print("changeset gate: ok (release pull request)")
        return 0
    message = missing_changeset_message(changed, added, released_package_dirs(root))
    if message is None:
        print("changeset gate: ok")
        return 0
    print(f"::error::{message}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())

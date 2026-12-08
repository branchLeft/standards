#!/usr/bin/env python3
"""Package the tripwire for a root-owned install, with a MANIFEST.sha256.

    build_manifest.py --out DIR     copy the install files into DIR and write
                                    DIR/MANIFEST.sha256 over them
    build_manifest.py --check DIR   verify a package directory against its manifest

The manifest is `sha256sum` output, `<64 hex digits>  <name>`, one line per file,
sorted in C order, never listing itself: the shape the runbook wrapper's install
verifies, so the owner can compare it by eye with `shasum -a 256` of the files.
Only the files the hook needs at run time are installed: the program, its text reader and its table.
Nothing here installs anything; the install is the owner's step.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
from pathlib import Path
from typing import Dict, List, Optional

INSTALL_FILES = ("tripwire.py", "prose.py", "rules.json")
MANIFEST_NAME = "MANIFEST.sha256"
LINE_RE = re.compile(r"^([0-9a-f]{64})  ([A-Za-z0-9._/-]+)$")
SOURCE = Path(__file__).resolve().parent.parent


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest_text(directory: Path) -> str:
    """The manifest lines for INSTALL_FILES as found in `directory`."""
    names = sorted(INSTALL_FILES, key=lambda name: name.encode())
    return "".join(f"{digest(directory / name)}  {name}\n" for name in names)


def build(source: Path, out: Path) -> str:
    """Copy the install files from `source` into `out` and write the manifest there."""
    out.mkdir(parents=True, exist_ok=True)
    for name in INSTALL_FILES:
        shutil.copyfile(source / name, out / name)
    text = manifest_text(out)
    (out / MANIFEST_NAME).write_text(text, encoding="utf-8")
    return text


def check(directory: Path) -> List[str]:
    """One line per way `directory` differs from its manifest; empty when it matches."""
    try:
        lines = (directory / MANIFEST_NAME).read_text(encoding="utf-8").splitlines()
    except OSError as err:
        return [f"cannot read {MANIFEST_NAME}: {err.strerror}"]
    listed: Dict[str, str] = {}
    problems: List[str] = []
    for line in lines:
        found = LINE_RE.match(line)
        if found is None:
            problems.append(f"malformed manifest line: {line[:80]!r}")
        else:
            listed[found.group(2)] = found.group(1)
    if sorted(listed) != sorted(INSTALL_FILES):
        problems.append(f"the manifest lists {sorted(listed)}, expected {sorted(INSTALL_FILES)}")
    for name, want in listed.items():
        target = directory / name
        if not target.is_file() or digest(target) != want:
            problems.append(f"{name} is missing or differs from the manifest")
    present = {p.name for p in directory.iterdir()} - {MANIFEST_NAME}
    problems.extend(f"{name} is not in the manifest" for name in sorted(present - set(listed)))
    return problems


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build or check the tripwire package.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--out", type=Path, help="directory to write the package into")
    group.add_argument("--check", type=Path, help="package directory to verify")
    args = parser.parse_args(argv)
    if args.out is not None:
        sys.stdout.write(build(SOURCE, args.out))
        return 0
    problems = check(args.check)
    for problem in problems:
        sys.stderr.write(f"FAIL: {problem}\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

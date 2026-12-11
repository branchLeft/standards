#!/usr/bin/env python3
"""Package the tripwire, its settings and the rtk program for a root-owned install.

    build_manifest.py --out DIR --rtk FILE [--zip ZIP]
                                    lay the package out in DIR (the files below, the program
                                    at bin/rtk, and beside FILE its LICENSE-rtk and rtk-source.txt,
                                    which fetch_rtk.py writes there) and write DIR/MANIFEST.sha256
                                    over them; with --zip also write one reproducible zip of DIR
    build_manifest.py --check DIR   verify a package directory against its manifest

The package is laid out as it is installed: the tripwire, its text reader, its rule table, this
installer, the rtk program in bin/, and the managed settings file that points at them. The manifest
is `sha256sum` output, `<64 hex digits>  <name>`, one line per file, sorted in C order, never listing
itself, so the owner can compare it by eye with `shasum -a 256` of the files.
Nothing here installs anything; the install is the owner's step.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import shutil
import stat
import sys
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# (name inside the package, mode, where it lands): a test holds this equal to install.PAYLOAD.
PAYLOAD: Tuple[Tuple[str, int, str], ...] = (
    ("bin/LICENSE-rtk", 0o644, "folder"),
    ("bin/rtk", 0o755, "folder"),
    ("bin/rtk-source.txt", 0o644, "folder"),
    ("install.py", 0o644, "folder"),
    ("managed-settings.json", 0o644, "managed"),
    ("prose.py", 0o644, "folder"),
    ("rules.json", 0o644, "folder"),
    ("tripwire.py", 0o644, "folder"),
)
INSTALL_FILES = tuple(name for name, _, _ in PAYLOAD)
MANIFEST_NAME = "MANIFEST.sha256"
LINE_RE = re.compile(r"^([0-9a-f]{64})  ([A-Za-z0-9._/-]+)$")
SOURCE = Path(__file__).resolve().parent.parent
ZIP_TIME = (2020, 1, 1, 0, 0, 0)  # a fixed time, so the same files always give the same zip


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def manifest_text(directory: Path) -> str:
    """The manifest lines for INSTALL_FILES as found in `directory`."""
    names = sorted(INSTALL_FILES, key=lambda name: name.encode())
    return "".join(f"{digest(directory / name)}  {name}\n" for name in names)


def build(source: Path, out: Path, rtk: Path) -> str:
    """Lay the package out in `out` from `source` (guardrails/) and the rtk program, write the manifest."""
    (out / "bin").mkdir(parents=True, exist_ok=True)
    sources: Dict[str, Path] = {name: source / name for name in INSTALL_FILES}
    sources["install.py"] = source / "install" / "install.py"
    sources["bin/rtk"] = rtk
    sources["bin/LICENSE-rtk"] = rtk.parent / "LICENSE-rtk"
    sources["bin/rtk-source.txt"] = rtk.parent / "rtk-source.txt"
    missing = [str(path) for path in sources.values() if not path.is_file()]
    if missing:
        raise FileNotFoundError(f"missing from the package: {', '.join(missing)}")
    for name, mode, _ in PAYLOAD:
        shutil.copyfile(sources[name], out / name)
        os.chmod(out / name, mode)
    os.chmod(out, 0o755)
    os.chmod(out / "bin", 0o755)
    text = manifest_text(out)
    (out / MANIFEST_NAME).write_text(text, encoding="utf-8")
    os.chmod(out / MANIFEST_NAME, 0o644)
    return text


def make_zip(directory: Path, target: Path) -> str:
    """One reproducible zip of a checked package directory; the sha256 of the zip."""
    names = sorted([*INSTALL_FILES, MANIFEST_NAME], key=lambda name: name.encode())
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        folder = zipfile.ZipInfo("bin/", ZIP_TIME)
        folder.create_system = 3
        folder.external_attr = ((stat.S_IFDIR | 0o755) << 16) | 0x10
        archive.writestr(folder, b"")
        for name in names:
            info = zipfile.ZipInfo(name, ZIP_TIME)
            info.create_system = 3
            mode = 0o755 if name == "bin/rtk" else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, (directory / name).read_bytes())
    return hashlib.sha256(target.read_bytes()).hexdigest()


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
        if not target.is_file() or target.is_symlink() or digest(target) != want:
            problems.append(f"{name} is missing or differs from the manifest")
    present = {str(p.relative_to(directory)) for p in directory.rglob("*") if not p.is_dir()}
    present -= {MANIFEST_NAME}
    problems.extend(f"{name} is not in the manifest" for name in sorted(present - set(listed)))
    return problems


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Build or check the guardrails package.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--out", type=Path, help="directory to write the package into")
    group.add_argument("--check", type=Path, help="package directory to verify")
    parser.add_argument("--rtk", type=Path, help="the rtk program to put at bin/rtk (with --out)")
    parser.add_argument("--zip", type=Path, help="also write the package as one zip (with --out)")
    args = parser.parse_args(argv)
    if args.out is not None:
        if args.rtk is None:
            parser.error("--out needs --rtk")
        try:
            sys.stdout.write(build(SOURCE, args.out, args.rtk))
        except OSError as err:
            sys.stderr.write(f"STOP: {err}\n")
            return 1
        if args.zip is not None:
            problems = check(args.out)
            for problem in problems:
                sys.stderr.write(f"FAIL: {problem}\n")
            if problems:
                return 1
            sys.stdout.write(f"{make_zip(args.out, args.zip)}  {args.zip.name}\n")
        return 0
    problems = check(args.check)
    for problem in problems:
        sys.stderr.write(f"FAIL: {problem}\n")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())

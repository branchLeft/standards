#!/usr/bin/env python3
"""Fetch the pinned rtk release and take its one program out, checking the digest first.

    fetch_rtk.py --lock rtk.lock --out FILE [--from-file TARBALL] [--licence-from-file LICENSE]

`rtk.lock` names an upstream release asset and its sha256, the digest GitHub publishes for that
asset. The digest is checked on the bytes before anything opens them; the archive must then hold
exactly one regular file named rtk, which is written to FILE with mode 0755. Any other member, a
link, a path with a folder in it, or a size over the cap stops the build. --from-file reads a
tarball from disk instead of the network (tests); the digest check is the same.

The program's licence travels with it. The upstream archive holds only the program, so the licence
text is fetched from the same tag, checked against `licence_sha256` in the lock, and written beside
the program as LICENSE-rtk with a small rtk-source.txt naming the repository, version and digests.
A missing or changed licence stops the build.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Dict, List, Optional

LOCK_KEYS = ("asset", "licence", "licence_sha256", "repository", "sha256", "url", "version")
LICENCE_NAME, SOURCE_NAME = "LICENSE-rtk", "rtk-source.txt"
MAX_ARCHIVE = 50_000_000
MAX_PROGRAM = 100_000_000
HEX64 = re.compile(r"^[0-9a-f]{64}$")
VERSION = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+$")


def read_lock(path: Path) -> Dict[str, str]:
    """The lock, or a ValueError naming what is wrong with it."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise ValueError(f"cannot read {path}: {err}") from err
    if not isinstance(raw, dict) or sorted(raw) != list(LOCK_KEYS):
        raise ValueError(f"{path} must be an object with exactly the keys {', '.join(LOCK_KEYS)}")
    lock: Dict[str, str] = {}
    for key in LOCK_KEYS:
        if not isinstance(raw[key], str):
            raise ValueError(f"{path}: {key} must be a string")
        lock[key] = raw[key]
    if not HEX64.match(lock["sha256"]) or not HEX64.match(lock["licence_sha256"]):
        raise ValueError(f"{path}: sha256 and licence_sha256 must be 64 lowercase hex digits")
    if not VERSION.match(lock["version"]):
        raise ValueError(f"{path}: version must look like 1.2.3")
    want = f"https://github.com/{lock['repository']}/releases/download/v{lock['version']}/{lock['asset']}"
    if lock["url"] != want:
        raise ValueError(f"{path}: url must be {want}")
    if not re.match(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$", lock["repository"]) or "/" in lock["asset"]:
        raise ValueError(f"{path}: repository or asset has an unexpected shape")
    return lock


def download(url: str) -> bytes:
    if not url.startswith("https://"):
        raise ValueError(f"{url} is not an https address")
    request = urllib.request.Request(url, headers={"User-Agent": "branchleft-guardrails-build"})
    with urllib.request.urlopen(request, timeout=120) as response:
        data: bytes = response.read(MAX_ARCHIVE + 1)
    if len(data) > MAX_ARCHIVE:
        raise ValueError(f"{url} is larger than {MAX_ARCHIVE} bytes")
    return data


def program_from(data: bytes) -> bytes:
    """The bytes of the one regular file named rtk in a gzip tarball, or a ValueError."""
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError) as err:
        raise ValueError(f"the archive cannot be read: {err}") from err
    with archive:
        members = archive.getmembers()
        names = [member.name for member in members]
        if len(members) != 1:
            raise ValueError(f"the archive must hold exactly one file, rtk; it holds {names}")
        member = members[0]
        if member.name not in ("rtk", "./rtk") or not member.isreg():
            raise ValueError(f"the archive's one member must be a regular file named rtk, not {member.name!r}")
        if member.size > MAX_PROGRAM:
            raise ValueError(f"rtk is larger than {MAX_PROGRAM} bytes")
        handle = archive.extractfile(member)
        if handle is None:
            raise ValueError("rtk cannot be read from the archive")
        return handle.read()


def licence_url(lock: Dict[str, str]) -> str:
    return f"https://raw.githubusercontent.com/{lock['repository']}/v{lock['version']}/LICENSE"


def licence_text(lock: Dict[str, str], licence: Optional[Path]) -> bytes:
    """The upstream licence at the pinned tag, or a ValueError: missing, changed or not the licence named."""
    try:
        data = licence.read_bytes() if licence is not None else download(licence_url(lock))
    except (OSError, ValueError, urllib.error.URLError) as err:
        raise ValueError(f"the licence of {lock['repository']} v{lock['version']} cannot be fetched: {err}") from err
    got = hashlib.sha256(data).hexdigest()
    if got != lock["licence_sha256"]:
        raise ValueError(f"the licence's digest is {got}, not the {lock['licence_sha256']} pinned in the lock")
    if lock["licence"] == "Apache-2.0" and not (b"Apache License" in data and b"Version 2.0" in data):
        raise ValueError("the licence file does not read as the Apache License, Version 2.0")
    return data


def fetch(lock: Dict[str, str], out: Path, tarball: Optional[Path], licence: Optional[Path] = None) -> str:
    """Write the program to `out` and its licence and source note beside it; return the sha256 of the program."""
    data = tarball.read_bytes() if tarball is not None else download(lock["url"])
    got = hashlib.sha256(data).hexdigest()
    if got != lock["sha256"]:
        raise ValueError(f"the asset's digest is {got}, not the {lock['sha256']} pinned in the lock; nothing was opened")
    program = program_from(data)
    text = licence_text(lock, licence)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(program)
    os.chmod(out, 0o755)
    (out.parent / LICENCE_NAME).write_bytes(text)
    os.chmod(out.parent / LICENCE_NAME, 0o644)
    program_sha = hashlib.sha256(program).hexdigest()
    (out.parent / SOURCE_NAME).write_text(
        f"rtk {lock['version']}\n"
        f"source: https://github.com/{lock['repository']} (tag v{lock['version']})\n"
        f"licence: {lock['licence']}; the text is in {LICENCE_NAME}, beside the program\n"
        f"upstream asset: {lock['asset']}, sha256 {lock['sha256']}\n"
        f"program (bin/rtk) sha256: {program_sha}\n", encoding="utf-8")
    os.chmod(out.parent / SOURCE_NAME, 0o644)
    return program_sha


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch the pinned rtk program.")
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--from-file", type=Path, dest="tarball", help="read the tarball from disk (tests)")
    parser.add_argument("--licence-from-file", type=Path, dest="licence", help="read the licence from disk (tests)")
    args = parser.parse_args(argv)
    try:
        lock = read_lock(args.lock)
        program = fetch(lock, args.out, args.tarball, args.licence)
    except (ValueError, OSError) as err:
        sys.stderr.write(f"STOP: {err}\n")
        return 1
    sys.stdout.write(f"rtk {lock['version']} from {lock['repository']} ({lock['licence']}): "
                     f"asset sha256 {lock['sha256']}, program sha256 {program}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

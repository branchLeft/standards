#!/usr/bin/env python3
"""Publish the guardrails package as a GitHub release, once, and check what GitHub holds.

    publish_release.py --repo OWNER/REPO --tag TAG --zip ZIP --target SHA [--gh GH]

The release is named for the commit and carries the zip as its one asset. This never replaces
anything: an existing release is read and checked, not changed (there is no upload, edit, delete or
clobber call in this file), and the checks are the same for a release it just made.

The owner's fixed command takes the tag and the zip's sha256 from the release page, so that value must
be on the page and must be the zip's. The digest is computed here from the zip, written into the release
notes on one fixed line, and compared with the digest GitHub shows for the asset. Any difference, or no
digest from GitHub after a few tries, is a failure, as is any asset other than the zip.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

ASSET = "branchleft-guardrails.zip"
TAG_RE = re.compile(r"^guardrails-[0-9a-f]{12}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REPO_RE = re.compile(r"^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$")


def notes_line(zip_sha: str) -> str:
    """The one line of the release notes that carries the digest."""
    return f"{ASSET} sha256: {zip_sha}"


def notes_for(tag: str, target: str, zip_sha: str) -> str:
    return (f"Guardrails package {tag}, built and rehearsed by the Guardrails package workflow at {target}.\n"
            f"{notes_line(zip_sha)}\n"
            "The owner's fixed command takes this tag and this digest.")


class Release:
    """What GitHub says about one release: its asset names, their digests (or None) and its notes."""

    def __init__(self, assets: Dict[str, Optional[str]], body: str) -> None:
        self.assets, self.body = assets, body


def run_gh(gh: Sequence[str], args: Sequence[str]) -> "subprocess.CompletedProcess[str]":
    return subprocess.run([*gh, *args], capture_output=True, text=True, check=False, timeout=120)


def read_release(gh: Sequence[str], repo: str, tag: str) -> Optional[Release]:
    """The release, None when GitHub says there is none, a RuntimeError for any other failure."""
    done = run_gh(gh, ["api", f"repos/{repo}/releases/tags/{tag}"])
    if done.returncode != 0:
        if "Not Found" in done.stderr or "HTTP 404" in done.stderr:
            return None
        raise RuntimeError(f"gh api could not read the release {tag}: {done.stderr.strip()[:200]}")
    try:
        found = json.loads(done.stdout)
        assets: Dict[str, Optional[str]] = {}
        for asset in found["assets"]:
            digest = asset.get("digest")
            assets[str(asset["name"])] = digest if isinstance(digest, str) and digest else None
        body = found.get("body") or ""
    except (ValueError, KeyError, TypeError, AttributeError) as err:
        raise RuntimeError(f"gh api gave an answer for {tag} that cannot be read: {err}") from err
    return Release(assets, str(body))


def problems_with(release: Release, zip_sha: str) -> List[str]:
    """Why the release is not the zip's, one line each; empty when it is."""
    found: List[str] = []
    if sorted(release.assets) != [ASSET]:
        found.append(f"the release holds {sorted(release.assets)}, not exactly [{ASSET!r}]")
    elif release.assets[ASSET] is None:
        found.append("GitHub shows no digest for the asset")
    elif release.assets[ASSET] != f"sha256:{zip_sha}":
        found.append(f"GitHub shows {release.assets[ASSET]} for the asset, the zip is sha256:{zip_sha}")
    if notes_line(zip_sha) not in release.body.splitlines():
        found.append(f"the release notes do not carry the line {notes_line(zip_sha)!r}")
    return found


def publish(gh: Sequence[str], repo: str, tag: str, zip_path: Path, target: str, tries: int = 6,
            wait: float = 5.0, sleep: Callable[[float], None] = time.sleep) -> int:
    zip_sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    existing = read_release(gh, repo, tag)
    if existing is None:
        made = run_gh(gh, ["release", "create", tag, str(zip_path), "--repo", repo, "--target", target,
                           "--title", f"Guardrails package {tag}", "--notes", notes_for(tag, target, zip_sha)])
        if made.returncode != 0:
            sys.stderr.write(f"STOP: the release {tag} could not be created: {made.stderr.strip()[:200]}\n")
            return 1
        say(f"created the release {tag}")
    else:
        say(f"the release {tag} exists already (a re-run); it is checked below and not changed")
    why: List[str] = []
    for attempt in range(tries):
        release = read_release(gh, repo, tag)
        why = [f"the release {tag} cannot be found"] if release is None else problems_with(release, zip_sha)
        waiting = release is not None and ASSET in release.assets and release.assets[ASSET] is None
        if not why or not waiting or attempt == tries - 1:
            break
        sleep(wait)  # GitHub fills the digest in a moment after the upload
    if why:
        for line in why:
            sys.stderr.write(f"STOP: {line}\n")
        return 1
    say(f"{tag}: the asset's digest on GitHub, and the line in the notes, are both sha256 {zip_sha}")
    return 0


def say(text: str) -> None:
    sys.stdout.write(text + "\n")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Publish the guardrails package release, once.")
    parser.add_argument("--repo", required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--zip", required=True, type=Path, dest="zip_path")
    parser.add_argument("--target", required=True)
    parser.add_argument("--gh", default="gh", help="the gh program (tests give a pretend one)")
    parser.add_argument("--tries", type=int, default=6)
    parser.add_argument("--wait", type=float, default=5.0)
    args = parser.parse_args(argv)
    if not (REPO_RE.match(args.repo) and TAG_RE.match(args.tag) and SHA_RE.match(args.target)):
        sys.stderr.write("STOP: the repository, tag or commit is not in the expected shape\n")
        return 1
    if not args.tag.endswith(args.target[:12]):
        sys.stderr.write("STOP: the tag does not name the commit it is made for\n")
        return 1
    try:
        return publish([args.gh], args.repo, args.tag, args.zip_path, args.target, args.tries, args.wait)
    except (OSError, RuntimeError, subprocess.SubprocessError) as err:
        sys.stderr.write(f"STOP: {err}\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())

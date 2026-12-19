#!/usr/bin/env python3
"""Detect or cut the release tag for a merged release pull request.

  detect --repo ORG/REPO --sha SHA   prints cut=true and tag=vX.Y.Z, or cut=false.
  cut --repo ORG/REPO --sha SHA      creates the annotated tag on SHA with the App token.

The version is the one shared version of packages/*/package.json. Stops on
disagreeing manifests, a non-semver version, or an existing tag. The tag
object is unsigned (the API cannot sign); see RELEASING.md. Tests:
tools/tests/test_release_tag.py.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

RELEASE_HEAD = "changeset-release/main"
SEMVER = re.compile(r"\d+\.\d+\.\d+")
# The tagger check_release_tag.py demands (its APP_TAGGER_NAME and APP_TAGGER_EMAIL_SUFFIX).
APP_TAGGER_NAME = "branchleft-release[bot]"
APP_TAGGER_EMAIL_SUFFIX = "+branchleft-release[bot]@users.noreply.github.com"


class ReleaseError(Exception):
    """A release that must not be cut; the message says why."""


@dataclass(frozen=True)
class Decision:
    cut: bool
    tag: str = ""


def is_release_merge(pulls: list[dict[str, object]], sha: str) -> bool:
    """Whether `sha` is the merge commit of a merged release pull request into main."""
    for pull in pulls:
        head = pull.get("head")
        base = pull.get("base")
        if not isinstance(head, dict) or not isinstance(base, dict):
            continue
        head_repo = head.get("repo")
        base_repo = base.get("repo")
        if not isinstance(head_repo, dict) or not isinstance(base_repo, dict):
            continue
        # A fork's branch named like the release branch is not this repo's release.
        same_repo = head_repo.get("full_name") == base_repo.get("full_name")
        if (
            same_repo
            and head.get("ref") == RELEASE_HEAD
            and base.get("ref") == "main"
            and bool(pull.get("merged_at"))
            and pull.get("merge_commit_sha") == sha
        ):
            return True
    return False


def manifest_versions(root: Path) -> set[str]:
    """The distinct `version` values of every packages/*/package.json under `root`."""
    found: set[str] = set()
    for manifest in sorted(root.glob("packages/*/package.json")):
        data = json.loads(manifest.read_text(encoding="utf-8"))
        version = data.get("version")
        if not isinstance(version, str):
            raise ReleaseError(f"{manifest} has no version string")
        found.add(version)
    return found


def pending_changesets(root: Path) -> list[Path]:
    """The changeset files still pending under `root`, as the release workflow counts them."""
    return sorted(p for p in (root / ".changeset").glob("*.md") if p.name != "README.md")


def candidate_tag(versions: set[str]) -> str:
    """The one tag the manifests name, checked to be plain vX.Y.Z. Raises otherwise."""
    if not versions:
        raise ReleaseError("no packages/*/package.json to read a version from")
    if len(versions) != 1:
        raise ReleaseError(f"packages disagree on the version: {sorted(versions)}")
    (version,) = versions
    if not SEMVER.fullmatch(version):
        raise ReleaseError(f"version {version!r} is not plain X.Y.Z; publish.yml would not match its tag")
    return f"v{version}"


def decide(pulls: list[dict[str, object]], sha: str, versions: set[str], tag_exists: bool, pending: int) -> Decision:
    """Cut nothing, or cut the manifests' tag on sha. Raises when a cut would be unsafe."""
    if not is_release_merge(pulls, sha):
        return Decision(cut=False)
    if pending:
        # A changeset still pending at the merge means the manifests here are not
        # the released ones; refuse rather than tag a version nobody reviewed.
        raise ReleaseError(f"{pending} changeset(s) pending at the release merge; no tag is cut")
    tag = candidate_tag(versions)
    if tag_exists:
        raise ReleaseError(f"{tag} already exists; a tag is never moved or cut twice")
    return Decision(cut=True, tag=tag)


def app_tagger(tagger: object) -> bool:
    """Whether a tag object's tagger is the release App's identity, as check_release_tag.py judges it."""
    if not isinstance(tagger, dict):
        return False
    return tagger.get("name") == APP_TAGGER_NAME and str(tagger.get("email", "")).endswith(APP_TAGGER_EMAIL_SUFFIX)


def gh_api(method: str, endpoint: str, fields: dict[str, str]) -> object:
    """Call the REST API through gh with string fields. Returns the parsed JSON body."""
    command = ["gh", "api", "--method", method, endpoint]
    for key, value in fields.items():
        command += ["-f", f"{key}={value}"]
    result = subprocess.run(command, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise ReleaseError(f"gh api {method} {endpoint} failed: {result.stderr.strip()}")
    return json.loads(result.stdout)


def tag_exists(repo: str, tag: str) -> bool:
    """Whether refs/tags/TAG exists. Only a 404 says no; any other failure stops the run."""
    result = subprocess.run(["gh", "api", f"repos/{repo}/git/ref/tags/{tag}"], check=False, capture_output=True, text=True)
    if result.returncode == 0:
        return True
    if "HTTP 404" in result.stderr:
        return False
    raise ReleaseError(f"could not read tag {tag}: {result.stderr.strip()}")


def pulls_for(repo: str, sha: str) -> list[dict[str, object]]:
    loaded = gh_api("GET", f"repos/{repo}/commits/{sha}/pulls", {})
    if not isinstance(loaded, list):
        raise ReleaseError("commits/pulls did not return a list")
    return [pull for pull in loaded if isinstance(pull, dict)]


def checkout_head(root: Path) -> str:
    result = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], check=True, capture_output=True, text=True)
    return result.stdout.strip()


def plan(repo: str, sha: str, root: Path) -> Decision:
    """Read the merge, the manifests and the tag, then decide. Writes nothing."""
    pulls = pulls_for(repo, sha)
    versions = manifest_versions(root)
    # The tag is looked up only for a real release merge: a merge that is not a
    # release has no candidate tag, and must not fail on the manifests.
    exists = False
    if is_release_merge(pulls, sha):
        exists = tag_exists(repo, candidate_tag(versions))
    return decide(pulls, sha, versions, exists, len(pending_changesets(root)))


def cut(repo: str, sha: str, root: Path) -> Decision:
    if checkout_head(root) != sha:
        raise ReleaseError(f"checkout HEAD is not {sha}; the manifests read would not be the tagged commit")
    decision = plan(repo, sha, root)
    if not decision.cut:
        raise ReleaseError(f"{sha} is not the merge commit of a release pull request into main")
    tag_object = gh_api("POST", f"repos/{repo}/git/tags", {"tag": decision.tag, "message": f"standards {decision.tag}", "object": sha, "type": "commit"})
    if not isinstance(tag_object, dict) or not isinstance(tag_object.get("sha"), str):
        raise ReleaseError("the tag object came back without a sha")
    # Read back what GitHub stamped, and stop before the ref exists: an unreferenced
    # tag object is harmless, but a ref with the wrong tagger burns the version,
    # because check_release_tag.py refuses it and the ruleset forbids moving it.
    stamped = gh_api("GET", f"repos/{repo}/git/tags/{tag_object['sha']}", {})
    if not isinstance(stamped, dict) or not app_tagger(stamped.get("tagger")):
        raise ReleaseError(f"the tag object's tagger is not {APP_TAGGER_NAME}; no ref was created, so {decision.tag} is still free")
    gh_api("POST", f"repos/{repo}/git/refs", {"ref": f"refs/tags/{decision.tag}", "sha": str(tag_object["sha"])})
    return decision


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Detect or cut the release tag for a merged release pull request.")
    parser.add_argument("command", choices=("detect", "cut"))
    parser.add_argument("--repo", required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--root", default=".", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "detect":
            decision = plan(args.repo, args.sha, args.root)
            print(f"cut={'true' if decision.cut else 'false'}")
            if decision.cut:
                print(f"tag={decision.tag}")
            return 0
        decision = cut(args.repo, args.sha, args.root)
        print(f"cut {decision.tag} on {args.sha}")
        return 0
    except ReleaseError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

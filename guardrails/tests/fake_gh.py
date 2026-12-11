#!/usr/bin/env python3
"""A pretend `gh`, for rehearsing publish_release.py without GitHub.

State is one JSON file named by FAKE_GH_STATE (releases by tag); every call is appended to the file named
by FAKE_GH_LOG, one line each, `release create ...`, `api ...` or `MUTATION ...`. It knows exactly the two
calls the publisher makes (`api repos/R/releases/tags/TAG` and `release create`). Any other `release`
call, an upload, an edit or a delete, is logged as MUTATION and fails, so a test can show none was made.
FAKE_GH_NO_DIGEST=1 leaves the asset's digest out of what `api` returns, as GitHub might for a moment.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Dict, List, Optional

ASSET = "branchleft-guardrails.zip"


def log(line: str) -> None:
    where = os.environ.get("FAKE_GH_LOG", "")
    if where:
        with open(where, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")


def load() -> Dict[str, Dict[str, object]]:
    where = Path(os.environ["FAKE_GH_STATE"])
    if not where.exists():
        return {}
    loaded = json.loads(where.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def save(state: Dict[str, Dict[str, object]]) -> None:
    Path(os.environ["FAKE_GH_STATE"]).write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")


def option(args: List[str], name: str) -> Optional[str]:
    return args[args.index(name) + 1] if name in args else None


def main(args: List[str]) -> int:
    log(" ".join(args[:3]) if args[:1] == ["api"] else " ".join(args[:2]) + (" " + args[2] if len(args) > 2 else ""))
    if args[:1] == ["api"] and len(args) == 2 and "/releases/tags/" in args[1]:
        tag = args[1].rsplit("/", 1)[1]
        release = load().get(tag)
        if release is None:
            sys.stderr.write("gh: Not Found (HTTP 404)\n")
            return 1
        asset: Dict[str, object] = {"name": release["asset_name"]}
        if os.environ.get("FAKE_GH_NO_DIGEST") != "1":
            asset["digest"] = release["asset_digest"]
        sys.stdout.write(json.dumps({"assets": [asset], "body": release["body"]}))
        return 0
    if args[:2] == ["release", "create"] and len(args) > 3:
        tag, zip_path = args[2], Path(args[3])
        state = load()
        if tag in state:
            sys.stderr.write("gh: tag already exists\n")
            return 1
        state[tag] = {"asset_name": zip_path.name,
                      "asset_digest": "sha256:" + hashlib.sha256(zip_path.read_bytes()).hexdigest(),
                      "body": option(args, "--notes") or ""}
        save(state)
        return 0
    log("MUTATION " + " ".join(args))
    sys.stderr.write("fake gh: a call the publisher must not make\n")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

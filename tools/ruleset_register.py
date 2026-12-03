#!/usr/bin/env python3
"""REPO-12: every public repository in the org is on the ruleset register.

`templates/ruleset-config/register.json` lists each repository once: `managed` (it
has payloads under `templates/rulesets/`), `fork` (an upstream's code, read
only) or `not_managed`. A repository created later is on no list, and this
check fails until someone decides which list it belongs on, so a repository
cannot sit outside the standard unnoticed.

    ruleset_register.py            offline: `managed` equals the payload directories
    ruleset_register.py --live     also: every public, unarchived org repo is listed
    ruleset_register.py --self-test

Private repositories are counted, never named: this repository is public.
Exit 0 clean, 1 a finding, 2 the org's repositories could not be read.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any, Dict, Iterable, List

HERE = os.path.dirname(os.path.abspath(__file__))
REGISTER = os.path.join(HERE, "..", "templates", "ruleset-config", "register.json")
RULESETS = os.path.join(HERE, "..", "templates", "rulesets")
ORG = "branchLeft"
LISTS = ("managed", "fork", "not_managed")


def offline_findings(register: Dict[str, List[str]], payload_dirs: Iterable[str]) -> List[str]:
    found: List[str] = []
    for name in LISTS:
        if not isinstance(register.get(name), list):
            found.append("the register has no `%s` list" % name)
    if found:
        return found
    seen: Dict[str, str] = {}
    for name in LISTS:
        for repo in register[name]:
            if repo in seen:
                found.append("%s is on two lists: %s and %s" % (repo, seen[repo], name))
            seen[repo] = name
    managed, dirs = set(register["managed"]), set(payload_dirs)
    for repo in sorted(dirs - managed):
        found.append("%s has payloads but is not on the `managed` list" % repo)
    for repo in sorted(managed - dirs):
        found.append("%s is on the `managed` list but has no payloads" % repo)
    return found


def live_findings(register: Dict[str, List[str]], repos: List[Dict[str, Any]]) -> List[str]:
    """`repos` is GitHub's listing of the org's repositories."""
    found: List[str] = []
    listed = {repo: name for name in LISTS for repo in register[name]}
    live = {r["name"]: r for r in repos}
    for name, repo in sorted(live.items()):
        if repo.get("archived") or repo.get("private"):
            continue
        where = listed.get(name)
        if where is None:
            found.append("UNLISTED: %s is public and on no list of the register" % name)
        elif where == "fork" and not repo.get("fork"):
            found.append("%s is listed as a fork and is not one" % name)
        elif where != "fork" and repo.get("fork"):
            found.append("%s is a fork and is listed as %s" % (name, where))
    for name in sorted(listed):
        if name not in live:
            found.append("%s is on the register and is not a repository this token can see" % name)
        elif live[name].get("archived"):
            found.append("%s is on the register and is archived" % name)
    return found


def private_count(repos: List[Dict[str, Any]]) -> int:
    return sum(1 for r in repos if r.get("private") and not r.get("archived"))


def payload_dirs(rulesets: str) -> List[str]:
    return sorted(d for d in os.listdir(rulesets) if os.path.isdir(os.path.join(rulesets, d)))


def read_org_repos() -> List[Dict[str, Any]]:
    done = subprocess.run(
        ["gh", "api", "--paginate", "--slurp", "orgs/%s/repos?per_page=100&type=all" % ORG],
        capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise OSError("`gh api orgs/%s/repos` failed: %s" % (ORG, done.stderr.strip()[:300]))
    pages = json.loads(done.stdout)
    return [repo for page in pages for repo in page]


def self_test() -> int:
    failures: List[str] = []

    def expect(name: str, ok: bool) -> None:
        if not ok:
            failures.append(name)

    reg = {"managed": ["a", "b"], "fork": ["f"], "not_managed": ["n"]}
    expect("a matching register is clean", offline_findings(reg, ["a", "b"]) == [])
    expect("a payload directory off the list is found",
           any("c has payloads" in f for f in offline_findings(reg, ["a", "b", "c"])))
    expect("a managed repo with no payloads is found",
           any("b is on the `managed` list" in f for f in offline_findings(reg, ["a"])))
    expect("a repo on two lists is found", any("two lists" in f for f in offline_findings(
        {"managed": ["a"], "fork": ["a"], "not_managed": []}, ["a"])))
    expect("a missing list is found",
           offline_findings({"managed": ["a"]}, ["a"]) != [])

    def repo(name: str, **flags: bool) -> Dict[str, Any]:
        base: Dict[str, Any] = {"name": name, "private": False, "archived": False, "fork": False}
        base.update(flags)
        return base

    live = [repo("a"), repo("b"), repo("f", fork=True), repo("n"),
            repo("secret", private=True), repo("old", archived=True)]
    expect("a fully listed org is clean", live_findings(reg, live) == [])
    expect("private repositories are counted", private_count(live) == 1)
    expect("a new public repo is UNLISTED",
           any(f.startswith("UNLISTED: fresh") for f in live_findings(reg, live + [repo("fresh")])))
    expect("a private repo is never named",
           not any("secret" in f for f in live_findings(reg, live)))
    expect("an archived repo need not be listed",
           not any("old" in f for f in live_findings(reg, live)))
    expect("a listed repo that is gone is found",
           any("b is on the register" in f for f in live_findings(reg, [r for r in live if r["name"] != "b"])))
    expect("a listed repo that is archived is found", any(
        "a is on the register and is archived" in f
        for f in live_findings(reg, [repo("a", archived=True)] + live[1:])))
    expect("a fork on the wrong list is found", any(
        "n is a fork" in f for f in live_findings(reg, live[:3] + [repo("n", fork=True)])))
    expect("a non-fork on the fork list is found", any(
        "f is listed as a fork" in f for f in live_findings(reg, live[:2] + [repo("f"), repo("n")])))

    for name in failures:
        print("  FAIL %s" % name)
    if failures:
        return 1
    print("ruleset_register.py: self-test passed")
    return 0


def main(argv: List[str]) -> int:
    if argv == ["--self-test"]:
        return self_test()
    if argv not in ([], ["--live"]):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    with open(REGISTER, encoding="utf-8") as fh:
        register = json.load(fh)
    found = offline_findings(register, payload_dirs(RULESETS))
    if not found and argv == ["--live"]:
        try:
            repos = read_org_repos()
        except (OSError, ValueError) as err:
            print("ERROR: %s" % err, file=sys.stderr)
            return 2
        found = live_findings(register, repos)
        print("%d private repositories are outside the register: GitHub Free gives "
              "a private repository no rulesets" % private_count(repos))
    for line in found:
        print(line)
    if found:
        return 1
    print("ruleset_register.py: %d managed, %d fork, %d not managed" % tuple(
        len(register[name]) for name in LISTS))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

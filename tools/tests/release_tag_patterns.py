#!/usr/bin/env python3
"""Prove a release-tags payload covers every tag family it must protect.

Usage: release_tag_patterns.py [--profile NAME] [--payload PATH] [--self-test]

A tag ruleset protects only the refs its patterns match. A workflow that
publishes, signs or delivers on a tag family the ruleset omits can be started,
or its tag moved, by anyone with push access. A profile names one repo's
payload, the tag patterns that payload must carry and the REPO-3 rules each
must sit under, with no bypass actor.

Profiles:
  ghost-platform  the version tag and the package tag families it signs on.
  shared-infra    host release tags, `<host>/<version>`: one slash, so one
                  pattern, and creation is blocked as well as update and
                  deletion, because a tag minted here decides what a host is
                  delivered.

`bypass_actors` counts as empty only when the key is present and is an empty
list. An absent key, null, or anything that is not a list is unreadable, not
none, and is a problem in its own right: nothing here reads a hidden list as an
empty one.

Exit 0 when it holds, 1 listing each gap. `--self-test` shows the check is red
when any one pattern, any one rule, or the bypass list is sabotaged, and green
on each real payload.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
RULESETS = ROOT / "templates" / "rulesets"


@dataclass(frozen=True)
class Profile:
    """One repo's tag payload and what it must hold."""

    payload: Path
    patterns: tuple[str, ...]
    rules: tuple[str, ...]


PROFILES: dict[str, Profile] = {
    "ghost-platform": Profile(
        payload=RULESETS / "ghost-platform" / "release-tags.json",
        patterns=(
            "refs/tags/v[0-9]*.[0-9]*.[0-9]*",
            "refs/tags/broker-v[0-9]*.[0-9]*.[0-9]*",
            "refs/tags/provisioning-controller-v[0-9]*.[0-9]*.[0-9]*",
            "refs/tags/ring-controller-v[0-9]*.[0-9]*.[0-9]*",
            "refs/tags/render-core-v[0-9]*.[0-9]*.[0-9]*",
        ),
        rules=("deletion", "non_fast_forward", "update", "required_signatures"),
    ),
    "shared-infra": Profile(
        payload=RULESETS / "shared-infra" / "release-tags.json",
        patterns=("refs/tags/*/*",),
        rules=("creation", "update", "deletion"),
    ),
}
DEFAULT_PROFILE = "ghost-platform"


def problems_in(payload: dict[str, Any], profile: Profile) -> list[str]:
    """One line per pattern, rule or setting the payload lacks."""
    problems: list[str] = []
    if payload.get("target") != "tag":
        problems.append("the ruleset's target is not 'tag'")
    if payload.get("enforcement") != "active":
        problems.append("the ruleset's enforcement is not 'active'")
    conditions = payload.get("conditions")
    ref_name = conditions.get("ref_name") if isinstance(conditions, dict) else None
    if not isinstance(ref_name, dict):
        ref_name = {}
    include = ref_name.get("include")
    included = set(include) if isinstance(include, list) else set()
    problems.extend(f"pattern not covered: {p}" for p in profile.patterns if p not in included)
    if ref_name.get("exclude"):
        problems.append("an exclude list carves a tag family out of the ruleset")
    rules = payload.get("rules")
    types = {r.get("type") for r in rules if isinstance(r, dict)} if isinstance(rules, list) else set()
    problems.extend(f"rule missing: {r}" for r in profile.rules if r not in types)
    bypass = payload.get("bypass_actors")
    if not isinstance(bypass, list):
        problems.append("bypass_actors is absent or not a list: unreadable is not none")
    elif bypass:
        problems.append("a bypass actor can move a release tag")
    return problems


def load(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object")
    return data


def self_test_profile(name: str, profile: Profile) -> list[str]:
    failures: list[str] = []
    real = load(profile.payload)
    failures.extend(f"{name} green: {p}" for p in problems_in(real, profile))

    for pattern in profile.patterns:
        mutated = copy.deepcopy(real)
        include = mutated["conditions"]["ref_name"]["include"]
        mutated["conditions"]["ref_name"]["include"] = [i for i in include if i != pattern]
        if f"pattern not covered: {pattern}" not in problems_in(mutated, profile):
            failures.append(f"{name}: sabotage stayed green: pattern {pattern} removed")

    for rule in profile.rules:
        mutated = copy.deepcopy(real)
        mutated["rules"] = [r for r in mutated["rules"] if r.get("type") != rule]
        if f"rule missing: {rule}" not in problems_in(mutated, profile):
            failures.append(f"{name}: sabotage stayed green: rule {rule} removed")

    bypassed = copy.deepcopy(real)
    bypassed["bypass_actors"] = [{"actor_type": "OrganizationAdmin", "bypass_mode": "always"}]
    if "a bypass actor can move a release tag" not in problems_in(bypassed, profile):
        failures.append(f"{name}: sabotage stayed green: a bypass actor was added")

    # An unreadable bypass list is not an empty one: each shape must be red.
    absent = copy.deepcopy(real)
    del absent["bypass_actors"]
    nulled = copy.deepcopy(real)
    nulled["bypass_actors"] = None
    stringy = copy.deepcopy(real)
    stringy["bypass_actors"] = "none"
    for label, mutated in (("absent", absent), ("null", nulled), ("not a list", stringy)):
        if "bypass_actors is absent or not a list: unreadable is not none" not in problems_in(mutated, profile):
            failures.append(f"{name}: sabotage stayed green: bypass_actors {label} read as none")

    carved = copy.deepcopy(real)
    carved["conditions"]["ref_name"]["exclude"] = [profile.patterns[0]]
    if "an exclude list carves a tag family out of the ruleset" not in problems_in(carved, profile):
        failures.append(f"{name}: sabotage stayed green: an exclude was added")

    for key, value in (("target", "branch"), ("enforcement", "evaluate")):
        mutated = copy.deepcopy(real)
        mutated[key] = value
        if not problems_in(mutated, profile):
            failures.append(f"{name}: sabotage stayed green: {key} set to {value}")

    return failures


def self_test() -> int:
    failures: list[str] = []
    for name, profile in PROFILES.items():
        failures.extend(self_test_profile(name, profile))
    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print("release_tag_patterns.py: self-test passed")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Prove a release-tags payload's coverage.")
    parser.add_argument("--profile", choices=sorted(PROFILES), default=DEFAULT_PROFILE)
    parser.add_argument("--payload", type=Path, default=None, help="payload to check; the profile's own by default")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    profile = PROFILES[args.profile]
    problems = problems_in(load(args.payload or profile.payload), profile)
    for problem in problems:
        print(f"FAIL: {problem}")
    if problems:
        return 1
    print(
        f"release_tag_patterns.py: {args.profile}: "
        f"{len(profile.patterns)} tag patterns and {len(profile.rules)} rules hold"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

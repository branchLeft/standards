#!/usr/bin/env python3
"""Prove a release-tags payload covers every tag family it must protect.

Usage: release_tag_patterns.py [--profile NAME] [--payload PATH] [--self-test]

A tag ruleset protects only the refs its patterns match, so a profile names one
repo's payload, the tag patterns it must carry and the REPO-3 rules each sits
under, with exactly the bypass actors it names (docs/repo-settings.md, REPO-2
and REPO-3).

Profiles: ghost-platform (the version tag and the package families it signs
on, no bypass actor) and shared-infra (host release tags, one slash, creation
blocked too, one bypass actor: the host-tagger App).

`bypass_actors` is read only when the key is present and a list; absent, null or
not a list is unreadable, and a problem of its own. A second actor, a different
id, type or mode, or a duplicate is a problem.

Exit 0 when it holds, 1 listing each gap. `--self-test` is red when a pattern,
a rule or the bypass list is sabotaged, and green on each real payload.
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
HOST_TAGGER_APP_ID = 6125341


@dataclass(frozen=True)
class Profile:
    """One repo's tag payload and what it must hold."""

    payload: Path
    patterns: tuple[str, ...]
    rules: tuple[str, ...]
    bypass: tuple[tuple[str, int, str], ...] = ()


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
        bypass=(("Integration", HOST_TAGGER_APP_ID, "always"),),
    ),
}
DEFAULT_PROFILE = "ghost-platform"


def _actor(entry: Any) -> tuple[str, int, str]:
    """An actor as a comparable triple; anything malformed compares as no allowed actor."""
    if not isinstance(entry, dict):
        return ("?", -1, "?")
    actor_id = entry.get("actor_id")
    return (str(entry.get("actor_type")), actor_id if isinstance(actor_id, int) else -1, str(entry.get("bypass_mode")))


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
    else:
        found = sorted(_actor(a) for a in bypass)
        if found != sorted(profile.bypass):
            if not profile.bypass:
                problems.append("a bypass actor can move a release tag")
            else:
                problems.append(f"bypass_actors must be exactly {sorted(profile.bypass)}, found {found}")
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

    allowed = [
        {"actor_id": actor_id, "actor_type": actor_type, "bypass_mode": mode}
        for actor_type, actor_id, mode in profile.bypass
    ]
    foreign = {"actor_id": 1, "actor_type": "OrganizationAdmin", "bypass_mode": "always"}
    other_app = {"actor_id": 99, "actor_type": "Integration", "bypass_mode": "always"}
    bypass_cases: dict[str, list[dict[str, Any]]] = {
        "an organization admin added": [*allowed, foreign],
        "a second app added": [*allowed, other_app],
        "an actor alone, not the allowed one": [other_app],
    }
    if allowed:
        bypass_cases["the allowed actor listed twice"] = [*allowed, *allowed]
        bypass_cases["a different id"] = [{**allowed[0], "actor_id": profile.bypass[0][1] + 1}]
        bypass_cases["a different mode"] = [{**allowed[0], "bypass_mode": "pull_request"}]
        bypass_cases["a different type"] = [{**allowed[0], "actor_type": "RepositoryRole"}]
        bypass_cases["the allowed actor removed"] = []
    for label, actors in bypass_cases.items():
        mutated = copy.deepcopy(real)
        mutated["bypass_actors"] = actors
        found = problems_in(mutated, profile)
        if not any(p.startswith(("a bypass actor can move", "bypass_actors must be exactly")) for p in found):
            failures.append(f"{name}: sabotage stayed green: bypass_actors with {label}")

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

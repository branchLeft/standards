#!/usr/bin/env python3
"""Prove the ghost-platform release-tags payload covers every tag family that
triggers a signing workflow.

Usage: release_tag_patterns.py [--payload PATH] [--self-test]

A tag ruleset protects only the refs its patterns match. A workflow that
publishes or signs on a tag family the ruleset omits can be started, or its
tag moved, by anyone with push access. Each pattern below is a tag family
ghost-platform builds on, and each must sit in the payload with the REPO-3
rules (deletion, update, non_fast_forward, required_signatures) and no bypass
actor. Exit 0 when it holds, 1 listing each gap. `--self-test` shows the check
is red when any one pattern, or any one rule, is removed, and green on the real
payload.
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
PAYLOAD = ROOT / "templates" / "rulesets" / "ghost-platform" / "release-tags.json"

REQUIRED_PATTERNS: tuple[str, ...] = (
    "refs/tags/v[0-9]*.[0-9]*.[0-9]*",
    "refs/tags/broker-v[0-9]*.[0-9]*.[0-9]*",
    "refs/tags/provisioning-controller-v[0-9]*.[0-9]*.[0-9]*",
    "refs/tags/ring-controller-v[0-9]*.[0-9]*.[0-9]*",
    "refs/tags/render-core-v[0-9]*.[0-9]*.[0-9]*",
)
REQUIRED_RULES: tuple[str, ...] = (
    "deletion",
    "non_fast_forward",
    "update",
    "required_signatures",
)


def problems_in(payload: dict[str, Any]) -> list[str]:
    """One line per pattern, rule or setting the payload lacks."""
    problems: list[str] = []
    if payload.get("target") != "tag":
        problems.append("the ruleset's target is not 'tag'")
    if payload.get("enforcement") != "active":
        problems.append("the ruleset's enforcement is not 'active'")
    ref_name = payload.get("conditions", {}).get("ref_name", {})
    included = set(ref_name.get("include", []))
    problems.extend(f"pattern not covered: {p}" for p in REQUIRED_PATTERNS if p not in included)
    if ref_name.get("exclude"):
        problems.append("an exclude list carves a tag family out of the ruleset")
    types = {rule.get("type") for rule in payload.get("rules", [])}
    problems.extend(f"rule missing: {r}" for r in REQUIRED_RULES if r not in types)
    if payload.get("bypass_actors"):
        problems.append("a bypass actor can move a release tag")
    return problems


def load(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not a JSON object")
    return data


def self_test() -> int:
    failures: list[str] = []
    real = load(PAYLOAD)
    failures.extend(f"green: {p}" for p in problems_in(real))

    for pattern in REQUIRED_PATTERNS:
        mutated = copy.deepcopy(real)
        include = mutated["conditions"]["ref_name"]["include"]
        mutated["conditions"]["ref_name"]["include"] = [i for i in include if i != pattern]
        if f"pattern not covered: {pattern}" not in problems_in(mutated):
            failures.append(f"sabotage stayed green: pattern {pattern} removed")

    for rule in REQUIRED_RULES:
        mutated = copy.deepcopy(real)
        mutated["rules"] = [r for r in mutated["rules"] if r.get("type") != rule]
        if f"rule missing: {rule}" not in problems_in(mutated):
            failures.append(f"sabotage stayed green: rule {rule} removed")

    bypassed = copy.deepcopy(real)
    bypassed["bypass_actors"] = [{"actor_type": "OrganizationAdmin", "bypass_mode": "always"}]
    if not problems_in(bypassed):
        failures.append("sabotage stayed green: a bypass actor was added")

    carved = copy.deepcopy(real)
    carved["conditions"]["ref_name"]["exclude"] = ["refs/tags/ring-controller-v*"]
    if not problems_in(carved):
        failures.append("sabotage stayed green: an exclude was added")

    for line in failures:
        print(f"FAIL: {line}")
    if failures:
        return 1
    print("release_tag_patterns.py: self-test passed")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Prove the release-tags payload's coverage.")
    parser.add_argument("--payload", type=Path, default=PAYLOAD)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    problems = problems_in(load(args.payload))
    for problem in problems:
        print(f"FAIL: {problem}")
    if problems:
        return 1
    print(f"release_tag_patterns.py: {len(REQUIRED_PATTERNS)} tag patterns and {len(REQUIRED_RULES)} rules hold")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""REPO-11: every ruleset payload is the standard shape plus a small overlay.

`templates/ruleset-config/standard.json` holds the standard shapes (one per kind of
ruleset) and, for each payload under `templates/rulesets/`, which shape it
takes and where it differs: its required checks, and any field set to another
value. A change to the standard is one edit to a shape; a repo's difference
from the standard is a line someone can read.

A payload that is no variation of a shape is listed with `"literal": true` and
is kept by hand.

    ruleset_generate.py            check: committed payloads equal generated
    ruleset_generate.py --write    write the generated payloads
    ruleset_generate.py --self-test

The comparison is of the JSON values with rules ordered by type, so formatting
is the formatter's business. Exit 0 equal, 1 a payload differs or is unlisted.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import tempfile
from typing import Any, Dict, List, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
STANDARD = os.path.join(HERE, "..", "templates", "ruleset-config", "standard.json")
RULESETS = os.path.join(HERE, "..", "templates", "rulesets")
CHECKS_RULE = "required_status_checks"

Json = Any


class Invalid(Exception):
    """The standard file says something that cannot be built."""


def _rule(payload: Dict[str, Json], rule_type: str, create: bool) -> Dict[str, Json]:
    for rule in payload["rules"]:
        if rule["type"] == rule_type:
            return rule
    if not create:
        raise Invalid("no rule of type %r to change" % rule_type)
    rule = {"type": rule_type}
    payload["rules"].append(rule)
    return rule


def _set(payload: Dict[str, Json], path: str, value: Json) -> None:
    """Set one field. `rules.<type>` replaces or adds that rule's parameters
    (`null` for a rule that takes none); `rules.<type>.<a>.<b>` sets one
    parameter; any other path is dotted keys from the top."""
    parts = path.split(".")
    if parts[0] == "rules":
        if len(parts) < 2:
            raise Invalid("%r names no rule type" % path)
        rule = _rule(payload, parts[1], create=len(parts) == 2)
        if len(parts) == 2:
            rule.pop("parameters", None)
            if value is not None:
                rule["parameters"] = copy.deepcopy(value)
            return
        target = rule.setdefault("parameters", {})
        parts = parts[2:]
    else:
        target = payload
    for key in parts[:-1]:
        if not isinstance(target.get(key), dict):
            raise Invalid("%r: %r is not an object in the shape" % (path, key))
        target = target[key]
    target[parts[-1]] = copy.deepcopy(value)


def build(shapes: Dict[str, Json], entry: Dict[str, Json]) -> Dict[str, Json]:
    """The payload one entry of the standard file describes."""
    name = entry.get("shape")
    if name not in shapes:
        raise Invalid("unknown shape %r" % (name,))
    payload: Dict[str, Json] = copy.deepcopy(shapes[name])
    for rule_type in entry.get("drop_rules", []):
        before = len(payload["rules"])
        payload["rules"] = [r for r in payload["rules"] if r["type"] != rule_type]
        if len(payload["rules"]) == before:
            raise Invalid("drop_rules names %r, which the shape does not have" % rule_type)
    for path, value in entry.get("set", {}).items():
        _set(payload, path, value)
    if "checks" in entry:
        _rule(payload, CHECKS_RULE, create=False)["parameters"]["required_status_checks"] = (
            copy.deepcopy(entry["checks"]))
    for rule in payload["rules"]:
        if rule["type"] == CHECKS_RULE and not isinstance(
                rule["parameters"].get("required_status_checks"), list):
            raise Invalid("a shape with required checks needs `checks` in the entry")
    return payload


def canonical(payload: Dict[str, Json]) -> Dict[str, Json]:
    out = copy.deepcopy(payload)
    out["rules"] = sorted(out.get("rules", []), key=lambda r: str(r.get("type")))
    return out


def problems(standard: Dict[str, Json], rulesets: str) -> List[str]:
    """Every way the committed payloads and the standard file disagree."""
    found: List[str] = []
    listed = set()
    for repo, files in sorted(standard["repos"].items()):
        for filename, entry in sorted(files.items()):
            rel = os.path.join(repo, filename)
            listed.add(rel)
            path = os.path.join(rulesets, rel)
            try:
                with open(path, encoding="utf-8") as fh:
                    committed = json.load(fh)
            except (OSError, ValueError) as err:
                found.append("%s: listed in the standard file but unreadable (%s)"
                             % (rel, type(err).__name__))
                continue
            if entry.get("literal") is True:
                continue
            try:
                generated = build(standard["shapes"], entry)
            except Invalid as err:
                found.append("%s: %s" % (rel, err))
                continue
            if canonical(generated) != canonical(committed):
                found.append("%s: the committed payload is not what its shape and "
                             "overlay generate; run ruleset_generate.py --write" % rel)
    for repo in sorted(os.listdir(rulesets)):
        directory = os.path.join(rulesets, repo)
        if not os.path.isdir(directory):
            continue
        for filename in sorted(os.listdir(directory)):
            if filename.endswith(".json") and os.path.join(repo, filename) not in listed:
                found.append("%s: a payload the standard file does not list"
                             % os.path.join(repo, filename))
    return found


def write(standard: Dict[str, Json], rulesets: str) -> List[str]:
    written = []
    for repo, files in sorted(standard["repos"].items()):
        for filename, entry in sorted(files.items()):
            if entry.get("literal") is True:
                continue
            path = os.path.join(rulesets, repo, filename)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(build(standard["shapes"], entry), fh, indent=2)
                fh.write("\n")
            written.append(os.path.join(repo, filename))
    return written


def self_test() -> int:
    shapes = {"branch": {"name": "Protect", "target": "branch", "rules": [
        {"type": "deletion"},
        {"type": "pull_request", "parameters": {"require_code_owner_review": True,
                                                "dismissal_restriction": {"enabled": False}}},
        {"type": CHECKS_RULE, "parameters": {"required_status_checks": "<CHECKS>",
                                             "strict_required_status_checks_policy": False}}]}}
    failures: List[str] = []

    def expect(name: str, ok: bool) -> None:
        if not ok:
            failures.append(name)

    plain = build(shapes, {"shape": "branch", "checks": [{"context": "a"}]})
    expect("checks fill the placeholder",
           plain["rules"][2]["parameters"]["required_status_checks"] == [{"context": "a"}])
    expect("the shape is not changed by a build",
           shapes["branch"]["rules"][2]["parameters"]["required_status_checks"] == "<CHECKS>")
    varied = build(shapes, {"shape": "branch", "checks": [], "drop_rules": ["deletion"], "set": {
        "name": "main", "rules.pull_request.require_code_owner_review": False,
        "rules.pull_request.dismissal_restriction.enabled": True,
        "rules.merge_queue": {"max_entries_to_build": 4}, "rules.required_signatures": None}})
    types = [r["type"] for r in varied["rules"]]
    expect("a top-level field is set", varied["name"] == "main")
    expect("a rule parameter is set",
           varied["rules"][0]["parameters"]["require_code_owner_review"] is False)
    expect("a nested rule parameter is set",
           varied["rules"][0]["parameters"]["dismissal_restriction"]["enabled"] is True)
    expect("a rule is dropped", "deletion" not in types)
    expect("a rule with parameters is added",
           {"type": "merge_queue", "parameters": {"max_entries_to_build": 4}} in varied["rules"])
    expect("a rule without parameters is added", {"type": "required_signatures"} in varied["rules"])
    for name, entry in (
            ("an unknown shape is refused", {"shape": "nope"}),
            ("missing checks are refused", {"shape": "branch"}),
            ("dropping a rule the shape lacks is refused",
             {"shape": "branch", "checks": [], "drop_rules": ["update"]}),
            ("setting a parameter of a rule the shape lacks is refused",
             {"shape": "branch", "checks": [], "set": {"rules.update.x": 1}})):
        try:
            build(shapes, entry)
            failures.append(name)
        except Invalid:
            pass

    with tempfile.TemporaryDirectory() as tmp:
        standard = {"shapes": shapes, "repos": {"demo": {
            "main.json": {"shape": "branch", "checks": [{"context": "a"}]},
            "odd.json": {"literal": True}}}}
        os.makedirs(os.path.join(tmp, "demo"))
        with open(os.path.join(tmp, "demo", "odd.json"), "w", encoding="utf-8") as fh:
            fh.write("{}")
        expect("a listed payload that is absent is a problem",
               any("main.json" in p for p in problems(standard, tmp)))
        expect("write lists what it wrote", write(standard, tmp) == [os.path.join("demo", "main.json")])
        expect("generated equals committed after a write", problems(standard, tmp) == [])
        reordered = build(shapes, standard["repos"]["demo"]["main.json"])
        reordered["rules"].reverse()
        with open(os.path.join(tmp, "demo", "main.json"), "w", encoding="utf-8") as fh:
            json.dump(reordered, fh)
        expect("rule order is not a difference", problems(standard, tmp) == [])
        reordered["rules"][0]["parameters"]["strict_required_status_checks_policy"] = True
        with open(os.path.join(tmp, "demo", "main.json"), "w", encoding="utf-8") as fh:
            json.dump(reordered, fh)
        expect("a hand edit to a generated payload is a problem",
               any("not what its shape" in p for p in problems(standard, tmp)))
        with open(os.path.join(tmp, "demo", "extra.json"), "w", encoding="utf-8") as fh:
            fh.write("{}")
        expect("an unlisted payload is a problem",
               any("extra.json" in p and "does not list" in p for p in problems(standard, tmp)))

    for name in failures:
        print("  FAIL %s" % name)
    if failures:
        return 1
    print("ruleset_generate.py: self-test passed")
    return 0


def main(argv: List[str]) -> int:
    if argv == ["--self-test"]:
        return self_test()
    if argv not in ([], ["--write"]):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    with open(STANDARD, encoding="utf-8") as fh:
        standard = json.load(fh)
    if argv == ["--write"]:
        for rel in write(standard, RULESETS):
            print("wrote %s" % rel)
    found = problems(standard, RULESETS)
    for line in found:
        print(line)
    if found:
        return 1
    count: Tuple[int, int] = (
        sum(len(files) for files in standard["repos"].values()),
        sum(1 for files in standard["repos"].values() for e in files.values()
            if e.get("literal") is True))
    print("ruleset_generate.py: %d payloads match the standard file (%d kept by hand)" % count)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

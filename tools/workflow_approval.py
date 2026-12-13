#!/usr/bin/env python3
"""REPO-14: no workflow may approve a pull request, in any repository on the register.

GitHub's Actions setting `can_approve_pull_request_reviews` lets a workflow's own
token approve a pull request. The value is declared once, false, in
`templates/ruleset-config/workflow-approval.json`, for every repository on the
register's `managed` list. The audit reads it live and reports a difference as
drift; the apply sets it and keeps `default_workflow_permissions` as it reads.

    workflow_approval.py audit REPO               read live, judge against the declaration
    workflow_approval.py apply [--dry-run] REPO   set it, keeping default_workflow_permissions
    workflow_approval.py --self-test

audit exits 0 when live agrees, 1 on DRIFT, 2 when the live value cannot be read.
apply exits 0 when live is false (or is now), 1 when it refuses or fails.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from typing import Any, Callable, Dict, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CONFIG = os.path.join(HERE, "..", "templates", "ruleset-config", "workflow-approval.json")
ORG = "branchLeft"
SETTING = "can_approve_pull_request_reviews"
DEFAULT_PERMISSIONS = "default_workflow_permissions"

# A runner takes gh's arguments and its stdin, and returns (exit code, stdout, stderr).
Runner = Callable[[List[str], Optional[str]], Tuple[int, str, str]]


class Unreadable(Exception):
    """The live answer cannot be read. The caller reports it; it is never judged."""


def _word(value: bool) -> str:
    return "true" if value else "false"


def gh_runner(args: List[str], stdin: Optional[str]) -> Tuple[int, str, str]:
    done = subprocess.run(["gh"] + args, input=stdin, capture_output=True, text=True, check=False)
    return done.returncode, done.stdout, done.stderr


def endpoint(repo: str) -> str:
    return "repos/%s/%s/actions/permissions/workflow" % (ORG, repo)


def declared_value(config: str) -> bool:
    with open(config, encoding="utf-8") as handle:
        data = json.load(handle)
    value = data.get(SETTING) if isinstance(data, dict) else None
    if not isinstance(value, bool):
        raise ValueError("%s does not declare %s as true or false" % (config, SETTING))
    return value


def read_live(runner: Runner, repo: str) -> Dict[str, Any]:
    code, out, err = runner(["api", endpoint(repo)], None)
    if code != 0:
        raise Unreadable("`gh api %s` failed (exit %d): %s"
                         % (endpoint(repo), code, err.strip()[:300]))
    try:
        body = json.loads(out)
    except (ValueError, RecursionError):
        raise Unreadable("the answer is not JSON") from None
    if not isinstance(body, dict):
        raise Unreadable("the answer is not an object")
    return body


def audit(runner: Runner, repo: str, declared: bool) -> Tuple[int, str]:
    try:
        live = read_live(runner, repo)
    except Unreadable as problem:
        return 2, "  ERROR: could not read %s for %s: %s" % (SETTING, repo, problem)
    value = live.get(SETTING)
    if not isinstance(value, bool):
        return 2, ("  ERROR: %s for %s is not true or false in the answer, so it is unreadable"
                   % (SETTING, repo))
    if value != declared:
        return 1, ("  DRIFT: %s is %s live, declared %s"
                   % (SETTING, _word(value), _word(declared)))
    return 0, "  ok: %s is %s" % (SETTING, _word(value))


def planned_write(live: Dict[str, Any], declared: bool) -> Optional[str]:
    """The body that sets the value, or None when live already agrees with it.

    Raises Unreadable when default_workflow_permissions cannot be kept as it reads,
    because a PUT replaces both fields and must send the one it read back."""
    default = live.get(DEFAULT_PERMISSIONS)
    if default not in ("read", "write"):
        raise Unreadable("%s is not read or write, so it cannot be kept" % DEFAULT_PERMISSIONS)
    value = live.get(SETTING)
    if isinstance(value, bool) and value == declared:
        return None
    return json.dumps({DEFAULT_PERMISSIONS: default, SETTING: declared}, sort_keys=True)


def apply(runner: Runner, repo: str, declared: bool, dry_run: bool) -> Tuple[int, str]:
    try:
        live = read_live(runner, repo)
    except Unreadable as problem:
        return 1, ("  FAILED: could not read the workflow permissions for %s, so nothing was "
                   "written: %s" % (repo, problem))
    try:
        payload = planned_write(live, declared)
    except Unreadable as problem:
        return 1, ("  REFUSED: could not settle %s for %s, so nothing was written: %s"
                   % (SETTING, repo, problem))
    default = live.get(DEFAULT_PERMISSIONS)
    if payload is None:
        return 0, "  ok: %s is already %s; nothing to write" % (SETTING, _word(declared))
    if dry_run:
        return 0, ("  dry run: would set %s to %s and keep %s as %s"
                   % (SETTING, _word(declared), DEFAULT_PERMISSIONS, default))
    code, _out, err = runner(["api", "--method", "PUT", endpoint(repo), "--input", "-"], payload)
    if code != 0:
        return 1, ("  FAILED: `gh api --method PUT %s` failed (exit %d): %s"
                   % (endpoint(repo), code, err.strip()[:300]))
    return 0, ("  set: %s is now %s; %s kept as %s"
               % (SETTING, _word(declared), DEFAULT_PERMISSIONS, default))


class FakeGh:
    """Stands in for `gh`: a GET returns `get`, a PUT returns `put`, and every call is kept."""

    def __init__(self, get: Tuple[int, str, str], put: Tuple[int, str, str] = (0, "{}", "")) -> None:
        self.get = get
        self.put = put
        self.calls: List[Tuple[List[str], Optional[str]]] = []

    def __call__(self, args: List[str], stdin: Optional[str]) -> Tuple[int, str, str]:
        self.calls.append((args, stdin))
        return self.put if "--method" in args else self.get

    def puts(self) -> List[Optional[str]]:
        return [stdin for args, stdin in self.calls if "--method" in args]


def self_test() -> int:
    failures: List[str] = []

    def expect(name: str, ok: bool) -> None:
        if not ok:
            failures.append(name)

    def ok_json(body: str) -> Tuple[int, str, str]:
        return 0, body, ""

    def live(setting: str, default: str = "write") -> Tuple[int, str, str]:
        return ok_json(json.dumps({DEFAULT_PERMISSIONS: default, SETTING: setting == "true"}))

    def raises_unreadable(body: str) -> bool:
        try:
            read_live(FakeGh(ok_json(body)), "demo")
        except Unreadable:
            return True
        return False

    expect("the committed declaration is false", declared_value(DEFAULT_CONFIG) is False)

    code, line = audit(FakeGh(live("false")), "demo", False)
    expect("a repo that reads false agrees with the declaration", code == 0 and "ok" in line)
    code, line = audit(FakeGh(live("true")), "demo", False)
    expect("a repo that reads true is DRIFT", code == 1 and line.startswith("  DRIFT")
           and "true live" in line)
    code, line = audit(FakeGh((1, "HTTP 403: Resource not accessible", "")), "demo", False)
    expect("a failed read is ERROR, not ok", code == 2 and line.startswith("  ERROR")
           and "could not read" in line)
    code, line = audit(FakeGh(ok_json("not json")), "demo", False)
    expect("a read that is not JSON is ERROR", code == 2 and "could not read" in line)
    code, line = audit(FakeGh(ok_json("[1, 2]")), "demo", False)
    expect("a read that is not an object is ERROR", code == 2 and "could not read" in line)
    code, line = audit(FakeGh(ok_json(json.dumps({DEFAULT_PERMISSIONS: "write"}))), "demo", False)
    expect("a missing field is unreadable, not fine", code == 2 and "unreadable" in line)
    code, line = audit(FakeGh(ok_json(json.dumps({SETTING: "false"}))), "demo", False)
    expect("a field that is not a boolean is unreadable, not fine", code == 2)
    code, line = audit(FakeGh(ok_json("[" * 200000)), "demo", False)
    expect("a read nested past the parser limit is ERROR", code == 2 and "could not read" in line)
    expect("the endpoint is the repository's workflow permissions",
           endpoint("demo") == "repos/branchLeft/demo/actions/permissions/workflow")

    runner = FakeGh(live("true", "write"))
    code, line = apply(runner, "demo", False, False)
    expect("apply sets a true repo to false", code == 0 and len(runner.puts()) == 1)
    expect("apply keeps default_workflow_permissions as read (write)",
           json.loads(runner.puts()[0] or "{}") == {DEFAULT_PERMISSIONS: "write", SETTING: False})
    runner = FakeGh(live("true", "read"))
    apply(runner, "demo", False, False)
    expect("apply keeps default_workflow_permissions as read (read)",
           json.loads(runner.puts()[0] or "{}") == {DEFAULT_PERMISSIONS: "read", SETTING: False})
    runner = FakeGh(live("true"))
    code, line = apply(runner, "demo", False, True)
    expect("a dry run writes nothing", code == 0 and runner.puts() == [] and "would set" in line)
    runner = FakeGh(live("false"))
    code, line = apply(runner, "demo", False, False)
    expect("apply leaves a repo already false alone", code == 0 and runner.puts() == [])
    runner = FakeGh((1, "HTTP 403", ""))
    code, line = apply(runner, "demo", False, False)
    expect("apply refuses to write when the live read fails", code == 1 and runner.puts() == [])
    runner = FakeGh(ok_json(json.dumps({SETTING: True})))
    code, line = apply(runner, "demo", False, False)
    expect("apply refuses when default_workflow_permissions cannot be kept",
           code == 1 and runner.puts() == [] and "REFUSED" in line)
    runner = FakeGh(live("true"), put=(1, "", "HTTP 422"))
    code, line = apply(runner, "demo", False, False)
    expect("a failed PUT is reported as a failure", code == 1 and "FAILED" in line)
    expect("unparseable JSON is unreadable to the apply too", raises_unreadable("not json"))

    for name in failures:
        print("  FAIL %s" % name)
    if failures:
        return 1
    print("workflow_approval.py: self-test passed")
    return 0


def main(argv: List[str]) -> int:
    if argv == ["--self-test"]:
        return self_test()
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--config", default=DEFAULT_CONFIG)
    commands = parser.add_subparsers(dest="command", required=True)
    audit_cmd = commands.add_parser("audit")
    audit_cmd.add_argument("repo")
    apply_cmd = commands.add_parser("apply")
    apply_cmd.add_argument("--dry-run", action="store_true")
    apply_cmd.add_argument("repo")
    args = parser.parse_args(argv)
    try:
        declared = declared_value(args.config)
    except (OSError, ValueError) as problem:
        print("ERROR: could not read the declaration: %s" % problem, file=sys.stderr)
        return 2
    if args.command == "audit":
        code, line = audit(gh_runner, args.repo, declared)
    else:
        code, line = apply(gh_runner, args.repo, declared, args.dry_run)
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

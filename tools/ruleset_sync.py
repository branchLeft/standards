#!/usr/bin/env python3
"""REPO-13: a merged payload is applied by CI, and a reduction only if declared.

Run by `.github/workflows/ruleset-apply.yml` when a payload lands on `main`.
It applies every payload of every managed repository, so live is whatever
`main` says and a hand change to a live ruleset is put back.

REPO-7 still holds: each payload is judged against live by `ruleset_guard.py`
first. Where the guard finds a reduction, the apply goes ahead only if
`templates/ruleset-config/reductions.json` declares that exact finding for that
repository and ruleset. The declaration is part of the pull request, so the
review that approves the payload approves the reduction with it, and nothing
is decided at the moment of the run. A finding the guard could not classify
is never applied.

Nothing is written unless every payload of the run is cleared: one refused
payload stops the whole run before the first write.

    ruleset_sync.py [--dry-run] [repo ...]
    ruleset_sync.py --self-test

Exit 0 applied (or would be), 1 refused or failed.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from typing import Callable, Dict, List, NamedTuple, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
# tools/ goes at the END of the path, so the standard library wins any name clash (REPO-13).
sys.path.append(HERE)

import ruleset_guard  # noqa: E402
import workflow_approval  # noqa: E402

RULESETS = os.path.join(HERE, "..", "templates", "rulesets")
REGISTER = os.path.join(HERE, "..", "templates", "ruleset-config", "register.json")
REDUCTIONS = os.path.join(HERE, "..", "templates", "ruleset-config", "reductions.json")
WORKFLOW_CONFIG = os.path.join(HERE, "..", "templates", "ruleset-config", "workflow-approval.json")
ORG = "branchLeft"
FREE_PLAN = "Upgrade to GitHub Pro"

# (returncode, output) of one `gh api` call; `body` is a file to send.
Api = Callable[[str, str, Optional[str]], Tuple[int, str]]
Declared = Dict[str, Dict[str, List[str]]]


class Plan(NamedTuple):
    repo: str
    name: str
    payload_path: str
    live_id: Optional[int]
    reductions: List[str]


class Refused(Exception):
    pass


def gh_api(method: str, path: str, body: Optional[str]) -> Tuple[int, str]:
    command = ["gh", "api", "--method", method, path]
    if body is not None:
        command += ["--input", body]
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    return done.returncode, done.stdout if done.returncode == 0 else done.stdout + done.stderr


def plan_one(repo: str, payload_path: str, declared: Declared, api: Api) -> Optional[Plan]:
    """The write this payload needs; None for a repository that cannot hold a
    ruleset. Raises Refused with every reason it may not be applied."""
    with open(payload_path, encoding="utf-8") as fh:
        payload_text = fh.read()
    name = json.loads(payload_text)["name"]
    code, listing = api("GET", "repos/%s/%s/rulesets" % (ORG, repo), None)
    if FREE_PLAN in listing:
        return None
    if code != 0:
        raise Refused("%s: the ruleset listing could not be read: %s" % (repo, listing.strip()[:300]))
    try:
        live_id = next((r["id"] for r in json.loads(listing) if r["name"] == name), None)
    except (ValueError, TypeError, KeyError, RecursionError) as err:
        raise Refused("%s: the ruleset listing is not a list of rulesets (%s)"
                      % (repo, type(err).__name__))
    if live_id is None:
        return Plan(repo, name, payload_path, None, [])
    code, live = api("GET", "repos/%s/%s/rulesets/%s" % (ORG, repo, live_id), None)
    if code != 0:
        raise Refused("%s: ruleset %s could not be read: %s" % (repo, live_id, live.strip()[:300]))
    lines, verdict = ruleset_guard.judge(payload_text, live)
    findings = [line.strip() for line in lines]
    if verdict not in (0, 1):
        raise Refused("%s / %s: the guard could not classify the difference from live; "
                      "no declaration covers that:\n      %s"
                      % (repo, name, "\n      ".join(findings)))
    allowed = set(declared.get(repo, {}).get(name, []))
    undeclared = [f for f in findings if f not in allowed]
    if undeclared:
        raise Refused(
            "%s / %s: the payload is weaker than live in a way the pull request did not "
            "declare. To make it deliberate, add to templates/ruleset-config/reductions.json:\n"
            "      %s" % (repo, name, json.dumps({repo: {name: undeclared}})))
    return Plan(repo, name, payload_path, live_id, findings)


def setting_runner(api: Api) -> workflow_approval.Runner:
    """The read workflow_approval makes, carried by this script's api. Reads only."""
    def runner(args: List[str], stdin: Optional[str]) -> Tuple[int, str, str]:
        code, text = api("GET", args[1], None)
        return (0, text, "") if code == 0 else (code, "", text)
    return runner


def plan_setting(repo: str, declared: bool, api: Api) -> Optional[str]:
    """The body that sets REPO-14's value on REPO, or None when live already agrees.
    Raises Refused when the live value cannot be read or kept."""
    try:
        live = workflow_approval.read_live(setting_runner(api), repo)
        return workflow_approval.planned_write(live, declared)
    except workflow_approval.Unreadable as err:
        raise Refused("%s: %s could not be settled: %s"
                      % (repo, workflow_approval.SETTING, err))


def write_setting(repo: str, body: str, declared: bool, api: Api) -> Tuple[int, str]:
    """PUT the body, then read the value back; a value that is not the declared one is a failure."""
    path = "repos/%s/%s/actions/permissions/workflow" % (ORG, repo)
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as fh:
        fh.write(body)
        name = fh.name
    try:
        code, text = api("PUT", path, name)
    finally:
        os.remove(name)
    if code != 0:
        return 1, "the write was refused: %s" % text.strip()[:300]
    try:
        live = workflow_approval.read_live(setting_runner(api), repo)
    except workflow_approval.Unreadable as err:
        return 1, "the write returned, but the value could not be read back: %s" % err
    value = live.get(workflow_approval.SETTING)
    if not isinstance(value, bool) or value != declared:
        return 1, "the write did not take: live reads %s" % json.dumps(value)
    return 0, ""


def run(repos: List[str], rulesets: str, declared: Declared, api: Api,
        dry_run: bool, out: Callable[[str], None],
        setting: Optional[bool] = None) -> int:
    """`setting` is the declared value of REPO-14's Actions setting, or None to leave it alone."""
    plans: List[Plan] = []
    refusals: List[str] = []
    for repo in repos:
        directory = os.path.join(rulesets, repo)
        for filename in sorted(os.listdir(directory)):
            if not filename.endswith(".json"):
                continue
            try:
                plan = plan_one(repo, os.path.join(directory, filename), declared, api)
            except Refused as err:
                refusals.append(str(err))
                continue
            if plan is None:
                out("== %s == skipped: a private repository on GitHub Free holds no ruleset" % repo)
                break
            plans.append(plan)
    # Per repository: a value that cannot be settled is that repository's failure only, so
    # it does not hold back the payloads or the other repositories' settings.
    settings: List[Tuple[str, Optional[str], Optional[str]]] = []
    if setting is not None:
        for repo in repos:
            try:
                settings.append((repo, plan_setting(repo, setting, api), None))
            except Refused as err:
                settings.append((repo, None, str(err)))
    if refusals:
        for reason in refusals:
            out("REFUSED: %s" % reason)
        out("Nothing was written: %d of this run's payloads may not be applied." % len(refusals))
        return 1
    failed = 0
    for plan in plans:
        head = "== %s: %s ==" % (plan.repo, plan.name)
        for finding in plan.reductions:
            out("%s declared reduction: %s" % (head, finding))
        if dry_run:
            out("%s dry run: would %s" % (head, "update %s" % plan.live_id if plan.live_id else "create"))
            continue
        if plan.live_id is None:
            code, text = api("POST", "repos/%s/%s/rulesets" % (ORG, plan.repo), plan.payload_path)
        else:
            code, text = api("PUT", "repos/%s/%s/rulesets/%s" % (ORG, plan.repo, plan.live_id),
                             plan.payload_path)
        if code != 0:
            failed += 1
            out("%s FAILED: %s" % (head, text.strip()[:300]))
        else:
            out("%s %s" % (head, "updated %s" % plan.live_id if plan.live_id else "created"))
    want = "true" if setting else "false"
    for repo, body, problem in settings:
        head = "== %s: %s ==" % (repo, workflow_approval.SETTING)
        if problem is not None:
            failed += 1
            out("%s FAILED: %s; this repository's setting was not written" % (head, problem))
            continue
        if body is None:
            out("%s ok: already %s; nothing written" % (head, want))
            continue
        if dry_run:
            out("%s dry run: would set %s, keeping default_workflow_permissions" % (head, want))
            continue
        code, reason = write_setting(repo, body, bool(setting), api)
        if code:
            failed += 1
            out("%s FAILED: %s" % (head, reason))
        else:
            out("%s set; read back: %s" % (head, want))
    return 1 if failed else 0


def self_test() -> int:
    failures: List[str] = []

    def expect(name: str, ok: bool) -> None:
        if not ok:
            failures.append(name)

    def ruleset(extra_rule: bool) -> Dict[str, object]:
        rules: List[Dict[str, object]] = [{"type": "deletion"}]
        if extra_rule:
            rules.append({"type": "non_fast_forward"})
        return {"name": "demo", "target": "branch", "enforcement": "active",
                "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
                "rules": rules, "bypass_actors": []}

    with tempfile.TemporaryDirectory() as tmp:
        for repo in ("one", "two"):
            os.makedirs(os.path.join(tmp, repo))
            with open(os.path.join(tmp, repo, "main.json"), "w", encoding="utf-8") as fh:
                json.dump(ruleset(False), fh)

        def scenario(live_one: object, live_two: object, declared: Declared,
                     dry_run: bool = False, listing_two: Optional[str] = None,
                     settings: Optional[Dict[str, bool]] = None,
                     setting: Optional[bool] = None,
                     put_takes: bool = True, put_fails: bool = False,
                     setting_unreadable: Tuple[str, ...] = ()):
            writes: List[str] = []
            lines: List[str] = []
            state: Dict[str, bool] = dict(settings or {"one": False, "two": False})

            def api(method: str, path: str, body: Optional[str]) -> Tuple[int, str]:
                repo = path.split("/")[2]
                if "/actions/permissions/workflow" in path:
                    if method == "GET":
                        if repo in setting_unreadable:
                            return 1, "HTTP 403: Resource not accessible"
                        return 0, json.dumps({"default_workflow_permissions": "read",
                                              "can_approve_pull_request_reviews": state[repo]})
                    with open(body or "", encoding="utf-8") as sent:
                        sent_body = json.load(sent)
                    writes.append("%s %s body=%s" % (method, path,
                                                     json.dumps(sent_body, sort_keys=True)))
                    if put_fails:
                        return 1, "HTTP 422: refused"
                    if put_takes:
                        state[repo] = bool(sent_body["can_approve_pull_request_reviews"])
                    return 0, "{}"
                live = live_one if repo == "one" else live_two
                if method != "GET":
                    writes.append("%s %s" % (method, path))
                    return 0, "{}"
                if path.endswith("/rulesets"):
                    if repo == "two" and listing_two is not None:
                        return 1, listing_two
                    return 0, json.dumps([] if live is None else [{"id": 7, "name": "demo"}])
                return 0, live if isinstance(live, str) else json.dumps(dict(live, id=7))  # type: ignore[call-overload]

            code = run(["one", "two"], tmp, declared, api, dry_run, lines.append, setting=setting)
            return code, writes, "\n".join(lines)

        same, stronger = ruleset(False), ruleset(True)
        code, writes, text = scenario(same, same, {})
        expect("equal live is updated", code == 0 and len(writes) == 2 and "updated 7" in text)
        code, writes, text = scenario(None, same, {})
        expect("a missing ruleset is created",
               code == 0 and writes[0] == "POST repos/branchLeft/one/rulesets")
        code, writes, text = scenario(same, stronger, {})
        expect("an undeclared reduction is refused", code == 1 and "REFUSED: two / demo" in text)
        expect("a refusal stops every write of the run", writes == [])
        expect("the refusal prints the declaration to add",
               '{"two": {"demo": [' in text)
        finding = [line.strip() for line in ruleset_guard.judge(
            json.dumps(same), json.dumps(dict(stronger, id=7)))[0]]
        code, writes, text = scenario(same, stronger, {"two": {"demo": finding}})
        expect("a declared reduction is applied",
               code == 0 and len(writes) == 2 and "declared reduction" in text)
        code, writes, text = scenario(same, stronger, {"one": {"demo": finding}})
        expect("a declaration for another repository does not cover it", code == 1 and writes == [])
        code, writes, text = scenario(same, stronger, {"two": {"other": finding}})
        expect("a declaration for another ruleset does not cover it", code == 1 and writes == [])
        hidden = {k: v for k, v in same.items() if k != "bypass_actors"}
        code, writes, text = scenario(same, hidden, {"two": {"demo": finding}})
        expect("a hidden bypass list is refused whatever is declared",
               code == 1 and writes == [] and "could not classify" in text)
        code, writes, text = scenario(same, "not json", {})
        expect("unreadable live is refused", code == 1 and writes == [])
        code, writes, text = scenario(same, same, {}, dry_run=True)
        expect("a dry run writes nothing", code == 0 and writes == [] and "would update 7" in text)
        code, writes, text = scenario(same, same, {}, listing_two="HTTP 502")
        expect("a failed listing is refused", code == 1 and writes == [])
        code, writes, text = scenario(same, same, {}, listing_two=FREE_PLAN + " to enable")
        expect("a private repository on Free is skipped", code == 0 and len(writes) == 1
               and "skipped" in text)

        # REPO-14 in the CI apply: a setting that differs is set and read back; one that
        # agrees is not written; a write refused or not taken fails the run; an unreadable
        # setting refuses the whole run before the first write.
        setting_puts = lambda writes: [w.split(" body=")[0] for w in writes  # noqa: E731
                                       if "/actions/permissions/workflow" in w]
        code, writes, text = scenario(same, same, {}, setting=False,
                                      settings={"one": True, "two": False})
        expect("a setting that reads true is set and read back",
               code == 0 and setting_puts(writes) == [
                   "PUT repos/branchLeft/one/actions/permissions/workflow"]
               and "read back: false" in text)
        # The PUT carries the declared value and keeps default_workflow_permissions as read.
        expect("the PUT body is the declared false, default kept as read",
               any('body={"can_approve_pull_request_reviews": false, '
                   '"default_workflow_permissions": "read"}' in w for w in writes))
        code, writes, text = scenario(same, same, {}, setting=True,
                                      settings={"one": False, "two": True})
        expect("a declared true is written as true, not as false",
               code == 0 and setting_puts(writes) == [
                   "PUT repos/branchLeft/one/actions/permissions/workflow"]
               and any('"can_approve_pull_request_reviews": true' in w for w in writes)
               and "read back: true" in text)
        code, writes, text = scenario(same, same, {}, setting=False)
        expect("a setting that already reads false is not written",
               code == 0 and setting_puts(writes) == [] and "already false" in text)
        code, writes, text = scenario(same, same, {}, setting=False,
                                      settings={"one": True, "two": False}, put_fails=True)
        expect("a refused setting write fails the run", code == 1 and "FAILED" in text)
        code, writes, text = scenario(same, same, {}, setting=False,
                                      settings={"one": True, "two": False}, put_takes=False)
        expect("a setting write that did not take fails the run",
               code == 1 and "did not take" in text)
        # One repository whose value cannot be read skips only its own setting write; the
        # other repository's setting is still written, and the run ends red naming it.
        code, writes, text = scenario(same, same, {}, setting=False,
                                      settings={"one": True, "two": True},
                                      setting_unreadable=("two",))
        expect("an unreadable setting skips only its repository and ends red naming it",
               code == 1 and setting_puts(writes) == [
                   "PUT repos/branchLeft/one/actions/permissions/workflow"]
               and len([w for w in writes if w.startswith("PUT repos/branchLeft/one/rulesets")
                        or w.startswith("PUT repos/branchLeft/two/rulesets")]) == 2
               and "two" in text and "could not be settled" in text)
        code, writes, text = scenario(same, same, {}, setting=False,
                                      settings={"one": True, "two": True},
                                      setting_unreadable=("one", "two"))
        expect("unreadable settings on every repository still write the rulesets, ends red",
               code == 1 and setting_puts(writes) == []
               and len([w for w in writes if w.startswith("PUT repos/branchLeft/")]) == 2)
        code, writes, text = scenario(same, stronger, {}, setting=False,
                                      settings={"one": True, "two": True})
        expect("a refused payload stops the setting write too",
               code == 1 and writes == [] and "REFUSED: two / demo" in text)
        code, writes, text = scenario(same, same, {}, setting=False, dry_run=True,
                                      settings={"one": True, "two": False})
        expect("a dry run reports the setting and writes nothing",
               code == 0 and writes == [] and "would set" in text)

    for name in failures:
        print("  FAIL %s" % name)
    if failures:
        return 1
    print("ruleset_sync.py: self-test passed")
    return 0


def main(argv: List[str]) -> int:
    if argv == ["--self-test"]:
        return self_test()
    dry_run = "--dry-run" in argv
    repos = [a for a in argv if a != "--dry-run"]
    if any(a.startswith("-") for a in repos):
        print(__doc__.strip(), file=sys.stderr)
        return 2
    with open(REGISTER, encoding="utf-8") as fh:
        managed = json.load(fh)["managed"]
    unknown = [r for r in repos if r not in managed]
    if unknown:
        print("not on the register's `managed` list: %s" % ", ".join(unknown), file=sys.stderr)
        return 2
    with open(REDUCTIONS, encoding="utf-8") as fh:
        declared = json.load(fh)
    setting = workflow_approval.declared_value(WORKFLOW_CONFIG)
    return run(repos or managed, RULESETS, declared, gh_api, dry_run, print, setting=setting)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

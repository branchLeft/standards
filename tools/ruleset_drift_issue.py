#!/usr/bin/env python3
"""REPO-6: drift opens an issue, so a red scheduled run is not the only signal.

Runs `ruleset-audit.sh` and `ruleset_register.py --live`. When either reports
a finding it opens one issue in the tracker, or rewrites the body of the one
already open, so there is a single issue however many days the drift lasts.
When both are clean it closes that issue. The findings go to the tracker
named by `RULESET_DRIFT_TRACKER` and never into this repository.

    ruleset_drift_issue.py
    ruleset_drift_issue.py --self-test

Exit 0 clean, 1 drift (issue opened or updated), 2 a check or the tracker
could not be read or written.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from typing import Callable, List, Optional, Tuple

HERE = os.path.dirname(os.path.abspath(__file__))
TITLE = "Live rulesets differ from the standards payloads"
SUMMARY_MARKS = ("== ", "  DRIFT", "  MISSING", "  ERROR", "UNLISTED", "  live: blocked")
BODY_LIMIT = 60000

# Runs a command; returns (exit code, stdout and stderr together).
Runner = Callable[[List[str]], Tuple[int, str]]


def run_command(command: List[str]) -> Tuple[int, str]:
    done = subprocess.run(command, capture_output=True, text=True, check=False)
    return done.returncode, done.stdout + done.stderr


def summary(output: str) -> List[str]:
    """The headings and finding lines, with a repository's heading kept only
    when a finding follows it."""
    kept: List[str] = []
    heading: Optional[str] = None
    for line in output.splitlines():
        if line.startswith("== "):
            heading = line
        elif line.startswith(SUMMARY_MARKS) and "blocked" not in line:
            if heading is not None:
                kept.append(heading)
                heading = None
            kept.append(line)
    return kept


def body(audit: str, register: str, run_url: str) -> str:
    lines = ["**True when closed:** every managed repository's live ruleset equals its "
             "payload in `branchLeft/standards`, and every public repository is on the "
             "ruleset register.",
             "", "**Where it is seen:** the `Ruleset watch` workflow in `standards` is green "
             "and closes this issue itself.", "",
             "## What differs", "", "```"]
    lines += summary(audit) + summary(register) or ["(a check failed without a finding line)"]
    lines += ["```", "", "## What to do", "",
              "- If the payload is right: run the `Ruleset apply` workflow in `standards`.",
              "- If live is right: change the payload by pull request; the merge applies it.",
              "", "Run: %s" % run_url, "", "<details><summary>Full output</summary>", "", "```"]
    text = "\n".join(lines) + "\n"
    room = BODY_LIMIT - len(text) - 20
    return text + (audit + "\n" + register)[:room] + "\n```\n\n</details>\n"


def open_issue(tracker: str, runner: Runner) -> Optional[int]:
    code, out = runner(["gh", "issue", "list", "--repo", tracker, "--state", "open",
                        "--search", 'in:title "%s"' % TITLE, "--json", "number,title"])
    if code != 0:
        raise OSError("the tracker's issues could not be listed: %s" % out.strip()[:300])
    for issue in json.loads(out):
        if issue["title"] == TITLE:
            return int(issue["number"])
    return None


def report(audit: Tuple[int, str], register: Tuple[int, str], tracker: str,
           run_url: str, runner: Runner, out: Callable[[str], None]) -> int:
    drift = audit[0] != 0 or register[0] != 0
    number = open_issue(tracker, runner)
    if not drift:
        if number is not None:
            code, text = runner(["gh", "issue", "close", str(number), "--repo", tracker,
                                 "--comment", "Clean: live equals the payloads and every "
                                 "public repository is on the register. Run: %s" % run_url])
            if code != 0:
                raise OSError("issue %s could not be closed: %s" % (number, text.strip()[:300]))
            out("clean: closed issue %s" % number)
        else:
            out("clean: no drift, no open issue")
        return 0
    with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False, encoding="utf-8") as fh:
        fh.write(body(audit[1], register[1], run_url))
        path = fh.name
    try:
        if number is None:
            command = ["gh", "issue", "create", "--repo", tracker, "--title", TITLE,
                       "--body-file", path]
        else:
            command = ["gh", "issue", "edit", str(number), "--repo", tracker, "--body-file", path]
        code, text = runner(command)
    finally:
        os.unlink(path)
    if code != 0:
        raise OSError("the drift issue could not be written: %s" % text.strip()[:300])
    out("drift: %s" % ("opened an issue" if number is None else "updated issue %s" % number))
    return 1


def self_test() -> int:
    failures: List[str] = []

    def expect(name: str, ok: bool) -> None:
        if not ok:
            failures.append(name)

    audit_drift = ("== a ==\n  code owner (live): OK\n== b ==\n  DRIFT: main (7)\n    2c2\n"
                   "== c ==\n  live: blocked (GitHub Free)\n")
    expect("the summary keeps only repositories with a finding",
           summary(audit_drift) == ["== b ==", "  DRIFT: main (7)"])
    expect("the body names the finding and the run",
           "DRIFT: main (7)" in body(audit_drift, "UNLISTED: x is public", "URL")
           and "UNLISTED: x" in body(audit_drift, "UNLISTED: x is public", "URL")
           and "Run: URL" in body(audit_drift, "", "URL"))
    expect("the body is bounded", len(body("x" * 200000, "", "URL")) <= BODY_LIMIT)

    def scenario(existing: Optional[int], audit_code: int, register_code: int,
                 fail_write: bool = False) -> Tuple[object, List[str]]:
        calls: List[str] = []

        def runner(command: List[str]) -> Tuple[int, str]:
            verb = command[2]
            calls.append(verb)
            if verb == "list":
                found = [] if existing is None else [{"number": existing, "title": TITLE},
                                                     {"number": 99, "title": TITLE + " (old)"}]
                return 0, json.dumps(found)
            return (1, "HTTP 403") if fail_write else (0, "")

        try:
            code: object = report((audit_code, audit_drift), (register_code, ""), "o/r", "URL",
                                  runner, lambda _line: None)
        except OSError:
            code = "error"
        return code, calls

    expect("drift with no issue opens one", scenario(None, 1, 0) == (1, ["list", "create"]))
    expect("drift with an issue rewrites it", scenario(5, 1, 0) == (1, ["list", "edit"]))
    expect("an unlisted repository alone is drift", scenario(None, 0, 1) == (1, ["list", "create"]))
    expect("an audit that could not read a repository is drift",
           scenario(None, 2, 0) == (1, ["list", "create"]))
    expect("clean with an issue closes it", scenario(5, 0, 0) == (0, ["list", "close"]))
    expect("clean with no issue writes nothing", scenario(None, 0, 0) == (0, ["list"]))
    expect("a failed write is an error, not a clean run",
           scenario(None, 1, 0, fail_write=True)[0] == "error")

    for name in failures:
        print("  FAIL %s" % name)
    if failures:
        return 1
    print("ruleset_drift_issue.py: self-test passed")
    return 0


def main(argv: List[str]) -> int:
    if argv == ["--self-test"]:
        return self_test()
    if argv:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    tracker = os.environ.get("RULESET_DRIFT_TRACKER", "")
    if not tracker:
        print("ERROR: RULESET_DRIFT_TRACKER is not set", file=sys.stderr)
        return 2
    run_url = os.environ.get("RULESET_RUN_URL", "(not a workflow run)")
    audit = run_command(["bash", os.path.join(HERE, "ruleset-audit.sh")])
    register = run_command([sys.executable, "-P", os.path.join(HERE, "ruleset_register.py"), "--live"])
    print(audit[1])
    print(register[1])
    try:
        return report(audit, register, tracker, run_url, run_command, print)
    except (OSError, ValueError) as err:
        print("ERROR: %s" % err, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

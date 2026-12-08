#!/usr/bin/env python3
"""Tripwire: a PreToolUse hook that catches an honest mistake and names the route.

Reads one tool call, matches its raw command (or file path) against `rules.json`
beside it, and on the first match denies with that rule's message. It is not a
barrier and never parses shell. Protocol and fail-open choice: README.md.
Limits, held by a test: 250 lines, 30 rules, standard library, Python 3.9.
"""

from __future__ import annotations

import bisect
import hashlib
import json
import os
import re
import stat
import sys
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Pattern, Tuple

TABLE_NAME = "rules.json"
FIRES_ENV = "BRANCHLEFT_HOOK_FIRES_FILE"
CLASSES = frozenset({"route-lesson", "irreversible", "live-system", "secret", "self-modification"})
FILE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "Read"})
TOOLS = FILE_TOOLS | {"Bash"}
MAX_RULES = 30
MAX_MESSAGE = 400
RULE_KEYS = frozenset("id enabled tools pattern unless message barrier class worktree_ok".split())
FRAGMENT_REF = re.compile(r"\{[a-z_]+\}")
# Prose is not a command: a heredoc body, and the text of -m/--body/--title. When unsure, it is
# a command: a double-quoted text holding $( or a backtick, and a body fed to a shell, stay.
OPENER = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1")
MASKED = re.compile(r"""'[^']*'|"(?:[^"\\]|\\.)*"|\$\(\([^)]*\)\)""")
SHELLS = re.compile(r"\b(?:bash|sh|zsh|dash|ksh|eval|source)\b")
CLOSER = re.compile(r"[ \t]*(\w+)")
PROSE_ARG = re.compile(r"""([ \t](?:-m|--message|--body|-b|--title)[ =])(?:"(?:[^"\\$`]|\\.)*"|'[^']*')""")


class TableError(Exception):
    """The rule table is missing, unreadable or invalid."""


@dataclass(frozen=True)
class Rule:
    id: str
    kind: str
    tools: Tuple[str, ...]
    pattern: Pattern[str]
    unless: Optional[Pattern[str]]
    message: str
    barrier: str
    enabled: bool
    worktree_ok: bool = False


def _text(item: Dict[str, object], key: str, where: str) -> str:
    value = item.get(key)
    if not isinstance(value, str) or not value.strip():
        raise TableError(f"{where}: '{key}' must be a non-empty string")
    return value


def _compile(text: str, fragments: Dict[str, str], where: str) -> Pattern[str]:
    for _ in range(3):  # a fragment may name another fragment
        for name, value in fragments.items():
            text = text.replace("{" + name + "}", value)
    if FRAGMENT_REF.search(text):
        raise TableError(f"{where}: pattern names a fragment the table does not define")
    try:
        return re.compile(text)
    except re.error as err:
        raise TableError(f"{where}: pattern does not compile ({err})") from err


def _rule(item: object, fragments: Dict[str, str], route: str, seen: List[str]) -> Rule:
    if not isinstance(item, dict):
        raise TableError("a rule is not an object")
    name = _text(item, "id", "a rule")
    where = f"rule {name}"
    if name in seen or set(item) - RULE_KEYS:
        raise TableError(f"{where}: duplicate id or unknown key")
    tools = item.get("tools")
    if not isinstance(tools, list) or not tools or not set(tools) <= TOOLS:
        raise TableError(f"{where}: 'tools' must be a non-empty list from {sorted(TOOLS)}")
    kind = _text(item, "class", where)
    message = _text(item, "message", where).replace("{merge_route}", route)
    if kind not in CLASSES or len(message) > MAX_MESSAGE or "Route:" not in message:
        raise TableError(f"{where}: bad class, or a message over {MAX_MESSAGE} or with no Route:")
    unless = item.get("unless")
    return Rule(
        name, kind, tuple(str(tool) for tool in tools),
        _compile(_text(item, "pattern", where), fragments, where),
        _compile(unless, fragments, where) if isinstance(unless, str) else None,
        message, _text(item, "barrier", where), item.get("enabled", True) is True,
        item.get("worktree_ok", False) is True,
    )


def load_table(path: str) -> List[Rule]:
    """Read and validate the table. Raises TableError (or OSError, ValueError)."""
    with open(path, encoding="utf-8") as handle:
        raw: object = json.load(handle)
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise TableError("the table is not a version 1 object")
    route = _text(raw, "merge_route", "the table header")
    fragments = raw.get("fragments", {})
    rules = raw.get("rules")
    if not isinstance(fragments, dict) or not all(isinstance(v, str) for v in fragments.values()):
        raise TableError("'fragments' must map names to strings")
    if not isinstance(rules, list) or not 0 < len(rules) <= MAX_RULES:
        raise TableError(f"'rules' must hold 1 to {MAX_RULES} rules")
    loaded: List[Rule] = []
    for item in rules:
        loaded.append(_rule(item, fragments, route, [r.id for r in loaded]))
    return loaded


def subject_of(payload: object) -> Tuple[str, str]:
    """The (tool, text) a call is judged on; text is empty when there is nothing to read."""
    if not isinstance(payload, dict):
        raise ValueError("the payload is not a JSON object")
    tool, given = payload.get("tool_name"), payload.get("tool_input")
    if not isinstance(tool, str) or not isinstance(given, dict):
        raise ValueError("the payload has no tool_name or tool_input")
    field = "command" if tool == "Bash" else "file_path"
    if tool != "Bash" and tool not in FILE_TOOLS:
        return tool, ""
    text = given.get(field)
    if not isinstance(text, str):
        raise ValueError(f"the {tool} payload has no {field}")
    return tool, text


def strip_heredocs(command: str) -> str:
    """Drop heredoc bodies, keeping each opener line. Linear in the text."""
    lines = command.split("\n")
    closers: Dict[str, List[int]] = {}
    for number, text in enumerate(lines):
        closing = CLOSER.match(text)
        if closing:
            closers.setdefault(closing.group(1), []).append(number)
    kept: List[str] = []
    number = 0
    while number < len(lines):
        line = lines[number]
        kept.append(line)
        number += 1
        quoted = [found.span() for found in MASKED.finditer(line)]
        opener = next((o for o in OPENER.finditer(line)
                       if not any(a < o.start() < b for a, b in quoted)), None)
        if opener is None or SHELLS.search(line):
            continue
        name, later = opener.group(2), closers.get(opener.group(2), [])
        at = bisect.bisect_left(later, number)
        if at < len(later):
            kept.append(lines[later[at]].lstrip(" \t")[len(name):])
            number = later[at] + 1
    return "\n".join(kept)


def strip_prose(command: str) -> str:
    """Drop heredoc bodies and quoted message text, keeping the command line."""
    return PROSE_ARG.sub(r'\1""', strip_heredocs(command))


def in_worktree(path: str) -> bool:
    """True when `path` sits in a linked worktree (its checkout's .git is a file)."""
    here = os.path.dirname(os.path.realpath(path))
    while True:
        marker = os.path.join(here, ".git")
        if os.path.exists(marker):
            return os.path.isfile(marker)
        if os.path.dirname(here) == here:
            return False
        here = os.path.dirname(here)


def first_match(rules: List[Rule], tool: str, text: str) -> Optional[Rule]:
    """The first enabled rule that reads this tool, matches, and is not cleared."""
    seen = strip_prose(text) if tool == "Bash" else text
    for rule in rules:
        if rule.enabled and tool in rule.tools and rule.pattern.search(seen):
            if rule.unless is not None and rule.unless.search(seen):
                continue
            if not (rule.worktree_ok and in_worktree(text)):
                return rule
    return None


def deny_output(rule: Rule) -> str:
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": f"{rule.message} (tripwire rule {rule.id})",
    }})


def log_fire(rule: Rule, tool: str, text: str, payload: object) -> None:
    """Append one fire-log row. Every failure is swallowed: the log never changes a verdict."""
    try:
        path = os.environ.get(FIRES_ENV, "")
        if not path:
            return
        row: Dict[str, object] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "key": "tripwire",
            "module": "tripwire", "verdict": "deny", "rule": rule.id, "class": rule.kind,
            "how": "run", "tool": tool,
            "cmd_sha256": hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12],
            "cmd_len": len(text),
        }
        if isinstance(payload, dict):
            for field in ("session_id", "agent_id"):
                if isinstance(payload.get(field), str) and payload[field]:
                    row[field] = payload[field]
        # O_NONBLOCK and O_NOFOLLOW: a FIFO or a symlink in the log's place must not hang us.
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NONBLOCK
                     | os.O_NOFOLLOW, 0o600)
        try:
            if stat.S_ISREG(os.fstat(fd).st_mode):
                os.write(fd, (json.dumps(row, sort_keys=True) + "\n").encode())
        finally:
            os.close(fd)
    except (OSError, ValueError, TypeError):
        return


def main() -> int:
    try:
        table = os.path.join(os.path.dirname(os.path.abspath(__file__)), TABLE_NAME)
        rules = load_table(table)
        payload: object = json.loads(sys.stdin.read())
        tool, text = subject_of(payload)
        rule = first_match(rules, tool, text) if text else None
    except Exception as err:  # noqa: BLE001 - every failure here is the fail-open path
        note = f"{type(err).__name__}: {err}".replace("\n", " ")
        sys.stderr.write(f"tripwire: NOT CHECKING this call, it is allowed ({note})\n")
        return 1
    if rule is not None:
        sys.stdout.write(deny_output(rule))
        sys.stdout.flush()
        log_fire(rule, tool, text, payload)
    return 0


if __name__ == "__main__":
    sys.exit(main())

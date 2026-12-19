#!/usr/bin/env python3
"""Tripwire: a PreToolUse hook that catches an honest mistake and names the route.

Reads one tool call, matches its raw command (or file path) against `rules.json`
beside it, and on the first match denies with that rule's message. It is not a
barrier and never parses shell. Protocol and fail-open choice: README.md.
Limits, held by a test: 250 lines, 30 rules, standard library, Python 3.9.
"""

from __future__ import annotations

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
MODE_ENV = "BRANCHLEFT_TRIPWIRE_MODE"  # unset or enforce: deny; observe: log and allow; else fail open
ALLOWS_ENV = "BRANCHLEFT_TRIPWIRE_LOG_ALLOWS"  # "1": also log each allowed call (digest only)
CLASSES = frozenset({"route-lesson", "irreversible", "live-system", "secret", "self-modification"})
FILE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "Read"})
TOOLS = FILE_TOOLS | {"Bash"}
MAX_RULES = 30
MAX_MESSAGE = 520  # the Route sentence, then the Instead line
RULE_KEYS = frozenset("id enabled tools pattern unless message barrier class worktree_ok enforce_for_repos".split())
FRAGMENT_REF = re.compile(r"\{[a-z_]+\}")
HERE = os.path.dirname(os.path.abspath(__file__))  # the table and prose.py sit here
UNQUOTED_HEREDOC = re.compile(r"<<-?[ \t]*\w")
HINT = " If this text is in a heredoc, quote its delimiter (<<'EOF') so the shell does not run it."
# A shell's -c string (sh, bash, zsh, ksh, su; a flag group holding c, as -lc, counts), read as a
# command after `;` so the rules' {start} sees it. Applied SHELL_DEPTH times: a shell inside a shell.
SHELL_C = re.compile(r"(?<![\w.-])(?:(?:ba|z|da|k)?sh|su)[ \t]+(?:-[\w-]+[ \t]+)*?-[\w-]*c[ \t]*"
                     r"(?P<q>['\"])(?P<body>(?:(?!(?P=q))[^\n])*)(?P=q)")
SHELL_DEPTH = 3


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
    private_repos: Optional[Tuple[str, ...]] = None  # observe mode still denies pushes to these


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


def _rule(item: object, fragments: Dict[str, str], seen: List[str]) -> Rule:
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
    message = _text(item, "message", where)
    if kind not in CLASSES or len(message) > MAX_MESSAGE or "Route:" not in message:
        raise TableError(f"{where}: bad class, or a message over {MAX_MESSAGE} or with no Route:")
    unless = item.get("unless")
    repos = item.get("enforce_for_repos")
    return Rule(
        name, kind, tuple(str(tool) for tool in tools),
        _compile(_text(item, "pattern", where), fragments, where),
        _compile(unless, fragments, where) if isinstance(unless, str) else None,
        message, _text(item, "barrier", where), item.get("enabled", True) is True,
        item.get("worktree_ok", False) is True,
        private_repos=tuple(r.lower() for r in repos) if isinstance(repos, list) and repos and all(isinstance(r, str) for r in repos) else None,
    )


def load_table(path: str) -> List[Rule]:
    """Read and validate the table. Raises TableError (or OSError, ValueError)."""
    with open(path, encoding="utf-8") as handle:
        raw: object = json.load(handle)
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise TableError("the table is not a version 1 object")
    fragments = raw.get("fragments", {})
    rules = raw.get("rules")
    if not isinstance(fragments, dict) or not all(isinstance(v, str) for v in fragments.values()):
        raise TableError("'fragments' must map names to strings")
    if not isinstance(rules, list) or not 0 < len(rules) <= MAX_RULES:
        raise TableError(f"'rules' must hold 1 to {MAX_RULES} rules")
    loaded: List[Rule] = []
    for item in rules:
        loaded.append(_rule(item, fragments, [r.id for r in loaded]))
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
    views = [text]
    if tool == "Bash":
        from prose import read_rtk, strip_prose  # beside this file; if it is missing, main fails open

        views = [strip_prose(text)]
        shelled = views[0]
        for _ in range(SHELL_DEPTH):  # each pass unwraps one shell, so a shell in a shell is read too
            shelled = SHELL_C.sub(r"; \g<body>", shelled)
        for rewritten in (read_rtk(views[0]), shelled, read_rtk(shelled)):
            if rewritten not in views:  # a refusal in the text or in any reading of it counts
                views.append(rewritten)
    elif os.path.realpath(text) != text:  # a file tool's path through a link counts as the path it reaches
        views.append(os.path.realpath(text))
    for rule in rules:
        if not (rule.enabled and tool in rule.tools) or (rule.worktree_ok and in_worktree(text)):
            continue
        for seen in views:
            if rule.pattern.search(seen) and not (rule.unless is not None and rule.unless.search(seen)):
                return rule
    return None


def deny_output(rule: Rule, text: str) -> str:
    hint = HINT if UNQUOTED_HEREDOC.search(text) else ""
    body, sep, instead = rule.message.partition("\nInstead: ")  # the Instead line stays last
    line = f"\nInstead: {instead}" if sep else ""
    reason = f"{body} (tripwire rule {rule.id}){hint}{line}"
    return json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }})


def log_row(tool: str, text: str, payload: object, extra: Dict[str, object]) -> None:
    """Append one fire-log row: a digest and a length, never the text. Failures are swallowed."""
    try:
        path = os.environ.get(FIRES_ENV, "")
        if not path:
            return
        row: Dict[str, object] = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "key": "tripwire",
            "module": "tripwire", "how": "run", "tool": tool,
            "cmd_sha256": hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12],
            "cmd_len": len(text),
        }
        row.update(extra)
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
        sys.path.insert(0, HERE)  # -I leaves the script's directory off the path
        mode = os.environ.get(MODE_ENV, "enforce")
        if mode not in ("enforce", "observe"):
            raise ValueError(f"{MODE_ENV} must be 'enforce' or 'observe', not {mode!r}")
        rules = load_table(os.path.join(HERE, TABLE_NAME))
        payload: object = json.loads(sys.stdin.read())
        tool, text = subject_of(payload)
        rule = first_match(rules, tool, text) if text else None
        private = False
        if rule is not None and mode == "observe" and rule.private_repos is not None:
            from target_repo import push_target  # beside this file, as prose is; a missing one fails open
            private = push_target(text, payload) in rule.private_repos
    except Exception as err:  # noqa: BLE001 - every failure here is the fail-open path
        note = f"{type(err).__name__}: {err}".replace("\n", " ")
        sys.stderr.write(f"tripwire: NOT CHECKING this call, it is allowed ({note})\n")
        return 1
    seen: Dict[str, object] = {"mode": "observe"} if mode == "observe" else {}
    if rule is not None:
        if mode == "enforce" or private:  # observe logs a match; it denies only on the private repos
            sys.stdout.write(deny_output(rule, text))
            sys.stdout.flush()
        log_row(tool, text, payload, dict(seen, verdict="deny", rule=rule.id, **{"class": rule.kind},
                                          **({"enforced": "private-repo"} if private else {})))
    elif text and os.environ.get(ALLOWS_ENV) == "1":
        log_row(tool, text, payload, dict(seen, allowed=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

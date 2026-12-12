"""Drop text that is a message, not a command: heredoc bodies and quoted -m/--body/--title text.

When unsure, the text is a command and stays. A body the shell expands (an unquoted delimiter
holding `$(` or a backtick) or runs (an opener line naming a shell) stays; so does a
double-quoted argument holding `$(` or a backtick. Limits: README.md. Linear in the text.
"""

from __future__ import annotations

import bisect
import re
from typing import Dict, List

OPENER = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1")
MASKED = re.compile(r"""'[^']*'|"(?:[^"\\]|\\.)*"|\$\(\([^)]*\)\)""")
SHELLS = re.compile(r"(?<![\w.-])(?:bash|sh|zsh|dash|ksh|eval|source|graphql)\b")
CLOSER = re.compile(r"[ \t]*(\w+)")
PROSE_ARG = re.compile(r"""([ \t](?:-m|--message|--body|-b|--title)[ =])(?:"(?:[^"\\$`]|\\.)*"|'[^']*')""")
# An rtk call at a command's start: group 1 keeps what precedes it, group 2 is what it runs.
# `rtk` by a path is not matched.
RTK_CALL = re.compile(
    r"((?:^|(?<=[;&|(`\n]))[ \t]*(?:[A-Za-z_]\w*=\S*[ \t]+)*)"
    r"rtk(?:[ \t]+-[\w-]+)*[ \t]+"
    r"(?:(?:run|err|test|summary)[ \t]+(?:(?:-c|--command)(?:=|[ \t]+))?"
    r"|proxy[ \t]+(?:(?:ba|z)?sh[ \t]+-c[ \t]+)?)?"
    r"([^;&|\n]*)"
)


def strip_heredocs(command: str) -> str:
    """Drop heredoc bodies, keeping each opener line."""
    lines = command.split("\n")
    closers: Dict[str, List[int]] = {}
    risky: List[int] = []  # lines the shell would expand in an unquoted heredoc
    for number, text in enumerate(lines):
        closing = CLOSER.match(text)
        if closing:
            closers.setdefault(closing.group(1), []).append(number)
        if "$(" in text or "`" in text:
            risky.append(number)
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
        if at == len(later):
            continue
        hit = bisect.bisect_left(risky, number)
        if not opener.group(1) and hit < len(risky) and risky[hit] < later[at]:
            continue
        kept.append(lines[later[at]].lstrip(" \t")[len(name):])
        number = later[at] + 1
    return "\n".join(kept)


def _read_rtk(found: "re.Match[str]") -> str:
    return found.group(1) + found.group(2).replace("'", "").replace('"', "")


def unwrap_rtk(command: str) -> str:
    """Rewrite each `rtk` call at a command's start as the text it runs, innermost first."""
    for _ in range(command.count("rtk") + 1):  # each pass removes one `rtk`, so this ends
        unwrapped = RTK_CALL.sub(_read_rtk, command)
        if unwrapped == command:
            break
        command = unwrapped
    return command


def strip_prose(command: str) -> str:
    """Drop heredoc bodies and quoted message text, keeping the command line; read rtk calls."""
    return unwrap_rtk(PROSE_ARG.sub(r'\1""', strip_heredocs(command)))

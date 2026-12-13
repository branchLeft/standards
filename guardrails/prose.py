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
PROSE_ARG = re.compile(r"""(([ \t](?:-m|--message|--body|-b|--title)[ =])|(?:^|[;&|(`\n])[ \t]*(?:git[ \t]+(?:-C[ \t]+\S+[ \t]+)?)?(?:(?:e|f)?grep|rg)[ \t]+(?:-{1,2}[\w=-]+[ \t]+)*)(?:"(?:[^"\\$`]|\\.|\$(?![({\w]))*"|'[^']*')""")
HELPER = re.compile(r"""([ \t]-c[ \t]+)(?:"credential\.[\w.-]*helper=BODY"|credential\.[\w.-]*helper=(?:'BODY'|"BODY"))(?=[ \t]+(?:push|fetch|pull|ls-remote)\b)""".replace("BODY", r"""!f\(\)[ \t]*\{(?:[ \t]*echo[ \t]+\\?"?(?:username|password)=\\?[\w${}.-]+\\?"?[ \t]*;?)+[ \t]*\}[ \t]*;[ \t]*f"""))
# An rtk call at a command's start: 1 what precedes it, 2 its bare verb, 3 its arguments.
VERB = {"read": "cat ", "smart": "cat ", "json": "jq ", "log": "tail "}
FLAGS = r"(?:-{1,2}[\w-]+=?[ \t]*)*"
RTK_CALL = re.compile(
    r"((?:^|(?<=[;&|(`\n]))[ \t]*(?:(?:[A-Za-z_]\w*=(?:\$\([^()\n]{0,300}\)\S{0,100}|[\"'][^\"'\n]{0,300}[\"']\S{0,100}|(?!\$\(|[\"'])\S{0,500})|(?:then|do|else|elif|if|while|until|time|exec|nohup|command|builtin|!|\{)"
    r"|(?:[\w./~-]*/)?env(?:[ \t]+-\S{1,40})*|timeout(?:[ \t]+(?:-[ks]|--kill-after|--signal)[ \t]+\S{1,20}|[ \t]+-\S{1,40})*[ \t]+\d\S{0,20}|xargs(?:[ \t]+-\S{1,20})*)[ \t]+)*)" r"(?:[\w./~-]*/)?rtk(?:[ \t]+-[\w-]+)*[ \t]+"
    r"(?:(?:run|err|test|summary)[ \t]+" + FLAGS + r"|proxy[ \t]+" + FLAGS
    + r"(?:(?:ba|z)?sh[ \t]+-c[ \t]*)?|(read|smart|json|log)[ \t]+)?"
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
    return found.group(1) + VERB.get(found.group(2) or "", "") + found.group(3).replace("'", "").replace('"', "")


def read_rtk(command: str) -> str:
    """Rewrite each `rtk` call at a command's start as the text it runs, innermost first."""
    before = ""
    while before != command:  # a pass that changes nothing ends it; each change removes an `rtk`
        before, command = command, RTK_CALL.sub(_read_rtk, command)
    return command


def strip_prose(command: str) -> str:
    """Drop heredoc bodies, quoted message text and a git helper's echo-only quoted body: it is a protocol, not a print."""
    return HELPER.sub(r'\1""', PROSE_ARG.sub(r'\1""', strip_heredocs(command)))

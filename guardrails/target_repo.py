#!/usr/bin/env python3
"""Which GitHub repository a Bash push is aimed at, read from files only: no subprocess, no network.

tripwire.py imports `push_target` lazily, beside it, as it does prose.py; a missing module fails open.
Standard library only, Python 3.9.
"""

from __future__ import annotations

import os
import re

URL = r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)([\w.-]+/[\w.-]+?)(?:\.git)?(?![\w.-])"
REMOTE = re.compile(URL)
SEGMENT = re.compile(r"[^;&|\n]+")  # one command between separators
PUSH = re.compile(r"\bpush\b")
CD = re.compile(r"(?:^|[;&|(\s'\"])(?:cd|pushd)[ \t]+(['\"]?)([^\s'\";&|]+)\1")
GIT_C = re.compile(r"\bgit[ \t]+-C[ \t]+(['\"]?)([^\s'\";&|]+)\1")
ORIGIN = re.compile(r'\[remote "origin"\][^\[]*?^[ \t]*url[ \t]*=[ \t]*(\S+)', re.M)


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _run_dir(text: str, cwd: str) -> str:
    """The directory the push runs in: the last `cd` before the push, then `git -C`, else cwd."""
    base = cwd
    pushed = PUSH.search(text)
    before = [m for m in CD.finditer(text) if pushed is None or m.start() < pushed.start()]
    if before:
        base = os.path.join(base, os.path.expanduser(before[-1].group(2)))
    dash_c = GIT_C.search(text)
    if dash_c:
        base = os.path.join(base, os.path.expanduser(dash_c.group(2)))
    return base


def origin_repo(start: str) -> str:
    """ORG/NAME of the origin remote of the checkout holding `start`; '' when unknown."""
    try:
        here = os.path.realpath(start) if start else ""
        while here and not os.path.lexists(os.path.join(here, ".git")):
            here = os.path.dirname(here) if os.path.dirname(here) != here else ""
        if not here:
            return ""
        git = os.path.join(here, ".git")
        if os.path.isfile(git):  # a worktree: gitdir names its folder, whose commondir names the main one
            git = os.path.normpath(os.path.join(here, _read(git).strip().removeprefix("gitdir:").strip()))
            common = os.path.join(git, "commondir")
            if os.path.isfile(common):
                git = os.path.normpath(os.path.join(git, _read(common).strip()))
        found = ORIGIN.search(_read(os.path.join(git, "config")))
        match = REMOTE.search(found.group(1)) if found else None
        return match.group(1).lower() if match else ""
    except (OSError, UnicodeError, ValueError):
        return ""


def push_target(text: str, payload: object) -> str:
    """ORG/NAME a Bash command pushes to: the URL it names, else the origin of its directory; '' when unknown."""
    raw = payload.get("cwd") if isinstance(payload, dict) else None
    named = _named_url(text)
    return named or origin_repo(_run_dir(text, raw if isinstance(raw, str) else ""))


def _named_url(text: str) -> str:
    """ORG/NAME of the first URL a push names in its own command, ''; one pass over the text."""
    for segment in SEGMENT.finditer(text):
        pushed = PUSH.search(segment.group())
        found = REMOTE.search(segment.group(), pushed.end()) if pushed else None
        if found:
            return found.group(1).lower()
    return ""

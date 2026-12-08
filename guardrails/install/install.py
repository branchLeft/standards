#!/usr/bin/env python3
"""Install the tripwire into a root-owned directory, and prove it is what was meant.

    install.py plan                                   read-only: what apply would do
    install.py apply --expect-manifest-sha256 HEX --source DIR
                                                      as root: stage, verify, rename into place
    install.py verify                                 read-only: owners, modes, digests, probes
    install.py rollback                               as root: restore <dest>.previous, or remove
    install.py --self-test

Run it with the Command Line Tools Python as `python3.9 -I -B install.py ...`; it refuses to start
otherwise. As root it runs only from a copy that sits in a root-only directory, and it reads the
files to install only from such a directory too (--source). Standard library only, Python 3.9, one
file: root runs this file, so it imports nothing from the checkout.
The procedure and the reasons: README.md, section "Install".
"""

from __future__ import annotations

import argparse
import ctypes
import errno
import grp
import hashlib
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

INSTALL_FILES = ("tripwire.py", "prose.py", "rules.json")  # a test holds this equal to build_manifest's
MANIFEST_NAME = "MANIFEST.sha256"
LINE_RE = re.compile(r"^([0-9a-f]{64})  ([A-Za-z0-9._/-]+)$")
DEFAULT_DEST = "/usr/local/libexec/branchleft-guardrails"
CLT_PYTHON = ("/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework"
              "/Versions/3.9/bin/python3.9")
PREVIOUS, DISCARD, STAGING = ".previous", ".discard", ".branchleft-guardrails-staging-"
DIR_MODE, FILE_MODE = 0o755, 0o644
INSTALLER = os.path.abspath(__file__)  # this file, as it was started
SOURCE = Path(__file__).resolve().parent.parent  # guardrails/, the checkout this file sits in
MAX_TREE = 100_000  # entries under the interpreter's prefix; more than this is not an interpreter
MODE_ENV = "BRANCHLEFT_TRIPWIRE_MODE"
# (expected, command, extra environment, rule the refusal must name): run through the INSTALLED copy.
PROBES: Tuple[Tuple[str, str, Dict[str, str], str], ...] = (
    ("REFUSED", "pulumi up --yes", {}, "pulumi-live-change"),
    ("ALLOWED", "git status", {}, ""),
    ("ALLOWED", "pulumi up --yes", {MODE_ENV: "observe"}, ""),
)


def invoking_groups() -> List[int]:
    """The groups of the person who ran this: group-write for them is a hole. Under sudo that is
    SUDO_USER; root's own groups (wheel among them) are not the person's, so they do not count."""
    groups = set(os.getgroups()) if os.getuid() != 0 else set()
    name = os.environ.get("SUDO_USER", "")
    if name:
        try:
            groups.update(os.getgrouplist(name, pwd.getpwnam(name).pw_gid))
        except KeyError:
            pass
    return sorted(groups)


def other_members(gid: int) -> List[str]:
    """Accounts in group `gid` that are not root: its listed members and any account whose primary
    group it is, as the system's own directory answers (no program is run). A group that cannot be
    read is reported as not trusted."""
    try:
        found = [name for name in grp.getgrgid(gid).gr_mem if _uid_of(name) != 0]
        found += [account.pw_name for account in pwd.getpwall() if account.pw_gid == gid and account.pw_uid != 0]
    except (KeyError, OSError):
        return [f"(group {gid} could not be read)"]
    return sorted(set(found))


def _uid_of(name: str) -> int:
    try:
        return pwd.getpwnam(name).pw_uid
    except KeyError:
        return -1  # a listed member that is no account is not root


def swap_directories(first: str, second: str) -> bool:
    """Atomically exchange two directories (macOS renamex_np with RENAME_SWAP), so there is no
    instant without an install. False where the system cannot, and the caller renames twice."""
    if sys.platform != "darwin":
        return False
    try:
        call = ctypes.CDLL(None, use_errno=True).renamex_np
    except (OSError, AttributeError):
        return False
    call.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    call.restype = ctypes.c_int
    if call(os.fsencode(first), os.fsencode(second), 2) == 0:
        return True
    code = ctypes.get_errno()
    if code in (errno.ENOTSUP, errno.EINVAL):
        return False
    raise OSError(code, os.strerror(code))


@dataclass(frozen=True)
class Host:
    """Who counts as root. Tests pass the current user, a no-op chown and a narrowed trust boundary."""

    root_uid: int = 0
    root_gid: int = 0
    trusted_from: str = "/"  # path components above this are not judged (tests only)
    is_root: Callable[[], bool] = lambda: os.geteuid() == 0
    chown: Callable[[str, int, int], None] = os.chown
    groups: Callable[[], List[int]] = invoking_groups
    members: Callable[[int], List[str]] = other_members  # accounts other than root in a group
    exchange: Callable[[str, str], bool] = swap_directories


REAL = Host()


def say(text: str = "") -> None:
    sys.stdout.write(text + "\n")


def stop(text: str) -> int:
    sys.stderr.write(f"STOP: {text}\n")
    return 1


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def manifest_text(files: Dict[str, bytes]) -> str:
    """The manifest for INSTALL_FILES: `sha256sum` shape, C order, never listing itself."""
    return "".join(f"{digest(files[n])}  {n}\n" for n in sorted(INSTALL_FILES, key=lambda n: n.encode()))


def read_regular(path: str) -> bytes:
    """The bytes of a regular file, read once. A link, a device or a FIFO is refused, and opening a
    FIFO does not wait for a writer, so a planted one cannot hang the install."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"{path} is not a regular file")
        return handle.read()


def read_sources(source: Path) -> Dict[str, bytes]:
    return {name: read_regular(str(source / name)) for name in INSTALL_FILES}


def checkout_commit(source: Path) -> str:
    """The commit the checkout says it is on, or 'unknown'. The checkout's claim, never proof."""
    try:
        git = source.parent / ".git"
        if git.is_file():
            git = Path(git.read_text(encoding="utf-8").split("gitdir:", 1)[1].strip())
        homes = [git]
        if (git / "commondir").is_file():
            homes.append((git / (git / "commondir").read_text(encoding="utf-8").strip()).resolve())
        head = (git / "HEAD").read_text(encoding="utf-8").strip()
        if head.startswith("ref: "):
            ref = head[5:]
            for home in homes:
                if (home / ref).is_file():
                    head = (home / ref).read_text(encoding="utf-8").strip()
                    break
                packed = home / "packed-refs"
                for line in packed.read_text(encoding="utf-8").splitlines() if packed.is_file() else []:
                    if line.endswith(" " + ref):
                        head = line.split(" ", 1)[0]
        return head if re.fullmatch(r"[0-9a-f]{40}", head) else "unknown"
    except (OSError, IndexError):
        return "unknown"


def hole(st: os.stat_result, host: Host) -> Optional[str]:
    """Why a user other than root could write to this entry, or None."""
    mode = stat.S_IMODE(st.st_mode)
    if st.st_uid != host.root_uid:
        return f"owned by uid {st.st_uid}, not root"
    if mode & stat.S_IWOTH:
        return "writable by everyone"
    if mode & stat.S_IWGRP:
        # Root's own group (wheel) may have write: its members are root's equals, and macOS ships
        # /Library/Developer that way. Any other group may not, and wheel may not once someone else is in it.
        if st.st_gid != host.root_gid:
            return f"writable by group {st.st_gid}"
        if host.root_gid in host.groups():
            return f"writable by group {st.st_gid}, which the person who ran this is in"
        others = host.members(host.root_gid)
        if others:
            return f"writable by group {st.st_gid}, which also has {', '.join(others)}"
    return None


def chain_problems(path: str, host: Host) -> List[str]:
    """Every existing component of `path` (from the trust boundary down) must be a real directory
    or file that only root can write. Components that do not exist yet end the walk: apply makes
    them."""
    if not os.path.isabs(path) or os.path.normpath(path) != path:
        return [f"{path} is not an absolute, normalised path"]
    base = host.trusted_from.rstrip("/")
    problems: List[str] = []
    parts = [part for part in path.split("/") if part]
    for here in ["/"] + ["/" + "/".join(parts[:count]) for count in range(1, len(parts) + 1)]:
        if here != base and not here.startswith(base + "/"):
            continue
        try:
            st = os.lstat(here)
        except FileNotFoundError:
            break
        why = "is a symbolic link" if stat.S_ISLNK(st.st_mode) else hole(st, host)
        if why:
            problems.append(f"{here} {why}")
    return problems


def tree_problems(prefix: str, host: Host) -> Tuple[List[str], int]:
    """Holes in every entry under `prefix` (links are not followed), and how many were looked at."""
    problems: List[str] = []
    seen = 0
    for here, dirs, files in os.walk(prefix, onerror=lambda err: problems.append(f"{err.filename} cannot be read")):
        for name in dirs + files:
            seen += 1
            st = os.lstat(os.path.join(here, name))
            why = None if stat.S_ISLNK(st.st_mode) else hole(st, host)
            if why:
                problems.append(f"{os.path.join(here, name)} {why}")
        if seen > MAX_TREE:
            return problems + [f"{prefix} holds more than {MAX_TREE} entries; not an interpreter"], seen
    return problems, seen


def interpreter_report(python: str, host: Host, tree: bool = True) -> Tuple[str, List[str], int]:
    """(real path, problems, entries checked). The interpreter runs inside the hook, so everything it
    loads must be root-writable only: its directories, its standard library, its site.py."""
    if not os.path.isfile(python) or not os.access(python, os.X_OK):
        return python, [f"{python} is not an executable file"], 0
    real = os.path.realpath(python)
    if real != os.path.normpath(os.path.abspath(python)):
        # A link can be pointed elsewhere after the check, and the hook would follow it.
        return real, [f"{python} is or passes through a symbolic link; name the real path {real}"], 0
    problems, seen = chain_problems(real, host), 0
    if tree:
        more, seen = tree_problems(os.path.dirname(os.path.dirname(real)), host)
        problems += more
    if not problems:
        try:
            done = subprocess.run([real, "-I", "-B", "-c", "import sys;print(sys.version_info[:2] >= (3, 9))"],
                                  capture_output=True, text=True, env={"PATH": "/usr/bin:/bin"},
                                  timeout=20, check=False)
            if done.stdout.strip() != "True":
                problems.append(f"{real} is not Python 3.9 or later")
        except (OSError, subprocess.SubprocessError) as err:
            problems.append(f"{real} did not run: {err}")
    return real, problems, seen


def start_problem() -> Optional[str]:
    """None when this process was started `-I -B`, else why not: no environment, no user site, no
    working-directory imports, and no bytecode written beside the source."""
    if not sys.flags.isolated:
        return "started without -I, so the environment, the user site or the working directory could change what it runs. Start it as `python3.9 -I -B install.py ...`."
    if not sys.flags.dont_write_bytecode:
        return "started without -B, so it could write bytecode beside its source. Start it as `python3.9 -I -B install.py ...`."
    return None


def installer_problems(installer: str, host: Host) -> List[str]:
    """Root must not run an installer that a user could have rewritten, or one reached by a link."""
    real = os.path.realpath(installer)
    if real != os.path.abspath(installer):
        return [f"this installer {installer} is or passes through a symbolic link"]
    return [f"this installer is not safe to run as root: {problem}" for problem in chain_problems(real, host)]


def source_problems(source: Path, host: Host) -> List[str]:
    """The directory the files are read from, and each file in it, must be root's alone."""
    path = os.path.abspath(str(source))
    if os.path.realpath(path) != os.path.normpath(path):
        return [f"{source} is or passes through a symbolic link"]
    if not os.path.isdir(path):
        return [f"{source} is not a directory"]
    problems = [f"the source folder {problem}" for problem in chain_problems(path, host)]
    for name in INSTALL_FILES:
        try:
            st = os.lstat(os.path.join(path, name))
        except OSError as err:
            problems.append(f"{name} cannot be read in {source}: {err.strerror}")
            continue
        why = hole(st, host) if stat.S_ISREG(st.st_mode) else "is not a regular file"
        if why:
            problems.append(f"{os.path.join(path, name)} {why}")
    return problems


def listing(directory: str, host: Host, want: Optional[Dict[str, bytes]] = None) -> Tuple[List[str], Dict[str, str]]:
    """Problems with an installed (or staged) directory, and the digest of each file as read now.
    Exact owners and modes, exactly the expected names, and digests equal to the manifest (and
    to `want`, when given)."""
    problems: List[str] = []
    found: Dict[str, str] = {}
    expected = set(INSTALL_FILES) | {MANIFEST_NAME}
    try:
        st = os.lstat(directory)
        if not stat.S_ISDIR(st.st_mode) or (st.st_uid, st.st_gid) != (host.root_uid, host.root_gid):
            problems.append(f"{directory} is not a real directory owned by root:wheel")
        elif stat.S_IMODE(st.st_mode) != DIR_MODE:
            problems.append(f"{directory} has mode {stat.S_IMODE(st.st_mode):04o}, not {DIR_MODE:04o}")
        names = set(os.listdir(directory))
    except OSError as err:
        return [f"cannot read {directory}: {err.strerror}"], found
    problems += [f"{n} is not expected here (a stray file or folder)" for n in sorted(names - expected)]
    problems += [f"{n} is missing" for n in sorted(expected - names)]
    for name in sorted(expected & names):
        path = os.path.join(directory, name)
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            problems.append(f"{name} is not a regular file")
        elif (info.st_uid, info.st_gid) != (host.root_uid, host.root_gid):
            problems.append(f"{name} is owned by {info.st_uid}:{info.st_gid}, not root:wheel")
        elif stat.S_IMODE(info.st_mode) != FILE_MODE:
            problems.append(f"{name} has mode {stat.S_IMODE(info.st_mode):04o}, not {FILE_MODE:04o}")
        else:
            found[name] = digest(read_regular(path))
    listed: Dict[str, str] = {}
    if MANIFEST_NAME in found:
        for line in read_regular(os.path.join(directory, MANIFEST_NAME)).decode("utf-8", "replace").splitlines():
            hit = LINE_RE.match(line)
            if hit:
                listed[hit.group(2)] = hit.group(1)
            else:
                problems.append(f"malformed manifest line {line[:60]!r}")
        if sorted(listed) != sorted(INSTALL_FILES):
            problems.append(f"the manifest lists {sorted(listed)}, expected {sorted(INSTALL_FILES)}")
    for name, want_digest in listed.items():
        if name in found and found[name] != want_digest:
            problems.append(f"{name} differs from the manifest")
    for name, data in (want or {}).items():
        if name in found and found[name] != digest(data):
            problems.append(f"{name} differs from what was read from the checkout")
    return problems, found


def checks(dest: str, python: str, host: Host, tree: bool) -> Tuple[str, List[str], int]:
    real, problems, seen = interpreter_report(python, host, tree)
    problems += chain_problems(dest, host)
    for extra in (dest, dest + PREVIOUS, dest + DISCARD):
        if os.path.islink(extra) or (os.path.lexists(extra) and not os.path.isdir(extra)):
            problems.append(f"{extra} exists and is not a directory")
    return real, list(dict.fromkeys(problems)), seen  # the path and tree checks overlap: say each once


def plan(dest: str, python: str, host: Host, source: Path, tree: bool = True) -> int:
    real, problems, seen = checks(dest, python, host, tree)
    try:
        files = read_sources(source)
    except OSError as err:
        return stop(f"cannot read the files to install from {source}: {err}")
    manifest = manifest_text(files)
    say(f"source        {source}")
    say(f"commit        {checkout_commit(source)}  (the checkout's own claim; the commit you pinned and the digests bind)")
    say(f"interpreter   {real}")
    say(f"  why: the Command Line Tools Python, root-owned all the way down; {seen} entries under its "
        "prefix were checked.")
    say("  /usr/bin/python3 is not used: on this Mac it resolves into Xcode.app, which the session user owns.")
    say(f"destination   {dest}  (exists: {'yes' if os.path.lexists(dest) else 'no'})")
    if os.path.lexists(dest):
        say(f"  the current install will be kept as {dest}{PREVIOUS}")
    say(f"sets          the directory root:wheel {DIR_MODE:04o}; each file root:wheel {FILE_MODE:04o}; nothing else inside")
    for name in sorted(INSTALL_FILES, key=lambda n: n.encode()):
        say(f"{digest(files[name])}  {name}")
    say(f"{digest(manifest.encode())}  {MANIFEST_NAME} (the manifest of the three lines above)")
    say(f"{digest(Path(__file__).read_bytes())}  install.py (this installer)")
    say(f"manifest sha256 for apply: {digest(manifest.encode())}")
    for problem in problems:
        sys.stderr.write(f"STOP: {problem}\n")
    say("PLAN REFUSED: apply would refuse for the reasons above." if problems
        else "PLAN OK: nothing was changed.")
    return 1 if problems else 0


def make_dirs(parent: str, host: Host) -> None:
    """Create the destination's missing parents, root-owned and 0755, from the top down."""
    missing, here = [], parent
    while here != os.path.dirname(here) and not os.path.lexists(here):
        missing.append(here)
        here = os.path.dirname(here)
    for path in reversed(missing):
        os.mkdir(path, DIR_MODE)
        host.chown(path, host.root_uid, host.root_gid)
        os.chmod(path, DIR_MODE)


def sync_dir(path: str) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def stage(parent: str, contents: Dict[str, bytes], host: Host) -> str:
    """Write the files into a new root-owned directory beside the destination."""
    path = tempfile.mkdtemp(prefix=STAGING, dir=parent)
    host.chown(path, host.root_uid, host.root_gid)
    for name, data in contents.items():
        target = os.path.join(path, name)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(target, flags, 0o600), "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        host.chown(target, host.root_uid, host.root_gid)
        os.chmod(target, FILE_MODE)
    os.chmod(path, DIR_MODE)
    sync_dir(path)
    return path


def put_in_place(staged: str, dest: str, prev: str, had: bool, host: Host) -> str:
    """Make `staged` the install and keep the old one as `prev`; say how. Where the system can
    exchange two directories this is one atomic step; otherwise two renames, with an instant of no
    folder."""
    if os.path.lexists(prev):
        shutil.rmtree(prev)
    if had and host.exchange(staged, dest):
        try:
            os.rename(staged, prev)  # the exchange left the old install under the staged name
        except OSError:
            shutil.rmtree(staged, ignore_errors=True)  # the new install is in place; drop the old
        return "exchanged in one atomic step: no instant without an install"
    if had:
        os.rename(dest, prev)
    try:
        os.rename(staged, dest)
    except OSError:
        if had:
            os.rename(prev, dest)
        raise
    return "renamed in two steps: an instant without an install" if had else "first install"


def apply(dest: str, python: str, expect: str, host: Host, source: Path, tree: bool = True,
          after_stage: Optional[Callable[[str], None]] = None, installer: str = INSTALLER) -> int:
    if not host.is_root():
        return stop("apply must run as root. Run it through /usr/bin/sudo (README, Install).")
    real, problems, _ = checks(dest, python, host, tree)
    problems = installer_problems(installer, host) + source_problems(source, host) + problems
    if problems:
        return stop("; ".join(problems[:5]) + (f"; and {len(problems) - 5} more" if len(problems) > 5 else "")
                    + ". Nothing was changed. Run it from a root-only copy (README, Install).")
    try:
        files = read_sources(source)
    except OSError as err:
        return stop(f"cannot read the files to install from {source}: {err}. Nothing was changed.")
    manifest = manifest_text(files)
    if digest(manifest.encode()) != expect:
        return stop(f"the manifest digest of this checkout is {digest(manifest.encode())}, not the "
                    f"{expect} you asked for. Nothing was changed.")
    parent, staged, prev, had = os.path.dirname(dest), "", dest + PREVIOUS, os.path.lexists(dest)
    try:
        make_dirs(parent, host)
        staged = stage(parent, dict(files, **{MANIFEST_NAME: manifest.encode()}), host)
        if after_stage is not None:
            after_stage(staged)
        broken, _ = listing(staged, host, files)
        if broken:
            return stop("the staged copy failed its check, so nothing was installed: " + "; ".join(broken))
        how = put_in_place(staged, dest, prev, had, host)
        staged = ""
        sync_dir(parent)
    except OSError as err:
        return stop(f"{err}. The previous install, if any, is untouched or was put back.")
    finally:
        if staged:
            shutil.rmtree(staged, ignore_errors=True)
    after, got = listing(dest, host, files)
    for line in sorted(got.items(), key=lambda item: item[0].encode()):
        say(f"{line[1]}  {line[0]}")
    if after:
        return stop("INSTALLED BUT FAILED ITS CHECK: " + "; ".join(after) + f". Run rollback. (interpreter {real})")
    say(f"INSTALLED {dest}")
    say(f"swap: {how}")
    say(f"previous install: {'kept at ' + prev if os.path.isdir(prev) else 'none'}")
    say("Not enforced anywhere yet: no settings file points at it. Next: run verify, no sudo.")
    return 0


def probe(python: str, dest: str, command: str, env: Dict[str, str]) -> Tuple[int, str, str]:
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}})
    done = subprocess.run([python, "-I", "-B", os.path.join(dest, "tripwire.py")], input=payload,
                          capture_output=True, text=True, env=dict({"PATH": "/usr/bin:/bin"}, **env),
                          timeout=10, check=False)
    return done.returncode, done.stdout, done.stderr


def judge(expected: str, rule: str, result: Tuple[int, str, str]) -> Optional[str]:
    """None when the hook's answer is the expected one, else what was wrong."""
    code, out, err = result
    if code != 0 or err:
        return f"exit {code}, stderr {err[:120]!r}"
    if expected == "ALLOWED":
        return None if out == "" else f"printed {out[:120]!r}"
    try:
        reason = str(json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"])
        decision = json.loads(out)["hookSpecificOutput"]["permissionDecision"]
    except (ValueError, KeyError, TypeError):
        return f"no denial, printed {out[:120]!r}"
    return None if decision == "deny" and f"(tripwire rule {rule})" in reason else f"denied for {reason[:120]!r}"


def verify(dest: str, python: str, host: Host, source: Path, tree: bool = True) -> int:
    real, problems, _ = checks(dest, python, host, tree)
    more, found = listing(dest, host)
    problems += more
    for name in sorted(found, key=lambda n: n.encode()):
        say(f"{found[name]}  {name}")
    try:
        same = all(found.get(n) == digest(d) for n, d in read_sources(source).items())
        say(f"same bytes as this checkout: {'yes' if same else 'no (fine after an update, or if you moved checkouts)'}")
    except OSError:
        say("same bytes as this checkout: not checked")
    if not problems:
        for expected, command, env, rule in PROBES:
            note = " (observe mode: it would have been refused)" if env else (f" (tripwire rule {rule})" if rule else "")
            wrong = judge(expected, rule, probe(real, dest, command, env))
            if wrong:
                problems.append(f"the installed tripwire should have given {expected} for {command!r}: {wrong}")
            else:
                say(f"{expected}  {command}{note}")
    if os.geteuid() in (0, host.root_uid):
        say("WRITE CHECK skipped: running as the owner of the files, so a refusal proves nothing")
    else:
        try:
            os.close(os.open(os.path.join(dest, "rules.json"), os.O_WRONLY | os.O_APPEND))
            problems.append("an ordinary user can open rules.json for writing")
        except PermissionError:
            say("WRITE REFUSED  rules.json (permission denied, as it must be)")
        except OSError as err:
            problems.append(f"the write check could not run: {err.strerror}")
    for problem in problems:
        sys.stderr.write(f"FAIL: {problem}\n")
    if not problems:
        say(f"VERIFIED {dest}, interpreter {real}")
        if os.path.isdir(dest + PREVIOUS):
            say(f"(a previous install is kept at {dest}{PREVIOUS}; rollback restores it)")
    else:
        say(f"NOT VERIFIED: {len(problems)} problem(s). Run rollback if you installed just now.")
    return 1 if problems else 0


def rollback(dest: str, host: Host, installer: str = INSTALLER) -> int:
    if not host.is_root():
        return stop("rollback must run as root. Run it through /usr/bin/sudo (README, Install).")
    prev, discard = dest + PREVIOUS, dest + DISCARD
    problems = installer_problems(installer, host) + chain_problems(os.path.dirname(dest), host)
    if problems:
        return stop("; ".join(problems) + ". Nothing was changed.")
    if not os.path.lexists(dest) and not os.path.lexists(prev):
        return stop(f"nothing is installed at {dest} and there is no previous install to restore.")
    if os.path.lexists(prev):  # a restored folder is read by every session: it gets the install's own checks
        broken, _ = listing(prev, host)
        if broken:
            return stop(f"the previous install at {prev} failed its check, so it was not restored and nothing "
                        "was changed: " + "; ".join(broken))
    try:
        if os.path.lexists(discard):
            shutil.rmtree(discard)
        restored = os.path.lexists(prev)
        if restored and os.path.lexists(dest) and host.exchange(prev, dest):
            shutil.rmtree(prev, ignore_errors=True)  # swapped in one step: the bad install is now under prev
        else:
            if os.path.lexists(dest):
                os.rename(dest, discard)
            if restored:
                os.rename(prev, dest)
            shutil.rmtree(discard, ignore_errors=True)
        sync_dir(os.path.dirname(dest))
    except OSError as err:
        return stop(f"{err}. Look at {os.path.dirname(dest)} before doing anything else.")
    say(f"ROLLED BACK: {dest} is now the previous install." if restored else f"REMOVED {dest}; there was no previous install.")
    say("Sessions: until a settings file points at it, nothing reads this folder. Once one does, a missing "
        "folder makes each checked call print one error line and run unchecked (the hook exits 1, which does "
        "not block); a restored folder is read as normal.")
    return 0


def wrapper_interpreter(directory: Path) -> str:
    """A shell wrapper around this Python, laid out as a tiny interpreter prefix: for the self-test and tests."""
    (directory / "bin").mkdir(parents=True)
    path = directory / "bin" / "python3"
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    path.chmod(0o755)
    return str(path)


def fake_root(top: str) -> Host:
    """The current user stands in for root, below `top`; nothing is chowned and sudo is never called."""
    return Host(root_uid=os.getuid(), root_gid=os.stat(top).st_gid, trusted_from=top,
                is_root=lambda: True, chown=lambda path, uid, gid: None, groups=lambda: [],
                members=lambda gid: [])


def self_test() -> int:
    """Install into a temp 'root' and make each kind of damage red. No sudo, nothing outside the temp dir."""
    results: List[Tuple[str, bool]] = []
    with tempfile.TemporaryDirectory(prefix="tripwire-install-") as tmp:
        top = os.path.realpath(tmp)
        host, python = fake_root(top), wrapper_interpreter(Path(top, "py"))
        dest = os.path.join(top, "libexec", "branchleft-guardrails")
        files = read_sources(SOURCE)
        expect = digest(manifest_text(files).encode())
        quiet = open(os.devnull, "w", encoding="utf-8")
        real_out, real_err = sys.stdout, sys.stderr
        sys.stdout = sys.stderr = quiet
        try:
            results.append(("plan changes nothing", plan(dest, python, host, SOURCE) == 0 and not os.path.exists(dest)))
            results.append(("a wrong manifest digest is refused",
                            apply(dest, python, "0" * 64, host, SOURCE) == 1 and not os.path.exists(dest)))
            results.append(("apply installs", apply(dest, python, expect, host, SOURCE) == 0))
            results.append(("verify passes the install", verify(dest, python, host, SOURCE) == 0))
            target = os.path.join(dest, "rules.json")
            Path(target).write_text("{}", encoding="utf-8")
            results.append(("a changed file is red", verify(dest, python, host, SOURCE) == 1))
            Path(target).write_bytes(files["rules.json"])
            os.mkdir(os.path.join(dest, "__pycache__"))
            results.append(("a stray folder is red", verify(dest, python, host, SOURCE) == 1))
            os.rmdir(os.path.join(dest, "__pycache__"))
            os.chmod(target, 0o666)
            results.append(("a writable file is red", verify(dest, python, host, SOURCE) == 1))
            results.append(("rollback removes", rollback(dest, host) == 0 and not os.path.exists(dest)))
        finally:
            sys.stdout, sys.stderr = real_out, real_err
            quiet.close()
    for name, ok in results:
        say(f"{'ok  ' if ok else 'FAIL'}  {name}")
    return 0 if results and all(ok for _, ok in results) else 1


def hex64(text: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{64}", text):
        raise argparse.ArgumentTypeError("must be 64 lowercase hex digits")
    return text


def main(argv: Optional[Sequence[str]] = None, host: Host = REAL, source: Path = SOURCE,
         tree: bool = True, installer: str = INSTALLER) -> int:
    parser = argparse.ArgumentParser(description="Install the tripwire root-owned, and verify it.")
    parser.add_argument("--self-test", action="store_true", help="run the built-in checks and exit")
    sub = parser.add_subparsers(dest="command")
    for name in ("plan", "apply", "verify", "rollback"):
        one = sub.add_parser(name)
        one.add_argument("--dest", default=DEFAULT_DEST)
        if name != "rollback":
            one.add_argument("--python", default=CLT_PYTHON)
            one.add_argument("--source", default=str(source), help="the folder holding the files to install")
        if name == "apply":
            one.add_argument("--expect-manifest-sha256", type=hex64, required=True, dest="expect")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.command is None:
        parser.error("give a command: plan, apply, verify or rollback (or --self-test)")
    dest: str = args.dest
    if args.command == "rollback":
        return rollback(dest, host, installer)
    chosen = Path(args.source)
    if args.command == "plan":
        return plan(dest, args.python, host, chosen, tree)
    if args.command == "verify":
        return verify(dest, args.python, host, chosen, tree)
    return apply(dest, args.python, args.expect, host, chosen, tree, installer=installer)


if __name__ == "__main__":
    BAD_START = start_problem()
    sys.exit(stop(BAD_START) if BAD_START else main())

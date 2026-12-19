#!/usr/bin/env python3
"""Install the tripwire, the rtk program and the managed settings root-owned, and prove it is what was meant.

    install.py assemble --tree DIR --archive FILE --out DIR
                                                      as root: lay the package out from an unpacked tree of one
                                                      commit, with rtk fetched from upstream and checked
    install.py serial --repo DIR [--write]            for authors: check, or bring in step, the package serial
    install.py plan --source DIR                      read-only: what apply would do
    install.py apply --expect-manifest-sha256 HEX --source DIR [--adopt]
                                                      as root: stage, verify, rename into place
    install.py verify                                 read-only: owners, modes, digests, probes
    install.py rollback                               as root: restore the previous install, or remove
    install.py --self-test

Run it with the Command Line Tools Python as `python3.9 -I -B install.py ...`; it refuses to start
otherwise. As root it runs only from a copy that sits in a root-only directory, and it reads the
files to install only from such a directory too (--source). Standard library only, Python 3.9, one
file: root runs this file, so it imports nothing from the checkout.
Two places are written: the install folder and Claude Code's managed settings file.
The procedure and the reasons: README.md, section "Install".
"""

from __future__ import annotations

import argparse
import ctypes
import datetime
import difflib
import errno
import grp
import hashlib
import io
import json
import os
import pwd
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Set, Tuple


@dataclass(frozen=True)
class Item:
    """One file of the package: its name in the package, its mode, and where it lands."""

    name: str
    mode: int
    where: str  # "folder": inside the install folder; "managed": Claude Code's managed settings file


# The package: what `assemble` lays out and what `plan` and `apply` read. Nothing else may be in it.
PAYLOAD: Tuple[Item, ...] = (
    Item("bin/LICENSE-rtk", 0o644, "folder"),
    Item("bin/rtk", 0o755, "folder"),
    Item("bin/rtk-source.txt", 0o644, "folder"),
    Item("commit.txt", 0o644, "folder"),
    Item("desk_bell.py", 0o644, "folder"),
    Item("install.py", 0o644, "folder"),
    Item("managed-settings.json", 0o644, "managed"),
    Item("prose.py", 0o644, "folder"),
    Item("rules.json", 0o644, "folder"),
    Item("target_repo.py", 0o644, "folder"),
    Item("tripwire.py", 0o644, "folder"),
)
INSTALL_FILES = tuple(item.name for item in PAYLOAD)
MANAGED_NAME = "managed-settings.json"
FOLDER_DIRS = ("bin",)
LEGACY_FILES = ("prose.py", "rules.json", "tripwire.py")  # what an install made before the rtk program held
MANIFEST_NAME = "MANIFEST.sha256"
LINE_RE = re.compile(r"^([0-9a-f]{64})  ([A-Za-z0-9._/-]+)$")
DEFAULT_DEST = "/usr/local/libexec/branchleft-guardrails"
DEFAULT_MANAGED = "/Library/Application Support/ClaudeCode/managed-settings.json"
# The Desk bell's directory (the workspace's desk_bell.py writes its ring file here). Owned by the owner's admin account
# (the account that ran this install under sudo), mode 2750, group the reader account's group: the reader enters through
# the group, and no account but the owner can create an entry in it, so a planted link cannot reach the ring file.
BELL_DIR = "/Users/Shared/branchleft-bell"
BELL_DIR_MODE = 0o2750
BELL_READER = "agent"
BELL_FILE = "desk-bell.jsonl"  # the one entry the directory may hold (the workspace's ring file)
BELL_FILE_MAX_MODE = 0o640  # the ring file is never wider: no account but the owner or root may write it
CLT_PYTHON = ("/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework"
              "/Versions/3.9/bin/python3.9")
PREVIOUS, DISCARD, STAGING = ".previous", ".discard", ".branchleft-guardrails-staging-"
MANAGED_STAGING = ".managed-settings-staging-"
DROP_INS = "managed-settings.d"  # Claude Code merges its *.json after the managed file: it can replace values
DIR_MODE, FILE_MODE = 0o755, 0o644
MAX_DIFF = 120  # lines of difference shown for a managed file that is not ours
INSTALLER = os.path.abspath(__file__)  # this file, as it was started
SOURCE = Path(__file__).resolve().parent.parent  # guardrails/, the checkout this file sits in
MAX_TREE = 100_000  # entries under the interpreter's prefix; more than this is not an interpreter
MODE_ENV = "BRANCHLEFT_TRIPWIRE_MODE"
RTK_RECORDS = ("history.db", "tee")  # what rtk writes when it keeps a record of a command
# A command that prints a lot and then fails: `rtk err` keeps its full output in a tee log unless told not to.
NOISY = ('i=0\nwhile [ "$i" -lt 200 ]; do\n  echo "error: line $i of output that goes wrong"\n  i=$((i+1))\ndone\nexit 1\n')
# (expected, command, extra environment, rule the refusal must name): run through the INSTALLED copy.
PROBES: Tuple[Tuple[str, str, Dict[str, str], str], ...] = (
    ("REFUSED", "pulumi up --yes", {}, "pulumi-live-change"),
    ("ALLOWED", "git status", {}, ""),
    ("ALLOWED", "pulumi up --yes", {MODE_ENV: "observe"}, ""),
)


def folder_modes(names: Sequence[str]) -> Dict[str, int]:
    """File name to mode, for the files that sit in the install folder (the manifest included)."""
    modes = {item.name: item.mode for item in PAYLOAD if item.where == "folder" and item.name in names}
    modes[MANIFEST_NAME] = FILE_MODE
    return modes


FOLDER_NAMES = tuple(item.name for item in PAYLOAD if item.where == "folder")


def bell_owner_uid() -> Optional[int]:
    """The uid of the owner's account: the person who ran this under sudo (SUDO_USER), or None."""
    name = os.environ.get("SUDO_USER", "")
    try:
        return pwd.getpwnam(name).pw_uid if name else None
    except KeyError:
        return None


def bell_reader_gid(name: str = BELL_READER) -> Optional[int]:
    """The primary group of the reader account (BELL_READER unless named), or None when it is not on this Mac."""
    try:
        return pwd.getpwnam(name).pw_gid
    except KeyError:
        return None


def bell_reader_uid(name: str = BELL_READER) -> Optional[int]:
    """The uid of the reader account (BELL_READER unless named), or None when it is not on this Mac."""
    try:
        return pwd.getpwnam(name).pw_uid
    except KeyError:
        return None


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


def read_confirmation() -> str:
    return sys.stdin.readline().strip()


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
    confirm: Callable[[], str] = read_confirmation  # the word the owner types to adopt a foreign file
    bell_dir: str = BELL_DIR  # the Desk bell's directory (tests point it at a temp folder)
    bell_owner: Callable[[], Optional[int]] = bell_owner_uid  # the owner's uid, None if unknown
    bell_reader: Callable[[], Optional[int]] = bell_reader_gid  # the reader's group, None if absent
    bell_reader_uid: Callable[[], Optional[int]] = bell_reader_uid  # the reader's uid, None if absent
    bell_reader_name: str = BELL_READER  # the reader's account name, as the messages name it
    fchown: Callable[[int, int, int], None] = os.fchown  # by descriptor: the bell directory is never named again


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
    return "".join(f"{digest(files[n])}  {n}" + "\n" for n in sorted(INSTALL_FILES, key=lambda n: n.encode()))


def read_regular(path: str) -> bytes:
    """The bytes of a regular file, read once. A link, a device or a FIFO is refused, and opening a
    FIFO does not wait for a writer, so a planted one cannot hang the install."""
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(f"{path} is not a regular file")
        return handle.read()


def read_sources(source: Path) -> Dict[str, bytes]:
    return {name: read_regular(str(source / name)) for name in INSTALL_FILES}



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


def remedy(path: str, why: str) -> str:
    """The one line root can run to put right a folder `hole` named, or nothing."""
    if why.startswith("owned by"):
        return f' Run: sudo /usr/sbin/chown root:wheel "{path}"'
    if "writable" in why:
        return f' Run: sudo /bin/chmod go-w "{path}"'
    return ""


def chain_problems(path: str, host: Host, advice: bool = False) -> List[str]:
    """Every existing component of `path` (from the trust boundary down) must be a real directory
    or file that only root can write. Components that do not exist yet end the walk: apply makes
    them. With `advice`, each problem that has a one-line fix says what to run."""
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
            problems.append(f"{here} {why}" + (remedy(here, why) if advice else ""))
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
    """The directory the files are read from, and everything in it, must be root's alone, hold only
    the files of the package, and hold no link."""
    path = os.path.abspath(str(source))
    if os.path.realpath(path) != os.path.normpath(path):
        return [f"{source} is or passes through a symbolic link"]
    if not os.path.isdir(path):
        return [f"{source} is not a directory"]
    problems = [f"the source folder {problem}" for problem in chain_problems(path, host)]
    allowed = set(INSTALL_FILES) | {MANIFEST_NAME}
    allowed_dirs = set(FOLDER_DIRS)
    seen: Set[str] = set()
    for here, dirs, files in os.walk(path, onerror=lambda err: problems.append(f"{err.filename} cannot be read")):
        for name in dirs + files:
            full = os.path.join(here, name)
            rel = os.path.relpath(full, path)
            seen.add(rel)
            try:
                st = os.lstat(full)
            except OSError as err:
                problems.append(f"{full} cannot be read: {err.strerror}")
                continue
            if stat.S_ISLNK(st.st_mode):
                problems.append(f"{full} is a symbolic link")
            elif stat.S_ISDIR(st.st_mode):
                if rel not in allowed_dirs:
                    problems.append(f"{full} is a folder the package does not hold")
                elif hole(st, host):
                    problems.append(f"{full} {hole(st, host)}")
            elif not stat.S_ISREG(st.st_mode):
                problems.append(f"{full} is not a regular file")
            elif rel not in allowed:
                problems.append(f"{full} is not a file of the package")
            else:
                why = hole(st, host)
                if why:
                    problems.append(f"{full} {why}")
    for name in sorted(allowed - seen):
        problems.append(f"{name} cannot be read in {source}: no such file")
    return problems


def package_problems(source: Path, files: Dict[str, bytes]) -> List[str]:
    """The package's own manifest: it lists only the package's files, and says what the files say."""
    try:
        text = read_regular(str(source / MANIFEST_NAME)).decode("utf-8")
    except (OSError, UnicodeDecodeError) as err:
        return [f"the package has no readable {MANIFEST_NAME}: {err}"]
    problems: List[str] = []
    for line in text.splitlines():
        hit = LINE_RE.match(line)
        if hit is None:
            problems.append(f"{MANIFEST_NAME} has a malformed line {line[:60]!r}")
        elif hit.group(2) not in INSTALL_FILES:
            problems.append(f"{MANIFEST_NAME} lists {hit.group(2)}, a path outside the two places this installs to")
    if not problems and text != manifest_text(files):
        problems.append(f"{MANIFEST_NAME} does not say what the files in the package say")
    if parse_commit(files.get(COMMIT_NAME, b"")) is None:
        problems.append(f"{COMMIT_NAME} does not read as `commit <40 hex digits>` and `serial <number>`")
    return problems


LOCK_KEYS = ("asset", "licence", "licence_sha256", "repository", "sha256", "url", "version")
LICENCE_NAME, RTK_NOTE_NAME, COMMIT_NAME = "bin/LICENSE-rtk", "bin/rtk-source.txt", "commit.txt"
LOCK_PATH = "guardrails/rtk.lock"
SERIAL_PATH = "guardrails/package-serial"
# Where each file of the package sits in the repository's tree. These nine paths, and no others, are
# read from the tree the owner command unpacks; the owner command names the same nine when it unpacks.
TREE_PATHS: Dict[str, str] = {
    "desk_bell.py": "guardrails/desk_bell.py",
    "install.py": "guardrails/install/install.py",
    "managed-settings.json": "guardrails/managed-settings.json",
    "prose.py": "guardrails/prose.py",
    "rules.json": "guardrails/rules.json",
    "target_repo.py": "guardrails/target_repo.py",
    "tripwire.py": "guardrails/tripwire.py",
}
INPUT_PATHS = tuple(sorted([*TREE_PATHS.values(), LOCK_PATH]))  # what the serial counts changes to
TREE_MEMBERS = tuple(sorted([*INPUT_PATHS, SERIAL_PATH]))
TREE_DIRS = ("guardrails", "guardrails/install")
MAX_ARCHIVE = 50_000_000
MAX_PROGRAM = 100_000_000
HEX40 = re.compile(r"[0-9a-f]{40}\Z")
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+\Z")
COMMIT_RE = re.compile(r"commit ([0-9a-f]{40})\nserial ([0-9]{1,9})\n\Z")
SERIAL_RE = re.compile(r"serial ([0-9]{1,9})\ninputs ([0-9a-f]{64})\n\Z")
CURL = "/usr/bin/curl"
EARLIEST_COMMIT = 1_577_836_800  # 1 January 2020: no commit of this repository is older
Fetcher = Callable[[str, int], bytes]


def commit_text(sha: str, serial: int) -> str:
    return f"commit {sha}\nserial {serial}\n"


def parse_commit(data: bytes) -> Optional[Tuple[str, int]]:
    """(commit sha, package serial) from a commit.txt, or None when it is not one."""
    hit = COMMIT_RE.match(data.decode("utf-8", "replace"))
    return (hit.group(1), int(hit.group(2))) if hit else None


def stamp(when: int) -> str:
    return datetime.datetime.fromtimestamp(when, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def inputs_digest(contents: Dict[str, bytes]) -> str:
    """One digest over the files whose changes the package serial counts: path and sha256 of each, in order."""
    return hashlib.sha256("".join(f"{hashlib.sha256(contents[path]).hexdigest()}  {path}\n"
                                  for path in INPUT_PATHS).encode("utf-8")).hexdigest()


def read_serial(tree: Path) -> int:
    """The serial of the unpacked tree. The file says the serial and the digest of the inputs it counts, and
    a tree whose inputs are not those it names has a serial nobody bumped: refused."""
    hit = SERIAL_RE.match(read_regular(str(tree / SERIAL_PATH)).decode("utf-8", "replace"))
    if hit is None:
        raise ValueError(f"{SERIAL_PATH} does not read as `serial <number>` and `inputs <64 hex digits>`")
    found = inputs_digest({path: read_regular(str(tree / path)) for path in INPUT_PATHS})
    if hit.group(2) != found:
        raise ValueError(f"{SERIAL_PATH} names inputs {hit.group(2)[:12]} but the files in the tree are "
                         f"{found[:12]}: the serial was not bumped with them")
    return int(hit.group(1))


def downgrade_problem(dest: str, files: Dict[str, bytes]) -> Optional[str]:
    """Why this package may not replace the install now at `dest`: its serial is lower than the installed one.
    Nothing installed, or an install that records no serial, is no reason to refuse. The same serial may be
    installed again. `rollback` is the deliberate way back, and it does not come through here."""
    new = parse_commit(files.get(COMMIT_NAME, b""))
    try:
        old = parse_commit(read_regular(os.path.join(dest, COMMIT_NAME)))
    except OSError:
        return None
    if new is None or old is None or new[1] >= old[1]:
        return None
    return (f"this package is serial {new[1]} (commit {new[0][:12]}), which is older than serial {old[1]} "
            f"(commit {old[0][:12]}) that is installed. Going back is refused here: a stale archive from "
            "GitHub looks the same. To go back on purpose, run rollback.")


def read_lock(data: bytes) -> Dict[str, str]:
    """The pinned rtk release, or a ValueError naming what is wrong with the lock."""
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as err:
        raise ValueError(f"{LOCK_PATH} cannot be read: {err}") from err
    if not isinstance(raw, dict) or sorted(raw) != list(LOCK_KEYS):
        raise ValueError(f"{LOCK_PATH} must be an object with exactly the keys {', '.join(LOCK_KEYS)}")
    lock: Dict[str, str] = {}
    for key in LOCK_KEYS:
        if not isinstance(raw[key], str):
            raise ValueError(f"{LOCK_PATH}: {key} must be a string")
        lock[key] = raw[key]
    if not HEX64.match(lock["sha256"]) or not HEX64.match(lock["licence_sha256"]):
        raise ValueError(f"{LOCK_PATH}: sha256 and licence_sha256 must be 64 lowercase hex digits")
    if not VERSION.match(lock["version"]):
        raise ValueError(f"{LOCK_PATH}: version must look like 1.2.3")
    if not re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", lock["repository"]) or not re.fullmatch(r"[A-Za-z0-9._-]+", lock["asset"]):
        raise ValueError(f"{LOCK_PATH}: repository or asset has an unexpected shape")
    want = f"https://github.com/{lock['repository']}/releases/download/v{lock['version']}/{lock['asset']}"
    if lock["url"] != want:
        raise ValueError(f"{LOCK_PATH}: url must be {want}")
    return lock


def curl_fetch(url: str, limit: int) -> bytes:
    """The body at an https address, fetched by curl as the owner command fetches: no curl configuration,
    https only (also across redirects), TLS 1.2 or later, a size cap and a time cap."""
    if not url.startswith("https://"):
        raise ValueError(f"{url} is not an https address")
    argv = [CURL, "-q", "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2", "--fail", "--silent",
            "--show-error", "--location", "--max-redirs", "5", "--max-time", "300", "--max-filesize", str(limit), url]
    try:
        done = subprocess.run(argv, capture_output=True, env={"PATH": "/usr/bin:/bin", "HOME": "/var/root", "LC_ALL": "C"},
                              timeout=330, check=False)
    except (OSError, subprocess.SubprocessError) as err:
        raise ValueError(f"{url} cannot be fetched: {err}") from err
    if done.returncode != 0:
        raise ValueError(f"{url} cannot be fetched: curl said {done.stderr.decode('utf-8', 'replace').strip()[:200]}")
    return done.stdout


def program_from(data: bytes) -> bytes:
    """The bytes of the one regular file named rtk in a gzip tarball, or a ValueError."""
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:gz")
    except (tarfile.TarError, OSError, EOFError) as err:
        raise ValueError(f"the rtk archive cannot be read: {err}") from err
    with archive:
        members = archive.getmembers()
        if len(members) != 1:
            raise ValueError(f"the rtk archive must hold exactly one file, rtk; it holds {[m.name for m in members]}")
        member = members[0]
        if member.name not in ("rtk", "./rtk") or not member.isreg():
            raise ValueError(f"the rtk archive's one member must be a regular file named rtk, not {member.name!r}")
        if member.size > MAX_PROGRAM:
            raise ValueError(f"rtk is larger than {MAX_PROGRAM} bytes")
        handle = archive.extractfile(member)
        if handle is None:
            raise ValueError("rtk cannot be read from the archive")
        return handle.read()


def rtk_files(lock: Dict[str, str], fetch: Fetcher) -> Dict[str, bytes]:
    """The program, its licence and its source note, from upstream, each checked against the lock before
    anything opens it. A digest that is not the pinned one stops everything, and nothing is installed."""
    try:
        asset = fetch(lock["url"], MAX_ARCHIVE)
    except ValueError as err:
        raise ValueError(f"the rtk release asset cannot be fetched: {err}") from err
    got = digest(asset)
    if got != lock["sha256"]:
        raise ValueError(f"the rtk asset's digest is {got}, not the {lock['sha256']} pinned in {LOCK_PATH}; nothing was opened")
    program = program_from(asset)
    address = f"https://raw.githubusercontent.com/{lock['repository']}/v{lock['version']}/LICENSE"
    try:
        licence = fetch(address, MAX_ARCHIVE)
    except ValueError as err:
        raise ValueError(f"the licence of {lock['repository']} v{lock['version']} cannot be fetched: {err}") from err
    if digest(licence) != lock["licence_sha256"]:
        raise ValueError(f"the licence's digest is {digest(licence)}, not the {lock['licence_sha256']} pinned in {LOCK_PATH}")
    if lock["licence"] == "Apache-2.0" and not (b"Apache License" in licence and b"Version 2.0" in licence):
        raise ValueError("the licence file does not read as the Apache License, Version 2.0")
    note = (f"rtk {lock['version']}\n"
            f"source: https://github.com/{lock['repository']} (tag v{lock['version']})\n"
            f"licence: {lock['licence']}; the text is in LICENSE-rtk, beside the program\n"
            f"upstream asset: {lock['asset']}, sha256 {lock['sha256']}\n"
            f"program (bin/rtk) sha256: {digest(program)}\n")
    return {"bin/rtk": program, LICENCE_NAME: licence, RTK_NOTE_NAME: note.encode("utf-8")}


def checkout_problems(tree: Path, host: Host) -> List[str]:
    """The unpacked tree must sit in a folder only root can write, and hold exactly the nine files the
    owner command unpacks, as regular files only root can write, with no link anywhere."""
    path = os.path.abspath(str(tree))
    if os.path.realpath(path) != os.path.normpath(path):
        return [f"{tree} is or passes through a symbolic link"]
    if not os.path.isdir(path):
        return [f"{tree} is not a directory"]
    problems = [f"the unpacked tree {problem}" for problem in chain_problems(path, host)]
    seen: Set[str] = set()
    for here, dirs, files in os.walk(path, onerror=lambda err: problems.append(f"{err.filename} cannot be read")):
        for name in dirs + files:
            full = os.path.join(here, name)
            rel = os.path.relpath(full, path)
            seen.add(rel)
            try:
                st = os.lstat(full)
            except OSError as err:
                problems.append(f"{full} cannot be read: {err.strerror}")
                continue
            if stat.S_ISLNK(st.st_mode):
                problems.append(f"{full} is a symbolic link")
            elif stat.S_ISDIR(st.st_mode):
                if rel not in TREE_DIRS:
                    problems.append(f"{full} is a folder the unpacked tree does not hold")
                elif hole(st, host):
                    problems.append(f"{full} {hole(st, host)}")
            elif not stat.S_ISREG(st.st_mode):
                problems.append(f"{full} is not a regular file")
            elif rel not in TREE_MEMBERS:
                problems.append(f"{full} is not one of the files read from the tree")
            elif hole(st, host):
                problems.append(f"{full} {hole(st, host)}")
    problems += [f"{name} cannot be read in {tree}: no such file" for name in sorted(set(TREE_MEMBERS) - seen)]
    return problems


def serial_in_step(repo: Path, write: bool) -> int:
    """For whoever changes the package's inputs: say whether the serial file is in step with them, and with
    `write` bring it in step by raising the serial by one. A test and the rehearsal job refuse a change to
    the inputs that does not come with a higher serial than main's."""
    current = inputs_digest({path: read_regular(str(repo / path)) for path in INPUT_PATHS})
    hit = SERIAL_RE.match(read_regular(str(repo / SERIAL_PATH)).decode("utf-8", "replace")) \
        if os.path.lexists(repo / SERIAL_PATH) else None
    if hit is not None and hit.group(2) == current:
        say(f"serial {hit.group(1)} is in step with the inputs {current[:12]}")
        return 0
    if not write:
        return stop(f"{SERIAL_PATH} is not in step with the inputs {current[:12]}; "
                    f"run `install.py serial --repo {repo} --write` and commit the result")
    number = int(hit.group(1)) + 1 if hit is not None else 1
    (repo / SERIAL_PATH).write_text(f"serial {number}\ninputs {current}\n", encoding="utf-8")
    say(f"{SERIAL_PATH} is now serial {number}, inputs {current[:12]}")
    return 0


def made_time(tree: Path) -> Optional[int]:
    """When the commit was made, as the unpacked files say (the archive gives every file the commit's time).
    Information only: nothing is decided from it, and a tree unpacked without its times has none."""
    when = int(os.lstat(str(tree / LOCK_PATH)).st_mtime)
    return when if EARLIEST_COMMIT <= when <= int(time.time()) + 600 else None


def package_files(tree: Path, commit: str, fetch: Fetcher) -> Dict[str, bytes]:
    """Every file of the package, read from the checked tree (and from upstream for rtk)."""
    lock = read_lock(read_regular(str(tree / LOCK_PATH)))
    files = {name: read_regular(str(tree / path)) for name, path in TREE_PATHS.items()}
    files.update(rtk_files(lock, fetch))
    files[COMMIT_NAME] = commit_text(commit, read_serial(tree)).encode("utf-8")
    return files


def write_package(out: Path, files: Dict[str, bytes]) -> None:
    """Lay the package out in a new folder, each file with its exact mode, and write its manifest."""
    os.mkdir(out, DIR_MODE)
    os.mkdir(out / "bin", DIR_MODE)
    for item in PAYLOAD:
        target = out / item.name
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(files[item.name])
        os.chmod(target, item.mode)
    manifest = out / MANIFEST_NAME
    manifest.write_text(manifest_text(files), encoding="utf-8")
    os.chmod(manifest, FILE_MODE)
    os.chmod(out, DIR_MODE)


def archive_problems(archive: Path, host: Host) -> List[str]:
    """The downloaded archive must be a regular file only root can write, in a folder only root can write."""
    path = os.path.abspath(str(archive))
    problems = [f"the archive's folder {problem}" for problem in chain_problems(os.path.dirname(path), host)]
    try:
        st = os.lstat(path)
    except OSError as err:
        return problems + [f"{archive} cannot be read: {err.strerror}"]
    if not stat.S_ISREG(st.st_mode):
        problems.append(f"{archive} is not a regular file")
    elif hole(st, host):
        problems.append(f"{archive} {hole(st, host)}")
    return problems


def archive_commit(archive: Path) -> str:
    """The commit a GitHub source archive was made from: the comment of its pax global header, which is
    what `git get-tar-commit-id` prints. A ValueError says why there is none, or why it is not a sha."""
    try:
        fd = os.open(str(archive), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            with tarfile.open(fileobj=handle, mode="r:gz") as opened:
                comment = opened.pax_headers.get("comment")
    except (tarfile.TarError, OSError, EOFError) as err:
        raise ValueError(f"the archive cannot be read: {err}") from err
    if comment is None:
        raise ValueError("the archive carries no commit id (no comment in its global header)")
    if not HEX40.match(comment):
        raise ValueError(f"the commit id in the archive is {comment[:60]!r}, not 40 lowercase hex digits")
    return comment


def assemble(tree: Path, archive: Path, out: Path, python: str, host: Host, fetch: Fetcher = curl_fetch,
             tree_check: bool = True, installer: str = INSTALLER) -> int:
    """Turn the unpacked tree of one commit into the package `plan` and `apply` read: the seven files of
    the tree, rtk and its licence fetched from upstream and checked against the lock, and the commit,
    which is the id the archive itself carries."""
    if not host.is_root():
        return stop("assemble must run as root. Run it through /usr/bin/sudo (README, Install).")
    _, problems, _ = interpreter_report(python, host, tree_check)
    problems = installer_problems(installer, host) + checkout_problems(tree, host) + archive_problems(archive, host) + problems
    problems += [f"{out} exists already"] if os.path.lexists(out) else []
    problems += [f"the folder for {out} {why}" for why in chain_problems(os.path.dirname(str(out)), host)]
    if problems:
        return stop("; ".join(problems[:5]) + (f"; and {len(problems) - 5} more" if len(problems) > 5 else "")
                    + ". Nothing was changed.")
    try:
        commit = archive_commit(archive)
        files = package_files(tree, commit, fetch)
        write_package(out, files)
    except (ValueError, OSError) as err:
        shutil.rmtree(out, ignore_errors=True)
        return stop(f"{err}. Nothing was installed.")
    when = made_time(tree)
    record = parse_commit(files[COMMIT_NAME])
    say(f"commit        {commit}  serial {record[1] if record else '?'}"
        f"  made {stamp(when) if when else 'at an unknown time'}  (the id is the archive's own; the date is information only)")
    say(f"rtk           {digest(files['bin/rtk'])}  bin/rtk, from the upstream asset whose digest {read_lock(read_regular(str(tree / LOCK_PATH)))['sha256']} is pinned")
    say(f"package       {out}")
    return 0


def scan(directory: str) -> Tuple[List[str], List[str], List[str]]:
    """(regular files, folders, anything else) below `directory`, as relative names. Links are not followed."""
    files: List[str] = []
    dirs: List[str] = []
    other: List[str] = []

    def walk(here: str, prefix: str) -> None:
        for entry in sorted(os.listdir(here)):
            rel = prefix + entry
            st = os.lstat(os.path.join(here, entry))
            if stat.S_ISDIR(st.st_mode):
                dirs.append(rel)
                walk(os.path.join(here, entry), rel + "/")
            elif stat.S_ISREG(st.st_mode):
                files.append(rel)
            else:
                other.append(rel)

    walk(directory, "")
    return files, dirs, other


def parse_manifest(text: str) -> Tuple[Dict[str, str], List[str]]:
    listed: Dict[str, str] = {}
    problems: List[str] = []
    for line in text.splitlines():
        hit = LINE_RE.match(line)
        if hit:
            listed[hit.group(2)] = hit.group(1)
        else:
            problems.append(f"malformed manifest line {line[:60]!r}")
    return listed, problems


def installed_manifest(directory: str) -> Dict[str, str]:
    """The digests an install folder's own manifest lists, or nothing when it cannot be read."""
    try:
        return parse_manifest(read_regular(os.path.join(directory, MANIFEST_NAME)).decode("utf-8", "replace"))[0]
    except OSError:
        return {}


def listing(directory: str, host: Host, want: Optional[Dict[str, bytes]] = None) -> Tuple[List[str], Dict[str, str]]:
    """Problems with an installed (or staged) folder, and the digest of each file as read now.
    Exact owners and modes, exactly the expected names, and digests equal to the manifest (and
    to `want`, when given). An install made before the rtk program held three files and no folder."""
    problems: List[str] = []
    found: Dict[str, str] = {}
    try:
        st = os.lstat(directory)
        if not stat.S_ISDIR(st.st_mode) or (st.st_uid, st.st_gid) != (host.root_uid, host.root_gid):
            problems.append(f"{directory} is not a real directory owned by root:wheel")
        elif stat.S_IMODE(st.st_mode) != DIR_MODE:
            problems.append(f"{directory} has mode {stat.S_IMODE(st.st_mode):04o}, not {DIR_MODE:04o}")
        files, dirs, other = scan(directory)
    except OSError as err:
        return [f"cannot read {directory}: {err.strerror}"], found
    listed, bad_lines = parse_manifest(
        read_regular(os.path.join(directory, MANIFEST_NAME)).decode("utf-8", "replace")
        if MANIFEST_NAME in files else "")
    legacy = bool(listed) and sorted(listed) == sorted(LEGACY_FILES)
    names = LEGACY_FILES if legacy else FOLDER_NAMES
    modes = folder_modes(names)
    expected_dirs = set() if legacy else set(FOLDER_DIRS)
    present = set(files) | set(other)
    problems += [f"{n} is not expected here (a stray file or folder)" for n in sorted(present - set(modes))]
    problems += [f"{n} is not expected here (a stray file or folder)" for n in sorted(set(dirs) - expected_dirs)]
    problems += [f"{n} is missing" for n in sorted(set(modes) - present)]
    problems += [f"{n} is missing" for n in sorted(expected_dirs - set(dirs))]
    for name in sorted(expected_dirs & set(dirs)):
        info = os.lstat(os.path.join(directory, name))
        if (info.st_uid, info.st_gid) != (host.root_uid, host.root_gid):
            problems.append(f"{name} is owned by {info.st_uid}:{info.st_gid}, not root:wheel")
        elif stat.S_IMODE(info.st_mode) != DIR_MODE:
            problems.append(f"{name} has mode {stat.S_IMODE(info.st_mode):04o}, not {DIR_MODE:04o}")
    for name in sorted(set(modes) & present):
        path = os.path.join(directory, name)
        info = os.lstat(path)
        if name not in files:
            problems.append(f"{name} is not a regular file")
        elif (info.st_uid, info.st_gid) != (host.root_uid, host.root_gid):
            problems.append(f"{name} is owned by {info.st_uid}:{info.st_gid}, not root:wheel")
        elif stat.S_IMODE(info.st_mode) != modes[name]:
            problems.append(f"{name} has mode {stat.S_IMODE(info.st_mode):04o}, not {modes[name]:04o}")
        else:
            found[name] = digest(read_regular(path))
    if MANIFEST_NAME in found:
        problems += bad_lines
        every = LEGACY_FILES if legacy else INSTALL_FILES
        if sorted(listed) != sorted(every):
            problems.append(f"the manifest lists {sorted(listed)}, expected {sorted(every)}")
    for name, want_digest in listed.items():
        if name in found and found[name] != want_digest:
            problems.append(f"{name} differs from the manifest")
    for name, data in (want or {}).items():
        if name in found and found[name] != digest(data):
            problems.append(f"{name} differs from what was read from the package")
    return problems, found


def checks(dest: str, python: str, host: Host, tree: bool) -> Tuple[str, List[str], int]:
    real, problems, seen = interpreter_report(python, host, tree)
    problems += chain_problems(dest, host)
    for extra in (dest, dest + PREVIOUS, dest + DISCARD):
        if os.path.islink(extra) or (os.path.lexists(extra) and not os.path.isdir(extra)):
            problems.append(f"{extra} exists and is not a directory")
    return real, list(dict.fromkeys(problems)), seen  # the path and tree checks overlap: say each once


def dropin_problems(directory: str, host: Host) -> List[str]:
    """Claude Code merges `managed-settings.d/*.json` after the managed file, so a value there replaces
    ours. The folder must not exist, or be root's and empty."""
    folder = os.path.join(directory, DROP_INS)
    try:
        st = os.lstat(folder)
    except FileNotFoundError:
        return []
    except OSError as err:
        return [f"{folder} cannot be read: {err.strerror}"]
    if not stat.S_ISDIR(st.st_mode):
        return [f"{folder} exists and is not a plain folder; Claude Code merges what is in it after the managed file"]
    problems: List[str] = []
    why = hole(st, host)
    if why:
        problems.append(f"{folder} {why}" + remedy(folder, why))
    try:
        names = sorted(os.listdir(folder))
    except OSError as err:
        return problems + [f"{folder} cannot be listed by this account: {err.strerror}"]
    if names:
        shown = ", ".join(names[:8]) + (f" and {len(names) - 8} more" if len(names) > 8 else "")
        problems.append(f"{folder} holds {shown}: Claude Code merges these after the managed file, so they can "
                        "replace its values. Move them out as root, then run this again")
    return problems


def other_entries(managed: str) -> List[str]:
    """What else is in Claude Code's folder: not this installer's, so it is listed and never touched."""
    directory, base = os.path.dirname(managed), os.path.basename(managed)
    try:
        names = os.listdir(directory)
    except OSError:
        return []
    mine = (base, base + PREVIOUS, DROP_INS)
    return sorted(n for n in names if n not in mine and not n.startswith(MANAGED_STAGING))


def folder_fix(directory: str, host: Host) -> str:
    """What apply will change about an existing Claude Code folder that root owns, or ''."""
    try:
        st = os.lstat(directory)
    except OSError:
        return ""
    if not stat.S_ISDIR(st.st_mode):
        return ""
    now = f"{stat.S_IMODE(st.st_mode):04o}"
    if stat.S_IMODE(st.st_mode) != DIR_MODE or st.st_gid != host.root_gid:
        return f"{directory} is {now} (group {st.st_gid}) now; apply sets it to root:wheel {DIR_MODE:04o}"
    return ""


def managed_problems(managed: str, host: Host, contents: bool = True) -> List[str]:
    """Why root must not write the managed settings file at `managed`, found before anything changes.
    Every folder above Claude Code's folder, up to /, must be root's and not writable by a group or
    others: a group that can write /Library/Application Support can rename Claude Code's folder away
    and put its own there. With `contents`, Claude Code's own folder is read too, for drop-ins."""
    if not os.path.isabs(managed) or os.path.normpath(managed) != managed:
        return [f"{managed} is not an absolute, normalised path"]
    directory = os.path.dirname(managed)
    problems: List[str] = chain_problems(os.path.dirname(directory), host, advice=True)
    if os.path.realpath(directory) != directory:
        problems.append(f"{directory} is or passes through a symbolic link")
    try:
        st = os.lstat(directory)
        if not stat.S_ISDIR(st.st_mode):
            problems.append(f"{directory} is not a directory")
        else:
            why = hole(st, host)
            if why:
                problems.append(f"{directory} {why}" + remedy(directory, why))
            elif contents:
                problems += dropin_problems(directory, host)
    except FileNotFoundError:
        pass
    except OSError as err:
        problems.append(f"{directory} cannot be read: {err.strerror}")
    for path in (managed, managed + PREVIOUS):
        if os.path.islink(path):
            problems.append(f"{path} is a symbolic link; it will not be written through or removed")
        elif os.path.lexists(path) and not os.path.isfile(path):
            problems.append(f"{path} exists and is not a regular file")
    return list(dict.fromkeys(problems))


def managed_state(dest: str, managed: str) -> Tuple[str, bytes]:
    """('absent' | 'ours' | 'foreign', its bytes). Ours means its digest is the one the install's
    own manifest lists, so this installer put it there; anything else is somebody else's file."""
    try:
        current = read_regular(managed)
    except FileNotFoundError:
        return "absent", b""
    except OSError:
        return "foreign", b""
    listed = installed_manifest(dest).get(MANAGED_NAME, "")
    return ("ours" if listed and digest(current) == listed else "foreign"), current


def managed_diff(current: bytes, new: bytes) -> List[str]:
    old_lines = current.decode("utf-8", "replace").splitlines()
    new_lines = new.decode("utf-8", "replace").splitlines()
    lines = list(difflib.unified_diff(old_lines, new_lines, "the file there now", "the file in the package",
                                      lineterm="", n=3))
    return lines[:MAX_DIFF] + ([f"... and {len(lines) - MAX_DIFF} more lines"] if len(lines) > MAX_DIFF else [])


def plan(dest: str, python: str, host: Host, source: Path, tree: bool = True,
         managed: str = DEFAULT_MANAGED) -> int:
    real, problems, seen = checks(dest, python, host, tree)
    problems += managed_problems(managed, host)
    try:
        files = read_sources(source)
    except OSError as err:
        return stop(f"cannot read the files to install from {source}: {err}")
    problems += package_problems(source, files)
    refused = downgrade_problem(dest, files)
    problems += [refused] if refused else []
    manifest = manifest_text(files)
    say(f"source        {source}")
    say(f"interpreter   {real}")
    say(f"  why: the Command Line Tools Python, root-owned all the way down; {seen} entries under its "
        "prefix were checked.")
    say("  /usr/bin/python3 is not used: on this Mac it resolves into Xcode.app, which the session user owns.")
    say(f"destination   {dest}  (exists: {'yes' if os.path.lexists(dest) else 'no'})")
    if os.path.lexists(dest):
        say(f"  the current install will be kept as {dest}{PREVIOUS}")
    say(f"sets          the directory root:wheel {DIR_MODE:04o}; each file root:wheel {FILE_MODE:04o} "
        "(bin/rtk 0755); nothing else inside")
    say(f"managed file  {managed}  (root:wheel {FILE_MODE:04o}; Claude Code reads it, the agent account cannot change it)")
    state, current = managed_state(dest, managed)
    if state == "absent":
        say("  there is no managed settings file now")
    elif state == "ours":
        say("  the file there now was put there by this installer; it will be kept as "
            f"{managed}{PREVIOUS}")
    else:
        say("  the file there now was NOT put there by this installer. apply will stop unless it is run as "
            f"`apply --adopt`; it would be kept as {managed}{PREVIOUS} and rollback puts it back.")
    if state != "absent":
        difference = managed_diff(current, files[MANAGED_NAME])
        say("  no difference from the package" if not difference else "  difference from the package:")
        for line in difference:
            say("    " + line)
    directory = os.path.dirname(managed)
    fix = folder_fix(directory, host)
    if fix:
        say("  " + fix)
    also = other_entries(managed)
    if also:
        say(f"  also in {directory}, which this does not touch: {', '.join(also)}")
    parsed = parse_commit(files.get(COMMIT_NAME, b""))
    if parsed:
        say(f"commit        {parsed[0]}  serial {parsed[1]}")
    for name in sorted(INSTALL_FILES, key=lambda n: n.encode()):
        say(f"{digest(files[name])}  {name}")
    say(f"{digest(manifest.encode())}  {MANIFEST_NAME} (the manifest of the lines above)")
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
    modes = folder_modes(list(contents))
    made: List[str] = []
    for name, data in contents.items():
        target = os.path.join(path, name)
        folder = os.path.dirname(target)
        if folder != path and not os.path.isdir(folder):
            os.mkdir(folder, 0o700)
            host.chown(folder, host.root_uid, host.root_gid)
            made.append(folder)
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        with os.fdopen(os.open(target, flags, 0o600), "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        host.chown(target, host.root_uid, host.root_gid)
        os.chmod(target, modes[name])
    for folder in made:
        os.chmod(folder, DIR_MODE)
        sync_dir(folder)
    os.chmod(path, DIR_MODE)
    sync_dir(path)
    return path


def write_beside(directory: str, data: bytes, host: Host, prefix: str) -> str:
    """Write `data` to a new root-owned 0644 file in `directory`, which `os.replace` then puts in place."""
    fd, path = tempfile.mkstemp(prefix=prefix, dir=directory)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        host.chown(path, host.root_uid, host.root_gid)
        os.chmod(path, FILE_MODE)
    except BaseException:
        os.unlink(path)
        raise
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


def undo_install(dest: str, prev: str, had: bool, host: Host) -> None:
    """The folder was swapped in and the managed file then failed: put the folder back as it was."""
    if had and os.path.lexists(prev):
        if not host.exchange(prev, dest):
            os.rename(dest, dest + DISCARD)
            os.rename(prev, dest)
        shutil.rmtree(prev if os.path.lexists(prev) else dest + DISCARD, ignore_errors=True)
    elif not had:
        shutil.rmtree(dest, ignore_errors=True)


def commit_managed(managed: str, staged_file: str, host: Host) -> str:
    """Keep the managed file there now as `<managed>.previous`, then put the staged one in place."""
    directory, prev = os.path.dirname(managed), managed + PREVIOUS
    if os.path.lexists(managed):
        os.replace(write_beside(directory, read_regular(managed), host, MANAGED_STAGING), prev)
    elif os.path.lexists(prev):
        os.unlink(prev)  # a leftover from an earlier life: it belongs to nothing now
    os.replace(staged_file, managed)
    sync_dir(directory)
    return f"{managed} written; the old one kept as {prev}" if os.path.lexists(prev) else f"{managed} written; there was none before"


def verify_unprivileged(dest: str, python: str, host: Host, tree: bool, managed: str) -> int:
    """Run verify as an account that is not root, so the read and write checks mean something."""
    if os.geteuid() != 0:
        return verify(dest, python, host, tree, managed)
    try:
        account = pwd.getpwnam("nobody")
    except KeyError:
        sys.stderr.write("FAIL: there is no account named nobody to run the checks as\n")
        return 1
    sys.stdout.flush()
    sys.stderr.flush()
    pid = os.fork()
    if pid == 0:
        code = 1
        try:
            os.setgroups([])
            os.setgid(account.pw_gid)
            os.setuid(account.pw_uid)
            code = verify(dest, python, host, tree, managed)
        except BaseException as err:  # the child must never return into the caller's frames
            sys.stderr.write(f"FAIL: the checks as nobody did not run: {err}\n")
        finally:
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(code)
    _, status = os.waitpid(pid, 0)
    return os.waitstatus_to_exitcode(status)


def apply(dest: str, python: str, expect: str, host: Host, source: Path, tree: bool = True,
          after_stage: Optional[Callable[[str], None]] = None, installer: str = INSTALLER,
          managed: str = DEFAULT_MANAGED, adopt: bool = False) -> int:
    if not host.is_root():
        return stop("apply must run as root. Run it through /usr/bin/sudo (README, Install).")
    real, problems, _ = checks(dest, python, host, tree)
    problems = installer_problems(installer, host) + source_problems(source, host) + problems
    problems += managed_problems(managed, host)
    problems += bell_problems(host)
    if problems:
        return stop("; ".join(problems[:5]) + (f"; and {len(problems) - 5} more" if len(problems) > 5 else "")
                    + ". Nothing was changed. Run it from a root-only copy (README, Install).")
    try:
        files = read_sources(source)
    except OSError as err:
        return stop(f"cannot read the files to install from {source}: {err}. Nothing was changed.")
    broken = package_problems(source, files)
    if broken:
        return stop("; ".join(broken[:5]) + ". Nothing was changed.")
    refused = downgrade_problem(dest, files)
    if refused:
        return stop(refused + " Nothing was changed.")
    manifest = manifest_text(files)
    if digest(manifest.encode()) != expect:
        return stop(f"the manifest digest of this package is {digest(manifest.encode())}, not the "
                    f"{expect} you asked for. Nothing was changed.")
    state, current = managed_state(dest, managed)
    if state == "foreign":
        if not adopt:
            return stop(f"{managed} exists and this installer did not put it there, so it will not replace it. "
                        "Nothing was changed. `plan` showed the difference; to replace it (the old file is kept as "
                        f"{managed}{PREVIOUS} and rollback puts it back) run the same command with `apply --adopt`.")
        say(f"{managed} was not put there by this installer. What would change:")
        for line in managed_diff(current, files[MANAGED_NAME]):
            say("    " + line)
        say("Type the word adopt and press Return to replace it; anything else stops here with nothing changed.")
        if host.confirm() != "adopt":
            return stop("the word adopt was not typed. Nothing was changed.")
    elif adopt:
        say("--adopt: there is no foreign managed file to adopt; carrying on as an ordinary install.")
    parent, staged, staged_managed = os.path.dirname(dest), "", ""
    prev, had, swapped = dest + PREVIOUS, os.path.lexists(dest), False
    folder_files = {name: data for name, data in files.items() if name != MANAGED_NAME}
    try:
        make_dirs(parent, host)
        make_dirs(os.path.dirname(managed), host)
        if folder_fix(os.path.dirname(managed), host):  # root's own folder, wrong mode or group: put right first
            host.chown(os.path.dirname(managed), host.root_uid, host.root_gid)
            os.chmod(os.path.dirname(managed), DIR_MODE)
        staged = stage(parent, dict(folder_files, **{MANIFEST_NAME: manifest.encode()}), host)
        staged_managed = write_beside(os.path.dirname(managed), files[MANAGED_NAME], host, MANAGED_STAGING)
        if after_stage is not None:
            after_stage(staged)
        broken, _ = listing(staged, host, folder_files)
        if broken:
            return stop("the staged copy failed its check, so nothing was installed: " + "; ".join(broken))
        if read_regular(staged_managed) != files[MANAGED_NAME]:
            return stop("the staged managed settings file failed its check, so nothing was installed")
        how = put_in_place(staged, dest, prev, had, host)
        staged, swapped = "", True
        sync_dir(parent)
        wrote = commit_managed(managed, staged_managed, host)
        staged_managed = ""
    except OSError as err:
        if swapped:
            try:
                undo_install(dest, prev, had, host)
            except OSError:
                return stop(f"{err}. The folder was swapped in and could not be put back: look at {parent}.")
        return stop(f"{err}. The previous install, if any, is untouched or was put back.")
    finally:
        if staged:
            shutil.rmtree(staged, ignore_errors=True)
        if staged_managed and os.path.lexists(staged_managed):
            os.unlink(staged_managed)
    after, got = listing(dest, host, folder_files)
    for name, found in sorted(got.items(), key=lambda item: item[0].encode()):
        say(f"{found}  {name}")
    say(f"{digest(files[MANAGED_NAME])}  {MANAGED_NAME} (installed at {managed})")
    if after:
        return stop("INSTALLED BUT FAILED ITS CHECK: " + "; ".join(after) + f". Run rollback. (interpreter {real})")
    try:
        say(ensure_bell_directory(host))
    except OSError as err:
        return stop(f"INSTALLED, BUT the Desk bell directory was not made: {err}. Run apply again once that is fixed.")
    say(f"INSTALLED {dest}")
    say(f"swap: {how}")
    say(f"managed settings: {wrote}")
    say(f"previous install: {'kept at ' + prev if os.path.isdir(prev) else 'none'}")
    say("Checking it again as an account that is not root:")
    code = verify_unprivileged(dest, python, host, tree, managed)
    if code:
        sys.stderr.write("STOP: the install is in place but failed the check above. Run rollback.\n")
    return code


def with_bell_reader(host: Host, name: str) -> Host:
    """The same host with the bell reader account named `name` instead of BELL_READER."""
    return replace(host, bell_reader_name=name, bell_reader=lambda: bell_reader_gid(name),
                   bell_reader_uid=lambda: bell_reader_uid(name))


def bell_problems(host: Host) -> List[str]:
    """What stops the Desk bell directory being made, checked before anything is changed."""
    if host.bell_owner() in (None, 0):
        return ["the owner account is not known: run apply through sudo from the owner's own account (SUDO_USER)"]
    if host.bell_reader() is None:
        return [f"the account {host.bell_reader_name} does not exist on this Mac, "
                "so the Desk bell directory cannot be made"]
    if os.path.islink(host.bell_dir) or (os.path.lexists(host.bell_dir) and not os.path.isdir(host.bell_dir)):
        return [f"{host.bell_dir} is not a plain directory the install may use"]
    return []


def _open_bell_directory(path: str) -> Tuple[int, bool]:
    """A descriptor for the bell directory and whether this call made it. The path is opened without following a link
    and must be a directory; a missing one is made by root (in the sticky shared folder no agent can replace a root
    entry). Everything after this uses the descriptor, so a link swapped in later is never followed."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    try:
        return os.open(path, flags), False
    except FileNotFoundError:
        os.mkdir(path, 0o755)
        return os.open(path, flags), True
    except OSError as err:
        raise OSError(err.errno, f"{path} is a symbolic link or not a directory, so it is refused") from err


def bell_file_refusal(st: os.stat_result, dir_owner: Optional[int]) -> Optional[str]:
    """Why an existing bell file is refused, or None: one regular file with one name, owned by root or by the directory's
    owner, and no wider than BELL_FILE_MAX_MODE."""
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        return "is not one regular file"
    if st.st_uid != 0 and st.st_uid != dir_owner:
        return f"is owned by uid {st.st_uid}, not by the owner or root"
    if stat.S_IMODE(st.st_mode) & ~BELL_FILE_MAX_MODE:
        return f"has mode {stat.S_IMODE(st.st_mode):o}, wider than {BELL_FILE_MAX_MODE:o}"
    return None


def ensure_bell_directory(host: Host) -> str:
    """Make, or put right, the Desk bell directory: owner the owner's account, group the reader's, mode 2750, and
    holding only the bell file. An existing directory is taken only when root owns it, or the owner owns it already at
    2750; anything else is refused, never adopted. Returns the line to print. Raises OSError when it cannot."""
    owner, group = host.bell_owner(), host.bell_reader()
    if owner is None or group is None:
        raise OSError(errno.EINVAL, "the owner or the reader account is not known")
    os.makedirs(os.path.dirname(host.bell_dir), exist_ok=True)
    fd, made = _open_bell_directory(host.bell_dir)
    try:
        st = os.fstat(fd)
        if not made and not (st.st_uid == 0 or (st.st_uid == owner and stat.S_IMODE(st.st_mode) == BELL_DIR_MODE)):
            raise OSError(errno.EEXIST, f"{host.bell_dir} already exists and is not root's or the owner's at "
                          f"{BELL_DIR_MODE:o}; move it aside and run apply again")
        host.fchown(fd, owner, group)
        os.fchmod(fd, BELL_DIR_MODE)  # after fchown: chown may clear the set-group bit
        names = os.listdir(fd)
        extra = sorted(name for name in names if name != BELL_FILE)
        if extra:
            raise OSError(errno.EEXIST, f"{host.bell_dir} holds {', '.join(extra)}, which the install did not make; "
                          "move it aside and run apply again")
        if BELL_FILE in names:
            entry = os.stat(BELL_FILE, dir_fd=fd, follow_symlinks=False)
            refusal = bell_file_refusal(entry, owner)
            if refusal:
                raise OSError(errno.EEXIST, f"{host.bell_dir}/{BELL_FILE} {refusal}; move it aside and run apply again")
    finally:
        os.close(fd)
    return f"bell directory {host.bell_dir}: owner uid {owner}, group {host.bell_reader_name}, mode {BELL_DIR_MODE:o}"


def _who() -> str:
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return str(os.getuid())


def bell_directory_problems(host: Host) -> Tuple[List[str], List[str]]:
    """(problems, notes) for the bell directory. The type, mode and owner of the directory are read by every account,
    since they need only search on the shared folder. The listing and the bell file are read only when this account can
    search and read the directory; otherwise they are NOTED as not checked, never reported as failed. Read-only."""
    path = host.bell_dir
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return [f"{path} is missing; the guardrails install makes it"], []
    if not stat.S_ISDIR(st.st_mode):
        return [f"{path} is not a plain directory"], []
    problems: List[str] = []
    if st.st_mode & 0o022:
        problems.append(f"{path} is writable by its group or others (mode {stat.S_IMODE(st.st_mode):o})")
    reader = host.bell_reader_uid()
    if reader is not None and st.st_uid == reader:
        problems.append(f"{path} is owned by the reader account")
    skipped = [f"not checked as {_who()}: {path} cannot be listed by this account; the owner's verify lists it"]
    if not os.access(path, os.R_OK | os.X_OK):
        return problems, skipped
    try:
        names = sorted(os.listdir(path))
        extra = [name for name in names if name != BELL_FILE]
        if extra:
            problems.append(f"{path} holds {', '.join(extra)}, which is not the bell file")
        if BELL_FILE in names:
            refusal = bell_file_refusal(os.lstat(os.path.join(path, BELL_FILE)), st.st_uid)
            if refusal:
                problems.append(f"{path}/{BELL_FILE} {refusal}")
    except PermissionError:
        return problems, skipped
    return problems, []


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


def settings_env(managed: str) -> Dict[str, str]:
    """The `env` block of the managed settings file, as Claude Code would hand it to a hook."""
    try:
        block = json.loads(read_regular(managed).decode("utf-8")).get("env", {})
    except (OSError, ValueError, AttributeError):
        return {}
    return {str(k): str(v) for k, v in block.items()} if isinstance(block, dict) else {}


def rewritten_command(out: str) -> Optional[str]:
    """The command the hook's answer says to run instead, or None."""
    texts = [out] + [line for line in out.splitlines() if line.lstrip().startswith("{")]
    for text in texts:
        try:
            found = json.loads(text)["hookSpecificOutput"]["updatedInput"]["command"]
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(found, str):
            return found
    return None


def rtk_probe(program: str, env: Dict[str, str]) -> Optional[str]:
    """None when this rtk program, given the `env` the managed settings hand it, rewrites `git status`
    as a hook and keeps no record of a command it runs, else why not. It runs in a scratch home."""
    scratch = tempfile.mkdtemp(prefix="rtk-probe-")
    try:
        run_env = dict(env, PATH="/usr/bin:/bin", HOME=scratch)
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "git status"}})
        done = subprocess.run([program, "hook", "claude"], input=payload, capture_output=True, text=True,
                              env=run_env, cwd=scratch, timeout=20, check=False)
        if done.returncode != 0:
            return f"`rtk hook claude` exited {done.returncode}: {done.stderr[:120]!r}"
        rewritten = rewritten_command(done.stdout)
        if rewritten != "rtk git status":
            return f"`rtk hook claude` did not rewrite `git status` as `rtk git status` (it gave {rewritten!r})"
        ran = subprocess.run([program, "ls", scratch], capture_output=True, text=True, env=run_env, cwd=scratch,
                             timeout=20, check=False)
        if ran.returncode != 0:
            return f"`rtk ls` exited {ran.returncode}: {ran.stderr[:120]!r}"
        script = os.path.join(scratch, "noisy.sh")
        with open(script, "w", encoding="utf-8") as handle:
            handle.write(NOISY)
        subprocess.run([program, "err", "sh", script], capture_output=True, text=True, env=run_env,
                       cwd=scratch, timeout=20, check=False)  # it fails on purpose: only what it leaves matters
        kept = sorted({n for _, dirs, names in os.walk(scratch) for n in dirs + names
                       if any(n == record or n.startswith(record + "-") for record in RTK_RECORDS)})
        if kept:
            return f"rtk left a record of the command it ran ({', '.join(kept)}) in a scratch home"
        return None
    except (OSError, subprocess.SubprocessError) as err:
        return f"the rtk program did not run: {err}"
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def managed_report(managed: str, manifest: Dict[str, str], host: Host) -> List[str]:
    """Problems with the installed managed settings file. An unreadable one fails silently in Claude
    Code (every session starts without it), so a reader that is not root is tried for real."""
    problems = managed_problems(managed, host)
    try:
        st = os.lstat(managed)
    except OSError as err:
        return problems + [f"{MANAGED_NAME} cannot be read at {managed}: {err.strerror}"]
    if not stat.S_ISREG(st.st_mode):
        return problems + [f"{MANAGED_NAME} is not a regular file"]
    if (st.st_uid, st.st_gid) != (host.root_uid, host.root_gid):
        problems.append(f"{MANAGED_NAME} is owned by {st.st_uid}:{st.st_gid}, not root:wheel")
    elif stat.S_IMODE(st.st_mode) != FILE_MODE:
        problems.append(f"{MANAGED_NAME} has mode {stat.S_IMODE(st.st_mode):04o}, not {FILE_MODE:04o}")
    try:
        data = read_regular(managed)
    except OSError as err:
        return problems + [f"{MANAGED_NAME} cannot be opened by this account ({err.strerror}); Claude Code would "
                           "skip it without a word"]
    if manifest.get(MANAGED_NAME) != digest(data):
        problems.append(f"{MANAGED_NAME} differs from the install's manifest")
    try:
        if not isinstance(json.loads(data.decode("utf-8")), dict):
            problems.append(f"{MANAGED_NAME} is not a JSON object")
    except ValueError:
        problems.append(f"{MANAGED_NAME} is not valid JSON; Claude Code would refuse to start")
    directory = os.path.dirname(managed)
    here = os.lstat(directory)
    if (here.st_uid, here.st_gid) != (host.root_uid, host.root_gid) or stat.S_IMODE(here.st_mode) != DIR_MODE:
        problems.append(f"{directory} is {stat.S_IMODE(here.st_mode):04o} owned by {here.st_uid}:{here.st_gid}, "
                        f"not root:wheel {DIR_MODE:04o}")
    if os.geteuid() not in (0, host.root_uid):
        try:
            os.close(os.open(managed, os.O_WRONLY | os.O_APPEND))
            problems.append(f"an ordinary user can open {MANAGED_NAME} for writing")
        except PermissionError:
            pass
        except OSError as err:
            problems.append(f"the managed file write check could not run: {err.strerror}")
    return problems


def short(name: str, problems: List[str]) -> List[str]:
    return [p for p in problems if p.startswith(name + " ") or p.startswith(name + ":")]


def verify(dest: str, python: str, host: Host, tree: bool = True, managed: str = DEFAULT_MANAGED) -> int:
    real, problems, _ = checks(dest, python, host, tree)
    more, found = listing(dest, host)
    problems += more
    manifest = installed_manifest(dest)
    legacy = sorted(manifest) == sorted(LEGACY_FILES)
    names = LEGACY_FILES if legacy else FOLDER_NAMES
    for name in sorted(names, key=lambda n: n.encode()):
        bad = short(name, more)
        mode = folder_modes(names)[name]
        say(f"{'STOP' if bad or name not in found else 'OK  '}  {os.path.join(dest, name)}  "
            + (f"root:wheel {mode:04o}, sha256 {found[name][:16]}" if name in found and not bad
               else "; ".join(bad) or "is missing"))
    if COMMIT_NAME in found:
        installed = parse_commit(read_regular(os.path.join(dest, COMMIT_NAME)))
        if installed:
            say(f"INFO  built from commit {installed[0]}, serial {installed[1]}")
        else:
            problems.append(f"{COMMIT_NAME} does not read as a commit record")
    mine = managed_report(managed, manifest, host)
    problems += mine
    say(f"{'STOP' if mine else 'OK  '}  {managed}  "
        + ("; ".join(mine) if mine else f"root:wheel {FILE_MODE:04o}, readable by an ordinary user, "
           f"sha256 {manifest.get(MANAGED_NAME, '')[:16]}"))
    bell, bell_notes = bell_directory_problems(host)
    problems += bell
    say(f"{'STOP' if bell else ('NOTE' if bell_notes else 'OK  ')}  {host.bell_dir}  "
        + ("; ".join(bell) if bell else ("; ".join(bell_notes) if bell_notes else
           "owner's directory, not writable by group or others, holding only the bell file")))
    also = other_entries(managed)
    if also:
        say(f"NOTE  also in {os.path.dirname(managed)}, which this does not judge: {', '.join(also)}")
    if not problems:
        for expected, command, env, rule in PROBES:
            note = " (observe mode: it would have been refused)" if env else (f" (tripwire rule {rule})" if rule else "")
            wrong = judge(expected, rule, probe(real, dest, command, env))
            if wrong:
                problems.append(f"the installed tripwire should have given {expected} for {command!r}: {wrong}")
            else:
                say(f"OK    {expected}  {command}{note}")
        bad_rtk = rtk_probe(os.path.join(dest, "bin", "rtk"), settings_env(managed))
        if bad_rtk:
            problems.append(bad_rtk)
            say(f"STOP  {bad_rtk}")
        else:
            say("OK    the rtk program rewrote `git status` as `rtk git status` and kept no record of it")
    if os.geteuid() in (0, host.root_uid):
        say("WRITE CHECK skipped: running as the owner of the files, so a refusal proves nothing")
    else:
        try:
            os.close(os.open(os.path.join(dest, "rules.json"), os.O_WRONLY | os.O_APPEND))
            problems.append("an ordinary user can open rules.json for writing")
        except PermissionError:
            say("OK    WRITE REFUSED  rules.json (permission denied, as it must be)")
        except OSError as err:
            problems.append(f"the write check could not run: {err.strerror}")
    for problem in problems:
        sys.stderr.write(f"FAIL: {problem}\n")
    if not problems:
        if os.path.isdir(dest + PREVIOUS):
            say(f"(a previous install is kept at {dest}{PREVIOUS}; rollback restores it)")
        say(f"VERIFIED {dest} manifest sha256 {digest(read_regular(os.path.join(dest, MANIFEST_NAME)))} "
            f"({len(names) + 1} files in the folder, 1 managed settings file)")
    else:
        say(f"NOT VERIFIED: {len(problems)} problem(s). Run rollback if you installed just now.")
    return 1 if problems else 0


def rollback(dest: str, host: Host, installer: str = INSTALLER, managed: str = DEFAULT_MANAGED) -> int:
    if not host.is_root():
        return stop("rollback must run as root. Run it through /usr/bin/sudo (README, Install).")
    prev, discard = dest + PREVIOUS, dest + DISCARD
    problems = (installer_problems(installer, host) + chain_problems(os.path.dirname(dest), host)
                + managed_problems(managed, host, contents=False))
    if problems:
        return stop("; ".join(problems) + ". Nothing was changed.")
    if not os.path.lexists(dest) and not os.path.lexists(prev):
        return stop(f"nothing is installed at {dest} and there is no previous install to restore.")
    if os.path.lexists(prev):  # a restored folder is read by every session: it gets the install's own checks
        broken, _ = listing(prev, host)
        if broken:
            return stop(f"the previous install at {prev} failed its check, so it was not restored and nothing "
                        "was changed: " + "; ".join(broken))
    state, _ = managed_state(dest, managed)
    prev_managed = managed + PREVIOUS
    if state == "foreign":
        return stop(f"{managed} is not the file this installer put there (or the install's manifest cannot be "
                    "read), so it was not touched and nothing was changed. Look at it by hand.")
    if os.path.lexists(prev_managed):
        old = os.lstat(prev_managed)
        why = hole(old, host) if stat.S_ISREG(old.st_mode) else "is not a regular file"
        if why:
            return stop(f"{prev_managed} {why}, so it was not restored and nothing was changed.")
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
        if os.path.lexists(prev_managed):
            os.replace(prev_managed, managed)
            managed_note = f"{managed} is the previous file again"
        elif state == "ours":
            os.unlink(managed)
            managed_note = f"{managed} was removed; there was none before"
        else:
            managed_note = f"{managed} was not there and is not now"
        sync_dir(os.path.dirname(managed))
    except OSError as err:
        return stop(f"{err}. Look at {os.path.dirname(dest)} and {os.path.dirname(managed)} before doing anything else.")
    say(f"ROLLED BACK: {dest} is now the previous install." if restored else f"REMOVED {dest}; there was no previous install.")
    say(f"managed settings: {managed_note}")
    say("Sessions: a missing install folder makes each checked call print one error line and run unchecked "
        "(the hook exits 1, which does not block); a restored folder is read as normal.")
    return 0


def wrapper_interpreter(directory: Path) -> str:
    """A shell wrapper around this Python, laid out as a tiny interpreter prefix: for the self-test and tests."""
    (directory / "bin").mkdir(parents=True)
    path = directory / "bin" / "python3"
    path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n', encoding="utf-8")
    path.chmod(0o755)
    return str(path)


# A stand-in for the real program in tests and the self-test: it rewrites as a hook does, and it keeps a
# history record, and a tee log when a command fails, exactly when its settings do not turn them off.
STUB_RTK = (
    "#!/bin/sh\n"
    "if [ \"$1\" = hook ]; then\n"
    "  cat > /dev/null\n"
    "  printf '%s\\n' '{\"hookSpecificOutput\":{\"hookEventName\":\"PreToolUse\","
    "\"updatedInput\":{\"command\":\"rtk git status\"}}}'\n"
    "else\n"
    "  [ -n \"$RTK_DB_PATH\" ] || : > \"$HOME/history.db\"\n"
    "  if [ \"$1\" = err ] && [ \"$RTK_TEE\" != 0 ]; then mkdir -p \"$HOME/tee\"; : > \"$HOME/tee/1_err.log\"; fi\n"
    "fi\n"
)


def fake_root(top: str) -> Host:
    """The current user stands in for root, below `top`; nothing is chowned and sudo is never called. The bell
    directory is made below `top` too, with a made-up owner and reader."""
    return Host(root_uid=os.getuid(), root_gid=os.stat(top).st_gid, trusted_from=top,
                is_root=lambda: True, chown=lambda path, uid, gid: None, groups=lambda: [],
                members=lambda gid: [], bell_dir=os.path.join(top, "Users", "Shared", "branchleft-bell"),
                bell_owner=lambda: os.getuid(), bell_reader=lambda: os.getgid(), bell_reader_uid=lambda: 4242,
                fchown=lambda fd, uid, gid: None)


STAND_IN_COMMIT, STAND_IN_SERIAL = "0123456789abcdef0123456789abcdef01234567", 1


def make_package(top: Path, rtk: Optional[str] = None, commit: str = STAND_IN_COMMIT,
                 serial: int = STAND_IN_SERIAL) -> Path:
    """A package laid out as `assemble` lays it out, from the checkout this file sits in, with a stand-in rtk program."""
    package = top / "package"
    (package / "bin").mkdir(parents=True)
    for item in PAYLOAD:
        if item.name == "bin/rtk":
            (package / item.name).write_text(rtk if rtk is not None else STUB_RTK, encoding="utf-8")
        elif item.name in ("bin/LICENSE-rtk", "bin/rtk-source.txt"):
            (package / item.name).write_text(f"stand-in for {item.name}\n", encoding="utf-8")
        elif item.name == COMMIT_NAME:
            (package / item.name).write_text(commit_text(commit, serial), encoding="utf-8")
        elif item.name == "install.py":
            shutil.copyfile(INSTALLER, package / item.name)
        else:  # in a checkout these sit one folder up from install/; in a package, beside this file
            here = Path(INSTALLER).resolve().parent
            shutil.copyfile(here / item.name if (here / item.name).is_file() else SOURCE / item.name,
                            package / item.name)
        os.chmod(package / item.name, item.mode)
    files = read_sources(package)
    (package / MANIFEST_NAME).write_text(manifest_text(files), encoding="utf-8")
    os.chmod(package / MANIFEST_NAME, FILE_MODE)
    os.chmod(package, DIR_MODE)
    os.chmod(package / "bin", DIR_MODE)
    return package


def self_test() -> int:
    """Install into a temp 'root' and make each kind of damage red. No sudo, nothing outside the temp dir."""
    results: List[Tuple[str, bool]] = []
    with tempfile.TemporaryDirectory(prefix="tripwire-install-") as tmp:
        top = os.path.realpath(tmp)
        host, python = fake_root(top), wrapper_interpreter(Path(top, "py"))
        dest = os.path.join(top, "libexec", "branchleft-guardrails")
        managed = os.path.join(top, "Library", "ClaudeCode", MANAGED_NAME)
        package = make_package(Path(top))
        files = read_sources(package)
        expect = digest(manifest_text(files).encode())
        quiet = open(os.devnull, "w", encoding="utf-8")
        real_out, real_err = sys.stdout, sys.stderr
        sys.stdout = sys.stderr = quiet
        try:
            results.append(("plan changes nothing",
                            plan(dest, python, host, package, managed=managed) == 0 and not os.path.exists(dest)))
            results.append(("a wrong manifest digest is refused",
                            apply(dest, python, "0" * 64, host, package, managed=managed) == 1
                            and not os.path.exists(dest)))
            results.append(("apply installs", apply(dest, python, expect, host, package, managed=managed) == 0))
            results.append(("verify passes the install", verify(dest, python, host, managed=managed) == 0))
            target = os.path.join(dest, "rules.json")
            Path(target).write_text("{}", encoding="utf-8")
            results.append(("a changed file is red", verify(dest, python, host, managed=managed) == 1))
            Path(target).write_bytes(files["rules.json"])
            os.mkdir(os.path.join(dest, "__pycache__"))
            results.append(("a stray folder is red", verify(dest, python, host, managed=managed) == 1))
            os.rmdir(os.path.join(dest, "__pycache__"))
            os.chmod(target, 0o666)
            results.append(("a writable file is red", verify(dest, python, host, managed=managed) == 1))
            os.chmod(target, FILE_MODE)
            os.chmod(managed, 0o600)
            results.append(("an unreadable managed file is red", verify(dest, python, host, managed=managed) == 1))
            os.chmod(managed, FILE_MODE)
            results.append(("rollback removes everything",
                            rollback(dest, host, managed=managed) == 0 and not os.path.exists(dest)
                            and not os.path.exists(managed)))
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


def main(argv: Optional[Sequence[str]] = None, host: Host = REAL, tree: bool = True,
         installer: str = INSTALLER) -> int:
    parser = argparse.ArgumentParser(description="Install the tripwire, rtk and the managed settings root-owned, and verify them.")
    parser.add_argument("--self-test", action="store_true", help="run the built-in checks and exit")
    sub = parser.add_subparsers(dest="command")
    built = sub.add_parser("assemble", help="lay the package out from an unpacked tree of one commit")
    built.add_argument("--tree", required=True, help="the root-only folder the nine files were unpacked into")
    built.add_argument("--archive", required=True, help="the downloaded archive; its own commit id is the commit")
    built.add_argument("--out", required=True, help="a new folder, in a root-only place, for the package")
    built.add_argument("--python", default=CLT_PYTHON)
    counted = sub.add_parser("serial", help="check, or with --write bring in step, the package serial file of a checkout")
    counted.add_argument("--repo", required=True, help="the checkout (its guardrails/ folder)")
    counted.add_argument("--write", action="store_true")
    for name in ("plan", "apply", "verify", "rollback"):
        one = sub.add_parser(name)
        one.add_argument("--dest", default=DEFAULT_DEST)
        one.add_argument("--managed", default=DEFAULT_MANAGED, help="where Claude Code reads its managed settings")
        if name != "rollback":
            one.add_argument("--python", default=CLT_PYTHON)
        if name in ("plan", "apply"):
            one.add_argument("--source", required=True, help="the root-only folder holding the unpacked package")
        if name == "apply":
            one.add_argument("--expect-manifest-sha256", type=hex64, required=True, dest="expect")
            one.add_argument("--adopt", action="store_true",
                             help="replace a managed settings file this installer did not put there, after a diff and a typed word")
            # Used by the rehearsal only: it runs on a CI Mac with no `agent` account, and its runner user stands in.
            one.add_argument("--bell-reader", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.command is None:
        parser.error("give a command: plan, apply, verify or rollback (or --self-test)")
    if args.command == "assemble":
        return assemble(Path(args.tree), Path(args.archive), Path(args.out), args.python, host, curl_fetch, tree,
                        installer)
    if args.command == "serial":
        return serial_in_step(Path(args.repo), args.write)
    dest: str = args.dest
    managed: str = args.managed
    bell_reader: Optional[str] = getattr(args, "bell_reader", None)
    if bell_reader is not None:
        if bell_reader == "root":
            parser.error("--bell-reader must not be root: the Desk bell is readable through its group")
        host = with_bell_reader(host, bell_reader)
    if args.command == "rollback":
        return rollback(dest, host, installer, managed)
    if args.command == "verify":
        return verify(dest, args.python, host, tree, managed)
    chosen = Path(args.source)
    if args.command == "plan":
        return plan(dest, args.python, host, chosen, tree, managed)
    return apply(dest, args.python, args.expect, host, chosen, tree, installer=installer, managed=managed,
                 adopt=bool(args.adopt))


if __name__ == "__main__":
    BAD_START = start_problem()
    os.umask(0o022)  # every mode this installer sets is explicit; the mask only keeps the rest tidy
    sys.exit(stop(BAD_START) if BAD_START else main())

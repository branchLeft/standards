#!/usr/bin/env python3
"""desk-bell: a stdio MCP server with five tools, `ring(card_id, kind)`,
`journey()`, `runlog()`, `ruling(id, choice, note)` and `metrics()`.

`runlog` is a read of the local lead handovers and reviews (see `runlog.py`
beside this file), which the Desk's Run log view watches. `ruling` records the
owner's answer to one of the orchestrator's asks on the ask's issue with
`owner_record.py record-page` and appends it to `reviews/rulings.jsonl`; it
takes only an open ask's id, one of that ask's own labels and a note.

`journey` is a read: the Desk's Journey view watches it to draw the road to
launch from the local state copy, `.claude/.state.json`, with `state.py`'s own
`derive` and `journey`, so the view is as fresh as the copy and needs no pass.
When the copy is older than `state.py`'s `FRESH_S` it starts one detached
`state.py sync` (which takes the sync lock itself and reads GitHub with the
agent App, never the owner's account) and answers from the copy as it is; the
next watch refresh sees the new read. It takes no input and writes nothing but
the copy, which is a cache of GitHub.

The owner's Desk calls it (as the host server `host:desk-bell`) after each answer or
pasted output it saves. The database write on the Desk is the record; the ring
is only the wake-up. `ring` appends ONE JSON line to a fixed file,

    {"card_id": "d3-defaults", "kind": "answer", "at": "2026-11-02T22:00:00Z"}

and the orchestrator's Monitor tails that file, so a click wakes it with no
model call. The call carries a card id and the kind of write, and may carry two
booleans the page worked out (`note`: the owner wrote more than a bare click;
`match`: a pasted output held the step's expected lines), which
`desk_bell_triage.py` reads to decide whether the ring needs a decision.
`card_id` must look like a Desk document id, `kind` is one of a closed list and
the two flags are booleans, so no pasted output, note or other free text can be
written to the file. An unknown argument that is a boolean under a flag-shaped
name is dropped and the ring is still written (the reply names it), so a page
ahead of this server is not silenced; any other unknown argument is refused.

    python3 desk_bell.py                  # speaks MCP on stdin/stdout
    python3 desk_bell.py --print-config   # prints the MCP config entry for this server

The file is `/Users/Shared/branchleft/desk-bell.jsonl`, the same for every account on the Mac (the
owner's helper and the lead's `agent` account). It is not configurable by a caller: no argument, environment
variable or tool input names a path. (`handle` and `ring` take a `path` only so the tests can use a scratch
file; a scratch file is made private to the user, the shared one group- and other-writable as above.)
The old `~/.claude/desk-bell.jsonl` is read as a fallback only, by the watch and the catch-up.

The transport is newline-delimited JSON-RPC 2.0, the MCP stdio transport.
Standard library only, and Python 3.9 compatible (no `X | Y`
annotations, no `match`).
"""

import datetime
import errno
import importlib.util
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import time

PROTOCOL_VERSIONS = ("2025-06-18", "2024-11-05")
SERVER_INFO = {"name": "desk-bell", "version": "1"}

# Where the bell is written, one path for every account on the Mac: the Desk's helper runs in the owner's (admin)
# account and the lead session in `agent`, so a file under either home is unreachable from the other. Expanded when
# it is used, never at import. The directory is group- and other-writable (sticky), and the file is 0o666, so either
# account can append; a ring holds only a Desk id and a closed kind, so that is all it lets another user write.
SHARED_BELL_FILE = "/Users/Shared/branchleft/desk-bell.jsonl"
SHARED_BELL_DIR_MODE = 0o1777
SHARED_BELL_FILE_MODE = 0o666
# The file the helper wrote before the shared path. Read only, so rings it already holds still count.
LEGACY_BELL_FILE = os.path.join("~", ".claude", "desk-bell.jsonl")

# The writes the Desk rings for: those a session has to read and act on.
KINDS = ("answer", "output", "stuck", "merged", "handback", "queued", "returned")

# The optional flags a ring may carry. Booleans only: nothing of the owner's can ride in one.
FLAGS = ("note", "match")

# An argument this server does not know is ignored, never written, only when it is a boolean under a flag-shaped
# name: a boolean cannot carry text, so a page ahead of this server is not silenced. Anything else unknown is refused.
FLAG_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")

# A Desk document id: `d3-defaults`, `merge-gp433`, `rb-ghost-03`, `m5`.
CARD_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}")

TOOL = {
    "name": "ring",
    "description": "Ring the desk bell: record that the owner saved an answer or "
                   "output on the Desk. Appends one line {card_id, kind, at} "
                   "and, when given, the booleans note and match, to a local "
                   "file a session is watching. Carries no text of the owner's.",
    "inputSchema": {
        "type": "object",
        "properties": {
            "card_id": {"type": "string", "pattern": CARD_ID_RE.pattern,
                        "maxLength": 96,
                        "description": "The Desk document id the write was "
                                       "for (a decision, step or merge row)."},
            "kind": {"type": "string", "enum": list(KINDS),
                     "description": "What was saved."},
            "note": {"type": "boolean",
                     "description": "True when the owner wrote more than a bare "
                                    "click (a note, a pasted output)."},
            "match": {"type": "boolean",
                      "description": "For an output: true when it held every "
                                     "expected line of its step."},
        },
        "required": ["card_id", "kind"],
        "additionalProperties": False,
    },
    # Honest, not read-only: it appends to a file. Not destructive: it only adds.
    "annotations": {"readOnlyHint": False, "destructiveHint": False,
                    "idempotentHint": False, "openWorldHint": False},
}


JOURNEY_TOOL = {
    "name": "journey",
    "description": "The road to launch from the local state copy: every town "
                   "in order with its why and done sentences, and each part's "
                   "state, who acts and what it waits on. Starts a background "
                   "GitHub read when the copy is stale. Takes no input.",
    "inputSchema": {"type": "object", "properties": {},
                    "additionalProperties": False},
    # A read: it changes nothing outside the local cache of GitHub.
    "annotations": {"readOnlyHint": True, "destructiveHint": False,
                    "idempotentHint": True, "openWorldHint": True},
}

RUNLOG_TOOL = {
    "name": "runlog",
    "description": "The leads' run log from the local handovers and reviews: "
                   "one row per lead window (delivery, usage, spawns), the "
                   "review scores over time, each review's worst slips and "
                   "edits, and the orchestrator's open asks. Takes no input.",
    "inputSchema": {"type": "object", "properties": {},
                    "additionalProperties": False},
    "annotations": {"readOnlyHint": True, "destructiveHint": False,
                    "idempotentHint": True, "openWorldHint": False},
}

METRICS_TOOL = {
    "name": "metrics",
    "description": "The CI panel's daily figures from the newest successful "
                   "ci-metrics run on GitHub: the median minutes for a pull "
                   "request's gate to go green and for a release to be "
                   "serving, per day, with how many each rests on. Cached for "
                   "an hour. Takes no input.",
    "inputSchema": {"type": "object", "properties": {},
                    "additionalProperties": False},
    # A read of GitHub, cached on this Mac; it changes nothing.
    "annotations": {"readOnlyHint": True, "destructiveHint": False,
                    "idempotentHint": True, "openWorldHint": True},
}

RULING_TOOL = {
    "name": "ruling",
    "description": "Record the owner's answer to one open orchestrator ask: "
                   "posted on the ask's issue by owner_record.py and kept in "
                   "rulings.jsonl. Only an open ask's id and one of its own "
                   "labels are accepted.",
    "inputSchema": {"type": "object",
                    "properties": {"id": {"type": "string"},
                                   "choice": {"type": "string"},
                                   "note": {"type": "string",
                                            "maxLength": 1500}},
                    "required": ["id", "choice"],
                    "additionalProperties": False},
    "annotations": {"readOnlyHint": False, "destructiveHint": False,
                    "idempotentHint": False, "openWorldHint": True},
}

TOOLS = (TOOL, JOURNEY_TOOL, RUNLOG_TOOL, RULING_TOOL, METRICS_TOOL)

# `runlog.py` beside this file, loaded fresh on each call like state.py.
RUNLOG_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "runlog.py")
# `ci_panel.py` beside this file, and where its cache of GitHub reads lives.
CI_PANEL_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "ci_panel.py")
METRICS_CACHE = os.path.join("~", ".claude", "desk-ci-metrics")

# `state.py` of the checkout this file is in: the root checkout, when the
# server runs as configured.
STATE_SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            os.pardir, os.pardir, "hooks", "state.py")
# The desktop app starts this server with a short PATH; `state.py sync` needs `gh`.
EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin")
SYNC_LOG = os.path.join("~", ".claude", "desk-journey-sync.log")


def load_state(script=None):
    """`state.py`, loaded fresh from its file on each call, so a pull of the
    checkout changes what `journey` answers without restarting the server."""
    spec = importlib.util.spec_from_file_location(
        "desk_bell_state", os.path.normpath(script or STATE_SCRIPT))
    if spec is None or spec.loader is None:
        raise ImportError("state.py not found")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def sync_env(base=None):
    env = dict(os.environ if base is None else base)
    parts = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    env["PATH"] = os.pathsep.join(parts + [p for p in EXTRA_PATH
                                           if p not in parts])
    return {k: v for k, v in env.items() if not k.startswith("GIT_")}


def start_sync(script, popen=None):
    """Start one detached `state.py sync`; never wait. True when started."""
    log = os.path.expanduser(SYNC_LOG)
    try:
        with open(log, "ab") as out:
            (popen or subprocess.Popen)(
                [sys.executable, os.path.normpath(script), "sync"],
                cwd=os.path.dirname(os.path.dirname(os.path.dirname(
                    os.path.normpath(script)))),
                env=sync_env(), stdin=subprocess.DEVNULL, stdout=out,
                stderr=out, start_new_session=True)
        return True
    except OSError:
        return False


def copy_age(copy, now):
    try:
        read = datetime.datetime.strptime(
            copy["read_at"], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=datetime.timezone.utc).timestamp()
    except (KeyError, TypeError, ValueError):
        return None
    return max(0, int(now - read))


def journey(script=None, now=None, popen=None):
    """The `journey` tool's answer: `state.journey` of the copy, with `age_s`
    (seconds since GitHub was read) and `syncing` (a read was started)."""
    script = script or STATE_SCRIPT
    st = load_state(script)
    copy = st.read_copy()
    age = copy_age(copy, time.time() if now is None else now) \
        if copy else None
    syncing = False
    if age is None or age >= st.FRESH_S:
        syncing = start_sync(script, popen)
    if copy is None:
        return {"read_at": None, "next": None, "towns": [], "age_s": None,
                "syncing": syncing}
    out = st.journey(copy, st.derive(copy, st.load_manifest(), st.CUTOVER))
    out.update(age_s=age, syncing=syncing)
    return out


def call_journey(args, script=None, now=None, popen=None):
    if args not in (None, {}):
        return {"content": [{"type": "text",
                             "text": "journey takes no arguments"}],
                "isError": True}
    try:
        payload = journey(script, now, popen)
    except Exception as exc:  # a bad copy is reported, never fatal
        return {"content": [{"type": "text",
                             "text": "could not read the state copy: %s"
                                     % type(exc).__name__}],
                "isError": True}
    return {"content": [{"type": "text",
                         "text": json.dumps(payload, separators=(",", ":"))}],
            "structuredContent": payload, "isError": False}


def load_runlog(script=None):
    spec = importlib.util.spec_from_file_location(
        "desk_bell_runlog", os.path.normpath(script or RUNLOG_SCRIPT))
    if spec is None or spec.loader is None:
        raise ImportError("runlog.py not found")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _text(payload, error=False):
    out = {"content": [{"type": "text",
                        "text": payload if isinstance(payload, str)
                        else json.dumps(payload, separators=(",", ":"))}],
           "isError": error}
    if isinstance(payload, dict) and not error:
        out["structuredContent"] = payload
    return out


def call_runlog(args, script=None, base=None):
    if args not in (None, {}):
        return _text("runlog takes no arguments", True)
    try:
        return _text(load_runlog(script).answer(base))
    except Exception as exc:  # unreadable files are reported, never fatal
        return _text("could not read the run log: %s" % type(exc).__name__,
                     True)


def load_ci_panel(script=None):
    spec = importlib.util.spec_from_file_location(
        "desk_bell_ci_panel", os.path.normpath(script or CI_PANEL_SCRIPT))
    if spec is None or spec.loader is None:
        raise ImportError("ci_panel.py not found")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def call_metrics(args, script=None, cache=None, now=None, run=None):
    if args not in (None, {}):
        return _text("metrics takes no arguments", True)
    try:
        panel = load_ci_panel(script)
        stamp = now or datetime.datetime.now(datetime.timezone.utc)
        folder = pathlib.Path(os.path.expanduser(cache or METRICS_CACHE))
        return _text(panel.latest_panel(folder, stamp, run or panel.run_gh))
    except Exception as exc:  # a failed read is reported, never fatal
        return _text("could not read the CI figures: %s" % type(exc).__name__,
                     True)


def call_ruling(args, script=None, base=None, runner=None, at=None):
    try:
        ok, message, row = load_runlog(script).ruling(
            args, base=base, runner=runner, at=at)
    except Exception as exc:  # a failed record is reported, never fatal
        return _text("could not record the ruling: %s" % type(exc).__name__,
                     True)
    if not ok:
        return _text(message, True)
    return _text({"message": message, "ruling": row})


def bell_path():
    return os.path.expanduser(SHARED_BELL_FILE)


def legacy_bell_path():
    return os.path.expanduser(LEGACY_BELL_FILE)


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ")


def ignorable(key, value):
    """True for an unknown argument that is dropped rather than refused."""
    return isinstance(value, bool) and bool(FLAG_NAME_RE.fullmatch(key))


def ignored_arguments(args):
    """The unknown arguments `check_arguments` lets pass, in order."""
    return [key for key in args if key not in ("card_id", "kind") + FLAGS]


def check_arguments(args):
    """The reason the arguments are refused, or None. Mirrors the schema."""
    if not isinstance(args, dict):
        return "arguments must be an object"
    for key in args:
        if key not in ("card_id", "kind") + FLAGS and not ignorable(key, args[key]):
            return "unknown argument %r" % key
    for key in ("card_id", "kind"):
        if key not in args:
            return "missing argument %r" % key
        if not isinstance(args[key], str):
            return "%s must be a string" % key
    if not CARD_ID_RE.fullmatch(args["card_id"]):
        return "card_id is not a Desk document id"
    if args["kind"] not in KINDS:
        return "kind must be one of %s" % ", ".join(KINDS)
    for key in FLAGS:
        if key in args and not isinstance(args[key], bool):
            return "%s must be a boolean" % key
    return None


class BellRefused(OSError):
    """The bell path is not what the writer expects; nothing was written. Raised as an OSError so the caller's
    tool-error path handles it like any failed write; `strerror` carries the reason the reply names."""


def _refuse(reason):
    print("desk-bell: ring not written, %s; skipped" % reason, file=sys.stderr)
    raise BellRefused(errno.ELOOP, reason)


def _check_shared_directory(parent):
    """The shared directory is world-writable, so it must be a real directory (not a symlink) and owned by root or
    by the account writing. Another account's directory is refused, not written into."""
    st = os.lstat(parent)
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        _refuse("the bell directory is not a plain directory")
    if st.st_uid not in (0, os.getuid()):
        _refuse("the bell directory belongs to another account")


def ring(card_id, kind, path=None, at=None, flags=None):
    """Append the one line; returns the record. The caller has checked the
    arguments. One `os.write` on an `O_APPEND` descriptor, so two rings never
    interleave and the line is whole or absent. `O_NOFOLLOW` refuses a symlink
    planted at the ring path, so the append can never land in its target."""
    record = {"card_id": card_id, "kind": kind, "at": at or now_utc()}
    record.update({key: flags[key] for key in FLAGS if flags and key in flags})
    line = (json.dumps(record, separators=(",", ":")) + "\n").encode("utf-8")
    target = path or bell_path()
    shared = target == bell_path()
    parent = os.path.dirname(target)
    if parent:
        if shared and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
            _best_effort(os.chmod, parent, SHARED_BELL_DIR_MODE)  # umask would strip the other-write bit
        else:
            os.makedirs(parent, mode=0o700, exist_ok=True)
    if shared:
        _check_shared_directory(parent)
    fd = _open_bell_file(target, SHARED_BELL_FILE_MODE if shared else 0o600)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)
    return record


def _open_bell_file(target, mode):
    """A descriptor to append to the bell file, checked before any write. The file is opened with O_CREAT|O_EXCL
    first, so this call knows whether it made the file; an existing file is opened without O_CREAT. O_NOFOLLOW refuses
    a symbolic link, and O_NONBLOCK stops a FIFO from holding the call (a FIFO with no reader fails to open, and one
    with a reader is refused by the type check). A file this call did not make is never changed: its mode and owner
    stay as they are. Refused unless the descriptor is a regular file with exactly one name, since a second name is
    another account's file reached through a hard link."""
    base = os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK
    try:
        fd = os.open(target, base | os.O_CREAT | os.O_EXCL, mode)
        created = True
    except FileExistsError:
        created = False
        try:
            fd = os.open(target, base)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                _refuse("the bell file is a symbolic link")
            if exc.errno == errno.ENXIO:
                _refuse("the bell file is a pipe with no reader")
            raise
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            _refuse("the bell file is not a regular file")
        if st.st_nlink != 1:
            _refuse("the bell file has more than one name")
        if created:
            os.fchmod(fd, mode)  # umask may have stripped the other-write bit; only a file this call made
    except BaseException:
        os.close(fd)
        raise
    return fd


def _best_effort(func, *args):
    """Run a permission change; a file or directory another account owns cannot be changed, and is written anyway."""
    try:
        func(*args)
    except OSError:
        pass


def call_tool(args, path=None, at=None):
    problem = check_arguments(args)
    if problem:
        return {"content": [{"type": "text", "text": problem}],
                "isError": True}
    try:
        ring(args["card_id"], args["kind"], path, at, args)
    except BellRefused as exc:
        return {"content": [{"type": "text", "text": "ring not written: %s" % exc.strerror}],
                "isError": True}
    except OSError as exc:
        return {"content": [{"type": "text",
                             "text": "could not write the bell file: %s"
                                     % type(exc).__name__}],
                "isError": True}
    dropped = ignored_arguments(args)
    text = "rung" + (" (ignored: %s)" % ", ".join(dropped) if dropped else "")
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _result(mid, result):
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _error(mid, code, message):
    return {"jsonrpc": "2.0", "id": mid,
            "error": {"code": code, "message": message}}


def handle(message, path=None, at=None):
    """One JSON-RPC message in, its response out; None for a notification."""
    if not isinstance(message, dict) or not isinstance(
            message.get("method"), str):
        mid = message.get("id") if isinstance(message, dict) else None
        return _error(mid, -32600, "invalid request")
    if "id" not in message:
        return None
    mid = message["id"]
    method = message["method"]
    try:
        params = message.get("params") or {}
        if method == "initialize":
            requested = params.get("protocolVersion")
            chosen = requested if requested in PROTOCOL_VERSIONS \
                else PROTOCOL_VERSIONS[0]
            return _result(mid, {"protocolVersion": chosen,
                                 "capabilities": {"tools": {}},
                                 "serverInfo": SERVER_INFO})
        if method == "ping":
            return _result(mid, {})
        if method == "tools/list":
            return _result(mid, {"tools": list(TOOLS)})
        if method == "tools/call":
            name = params.get("name")
            if name == JOURNEY_TOOL["name"]:
                return _result(mid, call_journey(params.get("arguments")))
            if name == RUNLOG_TOOL["name"]:
                return _result(mid, call_runlog(params.get("arguments")))
            if name == RULING_TOOL["name"]:
                return _result(mid, call_ruling(params.get("arguments")))
            if name == METRICS_TOOL["name"]:
                return _result(mid, call_metrics(params.get("arguments")))
            if name != TOOL["name"]:
                return _error(mid, -32602, "unknown tool %r" % (name,))
            return _result(mid, call_tool(params.get("arguments", {}),
                                          path, at))
        return _error(mid, -32601, "method not found: %s" % method)
    except Exception as exc:  # the server outlives any one call
        return _error(mid, -32603, "internal error: %s" % type(exc).__name__)


def _reply(message):
    if isinstance(message, list):
        if not message:
            return _error(None, -32600, "invalid request")
        replies = [r for r in (handle(m) for m in message) if r is not None]
        return replies or None
    return handle(message)


def serve(stdin, stdout):
    """Read messages until stdin closes; one reply line per message that
    needs one. Nothing else reaches stdout."""
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply = _error(None, -32700, "parse error")
        else:
            reply = _reply(message)
        if reply is not None:
            stdout.write(json.dumps(reply, separators=(",", ":")) + "\n")
            stdout.flush()
    return 0


# The root-owned copy an admin account registers (see the PR body): the same folder as the tripwire, with the
# interpreter the tripwire's install verified. Never a file under /Users/Shared or any agent-writable tree.
INSTALLED_SCRIPT = "/usr/local/libexec/branchleft-guardrails/desk_bell.py"
INSTALLED_PYTHON = ("/Library/Developer/CommandLineTools/Library/Frameworks/Python3.framework/"
                    "Versions/3.9/bin/python3.9")


def config_entry(python=None, script=None):
    """The MCP config document that registers this server: an absolute python
    and an absolute script path, so the host needs no PATH or working directory."""
    python = python or sys.executable
    script = script or os.path.abspath(__file__)
    return {"mcpServers": {"desk-bell": {
        "command": os.path.abspath(python), "args": [os.path.abspath(script)]}}}


def installed_config_entry():
    """The entry for the root-owned copy: the verified interpreter, isolated (`-I -B`), and the installed script."""
    return {"mcpServers": {"desk-bell": {
        "command": INSTALLED_PYTHON, "args": ["-I", "-B", INSTALLED_SCRIPT]}}}


def main(argv, stdin, stdout):
    if argv[1:] == ["--print-config"]:
        stdout.write(json.dumps(config_entry(), indent=2) + "\n")
        return 0
    if argv[1:] == ["--print-config", "--installed"]:
        stdout.write(json.dumps(installed_config_entry(), indent=2) + "\n")
        return 0
    if len(argv) > 1:
        sys.stderr.write("usage: desk_bell.py [--print-config [--installed]]\n")
        return 2
    return serve(stdin, stdout)


if __name__ == "__main__":
    sys.exit(main(sys.argv, sys.stdin, sys.stdout))

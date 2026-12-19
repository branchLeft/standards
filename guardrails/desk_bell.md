# desk_bell.py: the Desk bell server

desk-bell: a stdio MCP server with five tools, `ring(card_id, kind)`,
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

The file is `/Users/Shared/branchleft-bell/desk-bell.jsonl`, the same for every account on the Mac. It is
written at mode 0640, so the lead's `agent` account reads it through the folder's group. Its directory is owned
by the owner's admin account, mode 2750, group readable by `agent` and writable by no one else, so no agent uid
can create an entry in it (a planted hard link or symlink is refused by the kernel). The guardrails install makes
the directory; `ring` refuses, and never makes it, when it is missing, a symbolic link, or writable by another
account. It is not configurable by a caller: no argument, environment variable or tool input names a path.
(`handle` and `ring` take a `path` only so the tests can use a scratch file; a scratch file is made private to
the user.)
When the protected directory belongs to another account, `ring` writes to the writer's own
`~/.claude/desk-bell.jsonl` instead, and the watch follows that file too. The old world-writable
`/Users/Shared/branchleft/desk-bell.jsonl` is never written again. It is read as a fallback only, until 2027-01-31
(`PREVIOUS_SHARED_READ_UNTIL` in `desk_bell.py`), and the `~/.claude/desk-bell.jsonl` file is read as a fallback
by the watch and the catch-up.

The transport is newline-delimited JSON-RPC 2.0, the MCP stdio transport.
Standard library only, and Python 3.9 compatible (no `X | Y`
annotations, no `match`).

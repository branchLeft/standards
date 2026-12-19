"""Tests for the Desk bell server the package ships (`guardrails/desk_bell.py`).

The package installs a root-owned copy of the server for the owner's admin account, and that copy serves `ring`
only. These tests hold the ring's safety properties, which must be the same in the copy as in the workspace: a
ring carries a card id and a kind and nothing else, and a symlink planted at the shared bell path is refused and
its target never touched (the shared file is world-writable). They also hold the package's own wiring.
Run: python3 -I -B -m unittest discover -s guardrails/tests
"""

from __future__ import annotations

import ast
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

GUARDRAILS = Path(__file__).resolve().parent.parent
INSTALL_DIR = GUARDRAILS / "install"
BELL = GUARDRAILS / "desk_bell.py"
STANDARD_LIBRARY_USED = {"datetime", "errno", "importlib", "json", "os", "pathlib", "re", "stat", "subprocess",
                         "sys", "time"}
AT = "2026-11-02T22:00:00Z"
PASTED = "ghp_PASTED_SECRET and more words\nsecond line"
sys.path.insert(0, str(INSTALL_DIR))
import install  # noqa: E402


def load_bell() -> ModuleType:
    spec = importlib.util.spec_from_file_location("desk_bell_under_test", str(BELL))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


desk_bell = load_bell()


def call(arguments: object, rid: int = 1) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": "ring", "arguments": arguments}}


def lines_of(path: str) -> list:
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as handle:
        return handle.read().splitlines()


def pasted_text_reaches_the_file(path: str) -> bool:
    """Tries each way of putting free text in a ring; True when any of it lands in the bell file."""
    attempts = [{"card_id": PASTED, "kind": "output"},
                {"card_id": "rb-01", "kind": PASTED},
                {"card_id": "rb-01", "kind": "output", "text": PASTED},
                {"card_id": "rb-01", "kind": "output", "note": PASTED}]
    for arguments in attempts:
        desk_bell.handle(call(arguments), path=path, at=AT)
    return "PASTED" in "".join(lines_of(path))


class Package(unittest.TestCase):
    def test_the_package_carries_it_beside_the_tripwire_with_the_same_mode(self) -> None:
        items = {item.name: item for item in install.PAYLOAD}
        self.assertIn("desk_bell.py", items)
        self.assertEqual((items["desk_bell.py"].mode, items["desk_bell.py"].where), (0o644, "folder"))
        self.assertEqual(install.TREE_PATHS["desk_bell.py"], "guardrails/desk_bell.py")
        self.assertIn("desk_bell.py", install.INSTALL_FILES)

    def test_the_serial_counts_it_as_an_input(self) -> None:
        self.assertIn("guardrails/desk_bell.py", install.INPUT_PATHS)

    def test_the_owner_command_unpacks_it(self) -> None:
        command = (INSTALL_DIR / "owner-command.txt").read_text(encoding="utf-8")
        self.assertIn('"$top/guardrails/desk_bell.py"', command)


class Server(unittest.TestCase):
    def test_it_imports_only_the_standard_library(self) -> None:
        tree = ast.parse(BELL.read_text(encoding="utf-8"))
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                names.add((node.module or "").split(".")[0])
        self.assertLessEqual(names, STANDARD_LIBRARY_USED)

    def test_the_installed_config_names_the_root_owned_copy(self) -> None:
        done = subprocess.run([sys.executable, "-I", "-B", str(BELL), "--print-config", "--installed"],
                              capture_output=True, text=True, check=True)
        entry = json.loads(done.stdout)["mcpServers"]["desk-bell"]
        self.assertEqual(entry["command"], desk_bell.INSTALLED_PYTHON)
        self.assertEqual(entry["args"], ["-I", "-B", "/usr/local/libexec/branchleft-guardrails/desk_bell.py"])
        self.assertEqual(entry["args"][-1], desk_bell.INSTALLED_SCRIPT)


class Ring(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "bell", "desk-bell.jsonl")

    def test_a_ring_appends_one_line_of_exactly_card_id_kind_and_at(self) -> None:
        reply = desk_bell.handle(call({"card_id": "d3-defaults", "kind": "answer"}), path=self.path, at=AT)
        self.assertFalse(reply["result"]["isError"])
        self.assertEqual([{"card_id": "d3-defaults", "kind": "answer", "at": AT}],
                         [json.loads(x) for x in lines_of(self.path)])

    def test_the_file_and_its_directory_are_private_to_the_user(self) -> None:
        desk_bell.handle(call({"card_id": "m5", "kind": "merged"}), path=self.path, at=AT)
        self.assertEqual(0o600, stat.S_IMODE(os.stat(self.path).st_mode))
        self.assertEqual(0o700, stat.S_IMODE(os.stat(os.path.dirname(self.path)).st_mode))


class SymlinkRefused(unittest.TestCase):
    """The shared bell file is world-writable: a symlink another account plants at the ring path must not redirect
    the append. The refusal is a tool error on stderr, never a crash, and the target is never touched."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "branchleft")
        os.makedirs(self.dir)
        self.shared = os.path.join(self.dir, "desk-bell.jsonl")
        self.target = os.path.join(self.tmp.name, "victim.txt")
        with open(self.target, "w", encoding="utf-8") as handle:
            handle.write("untouched\n")
        patcher = mock.patch.object(desk_bell, "SHARED_BELL_FILE", self.shared)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_a_symlink_at_the_ring_path_is_refused_and_its_target_is_untouched(self) -> None:
        os.symlink(self.target, self.shared)
        err = io.StringIO()
        with mock.patch("sys.stderr", err):
            reply = desk_bell.handle(call({"card_id": "m5", "kind": "merged"}), at=AT)
        self.assertTrue(reply["result"]["isError"])
        with open(self.target, encoding="utf-8") as handle:
            self.assertEqual("untouched\n", handle.read())
        self.assertIn("desk-bell", err.getvalue())
        self.assertNotIn(self.target, json.dumps(reply), "the refusal names no path")

    def test_a_dangling_symlink_at_the_ring_path_is_refused_and_creates_nothing_at_its_target(self) -> None:
        missing = os.path.join(self.tmp.name, "not-yet.txt")
        os.symlink(missing, self.shared)
        with mock.patch("sys.stderr", io.StringIO()):
            reply = desk_bell.handle(call({"card_id": "m5", "kind": "merged"}), at=AT)
        self.assertTrue(reply["result"]["isError"])
        self.assertFalse(os.path.exists(missing))

    def test_a_directory_that_is_a_symlink_is_refused_and_nothing_is_written_under_its_target(self) -> None:
        elsewhere = os.path.join(self.tmp.name, "elsewhere")
        os.makedirs(elsewhere)
        linked = os.path.join(self.tmp.name, "linked")
        os.symlink(elsewhere, linked)
        with mock.patch.object(desk_bell, "SHARED_BELL_FILE", os.path.join(linked, "desk-bell.jsonl")), \
                mock.patch("sys.stderr", io.StringIO()):
            reply = desk_bell.handle(call({"card_id": "m5", "kind": "merged"}), at=AT)
        self.assertTrue(reply["result"]["isError"])
        self.assertEqual([], os.listdir(elsewhere))

    def test_a_plain_shared_file_still_takes_the_ring(self) -> None:
        reply = desk_bell.handle(call({"card_id": "m5", "kind": "merged"}), at=AT)
        self.assertFalse(reply["result"]["isError"])
        self.assertEqual(1, len(lines_of(self.shared)))


class NoFreeText(unittest.TestCase):
    """A ring never carries what the owner pasted: the card id is a Desk document id and the kind is a closed list."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "desk-bell.jsonl")

    def test_pasted_text_in_any_argument_is_refused_and_nothing_is_written(self) -> None:
        self.assertFalse(pasted_text_reaches_the_file(self.path))
        self.assertEqual([], lines_of(self.path))

    def test_each_refusal_names_the_argument_and_never_repeats_the_text(self) -> None:
        for arguments in ({"card_id": PASTED, "kind": "output"}, {"card_id": "rb-01", "kind": PASTED},
                          {"card_id": "rb-01", "kind": "output", "text": PASTED}, {"card_id": "rb-01"}, "rb-01", None):
            reply = desk_bell.handle(call(arguments), path=self.path, at=AT)
            self.assertTrue(reply["result"]["isError"], arguments)
            self.assertNotIn("PASTED", json.dumps(reply), arguments)

    def test_card_ids_the_desk_really_uses_are_accepted(self) -> None:
        for card_id in ("d3-defaults", "merge-gp433", "rb-ghost-03", "m5", "2026-W44", "rb-e-env-00", "sched-g1.r2"):
            self.assertIsNone(desk_bell.check_arguments({"card_id": card_id, "kind": "answer"}), card_id)

    def test_an_id_that_is_not_a_document_id_is_refused(self) -> None:
        for card_id in ("", " d1", "d1 ", "a b", "a/b", "../x", "a\nb", "-x", "x" * 97, "é"):
            self.assertIsNotNone(desk_bell.check_arguments({"card_id": card_id, "kind": "answer"}), repr(card_id))


class RingFileSafety(unittest.TestCase):
    """The shared bell file is world-writable and an admin account rings into it, so the ring opens it without following a
    link, never blocks on a pipe, writes only to a regular file with one name, and changes the mode only of a file it made.
    A refusal writes nothing and is a tool error that names the reason. Sabotage: with the one-name check removed, a hard
    link is appended to and the test is red."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "branchleft")
        os.makedirs(self.dir)
        self.shared = os.path.join(self.dir, "desk-bell.jsonl")
        self.victim = os.path.join(self.tmp.name, "admin-owned.txt")
        with open(self.victim, "w", encoding="utf-8") as handle:
            handle.write("owned\n")
        os.chmod(self.victim, 0o644)
        patcher = mock.patch.object(desk_bell, "SHARED_BELL_FILE", self.shared)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ring(self) -> dict:
        with mock.patch("sys.stderr", io.StringIO()):
            return desk_bell.handle(call({"card_id": "m5", "kind": "merged"}), at=AT)

    def assert_a_hard_link_is_refused_and_nothing_is_appended(self) -> None:
        os.link(self.victim, self.shared)
        reply = self.ring()
        self.assertTrue(reply["result"]["isError"], reply)
        self.assertIn("more than one name", reply["result"]["content"][0]["text"])
        with open(self.victim, encoding="utf-8") as handle:
            self.assertEqual("owned\n", handle.read())
        self.assertEqual(0o644, stat.S_IMODE(os.stat(self.victim).st_mode))

    def assert_a_fifo_is_refused_without_hanging(self) -> None:
        os.mkfifo(self.shared)
        reply = self.ring()
        self.assertTrue(reply["result"]["isError"], reply)
        self.assertIn("pipe", reply["result"]["content"][0]["text"])

    def assert_a_symlink_is_refused_and_its_target_is_untouched(self) -> None:
        os.symlink(self.victim, self.shared)
        reply = self.ring()
        self.assertTrue(reply["result"]["isError"], reply)
        self.assertIn("symbolic link", reply["result"]["content"][0]["text"])
        with open(self.victim, encoding="utf-8") as handle:
            self.assertEqual("owned\n", handle.read())

    def assert_a_fresh_file_is_created_with_mode_0640(self) -> None:
        reply = self.ring()
        self.assertFalse(reply["result"]["isError"], reply)
        self.assertEqual(0o640, stat.S_IMODE(os.stat(self.shared).st_mode))
        self.assertEqual(1, len(lines_of(self.shared)))

    def assert_an_existing_good_file_is_appended_and_its_mode_is_kept(self) -> None:
        with open(self.shared, "w", encoding="utf-8") as handle:
            handle.write('{"card_id":"old","kind":"merged","at":"2026-12-01T00:00:00Z"}\n')
        os.chmod(self.shared, 0o644)
        reply = self.ring()
        self.assertFalse(reply["result"]["isError"], reply)
        self.assertEqual(2, len(lines_of(self.shared)))
        self.assertEqual(0o644, stat.S_IMODE(os.stat(self.shared).st_mode))

    def test_a_hard_link_is_refused_and_nothing_is_appended(self) -> None:
        self.assert_a_hard_link_is_refused_and_nothing_is_appended()

    def test_a_fifo_is_refused_without_hanging(self) -> None:
        self.assert_a_fifo_is_refused_without_hanging()

    def test_a_fifo_with_a_reader_is_refused_without_hanging(self) -> None:
        os.mkfifo(self.shared)
        reader = os.open(self.shared, os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, reader)
        reply = self.ring()
        self.assertTrue(reply["result"]["isError"], reply)
        self.assertIn("not a regular file", reply["result"]["content"][0]["text"])

    def test_a_symlink_is_refused_and_its_target_is_untouched(self) -> None:
        self.assert_a_symlink_is_refused_and_its_target_is_untouched()

    def test_a_fresh_file_is_created_with_mode_0640(self) -> None:
        self.assert_a_fresh_file_is_created_with_mode_0640()

    def test_an_existing_good_file_is_appended_and_its_mode_is_kept(self) -> None:
        self.assert_an_existing_good_file_is_appended_and_its_mode_is_kept()


class RingFileSafetySabotage(unittest.TestCase):
    """The hard-link probe with the one-name check removed: the append lands, so the probe is red; restored, green."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.join(self.tmp.name, "branchleft")
        os.makedirs(self.dir)
        self.shared = os.path.join(self.dir, "desk-bell.jsonl")
        self.victim = os.path.join(self.tmp.name, "admin-owned.txt")
        with open(self.victim, "w", encoding="utf-8") as handle:
            handle.write("owned\n")
        os.chmod(self.victim, 0o644)
        patcher = mock.patch.object(desk_bell, "SHARED_BELL_FILE", self.shared)
        patcher.start()
        self.addCleanup(patcher.stop)

    def ring(self) -> dict:
        with mock.patch("sys.stderr", io.StringIO()):
            return desk_bell.handle(call({"card_id": "m5", "kind": "merged"}), at=AT)

    def test_red_with_the_one_name_check_removed_a_hard_link_is_appended_to(self) -> None:
        real_fstat = os.fstat

        def one_name(fd: int) -> os.stat_result:
            st = real_fstat(fd)
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev, 1, st.st_uid, st.st_gid, st.st_size,
                                   st.st_atime, st.st_mtime, st.st_ctime))

        with mock.patch.object(desk_bell.os, "fstat", one_name):
            with self.assertRaises(AssertionError):
                RingFileSafety.assert_a_hard_link_is_refused_and_nothing_is_appended(self)

    def test_green_with_the_one_name_check_restored(self) -> None:
        RingFileSafety.assert_a_hard_link_is_refused_and_nothing_is_appended(self)


class BellConstants(unittest.TestCase):
    """The shared bell file is the protected folder's file at mode 0640, never the old world-writable path.
    Sabotage: point SHARED_BELL_FILE back at /Users/Shared/branchleft/desk-bell.jsonl and this test goes red."""

    def test_the_shared_bell_file_is_in_the_protected_folder_and_not_the_old_path(self) -> None:
        self.assertEqual("/Users/Shared/branchleft-bell/desk-bell.jsonl", desk_bell.SHARED_BELL_FILE)
        self.assertEqual(0o640, desk_bell.SHARED_BELL_FILE_MODE)
        self.assertNotEqual(desk_bell.PREVIOUS_SHARED_BELL_FILE, desk_bell.SHARED_BELL_FILE)


class ProtectedFolder(unittest.TestCase):
    """The ring writes only into the protected bell folder, and refuses a missing, symlinked or other-writable folder
    with nothing written. Everything lives under a temp root; the real /Users/Shared is never touched."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = os.path.join(self.tmp.name, "branchleft-bell")
        self.shared = os.path.join(self.folder, "desk-bell.jsonl")
        self.old = os.path.join(self.tmp.name, "branchleft", "desk-bell.jsonl")
        os.makedirs(self.folder)
        os.chmod(self.folder, 0o750)
        for patcher in (mock.patch.object(desk_bell, "SHARED_BELL_DIR", self.folder),
                        mock.patch.object(desk_bell, "SHARED_BELL_FILE", self.shared),
                        mock.patch.object(desk_bell, "PREVIOUS_SHARED_BELL_FILE", self.old)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def ring_to(self, path: str) -> dict:
        with mock.patch.object(desk_bell, "SHARED_BELL_FILE", path), mock.patch("sys.stderr", io.StringIO()):
            return desk_bell.handle(call({"card_id": "m5", "kind": "merged"}), at=AT)

    def test_a_ring_with_the_folder_present_lands_in_the_new_file_with_mode_0640(self) -> None:
        reply = self.ring_to(self.shared)
        self.assertFalse(reply["result"]["isError"], reply)
        self.assertEqual(0o640, stat.S_IMODE(os.stat(self.shared).st_mode))
        self.assertEqual(1, len(lines_of(self.shared)))
        self.assertFalse(os.path.exists(self.old), "nothing is written to the old path")

    def test_a_missing_folder_is_refused_and_nothing_is_written(self) -> None:
        absent = os.path.join(self.tmp.name, "absent")
        reply = self.ring_to(os.path.join(absent, "desk-bell.jsonl"))
        self.assertTrue(reply["result"]["isError"], reply)
        self.assertIn("missing", reply["result"]["content"][0]["text"])
        self.assertFalse(os.path.exists(absent))
        self.assertFalse(os.path.exists(self.old))

    def test_a_symlinked_folder_is_refused_and_nothing_is_written_under_its_target(self) -> None:
        elsewhere = os.path.join(self.tmp.name, "elsewhere")
        os.makedirs(elsewhere)
        linked = os.path.join(self.tmp.name, "linked")
        os.symlink(elsewhere, linked)
        reply = self.ring_to(os.path.join(linked, "desk-bell.jsonl"))
        self.assertTrue(reply["result"]["isError"], reply)
        self.assertEqual([], os.listdir(elsewhere))
        self.assertFalse(os.path.exists(self.old))

    def test_a_folder_writable_by_others_is_refused_and_nothing_is_written(self) -> None:
        self.addCleanup(os.chmod, self.folder, 0o750)
        os.chmod(self.folder, 0o777)
        reply = self.ring_to(self.shared)
        self.assertTrue(reply["result"]["isError"], reply)
        self.assertIn("another account", reply["result"]["content"][0]["text"])
        self.assertFalse(os.path.exists(self.shared))
        self.assertFalse(os.path.exists(self.old))


if __name__ == "__main__":
    unittest.main()

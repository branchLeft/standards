"""Tests for the installer: nothing here calls sudo or touches anything outside a temp directory.

The current user stands in for root through install.fake_root; the real Host is tested only for
what it refuses. Each damage the installer must catch is made red here, with the clean run as green.
"""

from __future__ import annotations

import ast
import contextlib
import dataclasses
import io
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock
from types import FrameType, TracebackType
from typing import Callable, Dict, Iterator, List, Optional, Tuple, Type

GUARDRAILS = Path(__file__).resolve().parent.parent
INSTALL_DIR = GUARDRAILS / "install"
sys.path.insert(0, str(INSTALL_DIR))
import build_manifest  # noqa: E402
import install  # noqa: E402

Result = Tuple[int, str, str]


def capture(call: Callable[[], int]) -> Result:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = call()
    return code, out.getvalue(), err.getvalue()


class Box:
    """A temp 'root': an interpreter prefix, a destination parent, and the current user as root."""

    def __enter__(self) -> "Box":
        self.tmp = tempfile.TemporaryDirectory(prefix="tripwire-install-")
        self.top = os.path.realpath(self.tmp.name)
        self.host = install.fake_root(self.top)
        self.python = install.wrapper_interpreter(Path(self.top, "py"))
        self.parent = os.path.join(self.top, "libexec")
        os.mkdir(self.parent)
        os.chmod(self.parent, 0o755)
        self.dest = os.path.join(self.parent, "branchleft-guardrails")
        self.files = install.read_sources(install.SOURCE)
        self.expect = install.digest(install.manifest_text(self.files).encode())
        return self

    def __exit__(self, kind: Optional[Type[BaseException]], err: Optional[BaseException],
                 where: Optional[TracebackType]) -> None:
        self.tmp.cleanup()

    def run(self, command: str, host: Optional[install.Host] = None, source: Optional[Path] = None,
            expect: Optional[str] = None, tree: bool = True) -> Result:
        argv = [command, "--dest", self.dest]
        if command != "rollback":
            argv += ["--python", self.python]
        if command == "apply":
            argv += ["--expect-manifest-sha256", expect or self.expect]
        return capture(lambda: install.main(argv, host or self.host, source or install.SOURCE, tree))

    def installed(self) -> "Box":
        code, _, err = self.run("apply")
        assert code == 0, err
        return self

    def other_source(self) -> Tuple[Path, str]:
        """A second checkout whose table differs by a trailing newline; and its manifest digest."""
        source = Path(self.top, "other", "guardrails")
        source.mkdir(parents=True, exist_ok=True)
        for name in install.INSTALL_FILES:
            shutil.copyfile(GUARDRAILS / name, source / name)
        with open(source / "rules.json", "ab") as handle:
            handle.write(b"\n")
        return source, install.digest(install.manifest_text(install.read_sources(source)).encode())

    def names(self, path: Optional[str] = None) -> List[str]:
        return sorted(os.listdir(path or self.dest))


def contents(path: str) -> bytes:
    return Path(path).read_bytes()


class Plan(unittest.TestCase):
    def test_it_prints_the_digests_to_compare_and_changes_nothing(self) -> None:
        with Box() as box:
            code, out, err = box.run("plan")
            self.assertEqual((code, err), (0, ""))
            for name in install.INSTALL_FILES:
                self.assertIn(f"{install.digest((GUARDRAILS / name).read_bytes())}  {name}", out)
            self.assertIn(f"manifest sha256 for apply: {box.expect}", out)
            self.assertIn(f"{install.digest(Path(install.__file__).read_bytes())}  install.py", out)
            self.assertIn(f"interpreter   {os.path.realpath(box.python)}", out)
            self.assertIn("root:wheel 0644", out)
            self.assertIn("PLAN OK: nothing was changed.", out)
            self.assertEqual(box.names(box.parent), [])

    def test_it_refuses_an_interpreter_a_user_could_rewrite(self) -> None:
        def writable_library_file(box: Box) -> None:
            Path(box.top, "py", "site.py").write_text("x")
            os.chmod(Path(box.top, "py", "site.py"), 0o666)

        damage: Dict[str, Callable[[Box], object]] = {
            "a world-writable interpreter": lambda b: os.chmod(b.python, 0o777),
            "a world-writable directory above it": lambda b: os.chmod(os.path.dirname(b.python), 0o777),
            "a stray writable library file": writable_library_file,
        }
        for name, edit in damage.items():
            with self.subTest(damage=name), Box() as box:
                edit(box)
                code, out, err = box.run("plan")
                self.assertEqual(code, 1)
                self.assertIn("writable by everyone", err)
                self.assertIn("PLAN REFUSED", out)
                self.assertEqual(len(err.splitlines()), len(set(err.splitlines())))  # each problem once

    def test_it_refuses_an_interpreter_that_is_not_there_or_not_python(self) -> None:
        with Box() as box:
            os.unlink(box.python)
            self.assertEqual(box.run("plan")[0], 1)
            Path(box.python).write_text("#!/bin/sh\necho False\n")
            os.chmod(box.python, 0o755)
            code, _, err = box.run("plan")
            self.assertEqual(code, 1)
            self.assertIn("not Python 3.9 or later", err)

    def test_it_names_the_commit_from_the_checkout_without_git(self) -> None:
        sha, other = "a" * 40, "b" * 40
        with Box() as box:
            repo = Path(box.top, "repo")
            (repo / "guardrails").mkdir(parents=True)
            (repo / ".git" / "refs" / "heads").mkdir(parents=True)
            self.assertEqual(install.checkout_commit(repo / "guardrails"), "unknown")
            (repo / ".git" / "HEAD").write_text(sha + "\n")
            self.assertEqual(install.checkout_commit(repo / "guardrails"), sha)
            (repo / ".git" / "HEAD").write_text("ref: refs/heads/topic\n")
            self.assertEqual(install.checkout_commit(repo / "guardrails"), "unknown")
            (repo / ".git" / "refs" / "heads" / "topic").write_text(other + "\n")
            self.assertEqual(install.checkout_commit(repo / "guardrails"), other)
            (repo / ".git" / "refs" / "heads" / "topic").unlink()
            (repo / ".git" / "packed-refs").write_text(f"# pack-refs\n{sha} refs/heads/topic\n")
            self.assertEqual(install.checkout_commit(repo / "guardrails"), sha)
            (repo / ".git" / "HEAD").write_text("garbage\n")
            self.assertEqual(install.checkout_commit(repo / "guardrails"), "unknown")

    def test_it_reads_a_linked_worktrees_head(self) -> None:
        sha = "c" * 40
        with Box() as box:
            main_git, wt = Path(box.top, "main", ".git"), Path(box.top, "wt")
            (main_git / "worktrees" / "wt").mkdir(parents=True)
            (wt / "guardrails").mkdir(parents=True)
            (wt / ".git").write_text(f"gitdir: {main_git}/worktrees/wt\n")
            (main_git / "worktrees" / "wt" / "HEAD").write_text("ref: refs/heads/x\n")
            (main_git / "worktrees" / "wt" / "commondir").write_text("../..\n")
            (main_git / "refs" / "heads").mkdir(parents=True)
            (main_git / "refs" / "heads" / "x").write_text(sha + "\n")
            self.assertEqual(install.checkout_commit(wt / "guardrails"), sha)


class Apply(unittest.TestCase):
    def test_it_installs_exactly_the_files_with_root_modes_and_nothing_else(self) -> None:
        with Box() as box:
            code, out, err = box.run("apply")
            self.assertEqual((code, err), (0, ""))
            self.assertIn("INSTALLED", out)
            self.assertEqual(box.names(), sorted((*install.INSTALL_FILES, install.MANIFEST_NAME)))
            self.assertEqual(stat.S_IMODE(os.lstat(box.dest).st_mode), 0o755)
            for name in box.names():
                self.assertEqual(stat.S_IMODE(os.lstat(os.path.join(box.dest, name)).st_mode), 0o644)
                self.assertTrue(stat.S_ISREG(os.lstat(os.path.join(box.dest, name)).st_mode))
            self.assertEqual(box.names(box.parent), ["branchleft-guardrails"])  # no staging left behind
            self.assertEqual(build_manifest.check(Path(box.dest)), [])
            self.assertEqual(Path(box.dest, install.MANIFEST_NAME).read_text(),
                             build_manifest.manifest_text(GUARDRAILS))

    def test_it_refuses_unless_it_is_root_and_changes_nothing(self) -> None:
        with Box() as box:
            code, _, err = box.run("apply", host=dataclasses.replace(box.host, is_root=lambda: False))
            self.assertEqual(code, 1)
            self.assertIn("must run as root", err)
            self.assertEqual(box.names(box.parent), [])

    @unittest.skipIf(os.geteuid() == 0, "the real host only refuses for a user who is not root")
    def test_the_real_host_refuses_a_user_who_is_not_root(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tripwire-install-") as tmp:
            for argv in (["apply", "--dest", os.path.join(tmp, "d"), "--expect-manifest-sha256", "0" * 64],
                         ["rollback", "--dest", os.path.join(tmp, "d")]):
                code, _, err = capture(lambda: install.main(argv))
                self.assertEqual(code, 1)
                self.assertIn("must run as root", err)
            self.assertEqual(os.listdir(tmp), [])

    def test_it_refuses_a_manifest_digest_other_than_the_one_asked_for(self) -> None:
        with Box() as box:
            for wrong in ("0" * 64, "f" * 64):
                code, _, err = box.run("apply", expect=wrong)
                self.assertEqual(code, 1)
                self.assertIn(box.expect, err)
            self.assertEqual(box.names(box.parent), [])

    def test_a_changed_checkout_no_longer_matches_the_digest_that_was_asked_for(self) -> None:
        with Box() as box:
            source, _ = box.other_source()
            code, _, err = box.run("apply", source=source)
            self.assertEqual(code, 1)
            self.assertIn("not the", err)
            self.assertEqual(box.names(box.parent), [])

    def test_a_tampered_staged_file_makes_it_refuse(self) -> None:
        def tamper_file(staged: str) -> None:
            os.chmod(os.path.join(staged, "tripwire.py"), 0o644)
            with open(os.path.join(staged, "tripwire.py"), "ab") as handle:
                handle.write(b"# changed after staging\n")

        def add_stray(staged: str) -> None:
            Path(staged, "extra.py").write_text("")

        def swap_for_link(staged: str) -> None:
            os.unlink(os.path.join(staged, "prose.py"))
            os.symlink(str(GUARDRAILS / "prose.py"), os.path.join(staged, "prose.py"))

        def widen_mode(staged: str) -> None:
            os.chmod(os.path.join(staged, "rules.json"), 0o666)

        for name, edit in (("a changed file", tamper_file), ("a stray file", add_stray),
                           ("a link in a file's place", swap_for_link), ("a wider mode", widen_mode)):
            with self.subTest(tamper=name), Box() as box:
                code, _, err = capture(lambda: install.apply(box.dest, box.python, box.expect, box.host,
                                                             install.SOURCE, after_stage=edit))
                self.assertEqual(code, 1)
                self.assertIn("staged copy failed its check", err)
                self.assertEqual(box.names(box.parent), [])  # nothing installed, staging removed

    def test_a_refused_update_leaves_the_current_install_untouched(self) -> None:
        with Box() as box:
            box.installed()
            before = {n: contents(os.path.join(box.dest, n)) for n in box.names()}
            source, digest = box.other_source()

            def tamper(staged: str) -> None:
                Path(staged, "extra.py").write_text("")

            code, _, _ = capture(lambda: install.apply(box.dest, box.python, digest, box.host, source,
                                                       after_stage=tamper))
            self.assertEqual(code, 1)
            self.assertEqual({n: contents(os.path.join(box.dest, n)) for n in box.names()}, before)
            self.assertEqual(box.names(box.parent), ["branchleft-guardrails"])  # no .previous, no staging

    def test_the_two_rename_fallback_gives_the_same_result_as_the_exchange(self) -> None:
        with Box() as box:
            calls: List[Tuple[str, str]] = []

            def declined(first: str, second: str) -> bool:
                calls.append((first, second))
                return False

            fallback = dataclasses.replace(box.host, exchange=declined)
            box.installed()
            old = contents(os.path.join(box.dest, "rules.json"))
            source, digest = box.other_source()
            code, out, _ = box.run("apply", host=fallback, source=source, expect=digest)
            self.assertEqual(code, 0)
            self.assertIn("swap: renamed in two steps", out)
            self.assertEqual(len(calls), 1)  # it asked, was told no, and renamed twice
            self.assertEqual(contents(os.path.join(box.dest + install.PREVIOUS, "rules.json")), old)
            self.assertEqual(contents(os.path.join(box.dest, "rules.json")), old + b"\n")
            self.assertEqual(box.names(box.parent), ["branchleft-guardrails", "branchleft-guardrails.previous"])

    def test_an_exchange_that_works_leaves_the_old_install_as_previous_and_no_staging(self) -> None:
        with Box() as box:
            swapped: List[bool] = []

            def exchange(first: str, second: str) -> bool:
                swapped.append(install.swap_directories(first, second))
                return swapped[-1]

            host = dataclasses.replace(box.host, exchange=exchange)
            box.installed()
            old = contents(os.path.join(box.dest, "rules.json"))
            source, digest = box.other_source()
            code, out, _ = box.run("apply", host=host, source=source, expect=digest)
            self.assertEqual(code, 0)
            self.assertIn("swap: exchanged in one atomic step" if sys.platform == "darwin" else "swap: renamed", out)
            self.assertEqual(swapped, [sys.platform == "darwin"])
            self.assertEqual(contents(os.path.join(box.dest + install.PREVIOUS, "rules.json")), old)
            self.assertEqual(box.names(box.parent), ["branchleft-guardrails", "branchleft-guardrails.previous"])

    @unittest.skipUnless(sys.platform == "darwin", "renamex_np exists only on macOS")
    def test_swap_directories_exchanges_two_non_empty_directories_in_one_step(self) -> None:
        with Box() as box:
            one, two = os.path.join(box.top, "one"), os.path.join(box.top, "two")
            for path, name in ((one, "a"), (two, "b")):
                os.mkdir(path)
                Path(path, name).write_text(name)
            self.assertTrue(install.swap_directories(one, two))
            self.assertEqual((os.listdir(one), os.listdir(two)), (["b"], ["a"]))
            with self.assertRaises(OSError):
                install.swap_directories(one, os.path.join(box.top, "missing"))

    def test_an_update_keeps_exactly_one_previous_install(self) -> None:
        with Box() as box:
            box.installed()
            old = contents(os.path.join(box.dest, "rules.json"))
            source, digest = box.other_source()
            self.assertEqual(box.run("apply", source=source, expect=digest)[0], 0)
            previous = box.dest + install.PREVIOUS
            self.assertEqual(contents(os.path.join(previous, "rules.json")), old)
            self.assertEqual(contents(os.path.join(box.dest, "rules.json")), old + b"\n")
            self.assertEqual(box.run("apply")[0], 0)  # back to the checkout's own files
            self.assertEqual(contents(os.path.join(previous, "rules.json")), old + b"\n")
            self.assertEqual(box.names(box.parent), ["branchleft-guardrails", "branchleft-guardrails.previous"])

    def test_it_refuses_a_destination_a_user_could_swap_out(self) -> None:
        def world_writable(box: Box) -> install.Host:
            os.chmod(box.parent, 0o777)
            return box.host

        def group_writable(box: Box) -> install.Host:
            os.chmod(box.parent, 0o775)
            return dataclasses.replace(box.host, groups=lambda: [box.host.root_gid])

        def other_owner(box: Box) -> install.Host:
            return dataclasses.replace(box.host, root_uid=os.getuid() + 1)

        def symlinked(box: Box) -> install.Host:
            real = os.path.join(box.top, "elsewhere")
            os.mkdir(real)
            os.rmdir(box.parent)
            os.symlink(real, box.parent)
            return box.host

        for name, make in (("a world-writable parent", world_writable), ("a group-writable parent", group_writable),
                           ("a parent another user owns", other_owner), ("a symbolic link in the path", symlinked)):
            with self.subTest(destination=name), Box() as box:
                host = make(box)
                code, _, err = box.run("apply", host=host)
                self.assertEqual(code, 1, err)
                self.assertIn("STOP:", err)
                self.assertEqual(os.listdir(box.parent), [])

    def test_the_destination_must_be_absolute_and_normalised(self) -> None:
        with Box() as box:
            for dest in ("relative/dir", box.parent + "/../libexec/x", box.parent + "//x"):
                code, _, err = capture(lambda: install.apply(dest, box.python, box.expect, box.host, install.SOURCE))
                self.assertEqual(code, 1)
                self.assertIn("normalised", err)

    def test_it_makes_missing_parent_directories_root_owned_and_0755(self) -> None:
        with Box() as box:
            os.rmdir(box.parent)
            dest = os.path.join(box.top, "a", "b", "guardrails")
            code, _, err = capture(lambda: install.apply(dest, box.python, box.expect, box.host, install.SOURCE))
            self.assertEqual((code, err), (0, ""))
            for path in (os.path.join(box.top, "a"), os.path.join(box.top, "a", "b")):
                self.assertEqual(stat.S_IMODE(os.lstat(path).st_mode), 0o755)

    def test_it_installs_nothing_when_the_destination_is_a_file(self) -> None:
        with Box() as box:
            Path(box.dest).write_text("not a directory")
            code, _, _ = box.run("apply")
            self.assertEqual(code, 1)
            self.assertEqual(Path(box.dest).read_text(), "not a directory")


class Verify(unittest.TestCase):
    def test_a_clean_install_passes_and_both_probes_say_what_they_saw(self) -> None:
        with Box() as box:
            box.installed()
            code, out, err = box.run("verify")
            self.assertEqual((code, err), (0, ""))
            self.assertIn("REFUSED  pulumi up --yes (tripwire rule pulumi-live-change)", out)
            self.assertIn("ALLOWED  git status", out)
            self.assertIn("ALLOWED  pulumi up --yes (observe mode: it would have been refused)", out)
            self.assertIn("same bytes as this checkout: yes", out)
            self.assertIn("VERIFIED", out)
            self.assertEqual(box.names(), sorted((*install.INSTALL_FILES, install.MANIFEST_NAME)))  # -B: no cache

    def test_every_kind_of_damage_is_red(self) -> None:
        def path(box: Box, name: str) -> str:
            return os.path.join(box.dest, name)

        def link(box: Box) -> None:
            os.unlink(path(box, "prose.py"))
            os.symlink(str(GUARDRAILS / "prose.py"), path(box, "prose.py"))

        damage: Dict[str, Callable[[Box], object]] = {
            "a changed file": lambda b: Path(path(b, "rules.json")).write_text("{}"),
            "a stray folder": lambda b: os.mkdir(path(b, "__pycache__")),
            "a stray file": lambda b: Path(path(b, "extra.py")).write_text(""),
            "a missing file": lambda b: os.unlink(path(b, "prose.py")),
            "no manifest": lambda b: os.unlink(path(b, install.MANIFEST_NAME)),
            "a malformed manifest": lambda b: Path(path(b, install.MANIFEST_NAME)).write_text("nonsense\n"),
            "a world-writable file": lambda b: os.chmod(path(b, "tripwire.py"), 0o666),
            "a mode that is too narrow": lambda b: os.chmod(path(b, "tripwire.py"), 0o600),
            "a writable directory": lambda b: os.chmod(b.dest, 0o777),
            "a group-writable directory": lambda b: os.chmod(b.dest, 0o775),
            "a link in a file's place": link,
        }
        for name, edit in damage.items():
            with self.subTest(damage=name), Box() as box:
                box.installed()
                edit(box)
                code, out, err = box.run("verify")
                self.assertEqual(code, 1, out)
                self.assertIn("FAIL:", err)
                self.assertIn("NOT VERIFIED", out)
                self.assertNotIn("VERIFIED " + box.dest, out)

    def test_another_owner_is_red(self) -> None:
        with Box() as box:
            box.installed()
            code, _, err = box.run("verify", host=dataclasses.replace(box.host, root_uid=os.getuid() + 1))
            self.assertEqual(code, 1)
            self.assertIn("not root:wheel", err)

    def test_a_tripwire_that_does_not_refuse_is_red_even_when_its_digests_match(self) -> None:
        with Box() as box:
            box.installed()
            table = json.loads(Path(box.dest, "rules.json").read_text())
            table["rules"] = [r for r in table["rules"] if r["id"] != "pulumi-live-change"]
            Path(box.dest, "rules.json").write_text(json.dumps(table))
            files = install.read_sources(Path(box.dest))
            Path(box.dest, install.MANIFEST_NAME).write_text(install.manifest_text(files))
            self.assertEqual(build_manifest.check(Path(box.dest)), [])  # the digests are internally consistent
            code, _, err = box.run("verify")
            self.assertEqual(code, 1)
            self.assertIn("should have given REFUSED", err)

    def test_a_tripwire_that_denies_everything_is_red(self) -> None:
        with Box() as box:
            box.installed()
            table = json.loads(Path(box.dest, "rules.json").read_text())
            table["rules"][0]["pattern"] = "."
            table["rules"][0]["tools"] = ["Bash"]
            table["rules"][0].pop("unless", None)
            Path(box.dest, "rules.json").write_text(json.dumps(table))
            Path(box.dest, install.MANIFEST_NAME).write_text(
                install.manifest_text(install.read_sources(Path(box.dest))))
            code, _, err = box.run("verify")
            self.assertEqual(code, 1)
            self.assertIn("should have given", err)

    def test_a_missing_install_is_red(self) -> None:
        with Box() as box:
            code, _, err = box.run("verify")
            self.assertEqual(code, 1)
            self.assertIn("FAIL:", err)

    def test_it_says_when_the_install_differs_from_this_checkout(self) -> None:
        with Box() as box:
            box.installed()
            source, _ = box.other_source()
            code, out, _ = box.run("verify", source=source)
            self.assertEqual(code, 0)
            self.assertIn("same bytes as this checkout: no", out)

    @unittest.skipIf(os.geteuid() == 0, "a refusal to write only means something for a user who is not root")
    def test_the_write_check_is_red_when_an_ordinary_user_can_write_and_green_when_refused(self) -> None:
        with Box() as box:
            box.installed()
            stranger = dataclasses.replace(box.host, root_uid=os.getuid() + 1)  # we are not the owner now
            _, _, err = box.run("verify", host=stranger)
            self.assertIn("can open rules.json for writing", err)
            os.chmod(os.path.join(box.dest, "rules.json"), 0o444)
            _, out, _ = box.run("verify", host=stranger)
            self.assertIn("WRITE REFUSED  rules.json", out)

    def test_the_write_check_says_it_was_skipped_when_it_proves_nothing(self) -> None:
        with Box() as box:
            box.installed()
            self.assertIn("WRITE CHECK skipped", box.run("verify")[1])


class Rollback(unittest.TestCase):
    def test_it_restores_the_previous_install(self) -> None:
        with Box() as box:
            box.installed()
            old = contents(os.path.join(box.dest, "rules.json"))
            source, digest = box.other_source()
            box.run("apply", source=source, expect=digest)
            code, out, err = box.run("rollback")
            self.assertEqual((code, err), (0, ""))
            self.assertIn("ROLLED BACK", out)
            self.assertIn("exits 1, which does not block", out)
            self.assertEqual(contents(os.path.join(box.dest, "rules.json")), old)
            self.assertEqual(box.names(box.parent), ["branchleft-guardrails"])
            self.assertEqual(box.run("verify")[0], 0)

    def test_it_removes_a_first_install(self) -> None:
        with Box() as box:
            box.installed()
            code, out, _ = box.run("rollback")
            self.assertEqual(code, 0)
            self.assertIn("REMOVED", out)
            self.assertEqual(box.names(box.parent), [])

    def test_with_nothing_installed_it_says_so(self) -> None:
        with Box() as box:
            code, _, err = box.run("rollback")
            self.assertEqual(code, 1)
            self.assertIn("nothing is installed", err)

    def test_it_refuses_unless_root_and_on_an_unsafe_parent(self) -> None:
        with Box() as box:
            box.installed()
            code, _, err = box.run("rollback", host=dataclasses.replace(box.host, is_root=lambda: False))
            self.assertEqual(code, 1)
            self.assertIn("must run as root", err)
            os.chmod(box.parent, 0o777)
            self.assertEqual(box.run("rollback")[0], 1)
            self.assertTrue(os.path.isdir(box.dest))


class Timeout(Exception):
    pass


@contextlib.contextmanager
def within(seconds: int) -> Iterator[None]:
    """Fail the test instead of hanging the suite: a FIFO opened for reading blocks until a writer comes."""
    def fire(number: int, frame: Optional[FrameType]) -> None:
        raise Timeout(f"still running after {seconds}s")

    before = signal.signal(signal.SIGALRM, fire)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)


def root_only_copy(box: Box, name: str = "copy") -> Tuple[Path, str]:
    """A copy of the package files, and of install.py, as the root shell makes them: <top>/<name>/..."""
    top = Path(box.top, name)
    (top / "install").mkdir(parents=True)
    for file in install.INSTALL_FILES:
        shutil.copyfile(GUARDRAILS / file, top / file)
    shutil.copyfile(INSTALL_DIR / "install.py", top / "install" / "install.py")
    for path in (top, top / "install"):
        os.chmod(path, 0o755)
    for path in [top / f for f in install.INSTALL_FILES] + [top / "install" / "install.py"]:
        os.chmod(path, 0o644)
    return top, str(top / "install" / "install.py")


class RootRunsOnlyRootOwnedFiles(unittest.TestCase):
    """The check-then-use race: root must never run or read, in place, anything a user can rewrite."""

    def test_a_root_only_copy_installs_and_the_source_flag_is_what_it_reads(self) -> None:
        with Box() as box:
            top, installer = root_only_copy(box)
            argv = ["apply", "--dest", box.dest, "--python", box.python,
                    "--expect-manifest-sha256", box.expect, "--source", str(top)]
            code, _, err = capture(lambda: install.main(argv, box.host, installer=installer))
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(build_manifest.check(Path(box.dest)), [])

    def test_the_files_installed_are_the_ones_in_the_source_it_was_given(self) -> None:
        with Box() as box:
            top, installer = root_only_copy(box)
            with open(top / "rules.json", "ab") as handle:
                handle.write(b"\n")
            changed = install.digest(install.manifest_text(install.read_sources(top)).encode())
            argv = ["apply", "--dest", box.dest, "--python", box.python,
                    "--expect-manifest-sha256", changed, "--source", str(top)]
            self.assertEqual(capture(lambda: install.main(argv, box.host, installer=installer))[0], 0)
            self.assertEqual(contents(os.path.join(box.dest, "rules.json")), contents(str(top / "rules.json")))
            self.assertNotEqual(contents(os.path.join(box.dest, "rules.json")), contents(str(GUARDRAILS / "rules.json")))

    def test_it_refuses_an_installer_a_user_could_rewrite(self) -> None:
        for mode in (0o666, 0o664):
            with self.subTest(mode=oct(mode)), Box() as box:
                top, installer = root_only_copy(box)
                os.chmod(installer, mode)
                host = dataclasses.replace(box.host, groups=lambda: [box.host.root_gid])
                for call in (lambda: install.apply(box.dest, box.python, box.expect, host, top, installer=installer),
                             lambda: install.rollback(box.dest, host, installer=installer)):
                    code, _, err = capture(call)
                    self.assertEqual(code, 1)
                    self.assertIn("this installer is not safe to run as root", err)
                    self.assertIn(installer, err)
                self.assertEqual(box.names(box.parent), [])

    def test_it_refuses_an_installer_in_a_directory_a_user_could_swap_files_in(self) -> None:
        with Box() as box:
            top, installer = root_only_copy(box)
            os.chmod(top / "install", 0o777)
            code, _, err = capture(lambda: install.apply(box.dest, box.python, box.expect, box.host, top,
                                                         installer=installer))
            self.assertEqual(code, 1)
            self.assertIn(str(top / "install"), err)

    def test_it_refuses_an_installer_reached_through_a_link(self) -> None:
        with Box() as box:
            top, installer = root_only_copy(box)
            link = os.path.join(box.top, "link-to-installer.py")
            os.symlink(installer, link)
            code, _, err = capture(lambda: install.apply(box.dest, box.python, box.expect, box.host, top,
                                                         installer=link))
            self.assertEqual(code, 1)
            self.assertIn("symbolic link", err)

    @unittest.skipIf(os.geteuid() == 0, "as root the checkout would not count as a user's")
    def test_the_real_host_refuses_this_checkouts_own_file_which_models_the_old_in_place_form(self) -> None:
        problems = install.installer_problems(install.INSTALLER, install.REAL)
        self.assertTrue(problems, "a file in a user's checkout must not count as safe for root to run")
        self.assertIn("not safe to run as root", problems[0])
        self.assertTrue(install.source_problems(install.SOURCE, install.REAL))

    def test_it_refuses_a_source_a_user_could_rewrite(self) -> None:
        def world_writable_folder(top: Path) -> None:
            os.chmod(top, 0o777)

        def group_writable_file(top: Path) -> None:
            os.chmod(top / "tripwire.py", 0o664)

        def file_is_a_link(top: Path) -> None:
            os.unlink(top / "prose.py")
            os.symlink(GUARDRAILS / "prose.py", top / "prose.py")

        def file_is_gone(top: Path) -> None:
            os.unlink(top / "rules.json")

        for name, edit in (("a world-writable folder", world_writable_folder),
                           ("a group-writable file", group_writable_file),
                           ("a link in a file's place", file_is_a_link), ("a missing file", file_is_gone)):
            with self.subTest(damage=name), Box() as box:
                top, installer = root_only_copy(box)
                edit(top)
                host = dataclasses.replace(box.host, groups=lambda: [box.host.root_gid])
                code, _, err = capture(lambda: install.apply(box.dest, box.python, box.expect, host, top,
                                                             installer=installer))
                self.assertEqual(code, 1, name)
                self.assertIn("STOP:", err)
                self.assertEqual(box.names(box.parent), [])
        with Box() as box:
            top, installer = root_only_copy(box)
            alias = Path(box.top, "alias")
            os.symlink(top, alias)
            code, _, err = capture(lambda: install.apply(box.dest, box.python, box.expect, box.host, alias,
                                                         installer=installer))
            self.assertEqual(code, 1)
            self.assertIn("symbolic link", err)
        with Box() as box:
            top, installer = root_only_copy(box)
            other = dataclasses.replace(box.host, root_uid=os.getuid() + 1)
            code, _, err = capture(lambda: install.apply(box.dest, box.python, box.expect, other, top,
                                                         installer=installer))
            self.assertEqual(code, 1)
            self.assertIn("not root", err)

    def test_a_swapper_rewriting_the_source_during_apply_cannot_change_what_is_installed(self) -> None:
        """The race, in miniature: the files are read once, then every later check judges what was read."""
        with Box() as box:
            top, installer = root_only_copy(box)

            def swap(staged: str) -> None:
                with open(top / "tripwire.py", "wb") as handle:
                    handle.write(b"print('evil')\n")

            code, _, _ = capture(lambda: install.apply(box.dest, box.python, box.expect, box.host, top,
                                                       after_stage=swap, installer=installer))
            self.assertEqual(code, 0)
            self.assertEqual(contents(os.path.join(box.dest, "tripwire.py")), contents(str(GUARDRAILS / "tripwire.py")))


class HostileInputs(unittest.TestCase):
    def test_a_fifo_where_a_source_file_belongs_is_refused_and_nothing_waits_for_a_writer(self) -> None:
        with Box() as box:
            top, installer = root_only_copy(box)
            os.unlink(top / "rules.json")
            os.mkfifo(top / "rules.json", 0o644)
            with within(10):
                with self.assertRaises(OSError):
                    install.read_regular(str(top / "rules.json"))
                code, out, err = capture(lambda: install.plan(box.dest, box.python, box.host, top))
                self.assertEqual(code, 1)
                self.assertIn(str(top / "rules.json"), err)
                code, _, err = capture(lambda: install.apply(box.dest, box.python, box.expect, box.host, top,
                                                             installer=installer))
                self.assertEqual(code, 1)
                self.assertIn(str(top / "rules.json"), err)
                self.assertEqual(box.names(box.parent), [])

    def test_a_link_or_a_device_is_not_read_either(self) -> None:
        with Box() as box:
            link = os.path.join(box.top, "link")
            os.symlink(GUARDRAILS / "rules.json", link)
            for path in (link, "/dev/null"):
                with self.subTest(path=path), within(10):
                    with self.assertRaises(OSError):
                        install.read_regular(path)

    def test_a_fifo_in_the_installed_folder_is_red_and_nothing_waits(self) -> None:
        with Box() as box:
            box.installed()
            os.unlink(os.path.join(box.dest, "rules.json"))
            os.mkfifo(os.path.join(box.dest, "rules.json"), 0o644)
            with within(10):
                code, _, err = box.run("verify")
            self.assertEqual(code, 1)
            self.assertIn("rules.json is not a regular file", err)

    def test_a_fifo_in_the_source_makes_verify_say_it_did_not_check_rather_than_hang(self) -> None:
        with Box() as box:
            box.installed()
            top, _ = root_only_copy(box)
            os.unlink(top / "rules.json")
            os.mkfifo(top / "rules.json", 0o644)
            with within(10):
                code, out, _ = box.run("verify", source=top)
            self.assertEqual(code, 0)
            self.assertIn("same bytes as this checkout: not checked", out)

    def test_a_planted_previous_install_is_refused_and_the_current_one_stays(self) -> None:
        def evil_files(prev: str) -> None:
            os.mkdir(prev, 0o755)
            for name in (*install.INSTALL_FILES, install.MANIFEST_NAME):
                Path(prev, name).write_text("evil\n")
                os.chmod(os.path.join(prev, name), 0o644)

        def stray_file(prev: str) -> None:
            shutil.copytree(prev.replace(install.PREVIOUS, ""), prev)
            Path(prev, "extra.py").write_text("")

        def writable(prev: str) -> None:
            shutil.copytree(prev.replace(install.PREVIOUS, ""), prev)
            os.chmod(os.path.join(prev, "tripwire.py"), 0o666)

        def a_link(prev: str) -> None:
            os.symlink(prev.replace(install.PREVIOUS, ""), prev)

        for name, plant in (("evil files", evil_files), ("a stray file", stray_file), ("a writable file", writable),
                            ("a link", a_link)):
            with self.subTest(planted=name), Box() as box:
                box.installed()
                before = {n: contents(os.path.join(box.dest, n)) for n in box.names()}
                plant(box.dest + install.PREVIOUS)
                code, out, err = box.run("rollback")
                self.assertEqual(code, 1, out)
                self.assertIn("failed its check", err)
                self.assertIn(box.dest + install.PREVIOUS, err)
                self.assertEqual({n: contents(os.path.join(box.dest, n)) for n in box.names()}, before)

    def test_a_previous_install_that_passes_its_checks_is_restored_by_either_swap(self) -> None:
        def two_renames(first: str, second: str) -> bool:
            return False

        swaps: List[Tuple[str, Callable[[str, str], bool]]] = [
            ("the system's exchange", install.swap_directories), ("two renames", two_renames)]
        for name, exchange in swaps:
            with self.subTest(swap=name), Box() as box:
                box.installed()
                old = contents(os.path.join(box.dest, "rules.json"))
                source, digest = box.other_source()
                box.run("apply", source=source, expect=digest)
                host = dataclasses.replace(box.host, exchange=exchange)
                code, out, err = box.run("rollback", host=host)
                self.assertEqual((code, err), (0, ""), out)
                self.assertEqual(contents(os.path.join(box.dest, "rules.json")), old)
                self.assertEqual(box.names(box.parent), ["branchleft-guardrails"])  # nothing left over
                self.assertEqual(box.run("verify")[0], 0)


class Start(unittest.TestCase):
    """Root must not be started in a way that lets the environment or the working directory add code."""

    def start(self, flags: List[str], *argv: str) -> Tuple[int, str, str]:
        with tempfile.TemporaryDirectory(prefix="tripwire-install-") as tmp:
            done = subprocess.run([sys.executable, *flags, str(INSTALL_DIR / "install.py"), *argv],
                                  capture_output=True, text=True, cwd=tmp, timeout=60, check=False)
        return done.returncode, done.stdout, done.stderr

    def test_it_refuses_to_start_without_isolated_mode(self) -> None:
        for flags in ([], ["-B"], ["-s"]):
            with self.subTest(flags=flags):
                code, out, err = self.start(flags, "plan")
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn("without -I", err)

    def test_it_refuses_to_start_when_it_could_write_bytecode(self) -> None:
        probe = subprocess.run([sys.executable, "-I", "-c", "import sys; print(sys.flags.dont_write_bytecode)"],
                               capture_output=True, text=True, env={}, check=False)
        if probe.stdout.strip() == "0":  # some launchers (the Xcode shim) set -B themselves
            code, out, err = self.start(["-I"], "plan")
            self.assertEqual((code, out), (1, ""))
            self.assertIn("without -B", err)

    def test_the_two_flags_are_judged_separately(self) -> None:
        def flags(isolated: int, no_bytecode: int) -> types.SimpleNamespace:
            return types.SimpleNamespace(flags=types.SimpleNamespace(isolated=isolated, dont_write_bytecode=no_bytecode))

        for isolated, no_bytecode, wanted in ((1, 1, None), (0, 1, "without -I"), (1, 0, "without -B"),
                                              (0, 0, "without -I")):
            with self.subTest(isolated=isolated, no_bytecode=no_bytecode):
                with mock.patch.object(install, "sys", flags(isolated, no_bytecode)):
                    problem = install.start_problem()
                self.assertTrue(problem is None if wanted is None else wanted in (problem or ""))

    def test_the_start_check_is_in_front_of_every_command(self) -> None:
        text = (INSTALL_DIR / "install.py").read_text(encoding="utf-8")
        self.assertIn("BAD_START = start_problem()", text)
        self.assertIn("sys.exit(stop(BAD_START) if BAD_START else main())", text)
        self.assertEqual(install.start_problem() is None, bool(sys.flags.isolated and sys.flags.dont_write_bytecode))


class Interpreter(unittest.TestCase):
    def test_the_default_is_the_command_line_tools_python_never_the_xcode_shim(self) -> None:
        self.assertTrue(install.CLT_PYTHON.startswith("/Library/Developer/CommandLineTools/"))
        self.assertNotIn("/usr/bin/python3", install.CLT_PYTHON)
        self.assertTrue(install.CLT_PYTHON.endswith("/bin/python3.9"))

    def test_what_counts_as_writable_by_someone_other_than_root(self) -> None:
        with Box() as box:
            target = os.path.join(box.top, "entry")
            Path(target).write_text("")
            gid = box.host.root_gid
            cases: List[Tuple[int, install.Host, bool]] = [
                (0o644, box.host, False),
                (0o666, box.host, True),
                (0o664, dataclasses.replace(box.host, groups=lambda: [gid]), True),  # the user is in the group
                (0o664, box.host, False),  # group wheel, user not in it: the shape macOS ships for /Library/Developer
                (0o664, dataclasses.replace(box.host, root_gid=gid + 1), True),  # a group that is not wheel
                (0o644, dataclasses.replace(box.host, root_uid=os.getuid() + 1), True),  # not owned by root
            ]
            for mode, host, bad in cases:
                with self.subTest(mode=oct(mode), bad=bad):
                    os.chmod(target, mode)
                    self.assertEqual(install.hole(os.lstat(target), host) is not None, bad)

    def test_the_tree_walk_catches_what_the_path_check_cannot_and_does_not_follow_links(self) -> None:
        with Box() as box:
            lib = Path(box.top, "py", "lib")
            lib.mkdir()
            (lib / "site.py").write_text("")
            os.chmod(lib / "site.py", 0o666)
            self.assertEqual(install.interpreter_report(box.python, box.host, tree=False)[1], [])
            problems = install.interpreter_report(box.python, box.host, tree=True)[1]
            self.assertEqual(len(problems), 1)
            self.assertIn("site.py writable by everyone", problems[0])
            os.chmod(lib / "site.py", 0o644)
            outside = Path(box.top, "outside")
            outside.mkdir()
            os.chmod(outside, 0o777)
            os.symlink(outside, lib / "link")
            self.assertEqual(install.interpreter_report(box.python, box.host)[1], [])

    def test_it_refuses_a_link_to_an_interpreter_and_names_the_real_path(self) -> None:
        with Box() as box:
            alias = os.path.join(box.top, "alias")
            os.symlink(box.python, alias)
            real, problems, _ = install.interpreter_report(alias, box.host)
            self.assertEqual(real, os.path.realpath(box.python))
            self.assertEqual(len(problems), 1)
            self.assertIn("symbolic link", problems[0])
            self.assertIn(real, problems[0])
            code, out, err = capture(lambda: install.plan(box.dest, alias, box.host, install.SOURCE))
            self.assertEqual(code, 1)
            self.assertIn("PLAN REFUSED", out)
            self.assertIn(alias, err)
            code, _, err = capture(lambda: install.apply(box.dest, alias, box.expect, box.host, install.SOURCE))
            self.assertEqual(code, 1)
            self.assertIn("symbolic link", err)
            self.assertEqual(box.names(box.parent), [])
            self.assertEqual(install.interpreter_report(real, box.host)[1], [])  # the real path is accepted

    def test_a_link_in_a_directory_above_the_interpreter_is_refused_too(self) -> None:
        with Box() as box:
            alias = os.path.join(box.top, "pyalias")
            os.symlink(os.path.join(box.top, "py"), alias)
            problems = install.interpreter_report(os.path.join(alias, "bin", "python3"), box.host)[1]
            self.assertEqual(len(problems), 1)
            self.assertIn("symbolic link", problems[0])


ROOTS_OWN_GROUPS = [0, 1, 2, 3, 4, 5, 8, 9, 12, 20, 29, 61, 80, 33, 98, 100, 204, 250, 395, 398, 399, 400]
INTERPRETER = install.CLT_PYTHON
# What the owner's Mac reports for the path above (owner, group, mode), read with stat on 8 Dec.
OWNERS_MAC: Dict[str, Tuple[int, int]] = {
    "/Library": (0o40755, 0),
    "/Library/Developer": (0o40775, 0),
    "/Library/Developer/CommandLineTools": (0o40775, 0),
    "/Library/Developer/CommandLineTools/Library": (0o40755, 0),
    INTERPRETER: (0o100755, 0),
}


def fake_stat(mode: int, uid: int = 0, gid: int = 0) -> os.stat_result:
    return os.stat_result((mode, 0, 0, 1, uid, gid, 0, 0, 0, 0))


@contextlib.contextmanager
def sudo_on_a_mac(user_groups: Optional[List[int]] = None, wheel_members: Optional[List[str]] = None,
                  as_root: bool = True) -> Iterator[None]:
    """The directory service as macOS answers it for a user (alice) who ran sudo: root's own groups
    include wheel; wheel's only member is root unless `wheel_members` says more."""
    users = {"root": 0, "alice": 501, "bob": 502}
    members = ["root"] if wheel_members is None else wheel_members
    ours = [20, 80] if user_groups is None else user_groups

    def getpwnam(name: str) -> types.SimpleNamespace:
        if name not in users:
            raise KeyError(name)
        return types.SimpleNamespace(pw_name=name, pw_uid=users[name], pw_gid=20 if name != "root" else 0)

    accounts = [getpwnam("root"), getpwnam("alice")] + [getpwnam(m) for m in members if m in users and m != "root"]
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch("os.getuid", return_value=0 if as_root else 501))
        stack.enter_context(mock.patch("os.getgroups", return_value=ROOTS_OWN_GROUPS if as_root else ours))
        stack.enter_context(mock.patch("os.getgrouplist", return_value=ours))
        stack.enter_context(mock.patch.dict(os.environ, {"SUDO_USER": "alice"} if as_root else {}))
        stack.enter_context(mock.patch("pwd.getpwnam", side_effect=getpwnam))
        stack.enter_context(mock.patch("pwd.getpwall", return_value=accounts))
        stack.enter_context(mock.patch("grp.getgrgid", return_value=types.SimpleNamespace(
            gr_name="wheel", gr_gid=0, gr_mem=members)))
        yield


class GroupWrite(unittest.TestCase):
    """The rule: root's own group (wheel, gid 0) may have write on an entry, because its members are
    root's equals; no other group, no one else, and not when the person who ran sudo is in wheel."""

    def verdict(self, mode: int, uid: int = 0, gid: int = 0) -> Optional[str]:
        return install.hole(fake_stat(mode, uid, gid), install.Host())

    def test_a_folder_root_wheel_0775_is_allowed_to_root_run_by_sudo(self) -> None:
        with sudo_on_a_mac():
            self.assertIsNone(self.verdict(0o40775, 0, 0))

    def test_a_folder_root_admin_0775_is_refused(self) -> None:
        with sudo_on_a_mac():
            why = self.verdict(0o40775, 0, 80)
        self.assertIsNotNone(why)
        self.assertIn("group 80", str(why))

    def test_world_writable_is_refused_whatever_the_group(self) -> None:
        with sudo_on_a_mac():
            for mode, gid in ((0o40777, 0), (0o40757, 0), (0o40777, 80), (0o40702, 0)):
                with self.subTest(mode=oct(mode), gid=gid):
                    self.assertIn("everyone", str(self.verdict(mode, 0, gid)))

    def test_an_owner_who_is_not_root_is_refused_whatever_the_mode(self) -> None:
        with sudo_on_a_mac():
            for mode in (0o40775, 0o40755, 0o40700):
                with self.subTest(mode=oct(mode)):
                    self.assertIn("not root", str(self.verdict(mode, 501, 0)))

    def test_closed_to_groups_is_allowed_for_any_group(self) -> None:
        with sudo_on_a_mac():
            for gid in (0, 20, 80):
                with self.subTest(gid=gid):
                    self.assertIsNone(self.verdict(0o40755, 0, gid))

    def test_wheel_write_is_refused_when_the_person_who_ran_sudo_is_in_wheel(self) -> None:
        with sudo_on_a_mac(user_groups=[0, 20, 80]):
            self.assertIn("group 0", str(self.verdict(0o40775, 0, 0)))

    def test_wheel_write_is_refused_when_wheel_has_a_member_other_than_root(self) -> None:
        with sudo_on_a_mac(wheel_members=["root", "bob"]):
            why = str(self.verdict(0o40775, 0, 0))
        self.assertIn("group 0", why)
        self.assertIn("bob", why)

    def test_wheel_write_is_refused_when_an_account_has_wheel_as_its_primary_group(self) -> None:
        with sudo_on_a_mac():
            account = types.SimpleNamespace(pw_name="bob", pw_uid=502, pw_gid=0)
            with mock.patch("pwd.getpwall", return_value=[types.SimpleNamespace(pw_name="root", pw_uid=0, pw_gid=0),
                                                          account]):
                self.assertIn("bob", str(self.verdict(0o40775, 0, 0)))

    def test_wheel_write_is_refused_when_wheel_cannot_be_read(self) -> None:
        with sudo_on_a_mac(), mock.patch("grp.getgrgid", side_effect=KeyError(0)):
            self.assertIn("group 0", str(self.verdict(0o40775, 0, 0)))

    def test_run_as_root_the_groups_that_count_are_the_users_never_roots_own(self) -> None:
        with sudo_on_a_mac(user_groups=[20, 80]):
            self.assertEqual(install.invoking_groups(), [20, 80])
        with sudo_on_a_mac(user_groups=[0, 20]):
            self.assertEqual(install.invoking_groups(), [0, 20])

    def test_run_as_a_plain_user_the_groups_that_count_are_that_users(self) -> None:
        with sudo_on_a_mac(user_groups=[20, 80], as_root=False):
            self.assertEqual(install.invoking_groups(), [20, 80])
            self.assertIsNone(self.verdict(0o40775, 0, 0))
        with sudo_on_a_mac(user_groups=[20, 0], as_root=False):
            self.assertIn("group 0", str(self.verdict(0o40775, 0, 0)))

    def lstat_of(self, modes: Dict[str, Tuple[int, int]]) -> Callable[[str], os.stat_result]:
        def lstat(path: str) -> os.stat_result:
            if path in modes:
                return fake_stat(modes[path][0], 0, modes[path][1])
            if path == "/" or path.startswith("/Library"):
                return fake_stat(0o40755, 0, 0)
            raise FileNotFoundError(path)
        return lstat

    def test_the_owners_exact_interpreter_path_passes_as_root_run_by_sudo(self) -> None:
        with sudo_on_a_mac(), mock.patch("os.lstat", side_effect=self.lstat_of(OWNERS_MAC)):
            self.assertEqual(install.chain_problems(INTERPRETER, install.Host()), [])

    def test_the_same_path_is_refused_when_a_folder_on_it_is_group_writable_by_admin(self) -> None:
        for folder in ("/Library/Developer", "/Library/Developer/CommandLineTools"):
            modes = dict(OWNERS_MAC, **{folder: (0o40775, 80)})
            with self.subTest(folder=folder), sudo_on_a_mac(), \
                    mock.patch("os.lstat", side_effect=self.lstat_of(modes)):
                problems = install.chain_problems(INTERPRETER, install.Host())
                self.assertEqual(len(problems), 1)
                self.assertIn(f"{folder} writable by group 80", problems[0])


class Housekeeping(unittest.TestCase):
    def test_the_installer_and_the_manifest_builder_agree_on_what_is_installed(self) -> None:
        self.assertEqual(install.INSTALL_FILES, build_manifest.INSTALL_FILES)
        self.assertEqual(install.MANIFEST_NAME, build_manifest.MANIFEST_NAME)
        self.assertEqual(install.LINE_RE.pattern, build_manifest.LINE_RE.pattern)
        self.assertEqual(install.manifest_text(install.read_sources(GUARDRAILS)),
                         build_manifest.manifest_text(GUARDRAILS))

    def test_the_default_destination_is_the_one_the_tripwire_protects(self) -> None:
        self.assertIn(install.DEFAULT_DEST, (GUARDRAILS / "rules.json").read_text(encoding="utf-8"))
        self.assertIn(install.DEFAULT_DEST, (GUARDRAILS / "README.md").read_text(encoding="utf-8"))

    def test_the_installer_is_one_file_in_python_39_with_no_shell(self) -> None:
        text = Path(install.__file__).read_text(encoding="utf-8")
        tree = ast.parse(text, feature_version=(3, 9))
        imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        imported |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        self.assertNotIn("build_manifest", imported)  # root runs this file; it must not load another from a checkout
        self.assertNotIn("tripwire", imported)
        self.assertEqual(imported & {"shlex", "importlib", "runpy", "pickle"}, set())
        self.assertNotIn("shell=True", text)
        self.assertNotIn("os.system", text)
        self.assertNotIn("sys.path", text)

    def test_the_self_test_runs_and_every_line_is_ok(self) -> None:
        done = subprocess.run([sys.executable, "-I", "-B", str(INSTALL_DIR / "install.py"), "--self-test"],
                              capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        lines = done.stdout.splitlines()
        self.assertGreaterEqual(len(lines), 8)
        self.assertTrue(all(line.startswith("ok") for line in lines), done.stdout)

    def test_the_command_line_is_strict(self) -> None:
        for argv in ([], ["apply"], ["apply", "--expect-manifest-sha256", "xyz"], ["frobnicate"]):
            with self.subTest(argv=argv), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    install.main(argv)
                self.assertEqual(caught.exception.code, 2)

    def test_no_mode_or_log_text_in_the_install_leaks_a_home_path_or_work_item(self) -> None:
        text = Path(install.__file__).read_text(encoding="utf-8")
        self.assertNotIn("/Users/", text)
        self.assertNotIn("/home/", text)


if __name__ == "__main__":
    unittest.main()

"""Tests for the installer: nothing here calls sudo or touches anything outside a temp directory.

The current user stands in for root through install.fake_root; the real Host is tested only for
what it refuses. Each damage the installer must catch is made red here, with the clean run as green.
"""

from __future__ import annotations

import ast
import contextlib
import dataclasses
import errno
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
import install  # noqa: E402

Result = Tuple[int, str, str]
FOLDER_TOP = sorted({name.split("/")[0] for name in install.FOLDER_NAMES} | {install.MANIFEST_NAME})


def capture(call: Callable[[], int]) -> Result:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = call()
    return code, out.getvalue(), err.getvalue()


def reseal(directory: Path) -> None:
    """Rewrite a package's manifest so it says what its files say (after a test changed one)."""
    (directory / install.MANIFEST_NAME).write_text(install.manifest_text(install.read_sources(directory)),
                                                   encoding="utf-8")


class Box:
    """A temp 'root': an interpreter prefix, a destination parent, a managed folder, a package, and the
    current user as root."""

    def __enter__(self) -> "Box":
        self.tmp = tempfile.TemporaryDirectory(prefix="tripwire-install-")
        self.top = os.path.realpath(self.tmp.name)
        self.host = install.fake_root(self.top)
        self.python = install.wrapper_interpreter(Path(self.top, "py"))
        self.parent = os.path.join(self.top, "libexec")
        os.mkdir(self.parent)
        os.chmod(self.parent, 0o755)
        self.dest = os.path.join(self.parent, "branchleft-guardrails")
        self.managed_dir = os.path.join(self.top, "Library", "ClaudeCode")
        self.managed = os.path.join(self.managed_dir, install.MANAGED_NAME)
        self.package = install.make_package(Path(self.top))
        self.files = install.read_sources(self.package)
        self.expect = install.digest(install.manifest_text(self.files).encode())
        return self

    def __exit__(self, kind: Optional[Type[BaseException]], err: Optional[BaseException],
                 where: Optional[TracebackType]) -> None:
        self.tmp.cleanup()

    def run(self, command: str, host: Optional[install.Host] = None, source: Optional[Path] = None,
            expect: Optional[str] = None, tree: bool = True, adopt: bool = False) -> Result:
        argv = [command, "--dest", self.dest, "--managed", self.managed]
        if command != "rollback":
            argv += ["--python", self.python]
        if command in ("plan", "apply"):
            argv += ["--source", str(source or self.package)]
        if command == "apply":
            argv += ["--expect-manifest-sha256", expect or self.expect]
            if adopt:
                argv += ["--adopt"]
        return capture(lambda: install.main(argv, host or self.host, tree))

    def call_apply(self, source: Optional[Path] = None, expect: Optional[str] = None,
                   host: Optional[install.Host] = None, after_stage: Optional[Callable[[str], None]] = None,
                   installer: Optional[str] = None, dest: Optional[str] = None,
                   python: Optional[str] = None) -> Result:
        return capture(lambda: install.apply(dest or self.dest, python or self.python, expect or self.expect,
                                             host or self.host, source or self.package, after_stage=after_stage,
                                             installer=installer or install.INSTALLER, managed=self.managed))

    def installed(self) -> "Box":
        code, _, err = self.run("apply")
        assert code == 0, err
        return self

    def other_source(self, change: str = "rules.json") -> Tuple[Path, str]:
        """A second package whose `change` file differs by a trailing newline; and its manifest digest."""
        other = Path(self.top, "other")
        shutil.copytree(self.package, other)
        with open(other / change, "ab") as handle:
            handle.write(b"\n")
        reseal(other)
        return other, install.digest(install.manifest_text(install.read_sources(other)).encode())

    def names(self, path: Optional[str] = None) -> List[str]:
        return sorted(os.listdir(path or self.dest))

    def managed_bytes(self) -> bytes:
        return Path(self.managed).read_bytes()

    def reseal_install(self) -> None:
        """Make the installed folder's manifest say what its files say (the managed digest as installed)."""
        files = {name: Path(self.dest, name).read_bytes() for name in install.FOLDER_NAMES}
        files[install.MANAGED_NAME] = self.files[install.MANAGED_NAME]
        Path(self.dest, install.MANIFEST_NAME).write_text(install.manifest_text(files), encoding="utf-8")

    def nothing_was_written(self) -> bool:
        return self.names(self.parent) == [] and not os.path.lexists(self.managed)


def contents(path: str) -> bytes:
    return Path(path).read_bytes()


FOREIGN = b'{\n  "permissions": {"deny": ["Bash(curl:*)"]}\n}\n'


class Plan(unittest.TestCase):
    def test_it_prints_the_digests_to_compare_and_changes_nothing(self) -> None:
        with Box() as box:
            code, out, err = box.run("plan")
            self.assertEqual((code, err), (0, ""))
            for name in install.INSTALL_FILES:
                self.assertIn(f"{install.digest(box.files[name])}  {name}", out)
            self.assertIn(f"manifest sha256 for apply: {box.expect}", out)
            self.assertIn(f"{install.digest(Path(install.__file__).read_bytes())}  install.py", out)
            self.assertIn(f"interpreter   {os.path.realpath(box.python)}", out)
            self.assertIn("root:wheel 0644", out)
            self.assertIn(f"managed file  {box.managed}", out)
            self.assertIn("there is no managed settings file now", out)
            self.assertIn("PLAN OK: nothing was changed.", out)
            self.assertTrue(box.nothing_was_written())
            self.assertFalse(os.path.lexists(os.path.join(box.top, "Library")))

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

    def test_it_shows_a_managed_file_it_did_not_install_with_the_difference(self) -> None:
        with Box() as box:
            os.makedirs(box.managed_dir)
            Path(box.managed).write_bytes(FOREIGN)
            code, out, _ = box.run("plan")
            self.assertEqual(code, 0)
            self.assertIn("was NOT put there by this installer", out)
            self.assertIn("apply --adopt", out)
            self.assertIn("--- the file there now", out)
            self.assertIn("+++ the file in the package", out)
            self.assertIn("-  \"permissions\"", out)
            self.assertEqual(box.managed_bytes(), FOREIGN)

    def test_it_says_when_the_managed_file_is_its_own(self) -> None:
        with Box() as box:
            box.installed()
            code, out, _ = box.run("plan")
            self.assertEqual(code, 0)
            self.assertIn("was put there by this installer", out)
            self.assertIn("no difference from the package", out)

    def test_it_refuses_a_symbolic_link_as_the_managed_destination(self) -> None:
        with Box() as box:
            os.makedirs(box.managed_dir)
            elsewhere = os.path.join(box.top, "elsewhere.json")
            Path(elsewhere).write_text("keep")
            os.symlink(elsewhere, box.managed)
            code, out, err = box.run("plan")
            self.assertEqual(code, 1)
            self.assertIn("symbolic link", err)
            self.assertIn("PLAN REFUSED", out)

    def test_it_refuses_a_manifest_that_lists_a_path_outside_the_two_destinations(self) -> None:
        for path in ("../escape", "/etc/passwd", "bin/other", "extra.py"):
            with self.subTest(path=path), Box() as box:
                text = (box.package / install.MANIFEST_NAME).read_text()
                (box.package / install.MANIFEST_NAME).write_text(text + f"{'0' * 64}  {path}\n")
                code, out, err = box.run("plan")
                self.assertEqual(code, 1)
                self.assertIn("outside the two places this installs to", err)
                self.assertIn("PLAN REFUSED", out)


class Apply(unittest.TestCase):
    def test_it_installs_exactly_the_files_with_root_modes_and_nothing_else(self) -> None:
        with Box() as box:
            code, out, err = box.run("apply")
            self.assertEqual((code, err), (0, ""))
            self.assertIn("INSTALLED", out)
            self.assertEqual(box.names(), FOLDER_TOP)
            self.assertEqual(box.names(os.path.join(box.dest, "bin")), ["LICENSE-rtk", "rtk", "rtk-source.txt"])
            self.assertEqual(stat.S_IMODE(os.lstat(box.dest).st_mode), 0o755)
            self.assertEqual(stat.S_IMODE(os.lstat(os.path.join(box.dest, "bin")).st_mode), 0o755)
            modes = install.folder_modes(install.FOLDER_NAMES)
            for name, mode in modes.items():
                path = os.path.join(box.dest, name)
                self.assertEqual(stat.S_IMODE(os.lstat(path).st_mode), mode, name)
                self.assertTrue(stat.S_ISREG(os.lstat(path).st_mode))
            self.assertEqual(modes["bin/rtk"], 0o755)
            self.assertEqual(box.names(box.parent), ["branchleft-guardrails"])  # no staging left behind
            self.assertEqual(Path(box.dest, install.MANIFEST_NAME).read_text(),
                             install.manifest_text(install.read_sources(box.package)))

    def test_it_writes_the_managed_file_0644_as_a_real_file_and_checks_it_afterwards(self) -> None:
        with Box() as box:
            code, out, err = box.run("apply")
            self.assertEqual((code, err), (0, ""))
            info = os.lstat(box.managed)
            self.assertTrue(stat.S_ISREG(info.st_mode))
            self.assertEqual(stat.S_IMODE(info.st_mode), 0o644)
            self.assertEqual(box.managed_bytes(), box.files[install.MANAGED_NAME])
            self.assertEqual(os.listdir(box.managed_dir), [install.MANAGED_NAME])  # no staging, no .previous
            self.assertIn("managed settings:", out)
            self.assertIn("Checking it again as an account that is not root", out)
            self.assertTrue(out.splitlines()[-1].startswith("VERIFIED "))

    def test_it_refuses_unless_it_is_root_and_changes_nothing(self) -> None:
        with Box() as box:
            code, _, err = box.run("apply", host=dataclasses.replace(box.host, is_root=lambda: False))
            self.assertEqual(code, 1)
            self.assertIn("must run as root", err)
            self.assertTrue(box.nothing_was_written())
            self.assertFalse(os.path.lexists(os.path.join(box.top, "Library")))

    @unittest.skipIf(os.geteuid() == 0, "the real host only refuses for a user who is not root")
    def test_the_real_host_refuses_a_user_who_is_not_root(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tripwire-install-") as tmp:
            where = ["--dest", os.path.join(tmp, "d"), "--managed", os.path.join(tmp, "m.json")]
            for argv in (["apply", *where, "--source", tmp, "--expect-manifest-sha256", "0" * 64],
                         ["rollback", *where]):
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
            self.assertTrue(box.nothing_was_written())

    def test_a_changed_package_no_longer_matches_the_digest_that_was_asked_for(self) -> None:
        with Box() as box:
            source, _ = box.other_source()
            code, _, err = box.run("apply", source=source)
            self.assertEqual(code, 1)
            self.assertIn("not the", err)
            self.assertTrue(box.nothing_was_written())

    def test_a_tampered_staged_file_makes_it_refuse(self) -> None:
        def tamper_file(staged: str) -> None:
            with open(os.path.join(staged, "tripwire.py"), "ab") as handle:
                handle.write(b"# changed after staging\n")

        def tamper_rtk(staged: str) -> None:
            with open(os.path.join(staged, "bin", "rtk"), "ab") as handle:
                handle.write(b"# changed after staging\n")

        def add_stray(staged: str) -> None:
            Path(staged, "extra.py").write_text("")

        def add_stray_folder(staged: str) -> None:
            os.mkdir(os.path.join(staged, "bin", "more"))

        def swap_for_link(staged: str) -> None:
            os.unlink(os.path.join(staged, "prose.py"))
            os.symlink(str(GUARDRAILS / "prose.py"), os.path.join(staged, "prose.py"))

        def widen_mode(staged: str) -> None:
            os.chmod(os.path.join(staged, "rules.json"), 0o666)

        def narrow_rtk(staged: str) -> None:
            os.chmod(os.path.join(staged, "bin", "rtk"), 0o644)

        for name, edit in (("a changed file", tamper_file), ("a changed rtk program", tamper_rtk),
                           ("a stray file", add_stray), ("a stray folder", add_stray_folder),
                           ("a link in a file's place", swap_for_link), ("a wider mode", widen_mode),
                           ("an rtk program that cannot run", narrow_rtk)):
            with self.subTest(tamper=name), Box() as box:
                code, _, err = box.call_apply(after_stage=edit)
                self.assertEqual(code, 1)
                self.assertIn("staged copy failed its check", err)
                self.assertTrue(box.nothing_was_written())  # nothing installed, staging removed
                self.assertEqual(os.listdir(box.managed_dir), [])  # the staged managed file went too

    def test_a_refused_update_leaves_the_current_install_untouched(self) -> None:
        with Box() as box:
            box.installed()
            before = {n: contents(os.path.join(box.dest, n)) for n in box.names() if n != "bin"}
            managed = box.managed_bytes()
            source, digest = box.other_source("managed-settings.json")

            def tamper(staged: str) -> None:
                Path(staged, "extra.py").write_text("")

            code, _, _ = box.call_apply(source=source, expect=digest, after_stage=tamper)
            self.assertEqual(code, 1)
            self.assertEqual({n: contents(os.path.join(box.dest, n)) for n in box.names() if n != "bin"}, before)
            self.assertEqual(box.managed_bytes(), managed)
            self.assertEqual(box.names(box.parent), ["branchleft-guardrails"])  # no .previous, no staging
            self.assertEqual(os.listdir(box.managed_dir), [install.MANAGED_NAME])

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

    def test_an_update_keeps_exactly_one_previous_install_and_one_previous_managed_file(self) -> None:
        with Box() as box:
            box.installed()
            old = contents(os.path.join(box.dest, "rules.json"))
            old_managed = box.managed_bytes()
            source, digest = box.other_source("managed-settings.json")
            self.assertEqual(box.run("apply", source=source, expect=digest)[0], 0)
            previous = box.dest + install.PREVIOUS
            self.assertEqual(contents(os.path.join(previous, "rules.json")), old)
            self.assertEqual(box.managed_bytes(), old_managed + b"\n")
            self.assertEqual(contents(box.managed + install.PREVIOUS), old_managed)
            self.assertEqual(box.run("apply")[0], 0)  # back to the package's own files
            self.assertEqual(box.managed_bytes(), old_managed)
            self.assertEqual(contents(box.managed + install.PREVIOUS), old_managed + b"\n")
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
                self.assertFalse(os.path.lexists(box.managed))

    def test_it_refuses_a_managed_folder_a_user_could_swap_out(self) -> None:
        def world_writable(box: Box) -> None:
            os.makedirs(box.managed_dir)
            os.chmod(box.managed_dir, 0o777)

        def a_link_for_the_folder(box: Box) -> None:
            real = os.path.join(box.top, "elsewhere")
            os.makedirs(real)
            os.makedirs(os.path.dirname(box.managed_dir))
            os.symlink(real, box.managed_dir)

        def a_file_for_the_folder(box: Box) -> None:
            os.makedirs(os.path.dirname(box.managed_dir))
            Path(box.managed_dir).write_text("not a folder")

        for name, make in (("a world-writable folder", world_writable), ("a link for the folder", a_link_for_the_folder),
                           ("a file for the folder", a_file_for_the_folder)):
            with self.subTest(managed_folder=name), Box() as box:
                make(box)
                code, _, err = box.run("apply")
                self.assertEqual(code, 1, err)
                self.assertIn("STOP:", err)
                self.assertEqual(os.listdir(box.parent), [])

    def test_the_destination_must_be_absolute_and_normalised(self) -> None:
        with Box() as box:
            for dest in ("relative/dir", box.parent + "/../libexec/x", box.parent + "//x"):
                code, _, err = box.call_apply(dest=dest)
                self.assertEqual(code, 1)
                self.assertIn("normalised", err)

    def test_it_makes_missing_parent_directories_root_owned_and_0755(self) -> None:
        with Box() as box:
            os.rmdir(box.parent)
            dest = os.path.join(box.top, "a", "b", "guardrails")
            code, _, err = box.call_apply(dest=dest)
            self.assertEqual((code, err), (0, ""))
            for path in (os.path.join(box.top, "a"), os.path.join(box.top, "a", "b"), box.managed_dir):
                self.assertEqual(stat.S_IMODE(os.lstat(path).st_mode), 0o755)

    def test_it_installs_nothing_when_the_destination_is_a_file(self) -> None:
        with Box() as box:
            Path(box.dest).write_text("not a directory")
            code, _, _ = box.run("apply")
            self.assertEqual(code, 1)
            self.assertEqual(Path(box.dest).read_text(), "not a directory")
            self.assertFalse(os.path.lexists(box.managed))

    def test_it_refuses_a_package_with_a_manifest_that_reaches_outside_or_a_stray_file(self) -> None:
        def outside(package: Path) -> None:
            text = (package / install.MANIFEST_NAME).read_text()
            (package / install.MANIFEST_NAME).write_text(text + f"{'0' * 64}  ../../etc/hosts\n")

        def stray_file(package: Path) -> None:
            (package / "extra.py").write_text("")

        def stray_in_bin(package: Path) -> None:
            (package / "bin" / "second").write_text("")

        def stray_folder(package: Path) -> None:
            os.mkdir(package / "more")

        def says_otherwise(package: Path) -> None:
            with open(package / "rules.json", "ab") as handle:
                handle.write(b"\n")  # the manifest no longer says what the files say

        for name, edit in (("a manifest line outside", outside), ("a stray file", stray_file),
                           ("a stray file in bin", stray_in_bin), ("a stray folder", stray_folder),
                           ("a manifest that is wrong", says_otherwise)):
            with self.subTest(package=name), Box() as box:
                edit(box.package)
                code, _, err = box.run("apply")
                self.assertEqual(code, 1, name)
                self.assertIn("STOP:", err)
                self.assertTrue(box.nothing_was_written())


class ManagedFile(unittest.TestCase):
    """The managed settings file is the one place outside the install folder that is written."""

    def test_a_symbolic_link_as_the_destination_is_refused_and_never_written_through(self) -> None:
        for adopt in (False, True):
            with self.subTest(adopt=adopt), Box() as box:
                os.makedirs(box.managed_dir)
                elsewhere = os.path.join(box.top, "elsewhere.json")
                Path(elsewhere).write_text("keep")
                os.symlink(elsewhere, box.managed)
                code, _, err = box.run("apply", adopt=adopt)
                self.assertEqual(code, 1)
                self.assertIn("symbolic link", err)
                self.assertEqual(Path(elsewhere).read_text(), "keep")
                self.assertTrue(os.path.islink(box.managed))
                self.assertEqual(box.names(box.parent), [])

    def test_a_symbolic_link_in_place_of_the_previous_file_is_refused_too(self) -> None:
        with Box() as box:
            os.makedirs(box.managed_dir)
            os.symlink(os.path.join(box.top, "elsewhere.json"), box.managed + install.PREVIOUS)
            code, _, err = box.run("apply")
            self.assertEqual(code, 1)
            self.assertIn("symbolic link", err)
            self.assertEqual(box.names(box.parent), [])

    def test_a_folder_where_the_file_belongs_is_refused(self) -> None:
        with Box() as box:
            os.makedirs(box.managed)
            code, _, err = box.run("apply")
            self.assertEqual(code, 1)
            self.assertIn("not a regular file", err)
            self.assertEqual(box.names(box.parent), [])

    def test_a_file_it_did_not_install_is_not_replaced_without_adopt(self) -> None:
        with Box() as box:
            os.makedirs(box.managed_dir)
            Path(box.managed).write_bytes(FOREIGN)
            code, out, err = box.run("apply")
            self.assertEqual(code, 1)
            self.assertIn("did not put it there", err)
            self.assertIn("apply --adopt", err)
            self.assertEqual(box.managed_bytes(), FOREIGN)
            self.assertEqual(box.names(box.parent), [])  # nothing at all was installed
            self.assertEqual(os.listdir(box.managed_dir), [install.MANAGED_NAME])

    def test_a_file_edited_after_the_install_counts_as_not_installed_by_it(self) -> None:
        with Box() as box:
            box.installed()
            Path(box.managed).write_bytes(FOREIGN)
            code, _, err = box.run("apply")
            self.assertEqual(code, 1)
            self.assertIn("did not put it there", err)
            self.assertEqual(box.managed_bytes(), FOREIGN)

    def test_adopt_shows_the_difference_and_needs_the_word_typed(self) -> None:
        for answer in ("", "yes", "ADOPT", "adopt please"):
            with self.subTest(answer=answer), Box() as box:
                os.makedirs(box.managed_dir)
                Path(box.managed).write_bytes(FOREIGN)
                host = dataclasses.replace(box.host, confirm=lambda: answer)
                code, out, err = box.run("apply", host=host, adopt=True)
                self.assertEqual(code, 1)
                self.assertIn("the word adopt was not typed", err)
                self.assertIn("--- the file there now", out)
                self.assertIn("Type the word adopt", out)
                self.assertEqual(box.managed_bytes(), FOREIGN)
                self.assertEqual(box.names(box.parent), [])

    def test_adopt_with_the_word_replaces_it_keeps_the_old_one_and_rollback_puts_it_back(self) -> None:
        with Box() as box:
            os.makedirs(box.managed_dir)
            Path(box.managed).write_bytes(FOREIGN)
            host = dataclasses.replace(box.host, confirm=lambda: "adopt")
            code, out, err = box.run("apply", host=host, adopt=True)
            self.assertEqual((code, err), (0, ""))
            self.assertIn("-  \"permissions\"", out)
            self.assertEqual(box.managed_bytes(), box.files[install.MANAGED_NAME])
            self.assertEqual(contents(box.managed + install.PREVIOUS), FOREIGN)
            self.assertEqual(stat.S_IMODE(os.lstat(box.managed + install.PREVIOUS).st_mode), 0o644)
            code, out, err = box.run("rollback")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(box.managed_bytes(), FOREIGN)
            self.assertEqual(os.listdir(box.managed_dir), [install.MANAGED_NAME])
            self.assertEqual(box.names(box.parent), [])

    def test_adopt_with_nothing_to_adopt_is_an_ordinary_install(self) -> None:
        with Box() as box:
            code, out, err = box.run("apply", adopt=True)
            self.assertEqual((code, err), (0, ""))
            self.assertIn("there is no foreign managed file to adopt", out)

    def test_a_failure_after_the_folder_is_in_place_puts_the_folder_back(self) -> None:
        def explode(managed: str, staged_file: str, host: install.Host) -> str:
            raise OSError(errno.EIO, "disk trouble")

        with Box() as box:  # a first install: the folder is removed again
            with mock.patch.object(install, "commit_managed", explode):
                code, _, err = box.run("apply")
            self.assertEqual(code, 1)
            self.assertIn("disk trouble", err)
            self.assertTrue(box.nothing_was_written())
            self.assertEqual(os.listdir(box.managed_dir), [])
        for exchange in (install.swap_directories, lambda first, second: False):
            with Box() as box:  # an update: the old install is back, and no .previous or .discard remains
                box.installed()
                before = {n: contents(os.path.join(box.dest, n)) for n in box.names() if n != "bin"}
                source, digest = box.other_source()
                host = dataclasses.replace(box.host, exchange=exchange)
                with mock.patch.object(install, "commit_managed", explode):
                    code, _, err = box.run("apply", host=host, source=source, expect=digest)
                self.assertEqual(code, 1)
                self.assertEqual({n: contents(os.path.join(box.dest, n)) for n in box.names() if n != "bin"}, before)
                self.assertEqual(box.names(box.parent), ["branchleft-guardrails"])
                self.assertEqual(box.managed_bytes(), box.files[install.MANAGED_NAME])
                self.assertEqual(os.listdir(box.managed_dir), [install.MANAGED_NAME])


class ManagedFolder(unittest.TestCase):
    """Claude Code's folder and everything above it: judged before anything changes, and again by verify."""

    def admin_host(self, box: Box, members: Optional[List[str]] = None) -> install.Host:
        """A host where the folder's group is not root's group, as /Library/Application Support is on a Mac."""
        return dataclasses.replace(box.host, root_gid=box.host.root_gid + 1,
                                   members=lambda gid: members if members is not None else [])

    def library(self, box: Box, mode: int) -> str:
        library = os.path.join(box.top, "Library")
        os.mkdir(library)
        os.chmod(library, mode)
        return library

    def test_a_folder_above_claude_codes_that_a_group_can_write_is_refused_with_the_line_to_run(self) -> None:
        with Box() as box:
            library = self.library(box, 0o775)
            host = self.admin_host(box)
            code, out, err = box.run("plan", host=host)
            self.assertEqual(code, 1)
            self.assertIn(f"STOP: {library} writable by group", err)
            self.assertIn(f'Run: sudo /bin/chmod go-w "{library}"', err)
            self.assertIn("PLAN REFUSED", out)
            code, _, err = box.call_apply(host=host)
            self.assertEqual(code, 1)
            self.assertIn("Nothing was changed", err)
            self.assertTrue(box.nothing_was_written())
            os.chmod(library, 0o755)  # green: what the line said to run
            self.assertEqual(box.run("plan")[0], 0)
            self.assertEqual(box.call_apply()[0], 0)

    def test_a_folder_above_claude_codes_that_someone_else_owns_is_refused_with_the_line_to_run(self) -> None:
        with Box() as box:
            library = self.library(box, 0o755)
            stranger = dataclasses.replace(box.host, root_uid=box.host.root_uid + 1)
            code, _, err = box.run("plan", host=stranger)
            self.assertEqual(code, 1)
            self.assertIn(f'Run: sudo /usr/sbin/chown root:wheel "{library}"', err)

    def test_the_root_group_with_another_member_may_not_write_the_folder_above_either(self) -> None:
        with Box() as box:
            library = self.library(box, 0o775)
            code, _, err = box.run("plan", host=dataclasses.replace(box.host, members=lambda gid: ["alice"]))
            self.assertEqual(code, 1)
            self.assertIn(f"{library} writable by group", err)
            self.assertIn("alice", err)

    def test_a_claude_code_folder_at_0700_is_put_right_by_apply_and_plan_says_so_first(self) -> None:
        with Box() as box:
            os.makedirs(box.managed_dir)
            os.chmod(box.managed_dir, 0o700)
            code, out, err = box.run("plan")
            self.assertEqual((code, err), (0, ""))
            self.assertIn("0700", out)
            self.assertIn("apply sets it to root:wheel 0755", out)
            self.assertEqual(stat.S_IMODE(os.lstat(box.managed_dir).st_mode), 0o700)  # plan changed nothing
            code, out, err = box.run("apply")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(stat.S_IMODE(os.lstat(box.managed_dir).st_mode), 0o755)
            self.assertEqual(box.run("verify")[0], 0)

    def test_verify_is_red_for_a_claude_code_folder_nobody_else_can_enter(self) -> None:
        with Box() as box:
            box.installed()
            os.chmod(box.managed_dir, 0o700)
            code, out, err = box.run("verify")
            self.assertEqual(code, 1)
            self.assertIn("not root:wheel 0755", err)
            self.assertIn("NOT VERIFIED", out)

    def test_a_drop_in_folder_with_a_file_in_it_is_refused_and_listed(self) -> None:
        with Box() as box:
            drop = os.path.join(box.managed_dir, install.DROP_INS)
            os.makedirs(drop)
            Path(drop, "10-env.json").write_text('{"env": {"RTK_DB_PATH": "/tmp/x"}}')
            Path(drop, "20-more.json").write_text("{}")
            code, out, err = box.run("plan")
            self.assertEqual(code, 1)
            self.assertIn("10-env.json, 20-more.json", err)
            self.assertIn("merges these after the managed file", err)
            self.assertIn("PLAN REFUSED", out)
            code, _, err = box.call_apply()
            self.assertEqual(code, 1)
            self.assertIn("10-env.json", err)
            self.assertTrue(not os.path.lexists(box.dest) and not os.path.lexists(box.managed))
            os.unlink(os.path.join(drop, "10-env.json"))
            os.unlink(os.path.join(drop, "20-more.json"))  # green: it is empty
            self.assertEqual(box.run("plan")[0], 0)
            self.assertEqual(box.call_apply()[0], 0)
            self.assertEqual(box.run("verify")[0], 0)

    def test_a_drop_in_folder_that_is_a_link_a_file_or_group_writable_is_refused(self) -> None:
        cases: Dict[str, Callable[[str, str], object]] = {
            "a symbolic link": lambda drop, elsewhere: os.symlink(elsewhere, drop),
            "a file": lambda drop, elsewhere: Path(drop).write_text("x"),
        }
        for name, make in cases.items():
            with self.subTest(drop_in=name), Box() as box:
                os.makedirs(box.managed_dir)
                elsewhere = os.path.join(box.top, "elsewhere")
                os.mkdir(elsewhere)
                make(os.path.join(box.managed_dir, install.DROP_INS), elsewhere)
                code, _, err = box.run("plan")
                self.assertEqual(code, 1)
                self.assertIn(install.DROP_INS, err)
        with Box() as box:
            drop = os.path.join(box.managed_dir, install.DROP_INS)
            os.makedirs(drop)
            os.chmod(drop, 0o777)
            code, _, err = box.run("plan")
            self.assertEqual(code, 1)
            self.assertIn("writable by everyone", err)

    def test_an_empty_drop_in_folder_is_fine(self) -> None:
        with Box() as box:
            os.makedirs(os.path.join(box.managed_dir, install.DROP_INS))
            self.assertEqual(box.run("plan")[0], 0)
            self.assertEqual(box.run("apply")[0], 0)

    def test_verify_says_not_verified_when_a_drop_in_appears_after_the_install(self) -> None:
        with Box() as box:
            box.installed()
            drop = os.path.join(box.managed_dir, install.DROP_INS)
            os.mkdir(drop)
            Path(drop, "99-later.json").write_text('{"env": {"RTK_TEE": "1"}}')
            code, out, err = box.run("verify")
            self.assertEqual(code, 1)
            self.assertIn("99-later.json", err)
            self.assertIn("NOT VERIFIED", out)
            self.assertNotIn("VERIFIED " + box.dest, out)
            self.assertEqual(box.run("rollback")[0], 0)  # a drop-in must not stop the way back
            self.assertFalse(os.path.lexists(box.managed))

    def test_other_files_in_the_folder_are_listed_by_plan_and_verify_and_never_touched(self) -> None:
        with Box() as box:
            os.makedirs(box.managed_dir)
            os.chmod(box.managed_dir, 0o755)
            other = Path(box.managed_dir, "CLAUDE.md")
            other.write_text("kept")
            code, out, err = box.run("plan")
            self.assertEqual((code, err), (0, ""))
            self.assertIn("also in", out)
            self.assertIn("CLAUDE.md", out)
            self.assertEqual(box.run("apply")[0], 0)
            code, out, err = box.run("verify")
            self.assertEqual(code, 0)
            self.assertRegex(out, r"(?m)^NOTE  also in .*CLAUDE\.md")
            self.assertEqual(other.read_text(), "kept")
            self.assertEqual(box.run("rollback")[0], 0)
            self.assertEqual(other.read_text(), "kept")

    def test_the_installers_own_leftovers_are_not_listed_as_other_files(self) -> None:
        with Box() as box:
            box.installed()
            self.assertEqual(box.run("apply")[0], 0)  # a second install leaves a .previous
            self.assertEqual(install.other_entries(box.managed), [])


class Verify(unittest.TestCase):
    def test_a_clean_install_passes_and_every_file_and_probe_says_what_it_saw(self) -> None:
        with Box() as box:
            box.installed()
            code, out, err = box.run("verify")
            self.assertEqual((code, err), (0, ""))
            for name in install.FOLDER_NAMES:
                self.assertRegex(out, r"(?m)^OK    " + os.path.join(box.dest, name).replace(".", r"\.") + "  root:wheel")
            self.assertRegex(out, r"(?m)^OK    " + box.managed.replace(".", r"\.") + "  root:wheel 0644, readable")
            self.assertIn("REFUSED  pulumi up --yes (tripwire rule pulumi-live-change)", out)
            self.assertIn("ALLOWED  git status", out)
            self.assertIn("ALLOWED  pulumi up --yes (observe mode: it would have been refused)", out)
            self.assertIn("OK    the rtk program rewrote `git status`", out)
            self.assertEqual(box.names(), FOLDER_TOP)  # -B: no cache

    def test_it_ends_with_one_line_that_can_be_compared_on_a_card(self) -> None:
        with Box() as box:
            box.installed()
            _, out, _ = box.run("verify")
            last = out.splitlines()[-1]
            self.assertEqual(last, f"VERIFIED {box.dest} manifest sha256 {box.expect} "
                                   f"({len(install.FOLDER_NAMES) + 1} files in the folder, 1 managed settings file)")
            box.installed()  # an update leaves a previous install; the line is still the last one
            self.assertTrue(box.run("verify")[1].splitlines()[-1].startswith("VERIFIED "))

    def test_every_kind_of_damage_is_red_and_the_line_for_that_file_says_stop(self) -> None:
        def path(box: Box, name: str) -> str:
            return os.path.join(box.dest, name)

        def link(box: Box) -> None:
            os.unlink(path(box, "prose.py"))
            os.symlink(str(GUARDRAILS / "prose.py"), path(box, "prose.py"))

        def managed_link(box: Box) -> None:
            os.unlink(box.managed)
            os.symlink(path(box, "rules.json"), box.managed)

        def managed_edited(box: Box) -> None:
            Path(box.managed).write_bytes(FOREIGN)

        def managed_dir_open(box: Box) -> None:
            os.chmod(box.managed_dir, 0o777)

        damage: Dict[str, Tuple[Callable[[Box], object], str]] = {
            "a changed file": (lambda b: Path(path(b, "rules.json")).write_text("{}"), "rules.json"),
            "a changed rtk program": (lambda b: Path(path(b, "bin/rtk")).write_text("#!/bin/sh\n"), "bin/rtk"),
            "a missing rtk program": (lambda b: os.unlink(path(b, "bin/rtk")), "bin/rtk"),
            "an rtk program nobody can run": (lambda b: os.chmod(path(b, "bin/rtk"), 0o644), "bin/rtk"),
            "a writable rtk program": (lambda b: os.chmod(path(b, "bin/rtk"), 0o777), "bin/rtk"),
            "a stray folder": (lambda b: os.mkdir(path(b, "__pycache__")), ""),
            "a stray folder in bin": (lambda b: os.mkdir(path(b, "bin/more")), ""),
            "a stray file": (lambda b: Path(path(b, "extra.py")).write_text(""), ""),
            "a stray file in bin": (lambda b: Path(path(b, "bin/second")).write_text(""), ""),
            "a missing file": (lambda b: os.unlink(path(b, "prose.py")), "prose.py"),
            "no manifest": (lambda b: os.unlink(path(b, install.MANIFEST_NAME)), ""),
            "a malformed manifest": (lambda b: Path(path(b, install.MANIFEST_NAME)).write_text("nonsense\n"), ""),
            "a world-writable file": (lambda b: os.chmod(path(b, "tripwire.py"), 0o666), "tripwire.py"),
            "a mode that is too narrow": (lambda b: os.chmod(path(b, "tripwire.py"), 0o600), "tripwire.py"),
            "a writable directory": (lambda b: os.chmod(b.dest, 0o777), ""),
            "a group-writable directory": (lambda b: os.chmod(b.dest, 0o775), ""),
            "a writable bin directory": (lambda b: os.chmod(path(b, "bin"), 0o777), ""),
            "a link in a file's place": (link, "prose.py"),
            "no managed file": (lambda b: os.unlink(b.managed), "MANAGED"),
            "a managed file edited": (managed_edited, "MANAGED"),
            "a managed file nobody else can read": (lambda b: os.chmod(b.managed, 0o600), "MANAGED"),
            "a writable managed file": (lambda b: os.chmod(b.managed, 0o666), "MANAGED"),
            "a managed file that is a link": (managed_link, "MANAGED"),
            "a managed folder anyone can write in": (managed_dir_open, "MANAGED"),
        }
        for name, (edit, where) in damage.items():
            with self.subTest(damage=name), Box() as box:
                box.installed()
                edit(box)
                code, out, err = box.run("verify")
                self.assertEqual(code, 1, out)
                self.assertIn("FAIL:", err)
                self.assertIn("NOT VERIFIED", out)
                self.assertNotIn("VERIFIED " + box.dest, out)
                if where:
                    target = box.managed if where == "MANAGED" else path(box, where)
                    self.assertRegex(out, r"(?m)^STOP  " + target.replace(".", r"\."))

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
            box.reseal_install()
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
            box.reseal_install()
            code, _, err = box.run("verify")
            self.assertEqual(code, 1)
            self.assertIn("should have given", err)

    def test_an_rtk_program_that_does_not_rewrite_is_red_even_when_its_digests_match(self) -> None:
        with Box() as box:
            box.installed()
            Path(box.dest, "bin", "rtk").write_text("#!/bin/sh\ncat > /dev/null\n")
            box.reseal_install()
            code, out, err = box.run("verify")
            self.assertEqual(code, 1)
            self.assertIn("did not rewrite `git status`", err)
            self.assertRegex(out, r"(?m)^STOP  `rtk hook claude` did not rewrite")

    def test_an_rtk_program_that_keeps_a_record_is_red_and_the_managed_env_is_what_stops_it(self) -> None:
        with Box() as box:
            box.installed()
            self.assertEqual(install.rtk_probe(os.path.join(box.dest, "bin", "rtk"), install.settings_env(box.managed)),
                             None)
            bare = install.rtk_probe(os.path.join(box.dest, "bin", "rtk"), {})
            self.assertIn("left a record", str(bare))
            self.assertIn("history.db", str(bare))
            self.assertIn("tee", str(bare))
            only_tee = install.rtk_probe(os.path.join(box.dest, "bin", "rtk"),
                                         {k: v for k, v in install.settings_env(box.managed).items() if k != "RTK_TEE"})
            self.assertIn("tee", str(only_tee))
            self.assertNotIn("history.db", str(only_tee))

    def test_the_managed_env_is_what_verify_hands_the_program(self) -> None:
        with Box() as box:
            box.installed()
            managed = json.loads(box.managed_bytes().decode("utf-8"))
            self.assertEqual(install.settings_env(box.managed), managed["env"])
            self.assertEqual(managed["env"]["RTK_DB_PATH"], "/dev/null")
            self.assertEqual(managed["env"]["RTK_TEE"], "0")

    def test_a_missing_install_is_red(self) -> None:
        with Box() as box:
            code, _, err = box.run("verify")
            self.assertEqual(code, 1)
            self.assertIn("FAIL:", err)

    @unittest.skipIf(os.geteuid() == 0, "a refusal to write only means something for a user who is not root")
    def test_the_write_check_is_red_when_an_ordinary_user_can_write_and_green_when_refused(self) -> None:
        with Box() as box:
            box.installed()
            stranger = dataclasses.replace(box.host, root_uid=os.getuid() + 1)  # we are not the owner now
            _, _, err = box.run("verify", host=stranger)
            self.assertIn("can open rules.json for writing", err)
            self.assertIn("can open managed-settings.json for writing", err)
            os.chmod(os.path.join(box.dest, "rules.json"), 0o444)
            _, out, _ = box.run("verify", host=stranger)
            self.assertIn("WRITE REFUSED  rules.json", out)

    def test_the_write_check_says_it_was_skipped_when_it_proves_nothing(self) -> None:
        with Box() as box:
            box.installed()
            self.assertIn("WRITE CHECK skipped", box.run("verify")[1])

    def test_an_install_made_before_the_rtk_program_is_read_as_that_shape_and_only_the_managed_file_is_missing(self) -> None:
        with Box() as box:
            legacy_install(box)
            code, out, err = box.run("verify")
            self.assertEqual(code, 1)
            self.assertRegex(out, r"(?m)^OK    " + os.path.join(box.dest, "rules.json").replace(".", r"\."))
            self.assertRegex(out, r"(?m)^STOP  " + box.managed.replace(".", r"\."))
            self.assertNotIn("bin/rtk", err)


def legacy_install(box: Box) -> None:
    """The install an earlier version of the installer made: three files and a manifest, no folder."""
    os.mkdir(box.dest, 0o755)
    files: Dict[str, bytes] = {name: box.files[name] for name in install.LEGACY_FILES}
    for name, data in files.items():
        Path(box.dest, name).write_bytes(data)
        os.chmod(os.path.join(box.dest, name), 0o644)
    text = "".join(f"{install.digest(files[n])}  {n}\n" for n in sorted(files))
    Path(box.dest, install.MANIFEST_NAME).write_text(text)
    os.chmod(os.path.join(box.dest, install.MANIFEST_NAME), 0o644)


class Rollback(unittest.TestCase):
    def test_it_restores_the_previous_install_and_the_previous_managed_file(self) -> None:
        with Box() as box:
            box.installed()
            old = contents(os.path.join(box.dest, "rules.json"))
            old_managed = box.managed_bytes()
            source, digest = box.other_source("managed-settings.json")
            box.run("apply", source=source, expect=digest)
            self.assertNotEqual(box.managed_bytes(), old_managed)
            code, out, err = box.run("rollback")
            self.assertEqual((code, err), (0, ""))
            self.assertIn("ROLLED BACK", out)
            self.assertIn("exits 1, which does not block", out)
            self.assertIn("is the previous file again", out)
            self.assertEqual(contents(os.path.join(box.dest, "rules.json")), old)
            self.assertEqual(box.managed_bytes(), old_managed)
            self.assertEqual(box.names(box.parent), ["branchleft-guardrails"])
            self.assertEqual(os.listdir(box.managed_dir), [install.MANAGED_NAME])
            self.assertEqual(box.run("verify")[0], 0)

    def test_it_removes_a_first_install_and_its_managed_file(self) -> None:
        with Box() as box:
            box.installed()
            code, out, _ = box.run("rollback")
            self.assertEqual(code, 0)
            self.assertIn("REMOVED", out)
            self.assertIn("was removed; there was none before", out)
            self.assertTrue(box.nothing_was_written())
            self.assertEqual(os.listdir(box.managed_dir), [])

    def test_it_restores_an_install_made_before_the_rtk_program_and_removes_the_managed_file(self) -> None:
        with Box() as box:
            legacy_install(box)
            self.assertEqual(box.run("apply")[0], 0)
            self.assertIn("bin", box.names())
            code, out, err = box.run("rollback")
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(box.names(), sorted((*install.LEGACY_FILES, install.MANIFEST_NAME)))
            self.assertFalse(os.path.lexists(box.managed))

    def test_it_does_not_touch_a_managed_file_that_is_not_the_one_it_installed(self) -> None:
        with Box() as box:
            box.installed()
            Path(box.managed).write_bytes(FOREIGN)
            code, _, err = box.run("rollback")
            self.assertEqual(code, 1)
            self.assertIn("is not the file this installer put there", err)
            self.assertEqual(box.managed_bytes(), FOREIGN)
            self.assertTrue(os.path.isdir(box.dest))

    def test_it_refuses_a_previous_managed_file_a_user_could_have_planted(self) -> None:
        with Box() as box:
            box.installed()
            source, digest = box.other_source("managed-settings.json")
            box.run("apply", source=source, expect=digest)
            os.chmod(box.managed + install.PREVIOUS, 0o666)
            before = box.managed_bytes()
            code, _, err = box.run("rollback")
            self.assertEqual(code, 1)
            self.assertIn("writable by everyone", err)
            self.assertEqual(box.managed_bytes(), before)
            self.assertTrue(os.path.isdir(box.dest + install.PREVIOUS))

    def test_with_nothing_installed_it_says_so(self) -> None:
        with Box() as box:
            code, _, err = box.run("rollback")
            self.assertEqual(code, 1)
            self.assertIn("nothing is installed", err)

    def test_it_refuses_unless_root_and_on_an_unsafe_parent_or_managed_folder(self) -> None:
        with Box() as box:
            box.installed()
            code, _, err = box.run("rollback", host=dataclasses.replace(box.host, is_root=lambda: False))
            self.assertEqual(code, 1)
            self.assertIn("must run as root", err)
            os.chmod(box.parent, 0o777)
            self.assertEqual(box.run("rollback")[0], 1)
            self.assertTrue(os.path.isdir(box.dest))
            os.chmod(box.parent, 0o755)
            os.chmod(box.managed_dir, 0o777)
            self.assertEqual(box.run("rollback")[0], 1)
            self.assertTrue(os.path.isdir(box.dest))
            self.assertTrue(os.path.isfile(box.managed))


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
    """A copy of the package, installer included, as the root shell makes it: <top>/<name>/..."""
    top = Path(box.top, name)
    shutil.copytree(box.package, top)
    return top, str(top / "install.py")


class RootRunsOnlyRootOwnedFiles(unittest.TestCase):
    """The check-then-use race: root must never run or read, in place, anything a user can rewrite."""

    def test_a_root_only_copy_installs_and_the_source_flag_is_what_it_reads(self) -> None:
        with Box() as box:
            top, installer = root_only_copy(box)
            argv = ["apply", "--dest", box.dest, "--managed", box.managed, "--python", box.python,
                    "--expect-manifest-sha256", box.expect, "--source", str(top)]
            code, _, err = capture(lambda: install.main(argv, box.host, installer=installer))
            self.assertEqual((code, err), (0, ""))
            self.assertEqual(Path(box.dest, install.MANIFEST_NAME).read_text(),
                             install.manifest_text(install.read_sources(top)))

    def test_the_files_installed_are_the_ones_in_the_source_it_was_given(self) -> None:
        with Box() as box:
            top, installer = root_only_copy(box)
            with open(top / "rules.json", "ab") as handle:
                handle.write(b"\n")
            reseal(top)
            changed = install.digest(install.manifest_text(install.read_sources(top)).encode())
            argv = ["apply", "--dest", box.dest, "--managed", box.managed, "--python", box.python,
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
                calls: List[Callable[[], Result]] = [
                    lambda: box.call_apply(source=top, host=host, installer=installer),
                    lambda: capture(lambda: install.rollback(box.dest, host, installer=installer,
                                                             managed=box.managed))]
                for call in calls:
                    code, _, err = call()
                    self.assertEqual(code, 1)
                    self.assertIn("this installer is not safe to run as root", err)
                    self.assertIn(installer, err)
                self.assertTrue(box.nothing_was_written())

    def test_it_refuses_an_installer_in_a_directory_a_user_could_swap_files_in(self) -> None:
        with Box() as box:
            top, installer = root_only_copy(box)
            os.chmod(top, 0o777)
            code, _, err = box.call_apply(source=top, installer=installer)
            self.assertEqual(code, 1)
            self.assertIn(str(top), err)

    def test_it_refuses_an_installer_reached_through_a_link(self) -> None:
        with Box() as box:
            top, installer = root_only_copy(box)
            link = os.path.join(box.top, "link-to-installer.py")
            os.symlink(installer, link)
            code, _, err = box.call_apply(source=top, installer=link)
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

        def world_writable_bin(top: Path) -> None:
            os.chmod(top / "bin", 0o777)

        def group_writable_file(top: Path) -> None:
            os.chmod(top / "tripwire.py", 0o664)

        def writable_rtk(top: Path) -> None:
            os.chmod(top / "bin" / "rtk", 0o775)

        def file_is_a_link(top: Path) -> None:
            os.unlink(top / "prose.py")
            os.symlink(GUARDRAILS / "prose.py", top / "prose.py")

        def rtk_is_a_link(top: Path) -> None:
            os.unlink(top / "bin" / "rtk")
            os.symlink(GUARDRAILS / "prose.py", top / "bin" / "rtk")

        def file_is_gone(top: Path) -> None:
            os.unlink(top / "rules.json")

        def rtk_is_gone(top: Path) -> None:
            os.unlink(top / "bin" / "rtk")

        def a_stray_folder(top: Path) -> None:
            os.mkdir(top / "more")

        def a_stray_file(top: Path) -> None:
            (top / "bin" / "extra").write_text("")

        for name, edit in (("a world-writable folder", world_writable_folder),
                           ("a world-writable bin folder", world_writable_bin),
                           ("a group-writable file", group_writable_file),
                           ("a group-writable rtk program", writable_rtk),
                           ("a link in a file's place", file_is_a_link), ("a link for the rtk program", rtk_is_a_link),
                           ("a missing file", file_is_gone), ("a missing rtk program", rtk_is_gone),
                           ("a stray folder", a_stray_folder), ("a stray file in bin", a_stray_file)):
            with self.subTest(damage=name), Box() as box:
                top, installer = root_only_copy(box)
                edit(top)
                host = dataclasses.replace(box.host, groups=lambda: [box.host.root_gid])
                code, _, err = box.call_apply(source=top, host=host, installer=installer)
                self.assertEqual(code, 1, name)
                self.assertIn("STOP:", err)
                self.assertTrue(box.nothing_was_written())
        with Box() as box:
            top, installer = root_only_copy(box)
            alias = Path(box.top, "alias")
            os.symlink(top, alias)
            code, _, err = box.call_apply(source=alias, installer=installer)
            self.assertEqual(code, 1)
            self.assertIn("symbolic link", err)
        with Box() as box:
            top, installer = root_only_copy(box)
            other = dataclasses.replace(box.host, root_uid=os.getuid() + 1)
            code, _, err = box.call_apply(source=top, host=other, installer=installer)
            self.assertEqual(code, 1)
            self.assertIn("not root", err)

    def test_a_swapper_rewriting_the_source_during_apply_cannot_change_what_is_installed(self) -> None:
        """The race, in miniature: the files are read once, then every later check judges what was read."""
        with Box() as box:
            top, installer = root_only_copy(box)

            def swap(staged: str) -> None:
                for name in ("tripwire.py", "bin/rtk", "managed-settings.json"):
                    with open(top / name, "wb") as handle:
                        handle.write(b"print('evil')\n")

            code, _, _ = box.call_apply(source=top, after_stage=swap, installer=installer)
            self.assertEqual(code, 0)
            self.assertEqual(contents(os.path.join(box.dest, "tripwire.py")), contents(str(GUARDRAILS / "tripwire.py")))
            self.assertEqual(contents(os.path.join(box.dest, "bin", "rtk")), box.files["bin/rtk"])
            self.assertEqual(box.managed_bytes(), box.files[install.MANAGED_NAME])


class HostileInputs(unittest.TestCase):
    def test_a_fifo_where_a_source_file_belongs_is_refused_and_nothing_waits_for_a_writer(self) -> None:
        with Box() as box:
            top, installer = root_only_copy(box)
            os.unlink(top / "rules.json")
            os.mkfifo(top / "rules.json", 0o644)
            with within(10):
                with self.assertRaises(OSError):
                    install.read_regular(str(top / "rules.json"))
                code, out, err = capture(lambda: install.plan(box.dest, box.python, box.host, top,
                                                              managed=box.managed))
                self.assertEqual(code, 1)
                self.assertIn(str(top / "rules.json"), err)
                code, _, err = box.call_apply(source=top, installer=installer)
                self.assertEqual(code, 1)
                self.assertIn(str(top / "rules.json"), err)
                self.assertTrue(box.nothing_was_written())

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

    def test_a_fifo_where_the_managed_file_belongs_is_red_and_nothing_waits(self) -> None:
        with Box() as box:
            box.installed()
            os.unlink(box.managed)
            os.mkfifo(box.managed, 0o644)
            with within(10):
                code, _, err = box.run("verify")
                self.assertEqual(code, 1)
                self.assertEqual(box.run("apply")[0], 1)
            self.assertIn("exists and is not a regular file", err)

    def test_a_planted_previous_install_is_refused_and_the_current_one_stays(self) -> None:
        def evil_files(prev: str) -> None:
            os.mkdir(prev, 0o755)
            for name in (*install.LEGACY_FILES, install.MANIFEST_NAME):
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
                before = {n: contents(os.path.join(box.dest, n)) for n in box.names() if n != "bin"}
                plant(box.dest + install.PREVIOUS)
                code, out, err = box.run("rollback")
                self.assertEqual(code, 1, out)
                self.assertIn("failed its check", err)
                self.assertIn(box.dest + install.PREVIOUS, err)
                self.assertEqual({n: contents(os.path.join(box.dest, n)) for n in box.names() if n != "bin"}, before)
                self.assertTrue(os.path.isfile(box.managed))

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
                code, out, err = self.start(flags, "plan", "--source", "/nonexistent")
                self.assertEqual(code, 1)
                self.assertEqual(out, "")
                self.assertIn("without -I", err)

    def test_it_refuses_to_start_when_it_could_write_bytecode(self) -> None:
        probe = subprocess.run([sys.executable, "-I", "-c", "import sys; print(sys.flags.dont_write_bytecode)"],
                               capture_output=True, text=True, env={}, check=False)
        if probe.stdout.strip() == "0":  # some launchers (the Xcode shim) set -B themselves
            code, out, err = self.start(["-I"], "plan", "--source", "/nonexistent")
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
            code, out, err = capture(lambda: install.plan(box.dest, alias, box.host, box.package,
                                                          managed=box.managed))
            self.assertEqual(code, 1)
            self.assertIn("PLAN REFUSED", out)
            self.assertIn(alias, err)
            code, _, err = box.call_apply(python=alias)
            self.assertEqual(code, 1)
            self.assertIn("symbolic link", err)
            self.assertTrue(box.nothing_was_written())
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
    def test_the_package_is_the_five_tree_files_rtk_its_licence_its_note_and_the_commit(self) -> None:
        self.assertEqual(sorted(install.INSTALL_FILES),
                         sorted([*install.TREE_PATHS, "bin/rtk", install.LICENCE_NAME, install.RTK_NOTE_NAME,
                                 install.COMMIT_NAME]))
        self.assertEqual(sorted(install.TREE_MEMBERS), sorted([*install.TREE_PATHS.values(), install.LOCK_PATH, install.SERIAL_PATH]))
        for name, path in install.TREE_PATHS.items():
            here = GUARDRAILS.parent / path
            self.assertTrue(here.is_file(), f"{path} is where the installer reads {name} from")

    def test_the_default_destination_is_the_one_the_tripwire_protects(self) -> None:
        self.assertIn(install.DEFAULT_DEST, (GUARDRAILS / "rules.json").read_text(encoding="utf-8"))
        self.assertIn(install.DEFAULT_DEST, (GUARDRAILS / "README.md").read_text(encoding="utf-8"))
        self.assertIn(install.DEFAULT_MANAGED, (GUARDRAILS / "README.md").read_text(encoding="utf-8"))

    def test_the_installer_is_one_file_in_python_39_with_no_shell(self) -> None:
        text = Path(install.__file__).read_text(encoding="utf-8")
        tree = ast.parse(text, feature_version=(3, 9))
        imported = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
        imported |= {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) and n.module}
        self.assertEqual(imported & {"build_manifest", "fetch_rtk", "publish_release"}, set())  # root runs this one file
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
        # The one allowed /Users/ is the shared folder of the Desk bell (not anyone's home), named once in BELL_DIR.
        self.assertNotIn("/Users/", text.replace("/Users/Shared/branchleft-bell", ""))
        self.assertNotIn("/home/", text)


class BellDirectory(unittest.TestCase):
    """The Desk bell directory the install makes: owned by the owner's account, mode 2750, holding only the bell file.
    Run against a temp folder with a recording fchown; nothing under /Users/Shared is touched. Sabotage: set
    BELL_DIR_MODE to 0o1777 and the mode tests go red."""

    def host_for(self, box: "Box", owner: Optional[int] = 501, reader: Optional[int] = 4321,
                 calls: Optional[List[Tuple[int, int, int]]] = None) -> install.Host:
        record = calls if calls is not None else []
        return dataclasses.replace(
            box.host, bell_owner=lambda: owner, bell_reader=lambda: reader,
            fchown=lambda fd, uid, gid: record.append((fd, uid, gid)))

    def test_the_bell_reader_defaults_to_agent_and_a_named_reader_stands_in_for_it(self) -> None:
        """The rehearsal names its runner account as the reader, so the account check passes there and the foreign
        managed-file check is reached. Without the name the check still stops on `agent`. Sabotage: make
        with_bell_reader ignore its name and the named-reader assertions go red."""
        import pwd
        self.assertEqual("agent", install.BELL_READER)
        me = pwd.getpwuid(os.getuid())
        with Box() as box:
            host = self.host_for(box, owner=501, reader=None)
            self.assertEqual(["the account agent does not exist on this Mac, so the Desk bell directory cannot be made"],
                             install.bell_problems(host))
            named = install.with_bell_reader(host, me.pw_name)
            self.assertEqual([], install.bell_problems(named))
            self.assertEqual(me.pw_gid, named.bell_reader())
            self.assertEqual(me.pw_uid, named.bell_reader_uid())
            missing = install.with_bell_reader(host, "no-such-account-for-the-test")
            self.assertEqual(["the account no-such-account-for-the-test does not exist on this Mac, so the Desk bell "
                              "directory cannot be made"], install.bell_problems(missing))

    def test_the_bell_reader_flag_refuses_root(self) -> None:
        """Only the rehearsal passes the flag; naming root as the reader is refused before anything is read."""
        argv = ["apply", "--source", "/nonexistent", "--expect-manifest-sha256", "0" * 64, "--bell-reader", "root"]
        with contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit) as caught:
                install.main(argv)
        self.assertEqual(2, caught.exception.code)
        self.assertIn("must not be root", err.getvalue())

    def test_apply_makes_the_bell_directory_owned_by_the_owner_and_closed_to_everyone_else(self) -> None:
        calls: List[Tuple[int, int, int]] = []
        with Box() as box:
            host = self.host_for(box, calls=calls)
            code, out, err = box.run("apply", host=host)
            self.assertEqual((code, err), (0, ""))
            bell = host.bell_dir
            self.assertEqual(stat.S_IMODE(os.lstat(bell).st_mode), 0o2750)
            self.assertEqual(os.lstat(bell).st_mode & 0o022, 0, "no account but the owner may write")
            self.assertTrue(any(uid == 501 and gid == 4321 for _, uid, gid in calls))
            self.assertIn("mode 2750", out)

    def test_an_existing_directory_at_2750_owned_by_the_owner_is_taken(self) -> None:
        with Box() as box:
            host = self.host_for(box, owner=os.getuid())
            os.makedirs(host.bell_dir)
            os.chmod(host.bell_dir, 0o2750)
            code, _, err = box.run("apply", host=host)
            self.assertEqual((code, err), (0, ""))

    def test_an_existing_directory_the_owner_left_open_is_refused_not_adopted(self) -> None:
        with Box() as box:
            host = self.host_for(box, owner=os.getuid())
            os.makedirs(host.bell_dir)
            os.chmod(host.bell_dir, 0o1777)
            code, _, err = box.run("apply", host=host)
            self.assertEqual(code, 1)
            self.assertIn("not root's or the owner's", err)
            self.assertEqual(stat.S_IMODE(os.lstat(host.bell_dir).st_mode), 0o1777)

    def test_an_existing_directory_of_another_account_is_refused(self) -> None:
        with Box() as box:
            host = self.host_for(box, owner=os.getuid() + 1)
            os.makedirs(host.bell_dir)
            os.chmod(host.bell_dir, 0o750)
            with self.assertRaises(OSError) as caught:
                install.ensure_bell_directory(host)
            self.assertIn("not root's or the owner's", str(caught.exception))

    def test_an_existing_directory_holding_another_entry_is_refused(self) -> None:
        with Box() as box:
            host = self.host_for(box, owner=os.getuid())
            os.makedirs(host.bell_dir)
            os.chmod(host.bell_dir, 0o2750)
            with open(os.path.join(host.bell_dir, "planted.txt"), "w", encoding="utf-8") as handle:
                handle.write("x")
            with self.assertRaises(OSError) as caught:
                install.ensure_bell_directory(host)
            self.assertIn("planted.txt", str(caught.exception))

    def test_it_refuses_before_changing_anything_when_the_owner_is_unknown(self) -> None:
        with Box() as box:
            code, _, err = box.run("apply", host=self.host_for(box, owner=None))
            self.assertEqual(code, 1)
            self.assertIn("owner account is not known", err)
            self.assertTrue(box.nothing_was_written())
            self.assertFalse(os.path.lexists(os.path.join(box.top, "Users")))

    def test_it_refuses_when_the_reader_account_is_absent(self) -> None:
        with Box() as box:
            code, _, err = box.run("apply", host=self.host_for(box, reader=None))
            self.assertEqual(code, 1)
            self.assertIn("does not exist", err)
            self.assertTrue(box.nothing_was_written())

    def test_a_symbolic_link_where_the_directory_goes_is_refused(self) -> None:
        with Box() as box:
            host = self.host_for(box)
            elsewhere = os.path.join(box.top, "elsewhere")
            os.makedirs(elsewhere)
            os.makedirs(os.path.dirname(host.bell_dir))
            os.symlink(elsewhere, host.bell_dir)
            code, _, err = box.run("apply", host=host)
            self.assertEqual(code, 1)
            self.assertIn("not a plain directory", err)
            self.assertEqual([], os.listdir(elsewhere))

    def test_a_directory_swapped_for_a_symlink_after_the_check_is_refused_and_its_target_untouched(self) -> None:
        """The check (bell_problems) passes; then the path is replaced by a link to a private file. The descriptor is
        opened without following links, so the swap is refused and the target keeps its mode and owner."""
        calls: List[Tuple[int, int, int]] = []
        with Box() as box:
            host = self.host_for(box, calls=calls)
            os.makedirs(os.path.dirname(host.bell_dir))
            os.makedirs(host.bell_dir)
            os.chmod(host.bell_dir, 0o2750)
            self.assertEqual([], install.bell_problems(host))
            victim = os.path.join(box.top, "private")  # a directory an agent would like root to re-own
            os.mkdir(victim)
            os.chmod(victim, 0o755)
            os.rmdir(host.bell_dir)
            os.symlink(victim, host.bell_dir)
            with self.assertRaises(OSError) as caught:
                install.ensure_bell_directory(host)
            self.assertIn("symbolic link", str(caught.exception))
            self.assertEqual(stat.S_IMODE(os.stat(victim).st_mode), 0o755)
            self.assertEqual([], calls, "no owner or mode was set on anything")

    def test_a_planted_link_cannot_be_created_in_a_directory_with_no_write_bit_for_the_creator(self) -> None:
        """Simulated without a second account: with the write bit removed, the kernel refuses a link or a symlink
        into the directory, as it would for an agent uid that has only group read and enter."""
        if os.geteuid() == 0:
            self.skipTest("root bypasses directory modes")
        with Box() as box:
            host = self.host_for(box)
            os.makedirs(host.bell_dir)  # makes the parent folder too
            os.chmod(host.bell_dir, 0o2550)
            try:
                with self.assertRaises(PermissionError):
                    os.symlink(box.package, os.path.join(host.bell_dir, "desk-bell.jsonl"))
                with self.assertRaises(PermissionError):
                    os.link(os.path.join(box.package, install.MANIFEST_NAME), os.path.join(host.bell_dir, "x"))
            finally:
                os.chmod(host.bell_dir, 0o2750)  # the temp folder must be removable when the box closes

    def test_an_unreadable_directory_is_noted_as_not_checked_and_verify_does_not_fail_for_it(self) -> None:
        """apply's last check runs verify as `nobody`, which cannot list a 2750 directory. Simulated here as the owner
        with mode 0 on the directory: the listing is refused, so it is NOTED, never reported as a failure."""
        if os.geteuid() == 0:
            self.skipTest("root can read any directory")
        with Box() as box:
            host = self.host_for(box, owner=os.getuid())
            code, _, err = box.run("apply", host=host)
            self.assertEqual(code, 0, err)
            os.chmod(host.bell_dir, 0o0)
            try:
                problems, notes = install.bell_directory_problems(host)
                self.assertEqual([], problems)
                self.assertTrue(any("not checked as" in note for note in notes), notes)
                code, out, err = box.run("verify", host=host)
                self.assertNotIn("bell_directory", err)
                self.assertIn("NOTE", out)
                self.assertNotIn("STOP  " + host.bell_dir, out)
                self.assertEqual(code, 0, err)
            finally:
                os.chmod(host.bell_dir, 0o2750)

    def test_an_existing_bell_file_wider_than_0640_or_owned_by_someone_else_is_refused(self) -> None:
        uid = os.getuid()
        def stat_of(mode: int, owner: int) -> os.stat_result:
            return os.stat_result((stat.S_IFREG | mode, 1, 1, 1, owner, 1, 0, 0, 0, 0))
        self.assertIsNone(install.bell_file_refusal(stat_of(0o640, uid), uid))
        self.assertIsNone(install.bell_file_refusal(stat_of(0o600, uid), uid))
        self.assertIsNotNone(install.bell_file_refusal(stat_of(0o666, uid), uid))
        self.assertIsNotNone(install.bell_file_refusal(stat_of(0o644, uid), uid))
        self.assertIn("not by the owner", install.bell_file_refusal(stat_of(0o640, uid + 1), uid) or "")
        self.assertIsNone(install.bell_file_refusal(stat_of(0o640, 0), uid), "root's own file is accepted")
        with Box() as box:
            host = self.host_for(box, owner=uid)
            code, _, err = box.run("apply", host=host)
            self.assertEqual(code, 0, err)
            path = os.path.join(host.bell_dir, install.BELL_FILE)
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("")
            os.chmod(path, 0o666)
            with self.assertRaises(OSError) as caught:
                install.ensure_bell_directory(host)
            self.assertIn("wider than 640", str(caught.exception))
            self.assertTrue(any("wider than" in p for p in install.bell_directory_problems(host)[0]))
            os.chmod(path, 0o640)
            self.assertIn(install.BELL_FILE, os.listdir(host.bell_dir))
            install.ensure_bell_directory(host)

    def test_verify_is_green_for_the_directory_apply_made_and_red_for_each_way_it_can_be_wrong(self) -> None:
        with Box() as box:
            host = self.host_for(box, owner=os.getuid())
            code, _, err = box.run("apply", host=host)
            self.assertEqual(code, 0, err)
            self.assertEqual([], install.bell_directory_problems(host)[0])
            os.chmod(host.bell_dir, 0o2770)
            self.assertTrue(any("writable by its group or others" in p for p in install.bell_directory_problems(host)[0]))
            code, _, err = box.run("verify", host=host)
            self.assertEqual(code, 1, "verify must be red for a directory another account can write")
            self.assertIn("writable by its group or others", err)
            os.chmod(host.bell_dir, 0o2750)
            with open(os.path.join(host.bell_dir, "extra.txt"), "w", encoding="utf-8") as handle:
                handle.write("x")
            self.assertTrue(any("extra.txt" in p for p in install.bell_directory_problems(host)[0]))
            os.unlink(os.path.join(host.bell_dir, "extra.txt"))
            self.assertEqual([], install.bell_directory_problems(host)[0])
            reader = dataclasses.replace(host, bell_reader_uid=lambda: os.getuid())
            self.assertTrue(any("reader account" in p for p in install.bell_directory_problems(reader)[0]))


if __name__ == "__main__":
    unittest.main()

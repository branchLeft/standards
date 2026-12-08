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
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import TracebackType
from typing import Callable, Dict, List, Optional, Tuple, Type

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

    def test_it_follows_a_link_to_the_real_interpreter_and_records_the_real_path(self) -> None:
        with Box() as box:
            alias = os.path.join(box.top, "alias")
            os.symlink(box.python, alias)
            real, problems, _ = install.interpreter_report(alias, box.host)
            self.assertEqual((real, problems), (os.path.realpath(box.python), []))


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

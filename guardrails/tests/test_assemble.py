"""Tests for `assemble`: the package is built on the owner's Mac from one commit's tree, and rtk is
fetched there and checked against the pin. Nothing here uses the network, sudo, or a path outside a
temp directory; the current user stands in for root through install.fake_root."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from unittest import mock

GUARDRAILS = Path(__file__).resolve().parent.parent
REPO = GUARDRAILS.parent
sys.path.insert(0, str(GUARDRAILS / "install"))
sys.path.insert(0, str(GUARDRAILS / "tests"))
import install  # noqa: E402
import make_archive  # noqa: E402

PROGRAM = install.STUB_RTK.encode("utf-8")
LICENCE = b"                                 Apache License\n                           Version 2.0, January 2004\n"
SHA = "a" * 40
OLDER, NEWER = 1_700_000_000, 1_700_100_000  # file times
SERIAL, SERIAL_NEWER = 5, 6
Result = Tuple[int, str, str]


def capture(call: Callable[[], int]) -> Result:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = call()
    return code, out.getvalue(), err.getvalue()


def tarball(members: List[Tuple[str, bytes, Optional[bytes]]]) -> bytes:
    """A gzip tar of (name, data, link target) members; a link target makes the member a symbolic link."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data, link in members:
            info = tarfile.TarInfo(name)
            info.mode = 0o755
            if link is not None:
                info.type = tarfile.SYMTYPE
                info.linkname = link.decode()
                archive.addfile(info)
            elif name.endswith("/"):
                info.type = tarfile.DIRTYPE
                archive.addfile(info)
            else:
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def lock_for(data: bytes, **changes: str) -> Dict[str, str]:
    lock = {"version": "0.44.2", "repository": "rtk-ai/rtk", "licence": "Apache-2.0",
            "asset": "rtk-aarch64-apple-darwin.tar.gz",
            "url": "https://github.com/rtk-ai/rtk/releases/download/v0.44.2/rtk-aarch64-apple-darwin.tar.gz",
            "licence_sha256": hashlib.sha256(LICENCE).hexdigest(),
            "sha256": hashlib.sha256(data).hexdigest()}
    lock.update(changes)
    return lock


LICENCE_URL = "https://raw.githubusercontent.com/rtk-ai/rtk/v0.44.2/LICENSE"


class Net:
    """A stand-in for the network: addresses to bodies; anything else cannot be fetched."""

    def __init__(self, pages: Dict[str, bytes]) -> None:
        self.pages = pages
        self.asked: List[str] = []

    def __call__(self, url: str, limit: int) -> bytes:
        self.asked.append(url)
        if url not in self.pages:
            raise ValueError(f"{url} cannot be fetched: not found")
        return self.pages[url]


def net_for(data: bytes, licence: Optional[bytes] = LICENCE) -> Net:
    pages = {lock_for(data)["url"]: data}
    if licence is not None:
        pages[LICENCE_URL] = licence
    return Net(pages)


class Rtk(unittest.TestCase):
    """The program, its licence and its note come from upstream, and only after each digest matches the pin."""

    def test_a_matching_archive_gives_the_program_the_licence_and_a_note(self) -> None:
        data = tarball([("rtk", PROGRAM, None)])
        files = install.rtk_files(lock_for(data), net_for(data))
        self.assertEqual(sorted(files), ["bin/LICENSE-rtk", "bin/rtk", "bin/rtk-source.txt"])
        self.assertEqual(files["bin/rtk"], PROGRAM)
        self.assertEqual(files["bin/LICENSE-rtk"], LICENCE)
        note = files["bin/rtk-source.txt"].decode("utf-8")
        for fact in ("rtk 0.44.2", "https://github.com/rtk-ai/rtk (tag v0.44.2)", "Apache-2.0",
                     hashlib.sha256(PROGRAM).hexdigest(), lock_for(data)["sha256"]):
            self.assertIn(fact, note)

    def test_a_licence_that_is_missing_changed_or_not_apache_is_refused(self) -> None:
        data = tarball([("rtk", PROGRAM, None)])
        cases: Dict[str, Tuple[Optional[bytes], Dict[str, str]]] = {
            "a missing licence": (None, {}),
            "a changed licence": (LICENCE + b"extra\n", {}),
            "a licence that is not the one named": (b"MIT License\n", {"licence_sha256": hashlib.sha256(b"MIT License\n").hexdigest()}),
        }
        for name, (text, changes) in cases.items():
            with self.subTest(case=name), self.assertRaises(ValueError):
                install.rtk_files(lock_for(data, **changes), net_for(data, text))

    def test_a_dot_slash_name_is_the_same_program(self) -> None:
        data = tarball([("./rtk", PROGRAM, None)])
        self.assertEqual(install.rtk_files(lock_for(data), net_for(data))["bin/rtk"], PROGRAM)

    def test_a_digest_that_does_not_match_stops_before_the_archive_is_opened_or_the_licence_asked_for(self) -> None:
        data = tarball([("rtk", PROGRAM, None)])
        net = net_for(data)
        with mock.patch.object(install, "program_from", side_effect=AssertionError("opened")):
            with self.assertRaises(ValueError) as caught:
                install.rtk_files(lock_for(data, sha256="0" * 64), net)
        self.assertIn("nothing was opened", str(caught.exception))
        self.assertEqual(net.asked, [lock_for(data)["url"]])

    def test_an_archive_that_is_not_exactly_one_regular_file_named_rtk_is_refused(self) -> None:
        bad: Dict[str, bytes] = {
            "two files": tarball([("rtk", PROGRAM, None), ("LICENSE", b"x", None)]),
            "another name": tarball([("not-rtk", PROGRAM, None)]),
            "a folder in the name": tarball([("bin/rtk", PROGRAM, None)]),
            "a path that climbs": tarball([("../rtk", PROGRAM, None)]),
            "an absolute path": tarball([("/tmp/rtk", PROGRAM, None)]),
            "a link": tarball([("rtk", b"", b"/bin/sh")]),
            "a folder": tarball([("rtk/", b"", None)]),
            "nothing": tarball([]),
            "not an archive": b"this is not gzip",
        }
        for name, data in bad.items():
            with self.subTest(archive=name), self.assertRaises(ValueError):
                install.rtk_files(lock_for(data), net_for(data))

    def test_an_oversize_program_is_refused(self) -> None:
        data = tarball([("rtk", PROGRAM, None)])
        with mock.patch.object(install, "MAX_PROGRAM", 4), self.assertRaises(ValueError):
            install.rtk_files(lock_for(data), net_for(data))

    def test_curl_is_run_as_the_owner_command_runs_it(self) -> None:
        with self.assertRaises(ValueError):
            install.curl_fetch("http://example.invalid/rtk.tar.gz", 10)
        done = subprocess.CompletedProcess([], 0, stdout=b"body", stderr=b"")
        with mock.patch.object(subprocess, "run", return_value=done) as run:
            self.assertEqual(install.curl_fetch("https://example.invalid/x", 77), b"body")
        argv = run.call_args.args[0]
        self.assertEqual(argv[:2], ["/usr/bin/curl", "-q"])  # -q first: no curl configuration is read
        for flag in ("--proto", "--proto-redir", "--tlsv1.2", "--fail", "--max-filesize", "--max-time"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--proto") + 1], "=https")
        self.assertEqual(argv[argv.index("--proto-redir") + 1], "=https")
        self.assertEqual(argv[argv.index("--max-filesize") + 1], "77")
        self.assertEqual(sorted(run.call_args.kwargs["env"]), ["HOME", "LC_ALL", "PATH"])  # no proxy, no CA override
        failed = subprocess.CompletedProcess([], 22, stdout=b"", stderr=b"curl: (22) not found")
        with mock.patch.object(subprocess, "run", return_value=failed), self.assertRaises(ValueError):
            install.curl_fetch("https://example.invalid/x", 77)


class Lock(unittest.TestCase):
    def test_the_real_lock_is_valid_and_pins_one_arm64_release_asset(self) -> None:
        lock = install.read_lock((GUARDRAILS / "rtk.lock").read_bytes())
        self.assertEqual(lock["repository"], "rtk-ai/rtk")
        self.assertEqual(lock["version"], "0.44.2")
        self.assertEqual(lock["asset"], "rtk-aarch64-apple-darwin.tar.gz")
        self.assertRegex(lock["sha256"], r"^[0-9a-f]{64}$")
        self.assertRegex(lock["licence_sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(lock["licence"], "Apache-2.0")
        self.assertTrue(lock["url"].startswith("https://github.com/rtk-ai/rtk/releases/download/v0.44.2/"))

    def test_each_kind_of_bad_lock_is_refused(self) -> None:
        good = lock_for(b"x")
        broken: Dict[str, Callable[[Dict[str, object]], object]] = {
            "a short digest": lambda d: d.update(sha256="abc"),
            "a short licence digest": lambda d: d.update(licence_sha256="abc"),
            "a missing licence digest": lambda d: d.pop("licence_sha256"),
            "an upper-case digest": lambda d: d.update(sha256="A" * 64),
            "an extra key": lambda d: d.update(extra="x"),
            "a missing key": lambda d: d.pop("licence"),
            "a number for the version": lambda d: d.update(version=1),
            "a version with a letter": lambda d: d.update(version="0.44.x"),
            "a url for another release": lambda d: d.update(url="https://example.invalid/rtk.tar.gz"),
            "an http url": lambda d: d.update(url=str(d["url"]).replace("https", "http")),
            "an asset with a folder": lambda d: d.update(asset="a/b.tar.gz"),
        }
        for name, edit in broken.items():
            with self.subTest(lock=name):
                lock: Dict[str, object] = dict(good)
                edit(lock)
                with self.assertRaises(ValueError):
                    install.read_lock(json.dumps(lock).encode("utf-8"))
        for text in (b"not json", b"\xff\xfe", b"[]"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                install.read_lock(text)


class Commit(unittest.TestCase):
    def test_a_commit_record_round_trips_and_nothing_else_reads_as_one(self) -> None:
        self.assertEqual(install.parse_commit(install.commit_text(SHA, SERIAL).encode()), (SHA, SERIAL))
        for text in ("", "commit abc\nserial 5\n", f"commit {SHA}\n", f"commit {SHA}\nserial \n",
                     f"commit {SHA}\nserial 5\nmore\n", f"commit {SHA}\nserial 1234567890\n",
                     f"commit {SHA}\ncommit-time 1700000000\n", f"commit {SHA.upper()}\nserial 5\n"):
            with self.subTest(text=text):
                self.assertIsNone(install.parse_commit(text.encode()))


class Assembly:
    """A temp 'root' with a tree of one commit unpacked in it, a stand-in network, and an interpreter."""

    def __enter__(self) -> "Assembly":
        self.tmp = tempfile.TemporaryDirectory(prefix="tripwire-assemble-")
        self.top = os.path.realpath(self.tmp.name)
        self.host = install.fake_root(self.top)
        self.python = install.wrapper_interpreter(Path(self.top, "py"))
        self.parent = os.path.join(self.top, "libexec")
        os.mkdir(self.parent)
        os.chmod(self.parent, 0o755)
        self.dest = os.path.join(self.parent, "branchleft-guardrails")
        self.managed = os.path.join(self.top, "Library", "ClaudeCode", install.MANAGED_NAME)
        self.data = tarball([("rtk", PROGRAM, None)])
        self.net = net_for(self.data)
        self.tree = self.unpack("tree", OLDER)
        self.out = Path(self.top, "package")
        return self

    def __exit__(self, *_: object) -> None:
        self.tmp.cleanup()

    def unpack(self, name: str, when: int, lock: Optional[Dict[str, str]] = None, serial: int = SERIAL,
               in_step: bool = True) -> Path:
        """The nine files of this checkout, laid out as the owner command unpacks them, all dated `when`,
        with a serial file that says `serial` and the digest of the inputs as they are here."""
        tree = Path(self.top, name)
        for member in install.TREE_MEMBERS:
            target = tree / member
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / member, target)
            os.chmod(target, 0o644)
        (tree / install.LOCK_PATH).write_text(json.dumps(lock or lock_for(self.data)), encoding="utf-8")
        inputs = install.inputs_digest({path: (tree / path).read_bytes() for path in install.INPUT_PATHS})
        (tree / install.SERIAL_PATH).write_text(f"serial {serial}\ninputs {inputs if in_step else '0' * 64}\n",
                                                encoding="utf-8")
        for here, dirs, files in os.walk(tree):
            for entry in dirs + files:
                os.chmod(os.path.join(here, entry), 0o755 if entry in dirs else 0o644)
                os.utime(os.path.join(here, entry), (when, when))
        os.chmod(tree, 0o755)
        return tree

    def archive(self, comment: Optional[str], name: str = "archive.tgz") -> Path:
        """A source archive of the tree, carrying `comment` as its commit id (or none)."""
        path = Path(self.top, name)
        make_archive.make(self.tree, "standards-x", path, comment)
        os.chmod(path, 0o644)
        return path

    def assemble(self, commit: Optional[str] = SHA, tree: Optional[Path] = None, out: Optional[Path] = None,
                 net: Optional[Net] = None, host: Optional[install.Host] = None,
                 archive: Optional[Path] = None) -> Result:
        made = archive or self.archive(commit)
        return capture(lambda: install.assemble(tree or self.tree, made, out or self.out, self.python,
                                                host or self.host, net or self.net))

    def main(self, command: str, source: Optional[Path] = None) -> Result:
        argv = [command, "--dest", self.dest, "--managed", self.managed, "--python", self.python,
                "--source", str(source or self.out)]
        if command == "apply":
            files = install.read_sources(source or self.out)
            argv += ["--expect-manifest-sha256", install.digest(install.manifest_text(files).encode())]
        return capture(lambda: install.main(argv, self.host, True))


class Assemble(unittest.TestCase):
    def test_it_lays_out_exactly_the_package_with_the_pinned_rtk_and_the_commit(self) -> None:
        with Assembly() as box:
            code, out, err = box.assemble()
            self.assertEqual((code, err), (0, ""), out)
            self.assertEqual(sorted(os.listdir(box.out)), sorted(["bin", install.MANIFEST_NAME, "commit.txt", "desk_bell.py", "install.py",
                                                                  "managed-settings.json", "prose.py", "rules.json", "target_repo.py", "tripwire.py"]))
            self.assertEqual(sorted(os.listdir(box.out / "bin")), ["LICENSE-rtk", "rtk", "rtk-source.txt"])
            for item in install.PAYLOAD:
                self.assertEqual(stat.S_IMODE(os.lstat(box.out / item.name).st_mode), item.mode, item.name)
            self.assertEqual((box.out / "bin" / "rtk").read_bytes(), PROGRAM)
            for name, path in install.TREE_PATHS.items():
                self.assertEqual((box.out / name).read_bytes(), (REPO / path).read_bytes(), name)
            self.assertEqual(install.parse_commit((box.out / "commit.txt").read_bytes()), (SHA, SERIAL))
            self.assertEqual(box.net.asked, [lock_for(box.data)["url"], LICENCE_URL])
            self.assertIn(f"commit        {SHA}", out)
            self.assertEqual(install.package_problems(box.out, install.read_sources(box.out)), [])

    def test_the_package_it_lays_out_plans_applies_and_verifies(self) -> None:
        with Assembly() as box:
            self.assertEqual(box.assemble()[0], 0)
            code, out, err = box.main("plan")
            self.assertEqual((code, err), (0, ""), out)
            self.assertIn(f"commit        {SHA}", out)
            code, out, err = box.main("apply")
            self.assertEqual((code, err), (0, ""), out)
            self.assertIn("VERIFIED", out)
            self.assertIn(f"INFO  built from commit {SHA}", out)
            self.assertEqual(install.parse_commit(Path(box.dest, "commit.txt").read_bytes()), (SHA, SERIAL))

    def test_a_wrong_asset_digest_in_the_lock_is_refused_and_nothing_is_laid_out_or_installed(self) -> None:
        with Assembly() as box:
            tree = box.unpack("bad-asset", OLDER, lock_for(box.data, sha256="1" * 64))
            code, _, err = box.assemble(tree=tree)
            self.assertEqual(code, 1)
            self.assertIn("pinned", err)
            self.assertIn("Nothing was installed", err)
            self.assertFalse(box.out.exists())
            self.assertEqual(os.listdir(box.parent), [])
            self.assertFalse(os.path.lexists(box.managed))

    def test_a_wrong_licence_digest_in_the_lock_is_refused_and_nothing_is_laid_out(self) -> None:
        with Assembly() as box:
            tree = box.unpack("bad-licence", OLDER, lock_for(box.data, licence_sha256="2" * 64))
            code, _, err = box.assemble(tree=tree)
            self.assertEqual(code, 1)
            self.assertIn("licence", err)
            self.assertFalse(box.out.exists())

    def test_an_asset_that_upstream_changed_is_refused(self) -> None:
        with Assembly() as box:
            other = tarball([("rtk", PROGRAM + b"changed", None)])
            net = Net({lock_for(box.data)["url"]: other, LICENCE_URL: LICENCE})
            code, _, err = box.assemble(net=net)
            self.assertEqual(code, 1)
            self.assertIn("pinned", err)
            self.assertFalse(box.out.exists())

    def test_an_address_that_cannot_be_fetched_is_refused(self) -> None:
        with Assembly() as box:
            code, _, err = box.assemble(net=Net({}))
            self.assertEqual(code, 1)
            self.assertIn("cannot be fetched", err)
            self.assertFalse(box.out.exists())

    def test_an_archive_whose_commit_id_is_missing_or_not_forty_hex_digits_is_refused(self) -> None:
        with Assembly() as box:
            code, _, err = box.assemble(commit=None)
            self.assertEqual(code, 1)
            self.assertIn("carries no commit id", err)
            self.assertIn("Nothing was installed", err)
            self.assertFalse(box.out.exists())
            for commit in ("", "main", "a" * 39, "a" * 41, "A" * 40, "a" * 39 + "g", SHA + "\n", " " + SHA):
                with self.subTest(commit=commit):
                    code, _, err = box.assemble(commit=commit)
                    self.assertEqual(code, 1)
                    self.assertIn("not 40 lowercase hex digits", err)
                    self.assertFalse(box.out.exists())
            code, _, err = box.assemble(archive=Path(box.top, "nothing.tgz"))
            self.assertEqual(code, 1)
            plain = Path(box.top, "plain.tgz")
            plain.write_bytes(b"this is not gzip")
            os.chmod(plain, 0o644)
            code, _, err = box.assemble(archive=plain)
            self.assertEqual(code, 1)
            self.assertIn("cannot be read", err)
            self.assertFalse(box.out.exists())

    def test_the_commit_id_is_the_one_in_the_archive_whatever_its_folder_or_files_are_called(self) -> None:
        with Assembly() as box:
            other = "d" * 40
            code, out, err = box.assemble(commit=other)
            self.assertEqual((code, err), (0, ""), out)
            self.assertIn(f"commit        {other}", out)
            self.assertEqual(install.parse_commit((box.out / "commit.txt").read_bytes()), (other, SERIAL))

    def test_an_archive_a_user_can_write_or_that_is_a_link_is_refused(self) -> None:
        with Assembly() as box:
            made = box.archive(SHA)
            os.chmod(made, 0o666)
            code, _, err = box.assemble(archive=made)
            self.assertEqual(code, 1)
            self.assertIn("writable by everyone", err)
            os.chmod(made, 0o644)
            link = Path(box.top, "link.tgz")
            link.symlink_to(made)
            code, _, err = box.assemble(archive=link)
            self.assertEqual(code, 1)
            self.assertIn("is not a regular file", err)
            self.assertFalse(box.out.exists())

    def test_a_tree_that_is_not_exactly_the_six_files_is_refused(self) -> None:
        with Assembly() as box:
            def extra_file(tree: Path) -> None:
                (tree / "guardrails" / "extra.py").write_text("x", encoding="utf-8")

            def extra_folder(tree: Path) -> None:
                (tree / "guardrails" / "tests").mkdir()

            def missing(tree: Path) -> None:
                (tree / "guardrails" / "rules.json").unlink()

            def linked(tree: Path) -> None:
                (tree / "guardrails" / "prose.py").unlink()
                (tree / "guardrails" / "prose.py").symlink_to("/etc/hosts")

            def writable(tree: Path) -> None:
                os.chmod(tree / "guardrails" / "tripwire.py", 0o666)

            def a_fifo(tree: Path) -> None:
                (tree / "guardrails" / "prose.py").unlink()
                os.mkfifo(tree / "guardrails" / "prose.py")

            cases: Dict[str, Callable[[Path], None]] = {
                "an extra file": extra_file, "an extra folder": extra_folder, "a missing file": missing,
                "a symbolic link": linked, "a file anyone can write": writable, "a pipe": a_fifo}
            for name, damage in cases.items():
                with self.subTest(case=name):
                    tree = box.unpack(f"damaged-{len(name)}", OLDER)
                    damage(tree)
                    code, _, err = box.assemble(tree=tree)
                    self.assertEqual(code, 1, name)
                    self.assertTrue(err.startswith("STOP: "))
                    self.assertFalse(box.out.exists())

    def test_a_tree_that_is_a_link_or_not_a_folder_is_refused(self) -> None:
        with Assembly() as box:
            link = Path(box.top, "link")
            link.symlink_to(box.tree)
            self.assertEqual(box.assemble(tree=link)[0], 1)
            self.assertEqual(box.assemble(tree=Path(box.top, "nothing"))[0], 1)

    def test_a_tree_whose_serial_is_not_in_step_with_its_inputs_is_refused(self) -> None:
        with Assembly() as box:
            code, _, err = box.assemble(tree=box.unpack("stale", OLDER, in_step=False))
            self.assertEqual(code, 1)
            self.assertIn("the serial was not bumped with them", err)
            self.assertFalse(box.out.exists())
            tree = box.unpack("garbled", OLDER)
            (tree / install.SERIAL_PATH).write_text("serial five\n", encoding="utf-8")
            code, _, err = box.assemble(tree=tree)
            self.assertEqual(code, 1)
            self.assertIn("does not read as `serial <number>`", err)
            tree = box.unpack("edited", OLDER)
            with open(tree / "guardrails" / "prose.py", "ab") as handle:
                handle.write(b"# edited after the serial was written\n")
            code, _, err = box.assemble(tree=tree)
            self.assertEqual(code, 1)
            self.assertIn("the serial was not bumped with them", err)
            self.assertFalse(box.out.exists())

    def test_a_tree_unpacked_without_its_file_times_is_still_built_and_the_date_is_only_information(self) -> None:
        with Assembly() as box:
            for when in (0, 2_000_000_000 * 2):
                with self.subTest(when=when):
                    code, out, err = box.assemble(tree=box.unpack(f"dated-{when}", when))
                    self.assertEqual((code, err), (0, ""), out)
                    self.assertIn("made at an unknown time", out)
                    shutil.rmtree(box.out)

    def test_the_serial_file_of_this_checkout_is_in_step_with_the_inputs_and_the_tool_that_keeps_it_so(self) -> None:
        code, out, err = capture(lambda: install.serial_in_step(REPO, False))
        self.assertEqual((code, err), (0, ""), out + "; run install.py serial --repo . --write")
        with tempfile.TemporaryDirectory(prefix="tripwire-serial-") as tmp:
            repo = Path(tmp)
            for path in install.TREE_MEMBERS:
                (repo / path).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(REPO / path, repo / path)
            self.assertEqual(capture(lambda: install.serial_in_step(repo, False))[0], 0)
            number = int((repo / install.SERIAL_PATH).read_text(encoding="utf-8").split()[1])
            with open(repo / "guardrails" / "rules.json", "ab") as handle:
                handle.write(b" ")
            code, _, err = capture(lambda: install.serial_in_step(repo, False))
            self.assertEqual(code, 1)
            self.assertIn("not in step", err)
            self.assertEqual(capture(lambda: install.serial_in_step(repo, True))[0], 0)
            self.assertTrue((repo / install.SERIAL_PATH).read_text(encoding="utf-8").startswith(f"serial {number + 1}\n"))
            self.assertEqual(capture(lambda: install.serial_in_step(repo, False))[0], 0)

    def test_it_will_not_overwrite_a_folder_and_must_run_as_root(self) -> None:
        with Assembly() as box:
            box.out.mkdir()
            code, _, err = box.assemble()
            self.assertEqual(code, 1)
            self.assertIn("exists already", err)
            box.out.rmdir()
            code, _, err = box.assemble(host=install.Host(root_uid=os.getuid(), root_gid=0, trusted_from=box.top,
                                                          is_root=lambda: False))
            self.assertEqual(code, 1)
            self.assertIn("must run as root", err)

    def test_the_real_checkout_files_are_what_it_reads(self) -> None:
        for member in install.TREE_MEMBERS:
            self.assertTrue((REPO / member).is_file(), member)


class Downgrade(unittest.TestCase):
    def install_at(self, box: Assembly, serial: int, commit: str, name: str) -> Path:
        out = Path(box.top, name)
        code, _, err = box.assemble(commit=commit, tree=box.unpack(f"tree-{name}", OLDER, serial=serial), out=out)
        self.assertEqual((code, err), (0, ""))
        return out

    def test_an_older_serial_is_refused_by_plan_and_apply_and_nothing_changes(self) -> None:
        with Assembly() as box:
            new = self.install_at(box, SERIAL_NEWER, "b" * 40, "new")
            old = self.install_at(box, SERIAL, "c" * 40, "old")
            self.assertEqual(box.main("apply", new)[0], 0)
            before = {n: Path(box.dest, n).read_bytes() for n in install.FOLDER_NAMES}
            code, out, err = box.main("plan", old)
            self.assertEqual(code, 1)
            self.assertIn("PLAN REFUSED", out)
            self.assertIn("older than serial", err)
            self.assertIn("rollback", err)
            code, _, err = box.main("apply", old)
            self.assertEqual(code, 1)
            self.assertIn("older than serial", err)
            self.assertEqual({n: Path(box.dest, n).read_bytes() for n in install.FOLDER_NAMES}, before)
            self.assertFalse(os.path.lexists(box.dest + install.PREVIOUS))

    def test_the_same_serial_a_newer_one_and_a_first_install_are_not_refused(self) -> None:
        with Assembly() as box:
            first = self.install_at(box, SERIAL, "b" * 40, "first")
            again = self.install_at(box, SERIAL, "b" * 40, "again")
            newer = self.install_at(box, SERIAL_NEWER, "c" * 40, "newer")
            for package in (first, again, newer):
                code, out, err = box.main("apply", package)
                self.assertEqual((code, err), (0, ""), out)
            self.assertEqual(install.parse_commit(Path(box.dest, "commit.txt").read_bytes()), ("c" * 40, SERIAL_NEWER))

    def test_an_install_that_records_no_commit_is_never_a_reason_to_refuse(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tripwire-assemble-") as tmp:
            files = {"commit.txt": install.commit_text(SHA, SERIAL).encode()}
            self.assertIsNone(install.downgrade_problem(tmp, files))
            Path(tmp, "commit.txt").write_text("not a record", encoding="utf-8")
            self.assertIsNone(install.downgrade_problem(tmp, files))

    def test_rollback_is_not_a_downgrade_check(self) -> None:
        with Assembly() as box:
            older = self.install_at(box, SERIAL, "b" * 40, "older")
            newer = self.install_at(box, SERIAL_NEWER, "c" * 40, "newer")
            self.assertEqual(box.main("apply", older)[0], 0)
            self.assertEqual(box.main("apply", newer)[0], 0)
            code, out, err = capture(lambda: install.main(["rollback", "--dest", box.dest, "--managed", box.managed], box.host))
            self.assertEqual((code, err), (0, ""), out)
            self.assertEqual(install.parse_commit(Path(box.dest, "commit.txt").read_bytes()), ("b" * 40, SERIAL))

    def test_a_package_whose_commit_record_is_not_one_is_refused_and_a_bad_record_installed_fails_verify(self) -> None:
        with Assembly() as box:
            package = self.install_at(box, SERIAL, "b" * 40, "p")
            (package / "commit.txt").write_text("commit main\n", encoding="utf-8")
            (package / install.MANIFEST_NAME).write_text(
                install.manifest_text(install.read_sources(package)), encoding="utf-8")
            code, _, err = box.main("plan", package)
            self.assertEqual(code, 1)
            self.assertIn("commit.txt does not read as", err)
            good = self.install_at(box, SERIAL, "b" * 40, "good")
            self.assertEqual(box.main("apply", good)[0], 0)
            Path(box.dest, "commit.txt").write_text("commit main\n", encoding="utf-8")
            code, _, err = capture(lambda: install.verify(box.dest, box.python, box.host, True, box.managed))
            self.assertEqual(code, 1)
            self.assertIn("commit.txt does not read as a commit record", err)


class Housekeeping(unittest.TestCase):
    def test_the_lock_in_this_checkout_is_the_one_the_installer_reads(self) -> None:
        lock = install.read_lock((REPO / install.LOCK_PATH).read_bytes())
        self.assertEqual(lock["url"], f"https://github.com/{lock['repository']}/releases/download/v{lock['version']}/{lock['asset']}")


if __name__ == "__main__":
    unittest.main()

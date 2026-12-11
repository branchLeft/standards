"""Tests for the rtk fetcher: the digest is checked before anything is opened, and only one program comes out."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import stat
import sys
import tarfile
import tempfile
import unittest
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from unittest import mock

GUARDRAILS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(GUARDRAILS / "install"))
import fetch_rtk  # noqa: E402

PROGRAM = b"\xcf\xfa\xed\xfe a stand-in for the rtk program\n"
LICENCE = b"                                 Apache License\n                           Version 2.0, January 2004\n"


def licence_at(tmp: str, data: bytes = LICENCE) -> Path:
    path = Path(tmp, "LICENSE")
    path.write_bytes(data)
    return path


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


class Fetch(unittest.TestCase):
    def test_a_matching_archive_gives_exactly_the_program_with_mode_0755(self) -> None:
        data = tarball([("rtk", PROGRAM, None)])
        with tempfile.TemporaryDirectory(prefix="fetch-") as tmp:
            tar = Path(tmp, "a.tar.gz")
            tar.write_bytes(data)
            out = Path(tmp, "out", "rtk")
            digest = fetch_rtk.fetch(lock_for(data), out, tar, licence_at(tmp))
            self.assertEqual(out.read_bytes(), PROGRAM)
            self.assertEqual(digest, hashlib.sha256(PROGRAM).hexdigest())
            self.assertEqual(stat.S_IMODE(os.lstat(out).st_mode), 0o755)
            self.assertEqual(sorted(os.listdir(out.parent)), ["LICENSE-rtk", "rtk", "rtk-source.txt"])
            self.assertEqual(Path(out.parent, "LICENSE-rtk").read_bytes(), LICENCE)
            self.assertEqual(stat.S_IMODE(os.lstat(out.parent / "LICENSE-rtk").st_mode), 0o644)
            note = Path(out.parent, "rtk-source.txt").read_text(encoding="utf-8")
            for fact in ("rtk 0.44.2", "https://github.com/rtk-ai/rtk (tag v0.44.2)", "Apache-2.0",
                         hashlib.sha256(PROGRAM).hexdigest(), lock_for(data)["sha256"]):
                self.assertIn(fact, note)

    def test_a_licence_that_is_missing_changed_or_not_apache_stops_the_build_and_nothing_is_written(self) -> None:
        data = tarball([("rtk", PROGRAM, None)])
        cases: Dict[str, Tuple[Optional[bytes], Dict[str, str]]] = {
            "a missing licence": (None, {}),
            "a changed licence": (LICENCE + b"extra\n", {}),
            "a licence that is not the one named": (b"MIT License\n", {"licence_sha256": hashlib.sha256(b"MIT License\n").hexdigest()}),
        }
        for name, (text, changes) in cases.items():
            with self.subTest(case=name), tempfile.TemporaryDirectory(prefix="fetch-") as tmp:
                tar = Path(tmp, "a.tar.gz")
                tar.write_bytes(data)
                out = Path(tmp, "out", "rtk")
                where = licence_at(tmp, text) if text is not None else Path(tmp, "nothing-here")
                with self.assertRaises(ValueError):
                    fetch_rtk.fetch(lock_for(data, **changes), out, tar, where)
                self.assertFalse(out.parent.exists())

    def test_a_dot_slash_name_is_the_same_program(self) -> None:
        data = tarball([("./rtk", PROGRAM, None)])
        with tempfile.TemporaryDirectory(prefix="fetch-") as tmp:
            tar = Path(tmp, "a.tar.gz")
            tar.write_bytes(data)
            fetch_rtk.fetch(lock_for(data), Path(tmp, "rtk"), tar, licence_at(tmp))
            self.assertEqual(Path(tmp, "rtk").read_bytes(), PROGRAM)

    def test_a_digest_that_does_not_match_stops_before_the_archive_is_opened(self) -> None:
        data = tarball([("rtk", PROGRAM, None)])
        with tempfile.TemporaryDirectory(prefix="fetch-") as tmp:
            tar = Path(tmp, "a.tar.gz")
            tar.write_bytes(data)
            out = Path(tmp, "out", "rtk")
            with mock.patch.object(fetch_rtk, "program_from", side_effect=AssertionError("opened")):
                with self.assertRaises(ValueError) as caught:
                    fetch_rtk.fetch(lock_for(data, sha256="0" * 64), out, tar, licence_at(tmp))
            self.assertIn("nothing was opened", str(caught.exception))
            self.assertFalse(out.exists())
            self.assertFalse(out.parent.exists())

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
            with self.subTest(archive=name), tempfile.TemporaryDirectory(prefix="fetch-") as tmp:
                tar = Path(tmp, "a.tar.gz")
                tar.write_bytes(data)
                out = Path(tmp, "out", "rtk")
                with self.assertRaises(ValueError):
                    fetch_rtk.fetch(lock_for(data), out, tar, licence_at(tmp))
                self.assertFalse(out.exists())

    def test_an_oversize_program_is_refused(self) -> None:
        data = tarball([("rtk", PROGRAM, None)])
        with tempfile.TemporaryDirectory(prefix="fetch-") as tmp:
            tar = Path(tmp, "a.tar.gz")
            tar.write_bytes(data)
            with mock.patch.object(fetch_rtk, "MAX_PROGRAM", 4):
                with self.assertRaises(ValueError):
                    fetch_rtk.fetch(lock_for(data), Path(tmp, "rtk"), tar, licence_at(tmp))

    def test_a_download_must_be_https_and_small(self) -> None:
        with self.assertRaises(ValueError):
            fetch_rtk.download("http://example.invalid/rtk.tar.gz")
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = b"x" * 11
        with mock.patch.object(urllib.request, "urlopen", return_value=response):
            with mock.patch.object(fetch_rtk, "MAX_ARCHIVE", 10):
                with self.assertRaises(ValueError):
                    fetch_rtk.download("https://example.invalid/rtk.tar.gz")
            self.assertEqual(fetch_rtk.download("https://example.invalid/rtk.tar.gz"), b"x" * 11)


class Lock(unittest.TestCase):
    def write(self, tmp: str, lock: Dict[str, object]) -> Path:
        path = Path(tmp, "rtk.lock")
        path.write_text(json.dumps(lock), encoding="utf-8")
        return path

    def test_the_real_lock_is_valid_and_pins_one_arm64_release_asset(self) -> None:
        lock = fetch_rtk.read_lock(GUARDRAILS / "rtk.lock")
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
            with self.subTest(lock=name), tempfile.TemporaryDirectory(prefix="fetch-") as tmp:
                lock: Dict[str, object] = dict(good)
                edit(lock)
                with self.assertRaises(ValueError):
                    fetch_rtk.read_lock(self.write(tmp, lock))
        with tempfile.TemporaryDirectory(prefix="fetch-") as tmp:
            Path(tmp, "rtk.lock").write_text("not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                fetch_rtk.read_lock(Path(tmp, "rtk.lock"))
            with self.assertRaises(ValueError):
                fetch_rtk.read_lock(Path(tmp, "missing"))


class Command(unittest.TestCase):
    def test_the_command_prints_what_it_took_and_a_bad_digest_is_a_stop_line_and_exit_1(self) -> None:
        data = tarball([("rtk", PROGRAM, None)])
        with tempfile.TemporaryDirectory(prefix="fetch-") as tmp:
            tar = Path(tmp, "a.tar.gz")
            tar.write_bytes(data)
            for lock, want_code in ((lock_for(data), 0), (lock_for(data, sha256="1" * 64), 1)):
                lock_path = Path(tmp, "rtk.lock")
                lock_path.write_text(json.dumps(lock), encoding="utf-8")
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = fetch_rtk.main(["--lock", str(lock_path), "--out", str(Path(tmp, "o", "rtk")),
                                           "--from-file", str(tar), "--licence-from-file", str(licence_at(tmp))])
                self.assertEqual(code, want_code)
                if want_code == 0:
                    self.assertIn("rtk 0.44.2 from rtk-ai/rtk (Apache-2.0)", out.getvalue())
                    self.assertIn(hashlib.sha256(PROGRAM).hexdigest(), out.getvalue())
                else:
                    self.assertTrue(err.getvalue().startswith("STOP: "))


if __name__ == "__main__":
    unittest.main()

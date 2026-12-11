"""Tests for the package builder: format, order, round trip, the zip, and a tampered package is red."""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import stat
import sys
import tempfile
import unittest
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Dict, Iterator, Tuple

INSTALL = Path(__file__).resolve().parent.parent / "install"
sys.path.insert(0, str(INSTALL))
import build_manifest  # noqa: E402
import install  # noqa: E402

RTK_BYTES = b"#!/bin/sh\necho a stand-in for the rtk program\n"


@contextmanager
def package() -> Iterator[Tuple[Path, Path]]:
    """A built package directory and the stand-in rtk program it was built from."""
    with tempfile.TemporaryDirectory(prefix="tripwire-") as tmp:
        rtk = Path(tmp) / "rtk-in"
        rtk.write_bytes(RTK_BYTES)
        (Path(tmp) / "LICENSE-rtk").write_bytes(b"Apache License\nVersion 2.0\n")  # fetch_rtk.py writes these beside rtk
        (Path(tmp) / "rtk-source.txt").write_bytes(b"rtk 0.0.0\n")
        out = Path(tmp) / "pkg"
        build_manifest.build(build_manifest.SOURCE, out, rtk)
        yield out, rtk


def link_in_place(out: Path) -> None:
    (out / "prose.py").unlink()
    os.symlink(out / "rules.json", out / "prose.py")


class Licence(unittest.TestCase):
    def test_the_licence_and_source_note_are_in_the_package_beside_the_program(self) -> None:
        with package() as (out, _):
            self.assertEqual((out / "bin" / "LICENSE-rtk").read_bytes(), b"Apache License\nVersion 2.0\n")
            self.assertEqual((out / "bin" / "rtk-source.txt").read_bytes(), b"rtk 0.0.0\n")

    def test_a_build_without_the_licence_or_the_note_fails(self) -> None:
        for gone in ("LICENSE-rtk", "rtk-source.txt"):
            with self.subTest(missing=gone), package() as (out, rtk):
                (rtk.parent / gone).unlink()
                with self.assertRaises(FileNotFoundError):
                    build_manifest.build(build_manifest.SOURCE, out.parent / "second", rtk)
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = build_manifest.main(["--out", str(out.parent / "third"), "--rtk", str(rtk)])
                self.assertEqual(code, 1)
                self.assertIn(gone, err.getvalue())


class Manifest(unittest.TestCase):
    def test_it_lists_exactly_the_install_files_in_sha256sum_shape_and_c_order(self) -> None:
        with package() as (out, _):
            lines = (out / build_manifest.MANIFEST_NAME).read_text(encoding="utf-8").splitlines()
        names = [line.split("  ", 1)[1] for line in lines]
        self.assertEqual(names, sorted(build_manifest.INSTALL_FILES))
        self.assertNotIn(build_manifest.MANIFEST_NAME, names)
        for line in lines:
            self.assertRegex(line, build_manifest.LINE_RE.pattern)

    def test_each_digest_is_the_sha256_of_the_file_it_was_built_from(self) -> None:
        with package() as (out, rtk):
            sources: Dict[str, Path] = {name: build_manifest.SOURCE / name for name in build_manifest.INSTALL_FILES}
            sources["install.py"] = build_manifest.SOURCE / "install" / "install.py"
            sources["bin/rtk"] = rtk
            sources["bin/LICENSE-rtk"] = rtk.parent / "LICENSE-rtk"
            sources["bin/rtk-source.txt"] = rtk.parent / "rtk-source.txt"
            for line in (out / build_manifest.MANIFEST_NAME).read_text(encoding="utf-8").splitlines():
                digest, name = line.split("  ", 1)
                self.assertEqual(digest, hashlib.sha256(sources[name].read_bytes()).hexdigest(), name)

    def test_the_package_is_the_program_its_table_the_settings_the_installer_and_the_rtk_program(self) -> None:
        self.assertEqual(sorted(build_manifest.INSTALL_FILES),
                         ["bin/LICENSE-rtk", "bin/rtk", "bin/rtk-source.txt", "install.py", "managed-settings.json",
                          "prose.py", "rules.json", "tripwire.py"])
        for name in build_manifest.INSTALL_FILES:
            if not name.startswith("bin/") and name != "install.py":
                self.assertTrue((build_manifest.SOURCE / name).is_file(), name)
        self.assertTrue((build_manifest.SOURCE / "install" / "install.py").is_file())

    def test_the_modes_are_the_ones_the_installer_sets(self) -> None:
        with package() as (out, _):
            for name, mode, _where in build_manifest.PAYLOAD:
                self.assertEqual(stat.S_IMODE(os.lstat(out / name).st_mode), mode, name)
            self.assertEqual(stat.S_IMODE(os.lstat(out).st_mode), 0o755)
            self.assertEqual(stat.S_IMODE(os.lstat(out / "bin").st_mode), 0o755)

    def test_a_fresh_package_checks_clean(self) -> None:
        with package() as (out, _):
            self.assertEqual(build_manifest.check(out), [])
            self.assertEqual(build_manifest.main(["--check", str(out)]), 0)

    def test_sabotage_each_kind_of_tampering_is_red(self) -> None:
        # Red recorded for every way a package can differ, with the clean run above as green.
        edits: Dict[str, Callable[[Path], object]] = {
            "a changed file": lambda out: (out / "rules.json").write_text("{}", encoding="utf-8"),
            "a changed rtk program": lambda out: (out / "bin" / "rtk").write_bytes(b"other"),
            "a changed managed file": lambda out: (out / "managed-settings.json").write_text("{}", encoding="utf-8"),
            "a missing file": lambda out: (out / "tripwire.py").unlink(),
            "a missing rtk program": lambda out: (out / "bin" / "rtk").unlink(),
            "an extra file": lambda out: (out / "extra.py").write_text("", encoding="utf-8"),
            "an extra file in bin": lambda out: (out / "bin" / "extra").write_text("", encoding="utf-8"),
            "no manifest": lambda out: (out / build_manifest.MANIFEST_NAME).unlink(),
            "a malformed line": lambda out: (out / build_manifest.MANIFEST_NAME).write_text(
                "not a digest  tripwire.py\n", encoding="utf-8"),
            "a line for a path outside": lambda out: (out / build_manifest.MANIFEST_NAME).write_text(
                (out / build_manifest.MANIFEST_NAME).read_text(encoding="utf-8") + f"{'0' * 64}  ../escape\n",
                encoding="utf-8"),
            "a link in a file's place": link_in_place,
        }
        for name, edit in edits.items():
            with self.subTest(tampering=name), package() as (out, _):
                edit(out)
                self.assertNotEqual(build_manifest.check(out), [])
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(build_manifest.main(["--check", str(out)]), 1)

    def test_building_twice_gives_the_same_manifest(self) -> None:
        with package() as (first, _), package() as (second, _):
            name = build_manifest.MANIFEST_NAME
            self.assertEqual((first / name).read_bytes(), (second / name).read_bytes())

    def test_building_needs_the_rtk_program(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tripwire-") as tmp, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as caught:
                build_manifest.main(["--out", str(Path(tmp) / "pkg")])
            self.assertEqual(caught.exception.code, 2)


class Zip(unittest.TestCase):
    def test_the_zip_holds_exactly_the_package_with_its_modes_and_is_the_same_every_time(self) -> None:
        with package() as (out, _), tempfile.TemporaryDirectory(prefix="tripwire-") as tmp:
            first, second = Path(tmp, "a.zip"), Path(tmp, "b.zip")
            digest = build_manifest.make_zip(out, first)
            self.assertEqual(build_manifest.make_zip(out, second), digest)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            self.assertEqual(digest, hashlib.sha256(first.read_bytes()).hexdigest())
            with zipfile.ZipFile(first) as archive:
                self.assertEqual(archive.testzip(), None)
                self.assertEqual(sorted(archive.namelist()),
                                 sorted(["bin/", build_manifest.MANIFEST_NAME, *build_manifest.INSTALL_FILES]))
                for info in archive.infolist():
                    if info.is_dir():
                        continue
                    self.assertEqual(archive.read(info.filename), (out / info.filename).read_bytes())
                    want = 0o755 if info.filename == "bin/rtk" else 0o644
                    self.assertEqual(stat.S_IMODE(info.external_attr >> 16), want, info.filename)

    def test_the_command_builds_a_checked_zip_and_prints_its_digest(self) -> None:
        with tempfile.TemporaryDirectory(prefix="tripwire-") as tmp:
            rtk = Path(tmp, "rtk-in")
            rtk.write_bytes(RTK_BYTES)
            Path(tmp, "LICENSE-rtk").write_bytes(b"Apache License\nVersion 2.0\n")
            Path(tmp, "rtk-source.txt").write_bytes(b"rtk 0.0.0\n")
            target = Path(tmp, "branchleft-guardrails.zip")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = build_manifest.main(["--out", str(Path(tmp, "pkg")), "--rtk", str(rtk), "--zip", str(target)])
            self.assertEqual(code, 0)
            self.assertEqual(out.getvalue().splitlines()[-1],
                             f"{hashlib.sha256(target.read_bytes()).hexdigest()}  branchleft-guardrails.zip")
            with zipfile.ZipFile(target) as archive:
                self.assertEqual(archive.read("install.py"),
                                 (build_manifest.SOURCE / "install" / "install.py").read_bytes())

    def test_the_installer_accepts_what_the_zip_unpacks_to(self) -> None:
        with package() as (out, _), tempfile.TemporaryDirectory(prefix="tripwire-") as tmp:
            top = os.path.realpath(tmp)
            target = Path(top, "p.zip")
            build_manifest.make_zip(out, target)
            unpacked = Path(top, "unpacked")
            with zipfile.ZipFile(target) as archive:
                archive.extractall(unpacked)
            host = install.fake_root(top)
            self.assertEqual(install.source_problems(unpacked, host), [])
            files = install.read_sources(unpacked)
            self.assertEqual(install.package_problems(unpacked, files), [])


if __name__ == "__main__":
    unittest.main()

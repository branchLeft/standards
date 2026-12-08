"""Tests for the package builder: format, order, round trip, and a tampered package is red."""

from __future__ import annotations

import contextlib
import hashlib
import io
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Dict, Iterator

INSTALL = Path(__file__).resolve().parent.parent / "install"
sys.path.insert(0, str(INSTALL))
import build_manifest  # noqa: E402


@contextmanager
def package() -> Iterator[Path]:
    with tempfile.TemporaryDirectory(prefix="tripwire-") as tmp:
        out = Path(tmp) / "pkg"
        build_manifest.build(build_manifest.SOURCE, out)
        yield out


class Manifest(unittest.TestCase):
    def test_it_lists_exactly_the_install_files_in_sha256sum_shape_and_c_order(self) -> None:
        with package() as out:
            lines = (out / build_manifest.MANIFEST_NAME).read_text(encoding="utf-8").splitlines()
        names = [line.split("  ", 1)[1] for line in lines]
        self.assertEqual(names, sorted(build_manifest.INSTALL_FILES))
        self.assertNotIn(build_manifest.MANIFEST_NAME, names)
        for line in lines:
            self.assertRegex(line, build_manifest.LINE_RE.pattern)

    def test_each_digest_is_the_sha256_of_the_source_file(self) -> None:
        with package() as out:
            for line in (out / build_manifest.MANIFEST_NAME).read_text(encoding="utf-8").splitlines():
                digest, name = line.split("  ", 1)
                source = (build_manifest.SOURCE / name).read_bytes()
                self.assertEqual(digest, hashlib.sha256(source).hexdigest())

    def test_the_install_files_are_the_program_and_its_table(self) -> None:
        self.assertEqual(sorted(build_manifest.INSTALL_FILES), ["prose.py", "rules.json", "tripwire.py"])
        for name in build_manifest.INSTALL_FILES:
            self.assertTrue((build_manifest.SOURCE / name).is_file(), name)

    def test_a_fresh_package_checks_clean(self) -> None:
        with package() as out:
            self.assertEqual(build_manifest.check(out), [])
            self.assertEqual(build_manifest.main(["--check", str(out)]), 0)

    def test_sabotage_each_kind_of_tampering_is_red(self) -> None:
        # Red recorded for every way a package can differ, with the clean run above as green.
        edits: Dict[str, Callable[[Path], object]] = {
            "a changed file": lambda out: (out / "rules.json").write_text("{}", encoding="utf-8"),
            "a missing file": lambda out: (out / "tripwire.py").unlink(),
            "an extra file": lambda out: (out / "extra.py").write_text("", encoding="utf-8"),
            "no manifest": lambda out: (out / build_manifest.MANIFEST_NAME).unlink(),
            "a malformed line": lambda out: (out / build_manifest.MANIFEST_NAME).write_text(
                "not a digest  tripwire.py\n", encoding="utf-8"),
        }
        for name, edit in edits.items():
            with self.subTest(tampering=name), package() as out:
                edit(out)
                self.assertNotEqual(build_manifest.check(out), [])
                with contextlib.redirect_stderr(io.StringIO()):
                    self.assertEqual(build_manifest.main(["--check", str(out)]), 1)

    def test_building_twice_gives_the_same_manifest(self) -> None:
        with package() as first, package() as second:
            name = build_manifest.MANIFEST_NAME
            self.assertEqual((first / name).read_bytes(), (second / name).read_bytes())


if __name__ == "__main__":
    unittest.main()

"""Tests for changeset_gate.py. Run: python3 -m unittest scripts/test_changeset_gate.py"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import changeset_gate as gate  # noqa: E402

RELEASED = {"packages/tsconfig": "@branchleft/tsconfig"}


class MissingChangesetTest(unittest.TestCase):
    def test_no_released_package_touched_passes(self) -> None:
        changed = ["docs/x.md", "scripts/changeset_gate.py"]
        self.assertIsNone(gate.missing_changeset_message(changed, [], RELEASED))

    def test_released_package_without_changeset_fails(self) -> None:
        changed = ["packages/tsconfig/src/Button.tsx"]
        message = gate.missing_changeset_message(changed, [], RELEASED)
        self.assertIsNotNone(message)
        self.assertIn("@branchleft/tsconfig", message or "")

    def test_released_package_with_added_changeset_passes(self) -> None:
        changed = ["packages/tsconfig/src/Button.tsx", ".changeset/brave-cats.md"]
        added = [".changeset/brave-cats.md"]
        self.assertIsNone(gate.missing_changeset_message(changed, added, RELEASED))

    def test_empty_changeset_marker_passes(self) -> None:
        changed = ["packages/tsconfig/README.md", ".changeset/quiet-owls.md"]
        added = [".changeset/quiet-owls.md"]
        self.assertIsNone(gate.missing_changeset_message(changed, added, RELEASED))

    def test_changeset_readme_does_not_count(self) -> None:
        changed = ["packages/tsconfig/src/a.ts", ".changeset/README.md"]
        added = [".changeset/README.md"]
        self.assertIsNotNone(gate.missing_changeset_message(changed, added, RELEASED))

    def test_existing_changeset_not_added_in_diff_does_not_count(self) -> None:
        changed = ["packages/tsconfig/src/a.ts"]
        added: list[str] = []
        self.assertIsNotNone(gate.missing_changeset_message(changed, added, RELEASED))

    def test_private_package_is_not_released(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "packages" / "internal").mkdir(parents=True)
            (root / "packages" / "internal" / "package.json").write_text(
                json.dumps({"name": "@branchleft/internal", "private": True})
            )
            (root / "packages" / "pub").mkdir(parents=True)
            (root / "packages" / "pub" / "package.json").write_text(
                json.dumps({"name": "@branchleft/pub"})
            )
            released = gate.released_package_dirs(root)
            self.assertEqual(released, {"packages/pub": "@branchleft/pub"})
            self.assertIsNone(
                gate.missing_changeset_message(
                    ["packages/internal/index.ts"], [], released
                )
            )


if __name__ == "__main__":
    unittest.main()

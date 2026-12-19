#!/usr/bin/env python3
"""Tests for tools/release_tag.py: the tag is cut only for a release merge, and only at the one shared version.

Run: python3 -m unittest discover -s tools/tests -p test_release_tag.py
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import release_tag as rt  # noqa: E402

SHA = "a" * 40


def release_pull(merge: str = SHA, merged: bool = True, head: str = rt.RELEASE_HEAD, base: str = "main") -> dict[str, object]:
    return {
        "head": {"ref": head},
        "base": {"ref": base},
        "merged_at": "2026-12-19T10:00:00Z" if merged else None,
        "merge_commit_sha": merge,
    }


def manifests(root: Path, versions: list[str]) -> None:
    for index, version in enumerate(versions):
        package = root / "packages" / f"p{index}"
        package.mkdir(parents=True)
        (package / "package.json").write_text(json.dumps({"name": f"p{index}", "version": version}))


class IsReleaseMergeTest(unittest.TestCase):
    def test_merged_release_head_into_main_at_sha_is_a_release(self) -> None:
        self.assertTrue(rt.is_release_merge([release_pull()], SHA))

    def test_unmerged_release_is_not_a_release(self) -> None:
        self.assertFalse(rt.is_release_merge([release_pull(merged=False)], SHA))

    def test_other_head_branch_is_not_a_release(self) -> None:
        self.assertFalse(rt.is_release_merge([release_pull(head="feature/x")], SHA))

    def test_base_other_than_main_is_not_a_release(self) -> None:
        self.assertFalse(rt.is_release_merge([release_pull(base="next")], SHA))

    def test_different_merge_commit_is_not_a_release(self) -> None:
        self.assertFalse(rt.is_release_merge([release_pull(merge="b" * 40)], SHA))

    def test_no_pulls_is_not_a_release(self) -> None:
        self.assertFalse(rt.is_release_merge([], SHA))


class CandidateTagTest(unittest.TestCase):
    def test_single_plain_version_gives_v_tag(self) -> None:
        self.assertEqual(rt.candidate_tag({"0.4.0"}), "v0.4.0")

    def test_disagreeing_versions_refuse(self) -> None:
        with self.assertRaisesRegex(rt.ReleaseError, "disagree"):
            rt.candidate_tag({"0.4.0", "0.4.1"})

    def test_no_packages_refuse(self) -> None:
        with self.assertRaisesRegex(rt.ReleaseError, "no packages"):
            rt.candidate_tag(set())

    def test_prerelease_refuses_because_publish_matches_plain_semver_only(self) -> None:
        with self.assertRaisesRegex(rt.ReleaseError, "not plain"):
            rt.candidate_tag({"0.4.0-rc.1"})


class DecideTest(unittest.TestCase):
    def test_release_merge_cuts_the_manifest_tag(self) -> None:
        self.assertEqual(rt.decide([release_pull()], SHA, {"1.2.3"}, False), rt.Decision(cut=True, tag="v1.2.3"))

    def test_ordinary_merge_cuts_nothing_even_with_bad_manifests(self) -> None:
        self.assertEqual(rt.decide([], SHA, {"1.0.0", "2.0.0"}, False), rt.Decision(cut=False))

    def test_existing_tag_is_never_cut_again(self) -> None:
        with self.assertRaisesRegex(rt.ReleaseError, "already exists"):
            rt.decide([release_pull()], SHA, {"1.2.3"}, True)

    def test_disagreeing_manifests_stop_a_release(self) -> None:
        with self.assertRaisesRegex(rt.ReleaseError, "disagree"):
            rt.decide([release_pull()], SHA, {"1.2.3", "1.2.4"}, False)


class ManifestVersionsTest(unittest.TestCase):
    def test_reads_every_package_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifests(root, ["0.4.0", "0.4.0"])
            self.assertEqual(rt.manifest_versions(root), {"0.4.0"})

    def test_reports_two_versions_as_two(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifests(root, ["0.4.0", "0.5.0"])
            self.assertEqual(rt.manifest_versions(root), {"0.4.0", "0.5.0"})

    def test_package_without_version_refuses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / "packages" / "p0"
            package.mkdir(parents=True)
            (package / "package.json").write_text(json.dumps({"name": "p0"}))
            with self.assertRaisesRegex(rt.ReleaseError, "no version"):
                rt.manifest_versions(root)


if __name__ == "__main__":
    unittest.main()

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
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import release_tag as rt  # noqa: E402

SHA = "a" * 40


REPO = "branchLeft/standards"


def release_pull(merge: str = SHA, merged: bool = True, head: str = rt.RELEASE_HEAD, base: str = "main", head_repo: str = REPO) -> dict[str, object]:
    return {
        "head": {"ref": head, "repo": {"full_name": head_repo}},
        "base": {"ref": base, "repo": {"full_name": REPO}},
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


    def test_pending_changeset_at_the_merge_refuses(self) -> None:
        with self.assertRaisesRegex(rt.ReleaseError, "pending"):
            rt.decide([release_pull()], SHA, {"1.2.3"}, False, 1)


class ForkTest(unittest.TestCase):
    def test_fork_branch_with_the_release_name_is_not_a_release(self) -> None:
        self.assertFalse(rt.is_release_merge([release_pull(head_repo="someone/standards")], SHA))


class PendingTest(unittest.TestCase):
    def test_readme_is_not_a_pending_changeset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".changeset").mkdir()
            (root / ".changeset" / "README.md").write_text("x")
            (root / ".changeset" / "a.md").write_text("x")
            self.assertEqual([p.name for p in rt.pending_changesets(root)], ["a.md"])


CUT_ORDER = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "release.yml"


def order_problems(text: str) -> list[str]:
    """What is wrong with where the tag is cut: it must be its own job, after detect, and never run version-packages."""
    problems: list[str] = []
    if "\n  cut-tag:\n" not in text:
        return ["no cut-tag job"]
    before, cut = text.split("\n  cut-tag:\n", 1)
    if "version-packages" in cut or "pnpm" in cut:
        problems.append("the cut-tag job runs pnpm or version-packages, so it could tag a rewritten manifest")
    if "group: release-tag-${{ github.sha }}" not in cut:
        problems.append("the cut-tag job is not in a per-commit concurrency group")
    head = text.split("\njobs:\n", 1)[0]
    if "group: release-pr" in head:
        problems.append("the release-pr group is at workflow level, so a cut-tag run can be cancelled by a later push")
    if "    concurrency:\n      group: release-pr\n" not in before:
        problems.append("the release-pr job lost its release-pr concurrency group")
    if cut.find("Detect a merged release pull request") > cut.find("- name: Cut the release tag"):
        problems.append("the cut runs before the detect step")
    if "version-packages" in before and "pending.outputs.count" not in before:
        problems.append("version-packages is no longer gated on pending changesets")
    return problems


class WorkflowOrderTest(unittest.TestCase):
    def test_real_workflow_cuts_in_its_own_job(self) -> None:
        self.assertEqual(order_problems(CUT_ORDER.read_text()), [])

    def test_sabotage_version_packages_in_the_cut_job_is_red(self) -> None:
        text = CUT_ORDER.read_text().replace("    steps:\n      - name: Checkout", "    steps:\n      - name: Checkout\n        run: pnpm version-packages\n      - name: Checkout", 1)
        self.assertTrue(any("version-packages" in p for p in order_problems(text)))

    def test_sabotage_shared_group_is_red(self) -> None:
        text = CUT_ORDER.read_text().replace("group: release-tag-${{ github.sha }}", "group: release-tag", 1)
        self.assertTrue(any("per-commit" in p for p in order_problems(text)))

    def test_sabotage_workflow_level_group_is_red(self) -> None:
        # The dropped-run race: the release-pr group back at workflow level covers cut-tag too.
        text = CUT_ORDER.read_text().replace(
            "    concurrency:\n      group: release-pr\n      cancel-in-progress: false\n", "", 1
        ).replace("\njobs:\n", "\nconcurrency:\n  group: release-pr\n  cancel-in-progress: false\n\njobs:\n", 1)
        self.assertTrue(any("workflow level" in p for p in order_problems(text)))


class AppTaggerTest(unittest.TestCase):
    def test_app_identity_is_accepted(self) -> None:
        self.assertTrue(rt.app_tagger({"name": "branchleft-release[bot]", "email": "1+branchleft-release[bot]@users.noreply.github.com"}))

    def test_other_identity_is_refused(self) -> None:
        self.assertFalse(rt.app_tagger({"name": "branchleft-agent[bot]", "email": "2+branchleft-agent[bot]@users.noreply.github.com"}))

    def test_missing_tagger_is_refused(self) -> None:
        self.assertFalse(rt.app_tagger(None))


class CutTaggerTest(unittest.TestCase):
    """cut creates the ref only when the tag object's tagger is the release App; the calls are faked."""

    def run_cut(self, tagger: dict[str, str]) -> tuple[list[tuple[str, str]], object]:
        calls: list[tuple[str, str]] = []

        def fake_api(method: str, endpoint: str, fields: dict[str, str]) -> object:
            calls.append((method, endpoint))
            if method == "POST" and endpoint.endswith("/git/tags"):
                return {"sha": "t" * 40}
            if method == "GET" and "/git/tags/" in endpoint:
                return {"sha": "t" * 40, "tagger": tagger}
            return {}

        decision = rt.Decision(cut=True, tag="v1.2.3")
        with mock.patch.object(rt, "checkout_head", return_value=SHA), mock.patch.object(rt, "plan", return_value=decision), mock.patch.object(rt, "gh_api", side_effect=fake_api):
            try:
                result: object = rt.cut(REPO, SHA, Path("."))
            except rt.ReleaseError as error:
                result = error
        return calls, result

    def test_wrong_tagger_refuses_and_creates_no_ref(self) -> None:
        calls, result = self.run_cut({"name": "branchleft-agent[bot]", "email": "2+branchleft-agent[bot]@users.noreply.github.com"})
        self.assertIsInstance(result, rt.ReleaseError)
        self.assertFalse(any(endpoint.endswith("/git/refs") for _, endpoint in calls), "a ref was created with the wrong tagger")

    def test_app_tagger_creates_the_ref(self) -> None:
        calls, result = self.run_cut({"name": "branchleft-release[bot]", "email": "1+branchleft-release[bot]@users.noreply.github.com"})
        self.assertEqual(result, rt.Decision(cut=True, tag="v1.2.3"))
        self.assertTrue(any(endpoint.endswith("/git/refs") for _, endpoint in calls))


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
        self.assertEqual(rt.decide([release_pull()], SHA, {"1.2.3"}, False, 0), rt.Decision(cut=True, tag="v1.2.3"))

    def test_ordinary_merge_cuts_nothing_even_with_bad_manifests(self) -> None:
        self.assertEqual(rt.decide([], SHA, {"1.0.0", "2.0.0"}, False, 0), rt.Decision(cut=False))

    def test_existing_tag_is_never_cut_again(self) -> None:
        with self.assertRaisesRegex(rt.ReleaseError, "already exists"):
            rt.decide([release_pull()], SHA, {"1.2.3"}, True, 0)

    def test_disagreeing_manifests_stop_a_release(self) -> None:
        with self.assertRaisesRegex(rt.ReleaseError, "disagree"):
            rt.decide([release_pull()], SHA, {"1.2.3", "1.2.4"}, False, 0)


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

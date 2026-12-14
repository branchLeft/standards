#!/usr/bin/env python3
"""Tests for tools/release_commit.py: the release commit is built through the API, and an unverified one leaves the branch untouched.

Each test works in a throwaway git repository. The GitHub API is replaced by a
fake that records every call, so the tests see what would be written to the
branch without contacting GitHub. Run: python3 -m unittest discover -s tools/tests -p test_release_commit.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import release_commit  # noqa: E402

REPO = "branchLeft/standards"
BRANCH = "changeset-release/main"
MESSAGE = "chore: version packages"
Call = tuple[str, str, "dict[str, object] | None"]


class FakeApi:
    """Stands in for gh api: records each call and answers the Git Data endpoints."""

    def __init__(self, verified: bool) -> None:
        self.verified = verified
        self.calls: list[Call] = []

    def __call__(self, method: str, endpoint: str, body: dict[str, object] | None = None) -> dict[str, object]:
        self.calls.append((method, endpoint, body))
        if endpoint.endswith("/git/blobs"):
            return {"sha": f"blob-{len(self.calls)}"}
        if endpoint.endswith("/git/trees"):
            return {"sha": "tree-new"}
        if endpoint.endswith("/git/commits"):
            return {"sha": "commit-new", "verification": {"verified": self.verified}}
        if "/git/refs" in endpoint and method in ("POST", "PATCH"):
            return {"ref": endpoint}
        raise AssertionError(f"unexpected call: {method} {endpoint}")

    def ref_writes(self) -> list[Call]:
        return [call for call in self.calls if "/git/refs" in call[1]]


def sh(*args: str) -> str:
    return subprocess.run(list(args), check=True, capture_output=True, text=True).stdout


class RepoCase(unittest.TestCase):
    """A repository with one commit holding a pending release: a changeset deleted, a package bumped, a changelog written."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        # A git hook exports GIT_DIR and GIT_INDEX_FILE for the repository it runs
        # in. The fixture must not inherit them, or it writes that repository's index.
        environment = mock.patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        for name in [name for name in os.environ if name.startswith("GIT_")]:
            del os.environ[name]
        os.chdir(tmp.name)
        sh("git", "init", "-q")
        Path(".changeset").mkdir()
        Path(".changeset/a.md").write_text("pending\n")
        Path("packages").mkdir()
        Path("packages/package.json").write_text('{"version": "0.1.0"}\n')
        Path("packages/CHANGELOG.md").write_text("# old\n")
        Path("tool.sh").write_text("#!/bin/sh\n")
        Path("keep.txt").write_text("keep\n")
        self.commit("initial")

    def commit(self, message: str) -> None:
        sh("git", "add", "-A")
        sh("git", "-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false", "commit", "-q", "-m", message)

    def pending_release(self) -> None:
        """Apply what `pnpm version-packages` does: delete the changeset, bump the version, write the changelog."""
        os.remove(".changeset/a.md")
        Path("packages/package.json").write_text('{"version": "0.2.0"}\n')
        Path("packages/CHANGELOG.md").write_text("# new\n")

    def release(self, api: FakeApi, ref_exists: bool) -> int:
        with (
            mock.patch.object(release_commit, "gh_api", side_effect=api),
            mock.patch.object(release_commit, "ref_exists", return_value=ref_exists),
        ):
            return release_commit.main(["--repo", REPO, "--branch", BRANCH, "--message", MESSAGE])


class ChangesTests(RepoCase):
    def test_added_modified_and_deleted_files_are_listed(self) -> None:
        self.pending_release()
        Path("new.txt").write_text("new\n")
        found = sorted((c.status, c.path) for c in release_commit.changes())
        self.assertEqual(
            found,
            [("A", "new.txt"), ("D", ".changeset/a.md"), ("M", "packages/CHANGELOG.md"), ("M", "packages/package.json")],
        )

    def test_a_rename_is_a_deletion_and_an_addition(self) -> None:
        sh("git", "mv", "keep.txt", "renamed.txt")
        found = sorted((c.status, c.path) for c in release_commit.changes())
        self.assertEqual(found, [("A", "renamed.txt"), ("D", "keep.txt")])

    def test_a_deletion_is_a_null_tree_entry(self) -> None:
        with mock.patch.object(release_commit, "gh_api", FakeApi(verified=True)):
            entry = release_commit.tree_entry(REPO, release_commit.Change("D", ".changeset/a.md"))
        self.assertEqual(entry, {"path": ".changeset/a.md", "mode": "100644", "type": "blob", "sha": None})

    def test_an_executable_keeps_its_mode(self) -> None:
        os.chmod("tool.sh", 0o755)
        with mock.patch.object(release_commit, "gh_api", FakeApi(verified=True)):
            entry = release_commit.tree_entry(REPO, release_commit.Change("M", "tool.sh"))
        self.assertEqual(entry["mode"], "100755")


class ReleaseTests(RepoCase):
    def test_a_verified_commit_creates_the_branch_on_head(self) -> None:
        self.pending_release()
        head = sh("git", "rev-parse", "HEAD").strip()
        tree = sh("git", "rev-parse", "HEAD^{tree}").strip()
        api = FakeApi(verified=True)
        self.assertEqual(self.release(api, ref_exists=False), 0)

        tree_call = next(call for call in api.calls if call[1].endswith("/git/trees"))
        self.assertEqual(tree_call[2] and tree_call[2]["base_tree"], tree)
        commit_call = next(call for call in api.calls if call[1].endswith("/git/commits"))
        self.assertEqual(commit_call[2], {"message": MESSAGE, "tree": "tree-new", "parents": [head]})
        self.assertEqual(
            api.ref_writes(),
            [("POST", f"repos/{REPO}/git/refs", {"ref": f"refs/heads/{BRANCH}", "sha": "commit-new"})],
        )

    def test_the_deleted_changeset_is_in_the_tree(self) -> None:
        self.pending_release()
        api = FakeApi(verified=True)
        self.release(api, ref_exists=False)
        tree_call = next(call for call in api.calls if call[1].endswith("/git/trees"))
        assert tree_call[2] is not None
        entries = tree_call[2]["tree"]
        assert isinstance(entries, list)
        self.assertIn({"path": ".changeset/a.md", "mode": "100644", "type": "blob", "sha": None}, entries)

    def test_a_verified_commit_moves_an_existing_branch_with_force(self) -> None:
        self.pending_release()
        api = FakeApi(verified=True)
        self.assertEqual(self.release(api, ref_exists=True), 0)
        self.assertEqual(
            api.ref_writes(),
            [("PATCH", f"repos/{REPO}/git/refs/heads/{BRANCH}", {"sha": "commit-new", "force": True})],
        )

    def test_an_unverified_commit_leaves_a_new_branch_untouched(self) -> None:
        self.pending_release()
        api = FakeApi(verified=False)
        with self.assertRaises(SystemExit) as caught:
            self.release(api, ref_exists=False)
        self.assertIn("did not verify", str(caught.exception))
        self.assertEqual(api.ref_writes(), [])

    def test_an_unverified_commit_leaves_an_existing_branch_untouched(self) -> None:
        self.pending_release()
        api = FakeApi(verified=False)
        with self.assertRaises(SystemExit) as caught:
            self.release(api, ref_exists=True)
        self.assertIn("the branch is untouched", str(caught.exception))
        self.assertEqual(api.ref_writes(), [])

    def test_nothing_changed_makes_no_api_call(self) -> None:
        api = FakeApi(verified=True)
        self.assertEqual(self.release(api, ref_exists=True), 0)
        self.assertEqual(api.calls, [])


if __name__ == "__main__":
    unittest.main()

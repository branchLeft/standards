"""Tests for changeset_gate.py. Run: python3 -m unittest scripts/test_changeset_gate.py"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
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

    def test_sibling_directory_is_not_the_package(self) -> None:
        changed = ["packages/tsconfig-extra/src/a.ts", "packages/tsconfigx"]
        self.assertIsNone(gate.missing_changeset_message(changed, [], RELEASED))

    def test_package_directory_itself_is_not_a_file_under_it(self) -> None:
        self.assertIsNone(gate.missing_changeset_message(["packages"], [], RELEASED))

    def test_nested_markdown_under_changeset_dir_does_not_count(self) -> None:
        self.assertFalse(gate.is_changeset(".changeset/sub/a.md"))
        self.assertTrue(gate.is_changeset(".changeset/a.md"))


def _always(_: str) -> bool:
    return True


RELEASE_DIFF = [
    ("M", "packages/tsconfig/package.json"),
    ("M", "packages/tsconfig/CHANGELOG.md"),
    ("A", "packages/vitest-config/CHANGELOG.md"),
    ("D", ".changeset/brave-cats.md"),
]


class ReleasePullRequestTest(unittest.TestCase):
    def release(
        self,
        head: str | None = gate.RELEASE_BRANCH,
        author: str | None = gate.RELEASE_AUTHOR,
        changes: list[tuple[str, str]] | None = None,
        version_only: Callable[[str], bool] = _always,
    ) -> bool:
        diff = RELEASE_DIFF if changes is None else changes
        return gate.is_release_pull_request(head, author, diff, version_only)

    def test_genuine_release_pull_request_is_exempt(self) -> None:
        self.assertTrue(self.release())

    def test_same_diff_from_another_branch_is_not_exempt(self) -> None:
        self.assertFalse(self.release(head="feature/bump"))
        self.assertFalse(self.release(head=None))

    def test_same_diff_from_another_author_is_not_exempt(self) -> None:
        self.assertFalse(self.release(author="octocat"))
        self.assertFalse(self.release(author=None))

    def test_extra_source_file_is_not_exempt(self) -> None:
        extra = [*RELEASE_DIFF, ("M", "packages/tsconfig/src/a.ts")]
        self.assertFalse(self.release(changes=extra))

    def test_workflow_or_script_edit_is_not_exempt(self) -> None:
        for path in (".github/workflows/ci.yml", "scripts/changeset_gate.py"):
            self.assertFalse(self.release(changes=[*RELEASE_DIFF, ("M", path)]))

    def test_manifest_change_beyond_version_is_not_exempt(self) -> None:
        self.assertFalse(self.release(version_only=lambda _: False))

    def test_added_or_deleted_manifest_is_not_exempt(self) -> None:
        for status in ("A", "D"):
            changes = [(status, "packages/new/package.json"), *RELEASE_DIFF]
            self.assertFalse(self.release(changes=changes))

    def test_deleted_changelog_is_not_exempt(self) -> None:
        changes = [("D", "packages/tsconfig/CHANGELOG.md"), *RELEASE_DIFF]
        self.assertFalse(self.release(changes=changes))

    def test_added_or_modified_changeset_is_not_exempt(self) -> None:
        for status in ("A", "M"):
            changes = [*RELEASE_DIFF, (status, ".changeset/new.md")]
            self.assertFalse(self.release(changes=changes))

    def test_changeset_config_is_not_exempt(self) -> None:
        changes = [*RELEASE_DIFF, ("D", ".changeset/config.json")]
        self.assertFalse(self.release(changes=changes))

    def test_nested_package_file_is_not_exempt(self) -> None:
        changes = [("M", "packages/tsconfig/sub/package.json")]
        self.assertFalse(self.release(changes=changes))

    def test_empty_diff_is_not_exempt(self) -> None:
        self.assertFalse(self.release(changes=[]))

    def test_symlinked_changelog_is_not_exempt(self) -> None:
        self.assertFalse(
            gate.is_release_pull_request(
                gate.RELEASE_BRANCH,
                gate.RELEASE_AUTHOR,
                RELEASE_DIFF,
                _always,
                frozenset({"packages/tsconfig/CHANGELOG.md"}),
            )
        )


class OnlyVersionDiffersTest(unittest.TestCase):
    def test_version_bump_only(self) -> None:
        before = json.dumps({"name": "a", "version": "0.9.1", "x": [1]})
        after = json.dumps({"name": "a", "version": "0.10.0", "x": [1]})
        self.assertTrue(gate.only_version_differs(before, after))

    def test_other_field_changed(self) -> None:
        before = json.dumps({"name": "a", "version": "0.9.1", "scripts": {}})
        after = json.dumps(
            {"name": "a", "version": "0.9.2", "scripts": {"postinstall": "x"}}
        )
        self.assertFalse(gate.only_version_differs(before, after))

    def test_field_added_or_removed(self) -> None:
        before = json.dumps({"name": "a", "version": "0.9.1"})
        self.assertFalse(
            gate.only_version_differs(before, json.dumps({"name": "a", "version": "0.9.2", "bin": "x"}))
        )
        self.assertFalse(gate.only_version_differs(before, json.dumps({"version": "0.9.2"})))

    def test_version_must_be_plain_semver(self) -> None:
        before = json.dumps({"version": "0.9.1"})
        for bad in ("latest", "file:../x", "1.2", 3):
            self.assertFalse(gate.only_version_differs(before, json.dumps({"version": bad})))

    def test_version_with_trailing_newline_is_refused(self) -> None:
        before = json.dumps({"version": "0.9.1"})
        self.assertFalse(gate.only_version_differs(before, json.dumps({"version": "1.0.0\n"})))
        self.assertFalse(gate.only_version_differs(before, json.dumps({"version": "1.0.0\n1"})))

    def test_unparseable_is_refused(self) -> None:
        self.assertFalse(gate.only_version_differs("{", "{}"))
        self.assertFalse(gate.only_version_differs("[]", "[]"))


GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.invalid",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.invalid",
}


class MainEndToEndTest(unittest.TestCase):
    """Runs main() against a real repository: the CI path the unit tests do not reach."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.git("init", "-q", "-b", "main")
        self.write("packages/tsconfig/package.json", {"name": "@b/t", "version": "0.9.1"})
        self.write_text(".changeset/old.md", "---\n---\nold\n")
        self.write_text(".changeset/README.md", "readme\n")
        self.commit("base")
        self.git("checkout", "-q", "-b", "feature")

    def git(self, *args: str) -> None:
        subprocess.run(
            ["git", *args], cwd=self.root, check=True, capture_output=True,
            env={**os.environ, **GIT_ENV},
        )

    def write_text(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def write(self, rel: str, data: dict[str, str]) -> None:
        self.write_text(rel, json.dumps(data))

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def run_gate(self, head: str | None = None, author: str | None = None) -> int:
        # The gate locates the repository from its own file, so point it at the temp one.
        original = gate.__file__
        gate.__file__ = str(self.root / "scripts" / "changeset_gate.py")
        args = ["--base", "main"]
        if head is not None:
            args += ["--head-ref", head]
        if author is not None:
            args += ["--author", author]
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
                io.StringIO()
            ):
                return gate.main(args)
        finally:
            gate.__file__ = original

    def release_diff(self, manifest: dict[str, str] | None = None) -> None:
        manifest = manifest or {"name": "@b/t", "version": "0.10.0"}
        self.write("packages/tsconfig/package.json", manifest)
        self.write_text("packages/tsconfig/CHANGELOG.md", "# changes\n")
        (self.root / ".changeset" / "old.md").unlink()
        self.commit("chore: version packages")

    def test_release_branch_by_release_author_passes(self) -> None:
        self.release_diff()
        self.assertEqual(self.run_gate(gate.RELEASE_BRANCH, gate.RELEASE_AUTHOR), 0)

    def test_same_diff_without_the_release_identity_fails(self) -> None:
        self.release_diff()
        self.assertEqual(self.run_gate(), 1)
        self.assertEqual(self.run_gate("feature", gate.RELEASE_AUTHOR), 1)
        self.assertEqual(self.run_gate(gate.RELEASE_BRANCH, "octocat"), 1)

    def test_release_author_is_the_release_app_not_github_token_or_agent_app(self) -> None:
        # The release workflow opens its pull request with the branchleft-release App
        # token, so CI runs on it; neither the GITHUB_TOKEN identity nor the agents'
        # App identity is exempt.
        self.assertEqual(gate.RELEASE_AUTHOR, "branchleft-release[bot]")
        self.release_diff()
        self.assertEqual(self.run_gate(gate.RELEASE_BRANCH, "branchleft-release[bot]"), 0)
        self.assertEqual(self.run_gate(gate.RELEASE_BRANCH, "github-actions[bot]"), 1)
        self.assertEqual(self.run_gate(gate.RELEASE_BRANCH, "branchleft-agent[bot]"), 1)

    def test_release_identity_with_a_tampered_manifest_fails(self) -> None:
        self.release_diff({"name": "@b/t", "version": "0.10.0", "scripts": {"x": "y"}})
        self.assertEqual(self.run_gate(gate.RELEASE_BRANCH, gate.RELEASE_AUTHOR), 1)

    def test_modified_existing_changeset_does_not_count_as_added(self) -> None:
        self.write_text("packages/tsconfig/src.ts", "x\n")
        self.write_text(".changeset/old.md", "---\n---\nedited\n")
        self.commit("change")
        self.assertEqual(self.run_gate("feature", "octocat"), 1)

    def test_symlinked_release_changelog_fails(self) -> None:
        self.write("packages/tsconfig/package.json", {"name": "@b/t", "version": "0.10.0"})
        os.symlink("package.json", self.root / "packages" / "tsconfig" / "CHANGELOG.md")
        (self.root / ".changeset" / "old.md").unlink()
        self.commit("chore: version packages")
        self.assertEqual(self.run_gate(gate.RELEASE_BRANCH, gate.RELEASE_AUTHOR), 1)

    def test_non_ascii_package_path_needs_a_changeset(self) -> None:
        # Git quotes this path in plain diff output, which would hide it from the gate.
        self.write_text("packages/tsconfig/é.ts", "x\n")
        self.commit("change")
        self.assertEqual(self.run_gate("feature", "octocat"), 1)

    def test_added_changeset_passes(self) -> None:
        self.write_text("packages/tsconfig/src.ts", "x\n")
        self.write_text(".changeset/new.md", "---\n---\nnew\n")
        self.commit("change")
        self.assertEqual(self.run_gate("feature", "octocat"), 0)


if __name__ == "__main__":
    unittest.main()

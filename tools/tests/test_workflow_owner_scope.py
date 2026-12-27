"""REPO-15: which CI files need a code owner, and that an unowned one fails."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from typing import Dict, List

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import workflow_owner_scope as scope  # noqa: E402

WORKFLOW = ".github/workflows/x.yml"
CALLEE = ".github/workflows/y.yml"
READ = "permissions:\n  contents: read\n"
PLAIN = "on: push\n" + READ + "jobs:\n  a:\n    runs-on: x\n    steps:\n      - run: echo hi\n"


def step(body: str) -> str:
    return "on: push\n" + READ + "jobs:\n  a:\n    steps:\n      - " + body + "\n"


def jobs(body: str) -> str:
    return "on: push\n" + READ + "jobs:\n  a:\n    " + body + "\n"


SECRET = step("run: x\n        env:\n          K: ${{ secrets.KEY }}")
CALL = jobs("uses: ./.github/workflows/y.yml")
REUSABLE = "on: workflow_call\n" + READ + "jobs:\n  a:\n    steps:\n      - run: x\n"


class Tree(unittest.TestCase):
    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)

    def write(self, files: Dict[str, str]) -> None:
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text, encoding="utf-8")

    def needs_owner(self, files: Dict[str, str]) -> List[str]:
        self.write(files)
        return sorted(scope.judge(self.root, "org/repo"))

    def assert_owners(self, text: str) -> None:
        self.assertEqual(self.needs_owner({WORKFLOW: text}), [WORKFLOW], text)

    def assert_ordinary(self, text: str) -> None:
        self.assertEqual(self.needs_owner({WORKFLOW: text}), [], text)


class Workflows(Tree):
    def test_secrets(self) -> None:
        for text in (
            SECRET,
            step("run: x\n        env:\n          K: ${{ SECRETS['KEY'] }}"),
            step("run: x\n        env:\n          K: ${{ toJSON(secrets) }}"),
            step("run: x\n        env:\n          K: ${{ secrets[matrix.name] }}"),
            step("run: x\n        env:\n          K: ${{ format('}}', secrets.KEY) }}"),
            step("run: x\n        if: secrets.KEY != ''"),
            step("run: x\n        env:\n          K: \"${{ \\x73ecrets.KEY }}\""),
            step("run: x\n        env:\n          K: ${{ secrets.GITHUB_TOKEN_2 }}"),
            jobs("uses: ./.github/workflows/y.yml\n    secrets: inherit"),
            jobs("secrets: {K: v}"),
            "on:\n  workflow_call:\n    secrets:\n      K: {required: true}\n" + READ + "jobs: {}\n",
        ):
            self.write({CALLEE: REUSABLE})
            self.assertIn(WORKFLOW, self.needs_owner({WORKFLOW: text}), text)

    def test_environment_and_triggers(self) -> None:
        for text in (
            jobs("environment: prod"),
            jobs("environment: {name: prod}"),
            "on: pull_request_target\n" + READ + "jobs: {}\n",
            "on: [push, workflow_run]\n" + READ + "jobs: {}\n",
            "on:\n  workflow_run:\n    workflows: [a]\n" + READ + "jobs: {}\n",
        ):
            self.assert_owners(text)

    def test_permissions_beyond_read(self) -> None:
        for text in (
            "on: push\npermissions: write-all\njobs: {}\n",
            "on: push\npermissions:\n  id-token: write\njobs: {}\n",
            "on: push\npermissions:\njobs: {}\n",
            jobs("permissions: {contents: write}"),
            "on: push\nx: &p {contents: write}\n" + READ + "jobs:\n  a:\n    permissions: *p\n",
            "on: push\n" + READ + "Permissions: write-all\njobs: {}\n",
        ):
            self.assert_owners(text)

    def test_no_top_level_permissions_block(self) -> None:
        self.assert_owners("on: push\njobs:\n  a:\n    steps:\n      - run: echo hi\n")
        self.assert_owners("on: push\njobs:\n  a:\n    permissions: {contents: read}\n")

    def test_what_cannot_be_judged(self) -> None:
        for text in (
            "on: [push\n",
            jobs("<<: {x: y}"),
            PLAIN + "# a\u2028permissions: write-all\n",
            "on: push\n" + READ + "jobs: [a]\n",
            "on: push\n" + READ + "jobs:\n  a: x\n",
            PLAIN + "---\n" + PLAIN,
        ):
            self.assert_owners(text)
        (self.root / WORKFLOW).write_bytes(PLAIN.encode("utf-16"))
        self.assertEqual(sorted(scope.judge(self.root)), [WORKFLOW])

    def test_an_anchor_cycle_is_the_owner_s_without_an_exception(self) -> None:
        for text in (PLAIN + "x: &a [*a]\n", PLAIN + "x: &a {b: [*a]}\n"):
            self.assert_owners(text)
        loop: List[object] = []
        loop.append(loop)
        with mock.patch.object(scope, "load_yaml", return_value={"x": loop}):
            self.assertEqual(scope.judge(self.root)[WORKFLOW], ["has an anchor that holds itself"])

    def test_a_shared_anchor_is_not_a_cycle(self) -> None:
        self.assertFalse(scope.has_cycle(scope.load_yaml("a: &x [1]\nb: *x\nc: [*x, *x]\n")))

    def test_standards_gates(self) -> None:
        for text in (
            jobs("uses: branchLeft/standards/.github/workflows/standards.yml@v1.0.0"),
            step("run: .standards/tools/check.sh ."),
            step("run: x\n        working-directory: .standards/tools"),
            step("run: bash .claude/hooks/run_tests.sh"),
        ):
            self.assert_owners(text)

    def test_ordinary_workflows_are_released(self) -> None:
        for text in (
            PLAIN,
            step("run: x\n        env:\n          T: ${{ secrets.GITHUB_TOKEN }}"),
            "on: push\npermissions: read-all\njobs: {}\n",
            "on: push\npermissions: {}\njobs: {}\n",
            step("run: |\n          # secrets and .standards/tools/ in a comment\n          echo no secrets here"),
            step("uses: o/r@v1\n      - uses: ./.github/actions/a\n      - run: bash .github/scripts/s.sh"),
        ):
            self.assert_ordinary(text)

    def test_documents_are_not_workflows(self) -> None:
        self.assertEqual(self.needs_owner({".github/workflows/x.md": "secrets\n"}), [])
        self.assertEqual(self.needs_owner({".github/workflows/x.sh": "x\n"}), [".github/workflows/x.sh"])

    def test_a_linked_workflow_is_the_owner_s(self) -> None:
        self.write({"other.yml": PLAIN})
        (self.root / ".github/workflows").mkdir(parents=True)
        (self.root / WORKFLOW).symlink_to(self.root / "other.yml")
        self.assertEqual(sorted(scope.judge(self.root)), [WORKFLOW])


class Calls(Tree):
    def test_a_caller_of_a_workflow_that_is_not_ordinary(self) -> None:
        for uses in (CALL, jobs("uses: org/repo/.github/workflows/y.yml@main")):
            found = self.needs_owner({WORKFLOW: uses, CALLEE: SECRET})
            self.assertIn(WORKFLOW, found)

    def test_a_workflow_called_by_one_that_is_not_ordinary(self) -> None:
        for uses in (
            CALL + "    environment: prod\n",
            jobs("uses: org/repo/.github/workflows/y.yml@main"),
        ):
            found = self.needs_owner({WORKFLOW: uses, CALLEE: REUSABLE})
            self.assertEqual(found, [WORKFLOW, CALLEE], uses)

    def test_the_two_directions_reach_a_fixed_point(self) -> None:
        other = ".github/workflows/z.yml"
        leaf = ".github/workflows/w.yml"
        found = self.needs_owner(
            {
                # z calls y; y is not ordinary only because x, which is not, calls it.
                other: jobs("uses: ./.github/workflows/y.yml\n  b:\n    uses: ./.github/workflows/w.yml"),
                WORKFLOW: CALL + "    environment: prod\n",
                CALLEE: REUSABLE,
                leaf: REUSABLE,
            }
        )
        self.assertEqual(found, sorted([leaf, WORKFLOW, CALLEE, other]))

    def test_what_a_workflow_that_cannot_be_read_may_call_is_the_owner_s(self) -> None:
        call = jobs("uses: ./.github/workflows/y.yml\n    secrets: inherit")
        for text in (
            call + "# a\u2028b\n",
            call.replace("uses: ", "uses:\t"),
            call + "x: &a [*a]\n",
            jobs("<<: {uses: ./.github/workflows/y.yml}"),
            "on: [push\n",
        ):
            found = self.needs_owner({WORKFLOW: text, CALLEE: REUSABLE})
            self.assertEqual(found, [WORKFLOW, CALLEE], text)
        (self.root / WORKFLOW).unlink()
        self.write({"other.yml": CALL})
        (self.root / WORKFLOW).symlink_to(self.root / "other.yml")
        self.assertEqual(sorted(scope.judge(self.root)), [WORKFLOW, CALLEE])

    def test_ordinary_calls_are_released(self) -> None:
        self.assertEqual(self.needs_owner({WORKFLOW: CALL, CALLEE: REUSABLE}), [])
        library = "branchLeft/github-workflows/.github/workflows/"
        for uses in (library + "docs-lint.yml@v1.3.4", library + "image-scan.yml@" + "a" * 40):
            self.assertNotIn(WORKFLOW, self.needs_owner({WORKFLOW: jobs("uses: " + uses)}), uses)

    def test_every_other_call_is_the_owner_s(self) -> None:
        library = "branchLeft/github-workflows/.github/workflows/"
        for uses in (
            library + "ansible-gated-step.yml@v2.2.1",
            library + "docs-lint.yml@main",
            "o/r/.github/workflows/docs-lint.yml@v1.0.0",
            "./.github/workflows/absent.yml",
            "./src/.github/workflows/y.yml",
        ):
            self.assert_owners(jobs("uses: " + uses))


class Folders(Tree):
    def test_every_file_under_actions_and_scripts_whatever_it_holds(self) -> None:
        files = {
            ".github/scripts/s.sh": "echo hi\n",
            ".github/scripts/d/README.md": "words\n",
            ".github/scripts/data": "",
            ".github/actions/a/action.yml": "runs:\n  using: composite\n  steps: []\n",
            ".github/actions/a/test_a.py": "x = 1\n",
        }
        self.assertEqual(self.needs_owner(files), sorted(files))
        self.write({".github/CODEOWNERS": "/.github/ @o\n"})
        self.assertEqual(scope.unowned(self.root), {})


class Ownership(Tree):
    def run_gate(self) -> int:
        done = subprocess.run(
            [sys.executable, str(TOOLS / "workflow_owner_scope.py"), str(self.root)],
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode

    def test_unowned_fails_and_owned_passes(self) -> None:
        self.write({WORKFLOW: SECRET, ".github/workflows/plain.yml": PLAIN})
        self.assertEqual(self.run_gate(), 1)
        self.write({".github/CODEOWNERS": "/.github/workflows/x.yml @o/team\n"})
        self.assertEqual(self.run_gate(), 0)
        self.write({".github/scripts/s.sh": "echo hi\n"})
        self.assertEqual(self.run_gate(), 1)

    def test_no_codeowners_passes_only_an_ordinary_repository(self) -> None:
        self.write({WORKFLOW: PLAIN})
        self.assertEqual(self.run_gate(), 0)

    def test_no_setting_softens_the_failure(self) -> None:
        self.write({WORKFLOW: SECRET, ".standards.mode": "warn\n", ".standardsignore": "* REPO-15 x\n"})
        self.assertEqual(self.run_gate(), 1)

    def test_a_later_line_can_release_and_one_star_stays_shallow(self) -> None:
        codeowners = "/.github/ @o\n/.github/workflows/x.yml\n"
        self.assertEqual(scope.owners_of(codeowners, WORKFLOW), [])
        self.assertEqual(scope.owners_of("/.github/scripts/* @o\n", ".github/scripts/d/e.sh"), [])
        self.assertEqual(scope.owners_of("/.github/scripts/ @o\n", ".github/scripts/d/e.sh"), ["@o"])
        self.assertEqual(scope.owners_of("!/.github/ @o\n", WORKFLOW), [])


class Sabotage(Tree):
    """Break one control and the unowned fixture slips through; restored, it fails."""

    def test_each_control_is_what_catches_its_fixture(self) -> None:
        for control, broken, files, caught in (
            ("references_secret", False, {WORKFLOW: SECRET}, WORKFLOW),
            ("grants_write", False, {WORKFLOW: "on: push\npermissions: write-all\njobs: {}\n"}, WORKFLOW),
            ("trigger_names", [], {WORKFLOW: "on: pull_request_target\n" + READ + "jobs: {}\n"}, WORKFLOW),
            ("runs_a_gate", False, {WORKFLOW: step("run: .standards/tools/a.sh")}, WORKFLOW),
            ("has_cycle", False, {WORKFLOW: PLAIN + "x: &a [*a]\n"}, WORKFLOW),
            ("spread", None, {WORKFLOW: CALL + "    environment: p\n", CALLEE: REUSABLE}, CALLEE),
            (
                "unread",
                scope.Workflow(reasons=["cannot be read"]),
                {WORKFLOW: CALL + "# a\u2028b\n", CALLEE: REUSABLE},
                CALLEE,
            ),
            ("files_under", [], {".github/scripts/s.sh": "x\n"}, ".github/scripts/s.sh"),
            ("owners_of", ["@anyone"], {WORKFLOW: SECRET}, WORKFLOW),
        ):
            with self.subTest(control=control):
                self.write(files)
                # BaseLoader itself refuses some recursive documents; load the cycle past it.
                loop: List[object] = []
                loop.append(loop)
                real = scope.load_yaml
                loader = (lambda text: {**real(PLAIN), "x": loop}) if control == "has_cycle" else real
                with mock.patch.object(scope, "load_yaml", loader):
                    with mock.patch.object(scope, control, return_value=broken):
                        self.assertNotIn(caught, scope.unowned(self.root))
                    self.assertIn(caught, scope.unowned(self.root))


class Typed(unittest.TestCase):
    def test_mypy_strict_is_clean(self) -> None:
        python = os.environ.get("GUARDRAILS_MYPY_PYTHON") or sys.executable
        if subprocess.run([python, "-c", "import mypy"], capture_output=True, check=False).returncode:
            if os.environ.get("CI"):
                self.fail("mypy is not importable by %s; CI must install it first" % python)
            self.skipTest("mypy is not installed here; CI runs it")
        done = subprocess.run(
            [python, "-m", "mypy", "--strict", "--disallow-any-explicit", "--python-version", "3.10",
             "--no-incremental", str(TOOLS / "workflow_owner_scope.py")],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)


if __name__ == "__main__":
    unittest.main()

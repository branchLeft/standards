"""REPO-15: what makes a file secret-bearing, and that an unowned one fails."""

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
PLAIN = "on: push\npermissions:\n  contents: read\njobs:\n  a:\n    runs-on: x\n    steps:\n      - run: echo hi\n"


def step(body: str) -> str:
    return "on: push\njobs:\n  a:\n    steps:\n      - " + body + "\n"


class Tree(unittest.TestCase):
    def setUp(self) -> None:
        holder = tempfile.TemporaryDirectory()
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name)

    def write(self, files: Dict[str, str]) -> None:
        for name, text in files.items():
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(text, encoding="utf-8")

    def bearing(self, files: Dict[str, str]) -> List[str]:
        self.write(files)
        return sorted(scope.judge(self.root, "org/repo"))

    def assert_bearing(self, text: str) -> None:
        self.assertEqual(self.bearing({WORKFLOW: text}), [WORKFLOW], text)


class Bearing(Tree):
    def test_secret_references(self) -> None:
        for text in (
            step("run: x\n        env:\n          K: ${{ secrets.KEY }}"),
            step("run: x\n        env:\n          K: ${{ SECRETS['KEY'] }}"),
            step("run: x\n        env:\n          K: ${{ toJSON(secrets) }}"),
            step("run: x\n        env:\n          K: ${{ secrets[matrix.name] }}"),
            step("run: x\n        env:\n          K: ${{ format('}}', secrets.KEY) }}"),
            step("run: x\n        if: secrets.KEY != ''"),
            step("run: x\n        env:\n          K: \"${{ \\x73ecrets.KEY }}\""),
            step("run: x\n        env:\n          K: ${{ secrets.GITHUB_TOKEN_2 }}"),
            "on: push\njobs:\n  a:\n    uses: o/r/.github/workflows/y.yml@v1\n    secrets: inherit\n",
            "on: push\njobs:\n  a: {uses: o/r/.github/workflows/y.yml@v1, \"secrets\": {K: v}}\n",
            "on: push\njobs:\n  a:\n    uses: branchLeft/github-workflows/.github/workflows/docs-lint.yml@v1.0.0\n"
            "    secrets: inherit\n",
        ):
            self.assert_bearing(text)

    def test_environment_permissions_and_triggers(self) -> None:
        for text in (
            "on: push\njobs:\n  a:\n    environment: prod\n",
            "on: push\njobs: {a: {environment: {name: prod}}}\n",
            "on: push\npermissions: write-all\njobs: {}\n",
            "on: push\npermissions:\n  id-token: write\njobs: {}\n",
            "on: push\njobs:\n  a:\n    permissions: {contents: write}\n",
            "on: push\nx: &p {contents: write}\njobs:\n  a:\n    permissions: *p\n",
            "on: pull_request_target\njobs: {}\n",
            "on: [push, workflow_run]\njobs: {}\n",
            "on:\n  workflow_run:\n    workflows: [a]\njobs: {}\n",
        ):
            self.assert_bearing(text)

    def test_what_cannot_be_judged_is_bearing(self) -> None:
        for text in (
            "on: [push\n",
            "on: push\njobs:\n  a:\n    <<: {x: y}\n",
            PLAIN + "# a\u2028permissions: write-all\n",
        ):
            self.assert_bearing(text)

    def test_checks_on_the_owner_paths(self) -> None:
        for text in (
            "on: push\njobs:\n  a:\n    uses: branchLeft/standards/.github/workflows/standards.yml@v1\n",
            step("run: python3 tools/check_codeowners.py"),
        ):
            self.assert_bearing(text)

    def test_ordinary_workflows_are_released(self) -> None:
        for text in (
            PLAIN,
            step("run: x\n        env:\n          T: ${{ secrets.GITHUB_TOKEN }}"),
            "on: push\npermissions: read-all\njobs: {}\n",
            step("run: |\n          # secrets and CODEOWNERS in a comment\n          echo no secrets here"),
        ):
            self.assertEqual(self.bearing({WORKFLOW: text}), [], text)


class Following(Tree):
    SECRET = step("run: x\n        env:\n          K: ${{ secrets.KEY }}")

    def test_a_caller_of_a_bearing_workflow_is_bearing(self) -> None:
        caller = "on: push\njobs:\n  a:\n    uses: ./.github/workflows/y.yml\n"
        for uses in (caller, caller.replace("./", "org/repo/").replace("y.yml", "y.yml@main")):
            found = self.bearing({WORKFLOW: uses, ".github/workflows/y.yml": self.SECRET})
            self.assertIn(WORKFLOW, found)

    def test_what_a_bearing_workflow_runs_is_bearing(self) -> None:
        found = self.bearing(
            {
                WORKFLOW: self.SECRET.replace("run: x", "uses: ./.github/actions/a\n      - run: bash .github/scripts/s.sh"),
                ".github/actions/a/action.yml": "runs:\n  using: composite\n  steps: []\n",
                ".github/actions/a/helper.py": "print(1)\n",
                ".github/actions/a/README.md": "secrets\n",
                ".github/scripts/s.sh": "python3 .github/scripts/t.py\n",
                ".github/scripts/t.py": "import u\n",
                ".github/scripts/u.py": "x = 1\n",
            }
        )
        self.assertEqual(
            found,
            [
                ".github/actions/a/action.yml",
                ".github/actions/a/helper.py",
                ".github/scripts/s.sh",
                ".github/scripts/t.py",
                ".github/scripts/u.py",
                WORKFLOW,
            ],
        )

    def test_every_import_of_a_script_beside_a_bearing_one_is_followed(self) -> None:
        run = self.SECRET.replace("run: x", "run: python3 .github/scripts/main.py")
        for line in (
            "import helper",
            "import os, helper",
            "from .helper import go",
            "from scripts.helper import go",
            "import scripts.helper",
            "require('./helper')",
        ):
            found = self.bearing(
                {WORKFLOW: run, ".github/scripts/main.py": line + "\n", ".github/scripts/helper.py": "x = 1\n"}
            )
            self.assertIn(".github/scripts/helper.py", found, line)

    def test_an_inline_import_names_its_script(self) -> None:
        for line in ("import os, helper", "from scripts.helper import go", "import scripts.helper"):
            self.assertEqual(
                scope.script_references([line], [".github/scripts/helper.py"]), [".github/scripts/helper.py"], line
            )

    def test_an_action_under_a_checkout_path_is_followed(self) -> None:
        found = self.bearing(
            {
                WORKFLOW: self.SECRET.replace("run: x", "uses: ./src/.github/actions/a"),
                ".github/actions/a/action.yml": "runs:\n  using: composite\n  steps: []\n",
            }
        )
        self.assertEqual(found, [".github/actions/a/action.yml", WORKFLOW])

    def test_a_local_path_that_cannot_be_read_is_bearing(self) -> None:
        for uses in ("./src/tools/a", "./../a", "./.github/actions/${{ matrix.a }}"):
            self.assert_bearing(step("uses: " + uses))

    def test_another_repository_s_reusable_workflow(self) -> None:
        call = "on: push\njobs:\n  a:\n    uses: %s\n"
        library = "branchLeft/github-workflows/.github/workflows/"
        for uses in (
            library + "ansible-gated-step.yml@v2.2.1",
            library + "docs-lint.yml@main",
            "o/r/.github/workflows/docs-lint.yml@v1.0.0",
            "org/repo/.github/workflows/x.yml@topic",
        ):
            self.assert_bearing(call % uses)
        for uses in (library + "docs-lint.yml@v1.3.4", library + "image-scan.yml@" + "a" * 40):
            self.assertEqual(self.bearing({WORKFLOW: call % uses}), [], uses)

    def test_a_named_folder_takes_every_script(self) -> None:
        found = self.bearing(
            {
                WORKFLOW: self.SECRET.replace("run: x", "run: cd .github/scripts && ./$NAME"),
                ".github/scripts/one": "x\n",
            }
        )
        self.assertIn(".github/scripts/one", found)

    def test_a_guard_test_makes_its_runner_bearing(self) -> None:
        found = self.bearing(
            {
                WORKFLOW: "on: push\nenv:\n  D: x\njobs:\n  a:\n    env:\n      D: .github/actions/a\n"
                "    steps:\n      - run: python3 -m unittest discover -s \"$D\"\n",
                ".github/actions/a/action.yml": "runs:\n  using: composite\n  steps: []\n",
                ".github/actions/a/test_a.py": "PATH = 'CODEOWNERS'\n",
            }
        )
        self.assertIn(WORKFLOW, found)


class Ownership(Tree):
    SECRET = step("run: x\n        env:\n          K: ${{ secrets.KEY }}")

    def run_gate(self) -> int:
        done = subprocess.run(
            [sys.executable, str(TOOLS / "workflow_owner_scope.py"), str(self.root)],
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode

    def test_secret_without_owner_fails_and_with_owner_passes(self) -> None:
        self.write({WORKFLOW: self.SECRET, ".github/workflows/plain.yml": PLAIN})
        self.assertEqual(self.run_gate(), 1)
        self.write({".github/CODEOWNERS": "/.github/workflows/x.yml @o/team\n"})
        self.assertEqual(self.run_gate(), 0)

    def test_no_setting_softens_the_failure(self) -> None:
        self.write({WORKFLOW: self.SECRET, ".standards.mode": "warn\n", ".standardsignore": "* REPO-15 x\n"})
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
        for control, broken, text in (
            ("references_secret", False, step("run: x\n        env:\n          K: ${{ secrets.KEY }}")),
            ("grants_write", False, "on: push\npermissions: write-all\njobs: {}\n"),
            ("trigger_names", [], "on: pull_request_target\njobs: {}\n"),
            ("owners_of", ["@anyone"], step("run: x\n        env:\n          K: ${{ secrets.KEY }}")),
        ):
            with self.subTest(control=control):
                self.write({WORKFLOW: text})
                with mock.patch.object(scope, control, return_value=broken):
                    self.assertEqual(sorted(scope.unowned(self.root)), [])
                self.assertEqual(sorted(scope.unowned(self.root)), [WORKFLOW])

    def test_each_following_control_is_what_catches_its_fixture(self) -> None:
        run = step("run: python3 .github/scripts/main.py\n        env:\n          K: ${{ secrets.KEY }}")
        self.write(
            {
                ".github/scripts/main.py": "import os, x\n",
                ".github/scripts/helper.py": "x = 1\n",
                ".github/actions/a/action.yml": "runs:\n  using: composite\n  steps: []\n",
                ".github/CODEOWNERS": "/.github/workflows/ @o\n/.github/scripts/main.py @o\n",
            }
        )
        for control, broken, text, caught in (
            ("neighbours", [], run, ".github/scripts/helper.py"),
            (
                "local_targets",
                [".github/workflows/x.yml"],
                step("uses: ./src/.github/actions/a\n        env:\n          K: ${{ secrets.KEY }}"),
                ".github/actions/a/action.yml",
            ),
            (
                "calls_unknown_workflow",
                False,
                "on: push\njobs:\n  a:\n    uses: o/r/.github/workflows/y.yml@v1.0.0\n",
                WORKFLOW,
            ),
        ):
            with self.subTest(control=control):
                self.write({WORKFLOW: text})
                if caught == WORKFLOW:
                    (self.root / ".github/CODEOWNERS").write_text("", encoding="utf-8")
                    (self.root / ".github/scripts/main.py").unlink()
                    (self.root / ".github/scripts/helper.py").unlink()
                    (self.root / ".github/actions/a/action.yml").unlink()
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

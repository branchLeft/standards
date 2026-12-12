"""The real rtk program, run on the machine that holds it. It skips unless RTK_PROGRAM names the program,
because the pinned asset is a macOS arm64 binary: the macOS rehearsal job sets it, and nothing else does.

Green: with the managed settings' env, the program rewrites `git status` and keeps no history record and
no tee log (the full output `rtk err` saves when a command fails).
Red: without that env, the same program keeps both; with either setting alone missing, the probe names
the one that is missing, so a renamed setting upstream cannot pass."""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from typing import Dict

GUARDRAILS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(GUARDRAILS / "install"))
import install  # noqa: E402

PROGRAM = os.environ.get("RTK_PROGRAM", "")


def managed_env() -> Dict[str, str]:
    block = json.loads((GUARDRAILS / "managed-settings.json").read_text(encoding="utf-8"))["env"]
    return {str(key): str(value) for key, value in block.items()}


@unittest.skipUnless(PROGRAM, "RTK_PROGRAM does not name a program to run")
class RealProgram(unittest.TestCase):
    def test_with_the_managed_env_it_rewrites_the_command_and_keeps_no_record(self) -> None:
        self.assertIsNone(install.rtk_probe(PROGRAM, managed_env()))

    def test_without_the_managed_env_it_keeps_a_history_record_and_the_probe_says_so(self) -> None:
        found = install.rtk_probe(PROGRAM, {})
        self.assertIn("left a record", str(found))
        self.assertIn("history.db", str(found))

    def test_without_the_managed_env_it_also_keeps_a_tee_log_of_a_noisy_failing_command(self) -> None:
        self.assertIn("tee", str(install.rtk_probe(PROGRAM, {})))

    def test_with_only_the_history_setting_missing_it_still_keeps_a_record(self) -> None:
        env = {key: value for key, value in managed_env().items() if key != "RTK_DB_PATH"}
        found = str(install.rtk_probe(PROGRAM, env))
        self.assertIn("history.db", found)
        self.assertNotIn("tee", found)

    def test_with_only_the_tee_setting_missing_it_still_keeps_a_log(self) -> None:
        env = {key: value for key, value in managed_env().items() if key != "RTK_TEE"}
        found = str(install.rtk_probe(PROGRAM, env))
        self.assertIn("left a record", found)
        self.assertIn("tee", found)
        self.assertNotIn("history.db", found)


if __name__ == "__main__":
    unittest.main()

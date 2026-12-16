"""The Desk bell server ships in the package beside tripwire.py, and runs as the root-owned copy.

The server is `guardrails/desk_bell.py`. It is the one file here that the owner's admin account runs, so the
package carries it, verify checks it, and `--print-config --installed` names the installed copy.
Run: python3 -I -B -m unittest discover -s guardrails/tests
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType

GUARDRAILS = Path(__file__).resolve().parent.parent
INSTALL_DIR = GUARDRAILS / "install"
BELL = GUARDRAILS / "desk_bell.py"
STANDARD_LIBRARY_USED = {"datetime", "errno", "importlib", "json", "os", "pathlib", "re", "stat", "subprocess",
                         "sys", "time"}
sys.path.insert(0, str(INSTALL_DIR))
import install  # noqa: E402


def load_bell() -> ModuleType:
    spec = importlib.util.spec_from_file_location("desk_bell_under_test", str(BELL))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Package(unittest.TestCase):
    def test_the_package_carries_it_beside_the_tripwire_with_the_same_mode(self) -> None:
        items = {item.name: item for item in install.PAYLOAD}
        self.assertIn("desk_bell.py", items)
        self.assertEqual((items["desk_bell.py"].mode, items["desk_bell.py"].where), (0o644, "folder"))
        self.assertEqual(install.TREE_PATHS["desk_bell.py"], "guardrails/desk_bell.py")
        self.assertIn("desk_bell.py", install.INSTALL_FILES)

    def test_the_serial_counts_it_as_an_input(self) -> None:
        self.assertIn("guardrails/desk_bell.py", install.INPUT_PATHS)

    def test_the_owner_command_unpacks_it(self) -> None:
        command = (INSTALL_DIR / "owner-command.txt").read_text(encoding="utf-8")
        self.assertIn('"$top/guardrails/desk_bell.py"', command)


class Server(unittest.TestCase):
    def test_it_imports_only_the_standard_library(self) -> None:
        tree = ast.parse(BELL.read_text(encoding="utf-8"))
        names: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                names.add((node.module or "").split(".")[0])
        self.assertLessEqual(names, STANDARD_LIBRARY_USED)

    def test_the_installed_config_names_the_root_owned_copy(self) -> None:
        bell = load_bell()
        done = subprocess.run([sys.executable, "-I", "-B", str(BELL), "--print-config", "--installed"],
                              capture_output=True, text=True, check=True)
        entry = json.loads(done.stdout)["mcpServers"]["desk-bell"]
        self.assertEqual(entry["command"], bell.INSTALLED_PYTHON)
        self.assertEqual(entry["args"], ["-I", "-B", "/usr/local/libexec/branchleft-guardrails/desk_bell.py"])
        self.assertEqual(entry["args"][-1], bell.INSTALLED_SCRIPT)

    def test_a_ring_appends_one_line_to_the_file_it_is_given(self) -> None:
        bell = load_bell()
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "ring", "arguments": {"card_id": "d3-defaults", "kind": "answer"}}}
        with tempfile.TemporaryDirectory(prefix="desk-bell-test-") as tmp:
            path = os.path.join(tmp, "bell.jsonl")
            reply = bell.handle(request, path=path, at="2026-12-16T12:00:00Z")
            self.assertIsNotNone(reply)
            with open(path, encoding="utf-8") as handle:
                lines = handle.read().splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0]), {"card_id": "d3-defaults", "kind": "answer",
                                                "at": "2026-12-16T12:00:00Z"})


if __name__ == "__main__":
    unittest.main()

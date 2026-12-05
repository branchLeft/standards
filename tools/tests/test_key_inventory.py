"""Tests for tools/key_inventory.py.

Fixtures are written into temporary directories at run time, so no key-shaped
file is committed to this repo. The private-key fixture is assembled from two
string pieces so this source file does not itself contain a private key marker.
"""

from __future__ import annotations

import base64
import contextlib
import inspect
import io
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))

import key_inventory as ki  # noqa: E402

PRIVATE_HEADER = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"


def git(repo: Path, *args: str) -> None:
    """Run git in repo with a fixed argument list; fixtures only."""
    binary = shutil.which("git")
    if binary is None:
        raise unittest.SkipTest("git is not on PATH")  # noqa: TRY003
    subprocess.run(  # noqa: S603
        [binary, "-C", str(repo), *args], check=True, env=ki.clean_git_env()
    )


def ssh_blob(key_type: str, body: bytes) -> bytes:
    name = key_type.encode("ascii")
    return struct.pack(">I", len(name)) + name + struct.pack(">I", len(body)) + body


def ssh_line(key_type: str, body: bytes, comment: str = "") -> str:
    encoded = base64.b64encode(ssh_blob(key_type, body)).decode("ascii")
    return f"{key_type} {encoded} {comment}".rstrip()


def der_spki(algorithm_oid: bytes, key: bytes) -> bytes:
    """Build a SubjectPublicKeyInfo with the given algorithm identifier bytes."""
    algorithm = b"\x30" + bytes([len(algorithm_oid)]) + algorithm_oid
    bit_string = b"\x03" + bytes([len(key) + 1]) + b"\x00" + key
    body = algorithm + bit_string
    return b"\x30" + bytes([len(body)]) + body


def pem(label: str, der: bytes) -> str:
    encoded = base64.b64encode(der).decode("ascii")
    wrapped = "\n".join(encoded[i : i + 64] for i in range(0, len(encoded), 64))
    return f"-----BEGIN {label}-----\n{wrapped}\n-----END {label}-----\n"


class ScanTextTests(unittest.TestCase):
    def test_ssh_ed25519_line_is_found_with_grant_from_comment(self) -> None:
        text = (
            "# deploy key for the Ansible runner\n"
            + ssh_line("ssh-ed25519", b"\1" * 32)
            + "\n"
        )
        found = ki.scan_text("x", text)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0].key_type, "ssh-ed25519")
        self.assertEqual(found[0].line, 2)
        self.assertEqual(found[0].grants, "comment: deploy key for the Ansible runner")
        self.assertTrue(found[0].fingerprint.startswith("SHA256:"))

    def test_ssh_rsa_line_is_found(self) -> None:
        found = ki.scan_text("x", ssh_line("ssh-rsa", b"\2" * 40) + "\n")
        self.assertEqual([f.key_type for f in found], ["ssh-rsa"])

    def test_ecdsa_line_is_found(self) -> None:
        found = ki.scan_text("x", ssh_line("ecdsa-sha2-nistp256", b"\3" * 65) + "\n")
        self.assertEqual([f.key_type for f in found], ["ecdsa-sha2-nistp256"])

    def test_sk_ed25519_line_is_found(self) -> None:
        line = ssh_line("sk-ssh-ed25519@openssh.com", b"\4" * 32)
        found = ki.scan_text("x", line + "\n")
        self.assertEqual([f.key_type for f in found], ["sk-ssh-ed25519@openssh.com"])

    def test_blob_naming_another_type_is_not_a_key(self) -> None:
        bad = (
            "ssh-ed25519 "
            + base64.b64encode(ssh_blob("ssh-rsa", b"\5" * 32)).decode()
            + "\n"
        )
        self.assertEqual(ki.scan_text("x", bad), [])

    def test_variable_name_gives_grant(self) -> None:
        text = 'RUNNER_KEY = "' + ssh_line("ssh-ed25519", b"\6" * 32) + '"\n'
        found = ki.scan_text("x", text)
        self.assertEqual(found[0].grants, "variable RUNNER_KEY")

    def test_key_with_no_hint_has_empty_grants(self) -> None:
        found = ki.scan_text("x", "\n" + ssh_line("ssh-ed25519", b"\7" * 32) + "\n")
        self.assertEqual(found[0].grants, "")

    def test_pem_ed25519_public_key(self) -> None:
        der = der_spki(ki.OID_ED25519, b"\x08" * 32)
        found = ki.scan_text("x", pem("PUBLIC KEY", der))
        self.assertEqual(found[0].key_type, "PEM public key (Ed25519)")
        self.assertEqual(found[0].fingerprint, ki.sha256_fingerprint(der))

    def test_pem_rsa_public_key(self) -> None:
        der = der_spki(ki.OID_RSA, b"\x09" * 64)
        found = ki.scan_text("x", pem("PUBLIC KEY", der))
        self.assertEqual(found[0].key_type, "PEM public key (RSA)")

    def test_pem_ecdsa_public_key_names_curve(self) -> None:
        der = der_spki(ki.OID_EC + ki.OID_P256, b"\x0a" * 65)
        found = ki.scan_text("x", pem("PUBLIC KEY", der))
        self.assertEqual(found[0].key_type, "PEM public key (ECDSA P-256)")

    def test_pkcs1_rsa_public_key(self) -> None:
        found = ki.scan_text("x", pem("RSA PUBLIC KEY", b"\x30\x03\x02\x01\x01"))
        self.assertEqual(found[0].key_type, "PEM public key (RSA, PKCS#1)")

    def test_raw_ed25519_hex_with_context(self) -> None:
        raw = "ab" * 32
        text = f'# the ed25519 public key for the broker\nBROKER_PUBKEY = "{raw}"\n'
        found = ki.scan_text("x", text)
        self.assertEqual([f.key_type for f in found], ["raw Ed25519 hex"])
        self.assertEqual(
            found[0].grants,
            "variable BROKER_PUBKEY; comment: the ed25519 public key for the broker",
        )

    def test_hex_digest_without_key_context_is_ignored(self) -> None:
        text = f'sha256sum = "{"cd" * 32}"\n'
        self.assertEqual(ki.scan_text("x", text), [])

    def test_plain_text_has_no_keys(self) -> None:
        self.assertEqual(ki.scan_text("x", "nothing to see here\n"), [])


class PrivateKeyRefusalTests(unittest.TestCase):
    def test_private_key_raises_with_path_only(self) -> None:
        material = "NOT-A-REAL-BODY-LINE"
        text = PRIVATE_HEADER + "\n" + material + "\n"
        with self.assertRaises(ki.PrivateKeyFoundError) as raised:
            ki.scan_text("repo/keys/deploy", text)
        self.assertEqual(raised.exception.path, "repo/keys/deploy")
        self.assertNotIn(material, str(raised.exception))

    def test_pem_private_key_is_refused(self) -> None:
        with self.assertRaises(ki.PrivateKeyFoundError):
            ki.scan_text("x", "-----BEGIN " + "RSA PRIVATE KEY-----\nAAAA\n")

    def test_private_key_in_a_repo_stops_the_run_and_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "leaky"
            repo.mkdir()
            git(repo, "init", "-q")
            (repo / "id").write_text(PRIVATE_HEADER + "\nxx\n", encoding="utf-8")
            git(repo, "add", "id")
            out = root / "inventory.md"
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                status = ki.main(["--root", str(root), "--out", str(out)])
            self.assertEqual(status, ki.EXIT_PRIVATE_KEY)
            self.assertFalse(out.exists())
            self.assertIn("leaky/id", err.getvalue())
            self.assertNotIn("xx", err.getvalue())


class NoExemptionTests(unittest.TestCase):
    """A line that only names a private key marker is rewritten, never allowed."""

    MARKER_FORMS = (
        "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
        "-----BEGIN " + "RSA PRIVATE KEY-----",
        "-----BEGIN " + "EC PRIVATE KEY-----",
        "-----BEGIN " + "ENCRYPTED PRIVATE KEY-----",
        "-----BEGIN " + "PRIVATE KEY-----",
        "PuTTY-User-Key-File-" + "3: ssh-ed25519",
    )

    def test_find_private_key_takes_the_text_and_nothing_else(self) -> None:
        # A path or a line digest as a parameter is what an exemption would key on.
        names = list(inspect.signature(ki.find_private_key).parameters)
        self.assertEqual(names, ["text"])

    def test_the_module_holds_no_exemption_table(self) -> None:
        pattern = re.compile(r"allow|exempt|exclu|ignor|skip|waive|reviewed", re.I)
        tables = [
            name
            for name, value in vars(ki).items()
            if pattern.search(name)
            and isinstance(value, (frozenset, set, dict, list, tuple))
        ]
        self.assertEqual(tables, [])

    def test_every_marker_form_is_refused_at_every_path(self) -> None:
        for form in self.MARKER_FORMS:
            for path in ("x/fake.py", "repo/tests/test_keys.py", "docs/runbook.md"):
                with self.subTest(form=form[:16], path=path):
                    with self.assertRaises(ki.PrivateKeyFoundError):
                        ki.scan_text(path, "notes\n" + form + "\nmore notes\n")

    def test_a_marker_inside_a_string_literal_line_is_refused(self) -> None:
        line = 'KEY = b"' + PRIVATE_HEADER + 'AAAABBBBCCCC"\n'
        with self.assertRaises(ki.PrivateKeyFoundError):
            ki.scan_text("x/fake.py", line)

    def test_a_split_header_is_not_a_marker(self) -> None:
        text = 'HEADER = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"\n'
        self.assertEqual(ki.scan_text("x/fake.py", text), [])


class RepoScanTests(unittest.TestCase):
    def test_scans_tracked_files_only_and_names_repo(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "alpha"
            repo.mkdir()
            git(repo, "init", "-q")
            (repo / "tracked.txt").write_text(
                ssh_line("ssh-ed25519", b"\1" * 32) + "\n"
            )
            (repo / "untracked.txt").write_text(ssh_line("ssh-rsa", b"\2" * 40) + "\n")
            git(repo, "add", "tracked.txt")
            rows = ki.scan_root(root)
            self.assertEqual(
                [(r.repo, r.path, r.key_type) for r in rows],
                [("alpha", "tracked.txt", "ssh-ed25519")],
            )

    def test_git_variables_from_a_hook_do_not_redirect_the_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "alpha"
            repo.mkdir()
            git(repo, "init", "-q")
            (repo / "tracked.txt").write_text(ssh_line("ssh-ed25519", b"\1" * 32) + "\n")
            git(repo, "add", "tracked.txt")
            hook_env = {"GIT_DIR": str(root / "elsewhere"), "GIT_INDEX_FILE": "/nonexistent"}
            with unittest.mock.patch.dict(os.environ, hook_env):
                rows = ki.scan_root(root)
            self.assertEqual([r.path for r in rows], ["tracked.txt"])

    def test_worktree_with_git_file_is_skipped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            wt = root / "alpha-wt"
            wt.mkdir()
            (wt / ".git").write_text("gitdir: elsewhere\n")
            self.assertEqual(ki.discover_repos(root), [])

    def test_render_is_stable_and_escapes_pipes(self) -> None:
        row = ki.KeyRow(
            "ssh-ed25519", "alpha", "a.txt", 3, "SHA256:abc", "variable A|B"
        )
        first = ki.render_markdown([row])
        self.assertEqual(first, ki.render_markdown([row]))
        self.assertIn("variable A\\|B", first)
        self.assertIn("| ssh-ed25519 | alpha | a.txt | 3 | SHA256:abc |", first)


class SelfTestTests(unittest.TestCase):
    def test_self_test_passes(self) -> None:
        self.assertEqual(ki.self_test(), ki.EXIT_OK)


if __name__ == "__main__":
    unittest.main()

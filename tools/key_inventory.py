#!/usr/bin/env python3
"""Inventory the public keys committed in every clone under a workspace root.

Each row gives the key type, the repo, the path and line, a SHA-256 fingerprint
and, where a nearby comment or assignment names it, what the key is for. Only
tracked files are read (`git ls-files`), so untracked caches and build output
are never scanned.

Public keys only. A private key anywhere in a tracked file stops the whole run:
the tool prints the repo-relative path of that file and nothing else from it,
writes no inventory, and exits with status 3.

Usage:
  key_inventory.py --root DIR --out FILE   write the inventory (Markdown)
  key_inventory.py --self-test             run the built-in checks
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_PRIVATE_KEY = 3

# Only these bytes-level markers are read; a file with a NUL byte is binary.
MAX_TEXT_BYTES = 2_000_000

OPENSSH_TYPES = (
    "ssh-ed25519",
    "ssh-rsa",
    "ssh-dss",
    "ecdsa-sha2-nistp256",
    "ecdsa-sha2-nistp384",
    "ecdsa-sha2-nistp521",
    "sk-ssh-ed25519@openssh.com",
    "sk-ecdsa-sha2-nistp256@openssh.com",
)
OPENSSH_RE = re.compile(
    r"(?<![A-Za-z0-9+/=])("
    + "|".join(re.escape(t) for t in OPENSSH_TYPES)
    + r")\s+([A-Za-z0-9+/]{16,}={0,2})(?![A-Za-z0-9+/=])"
)
PEM_PUBLIC_RE = re.compile(
    r"-----BEGIN (PUBLIC KEY|RSA PUBLIC KEY)-----(.*?)-----END \1-----",
    re.DOTALL,
)
PRIVATE_MARKER_RE = re.compile(
    r"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----|^PuTTY-User-Key-File-\d",
    re.MULTILINE,
)
RAW_ED25519_HEX_RE = re.compile(r"(?<![0-9A-Fa-f])[0-9A-Fa-f]{64}(?![0-9A-Fa-f])")
RAW_ED25519_CONTEXT_RE = re.compile(
    r"ed25519|pub(?:lic)?[ _-]?key|pubkey", re.IGNORECASE
)
RAW_ED25519_EXCLUDE_RE = re.compile(r"sha|digest|checksum|hash", re.IGNORECASE)

# DER algorithm identifiers, matched as raw bytes inside a SubjectPublicKeyInfo.
OID_RSA = bytes.fromhex("06092a864886f70d010101")
OID_ED25519 = bytes.fromhex("06032b6570")
OID_ED448 = bytes.fromhex("06032b6571")
OID_X25519 = bytes.fromhex("06032b656e")
OID_EC = bytes.fromhex("06072a8648ce3d0201")
OID_P256 = bytes.fromhex("06082a8648ce3d030107")
OID_P384 = bytes.fromhex("06052b81040022")
OID_P521 = bytes.fromhex("06052b81040023")

# Reviewed exceptions to the private-key refusal, keyed by repo-relative path and
# the SHA-256 of the exact line. Empty: the owner's rule for fake marker lines is
# still open, so every marker line is refused until that rule is recorded.
ALLOWED_MARKER_LINES: frozenset[tuple[str, str]] = frozenset()

COMMENT_RE = re.compile(r"^\s*(?:#|//|;|--|/\*|\*)\s?(.*?)\s*(?:\*/)?$")
ASSIGN_BEFORE_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_.-]*)\s*[:=]\s*[\"']?\s*$")


class PrivateKeyFoundError(Exception):
    """A tracked file holds private key material. Only its path is reported."""

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path


class InventoryError(Exception):
    """The inventory could not be built (for example, git is unavailable)."""


@dataclass(frozen=True)
class KeyRow:
    key_type: str
    repo: str
    path: str
    line: int
    fingerprint: str
    grants: str


@dataclass(frozen=True)
class KeyMatch:
    key_type: str
    line: int
    fingerprint: str
    grants: str


def sha256_fingerprint(data: bytes) -> str:
    """Return the OpenSSH-style SHA256 fingerprint of a byte string."""
    digest = hashlib.sha256(data).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


def openssh_blob_type(blob: bytes) -> str | None:
    """Return the key type named at the start of an SSH wire-format blob."""
    if len(blob) < 4:
        return None
    (length,) = struct.unpack(">I", blob[:4])
    if length > len(blob) - 4:
        return None
    try:
        return blob[4 : 4 + length].decode("ascii")
    except UnicodeDecodeError:
        return None


def classify_spki(der: bytes) -> str:
    """Name the algorithm of a DER SubjectPublicKeyInfo by its OIDs."""
    if OID_RSA in der:
        return "PEM public key (RSA)"
    if OID_ED25519 in der:
        return "PEM public key (Ed25519)"
    if OID_ED448 in der:
        return "PEM public key (Ed448)"
    if OID_X25519 in der:
        return "PEM public key (X25519)"
    if OID_EC in der:
        for oid, curve in (
            (OID_P256, "P-256"),
            (OID_P384, "P-384"),
            (OID_P521, "P-521"),
        ):
            if oid in der:
                return f"PEM public key (ECDSA {curve})"
        return "PEM public key (ECDSA)"
    return "PEM public key (unrecognised algorithm)"


def grants_for(lines: Sequence[str], index: int, column: int) -> str:
    """Return what a key is for, from an assignment name or a comment just above.

    Empty when neither is present: the inventory never guesses a purpose.
    """
    hints: list[str] = []
    before = lines[index][:column]
    assigned = ASSIGN_BEFORE_RE.search(before)
    if assigned is not None:
        hints.append(f"variable {assigned.group(1)}")
    for above in range(index - 1, max(-1, index - 4), -1):
        text = lines[above].strip()
        if text == "":
            break
        comment = COMMENT_RE.match(lines[above])
        if comment is None:
            break
        if comment.group(1).strip():
            hints.append(f"comment: {comment.group(1).strip()}")
            break
    return "; ".join(hints)


def line_of(text: str, position: int) -> int:
    """Return the 1-based line number of a character offset."""
    return text.count("\n", 0, position) + 1


def column_of(text: str, position: int) -> int:
    """Return the column of a character offset within its line."""
    return position - (text.rfind("\n", 0, position) + 1)


def find_private_key(path: str, text: str) -> bool:
    """Report whether text carries a private key marker outside the reviewed exceptions."""
    lines = text.split("\n")
    for match in PRIVATE_MARKER_RE.finditer(text):
        line = lines[line_of(text, match.start()) - 1]
        digest = hashlib.sha256(line.encode("utf-8")).hexdigest()
        if (path, digest) not in ALLOWED_MARKER_LINES:
            return True
    return False


def find_openssh_keys(text: str) -> list[KeyMatch]:
    """Find OpenSSH public key lines whose blob names the same type."""
    lines = text.split("\n")
    found: list[KeyMatch] = []
    for match in OPENSSH_RE.finditer(text):
        declared = match.group(1)
        try:
            blob = base64.b64decode(match.group(2), validate=True)
        except ValueError:
            continue
        if openssh_blob_type(blob) != declared:
            continue
        line_no = line_of(text, match.start())
        found.append(
            KeyMatch(
                key_type=declared,
                line=line_no,
                fingerprint=sha256_fingerprint(blob),
                grants=grants_for(lines, line_no - 1, column_of(text, match.start())),
            )
        )
    return found


def find_pem_keys(text: str) -> list[KeyMatch]:
    """Find PEM public key blocks (SubjectPublicKeyInfo and PKCS#1 RSA)."""
    lines = text.split("\n")
    found: list[KeyMatch] = []
    for match in PEM_PUBLIC_RE.finditer(text):
        body = "".join(match.group(2).split())
        try:
            der = base64.b64decode(body, validate=True)
        except ValueError:
            continue
        if not der:
            continue
        if match.group(1) == "RSA PUBLIC KEY":
            key_type = "PEM public key (RSA, PKCS#1)"
        else:
            key_type = classify_spki(der)
        line_no = line_of(text, match.start())
        found.append(
            KeyMatch(
                key_type=key_type,
                line=line_no,
                fingerprint=sha256_fingerprint(der),
                grants=grants_for(lines, line_no - 1, column_of(text, match.start())),
            )
        )
    return found


def find_raw_ed25519_hex(text: str) -> list[KeyMatch]:
    """Find 64-hex-digit values on a line that names an Ed25519 or public key.

    The context check is a heuristic: a bare 64-digit hex string is otherwise
    indistinguishable from a digest, so lines that mention one are skipped.
    """
    lines = text.split("\n")
    found: list[KeyMatch] = []
    for index, line in enumerate(lines):
        if not RAW_ED25519_CONTEXT_RE.search(line) or RAW_ED25519_EXCLUDE_RE.search(
            line
        ):
            continue
        for match in RAW_ED25519_HEX_RE.finditer(line):
            raw = bytes.fromhex(match.group(0))
            found.append(
                KeyMatch(
                    key_type="raw Ed25519 hex",
                    line=index + 1,
                    fingerprint=sha256_fingerprint(raw),
                    grants=grants_for(lines, index, match.start()),
                )
            )
    return found


def scan_text(path: str, text: str) -> list[KeyMatch]:
    """Return every public key in one file's text.

    Raises PrivateKeyFoundError, naming only the path, when any private key
    marker is present.
    """
    if find_private_key(path, text):
        raise PrivateKeyFoundError(path)
    found = find_openssh_keys(text) + find_pem_keys(text) + find_raw_ed25519_hex(text)
    return sorted(found, key=lambda k: (k.line, k.key_type, k.fingerprint))


def is_text(data: bytes) -> bool:
    """Report whether bytes look like text rather than binary."""
    return b"\0" not in data[:8000]


def git_binary() -> str:
    """Return the absolute path of git, so the call never resolves a relative name."""
    found = shutil.which("git")
    if found is None:
        raise InventoryError("git is not on PATH")  # noqa: TRY003
    return found


def clean_git_env() -> dict[str, str]:
    """Return the environment with every GIT_* variable removed.

    A git hook exports GIT_DIR and GIT_INDEX_FILE for the outer repo. Passing
    them on would point every call at that repo rather than at the one named.
    """
    return {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}


def tracked_files(repo: Path) -> list[str]:
    """Return the git-tracked paths of a repo, relative to its root."""
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv, paths come from the filesystem
            [git_binary(), "-C", str(repo), "ls-files", "-z"],
            check=True,
            capture_output=True,
            env=clean_git_env(),
        )
    except (OSError, subprocess.CalledProcessError) as error:
        raise InventoryError(f"git ls-files failed in {repo.name}") from error  # noqa: TRY003
    return [p for p in done.stdout.decode("utf-8", errors="replace").split("\0") if p]


def discover_repos(root: Path) -> list[Path]:
    """Return the clones directly under root, plus root itself when it is a repo.

    A git worktree has a `.git` file rather than a directory, so worktrees are
    skipped: their tracked files are the same repo's.
    """
    repos = [root] if (root / ".git").is_dir() else []
    for child in sorted(root.iterdir()):
        if child.is_dir() and not child.is_symlink() and (child / ".git").is_dir():
            repos.append(child)
    return repos


def scan_repo(root: Path, repo: Path) -> list[KeyRow]:
    """Scan every tracked text file of one repo."""
    name = "." if repo == root else repo.name
    rows: list[KeyRow] = []
    for rel in tracked_files(repo):
        path = repo / rel
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()[:MAX_TEXT_BYTES]
        if not is_text(data):
            continue
        text = data.decode("utf-8", errors="ignore")
        shown = f"{name}/{rel}" if name != "." else rel
        for match in scan_text(shown, text):
            rows.append(
                KeyRow(
                    key_type=match.key_type,
                    repo=name,
                    path=rel,
                    line=match.line,
                    fingerprint=match.fingerprint,
                    grants=match.grants,
                )
            )
    return rows


def scan_root(root: Path) -> list[KeyRow]:
    """Scan every clone under root; the result is sorted for a stable file."""
    rows: list[KeyRow] = []
    for repo in discover_repos(root):
        rows.extend(scan_repo(root, repo))
    return sorted(rows, key=lambda r: (r.repo, r.path, r.line, r.key_type))


def cell(text: str) -> str:
    """Make a value safe inside one Markdown table cell."""
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def render_markdown(rows: Iterable[KeyRow]) -> str:
    """Render the inventory as a Markdown table. No timestamps: output is stable."""
    lines = [
        "# Public key inventory",
        "",
        "Generated by `tools/key_inventory.py`. Do not edit by hand; rerun the tool.",
        "Public keys only: fingerprints, never key material. `Grants` is taken from a",
        "nearby comment or assignment name, and is empty where neither says what a key is for.",
        "",
        "| Key type | Repo | Path | Line | Fingerprint | Grants |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in rows:
        lines.append(
            "| "
            + " | ".join(
                cell(v)
                for v in (
                    row.key_type,
                    row.repo,
                    row.path,
                    str(row.line),
                    row.fingerprint,
                    row.grants,
                )
            )
            + " |"
        )
    return "\n".join(lines) + "\n"


def run(root: Path, out: Path) -> int:
    """Build the inventory for root and write it to out. Writes nothing on failure."""
    rows = scan_root(root)
    out.write_text(render_markdown(rows), encoding="utf-8")
    print(f"wrote {len(rows)} key rows to {out.name}")
    return EXIT_OK


def self_test() -> int:
    """Run the built-in checks on in-memory samples."""
    blob = struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32) + b"\1" * 32
    sample = (
        '# deploy key for the runner\nDEPLOY = "ssh-ed25519 '
        + base64.b64encode(blob).decode()
        + '"\n'
    )
    found = scan_text("sample", sample)
    if len(found) != 1 or found[0].key_type != "ssh-ed25519":
        print("self-test failed: ssh-ed25519 not found", file=sys.stderr)
        return EXIT_ERROR
    try:
        scan_text("sample", "-----BEGIN " + "OPENSSH PRIVATE KEY-----\n")
    except PrivateKeyFoundError:
        print("self-test ok")
        return EXIT_OK
    print("self-test failed: private key not refused", file=sys.stderr)
    return EXIT_ERROR


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inventory public keys in branchLeft clones."
    )
    parser.add_argument(
        "--root", type=Path, help="workspace directory holding the clones"
    )
    parser.add_argument("--out", type=Path, help="Markdown file to write")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test()
    if args.root is None or args.out is None:
        parser.error("--root and --out are required")
    try:
        return run(args.root, args.out)
    except PrivateKeyFoundError as error:
        print(
            f"private key found, inventory not written: {error.path}", file=sys.stderr
        )
        return EXIT_PRIVATE_KEY
    except InventoryError as error:
        print(f"inventory failed: {error}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())

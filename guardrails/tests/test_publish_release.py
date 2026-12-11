"""Tests for the release publisher, against a pretend gh: it creates once, never replaces, and fails unless the
digest GitHub shows for the asset and the line in the notes are both the zip's."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Dict, Iterator, List, Tuple

GUARDRAILS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(GUARDRAILS / "install"))
import publish_release  # noqa: E402

FAKE_GH = str(GUARDRAILS / "tests" / "fake_gh.py")
TARGET = "0123456789abcdef0123456789abcdef01234567"
TAG = "guardrails-0123456789ab"
REPO = "branchLeft/standards"


class Pretend:
    """A temp folder with a zip, the pretend gh's state and log, and a way to publish."""

    def __init__(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="publish-")
        self.zip = Path(self.tmp.name, publish_release.ASSET)
        self.zip.write_bytes(b"PK a stand-in for the package\n")
        self.sha = hashlib.sha256(self.zip.read_bytes()).hexdigest()
        self.state = Path(self.tmp.name, "state.json")
        self.log = Path(self.tmp.name, "log.txt")
        self.saved = {k: os.environ.get(k) for k in ("FAKE_GH_STATE", "FAKE_GH_LOG", "FAKE_GH_NO_DIGEST")}
        os.environ["FAKE_GH_STATE"], os.environ["FAKE_GH_LOG"] = str(self.state), str(self.log)
        os.environ.pop("FAKE_GH_NO_DIGEST", None)

    def close(self) -> None:
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def publish(self, tries: int = 3) -> Tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = publish_release.main(["--repo", REPO, "--tag", TAG, "--zip", str(self.zip), "--target", TARGET,
                                         "--gh", FAKE_GH, "--tries", str(tries), "--wait", "0"])
        return code, out.getvalue(), err.getvalue()

    def calls(self) -> List[str]:
        return self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []

    def release(self) -> Dict[str, str]:
        loaded = json.loads(self.state.read_text(encoding="utf-8"))
        found: Dict[str, str] = loaded[TAG]
        return found


@contextlib.contextmanager
def pretend() -> Iterator[Pretend]:
    box = Pretend()
    try:
        yield box
    finally:
        box.close()


class Publish(unittest.TestCase):
    def test_the_first_run_creates_the_release_with_the_digest_in_the_notes_and_checks_it(self) -> None:
        with pretend() as box:
            code, out, err = box.publish()
            self.assertEqual((code, err), (0, ""))
            self.assertIn(f"created the release {TAG}", out)
            self.assertEqual(sum(1 for c in box.calls() if c.startswith("release create")), 1)
            self.assertIn(f"{publish_release.ASSET} sha256: {box.sha}", box.release()["body"].splitlines())
            self.assertEqual(box.release()["asset_digest"], f"sha256:{box.sha}")

    def test_a_rerun_on_the_same_commit_changes_nothing_and_makes_no_write_call(self) -> None:
        with pretend() as box:
            self.assertEqual(box.publish()[0], 0)
            before = box.state.read_bytes()
            code, out, err = box.publish()
            self.assertEqual((code, err), (0, ""))
            self.assertIn("exists already", out)
            self.assertEqual(box.state.read_bytes(), before)
            self.assertEqual(sum(1 for c in box.calls() if c.startswith("release create")), 1)
            self.assertEqual([c for c in box.calls() if c.startswith("MUTATION")], [])

    def test_an_existing_release_whose_asset_is_not_the_zip_fails_and_is_not_touched(self) -> None:
        with pretend() as box:
            self.assertEqual(box.publish()[0], 0)
            state = json.loads(box.state.read_text(encoding="utf-8"))
            state[TAG]["asset_digest"] = "sha256:" + "0" * 64
            box.state.write_text(json.dumps(state), encoding="utf-8")
            before = box.state.read_bytes()
            code, _, err = box.publish()
            self.assertEqual(code, 1)
            self.assertIn("GitHub shows sha256:" + "0" * 64, err)
            self.assertEqual(box.state.read_bytes(), before)
            self.assertEqual([c for c in box.calls() if c.startswith(("MUTATION", "release create"))],
                             ["release create " + TAG])

    def test_a_different_zip_under_the_same_tag_is_refused_not_replaced(self) -> None:
        with pretend() as box:
            self.assertEqual(box.publish()[0], 0)
            box.zip.write_bytes(b"PK another build of the same commit\n")
            before = box.state.read_bytes()
            code, _, err = box.publish()
            self.assertEqual(code, 1)
            self.assertIn("GitHub shows", err)
            self.assertIn("the release notes do not carry the line", err)
            self.assertEqual(box.state.read_bytes(), before)

    def test_a_release_with_no_digest_from_github_fails_after_the_tries_and_green_when_it_appears(self) -> None:
        with pretend() as box:
            os.environ["FAKE_GH_NO_DIGEST"] = "1"
            code, _, err = box.publish(tries=3)
            self.assertEqual(code, 1)
            self.assertIn("GitHub shows no digest for the asset", err)
            self.assertEqual(sum(1 for c in box.calls() if c.startswith("api")), 1 + 3)  # one read before, three after
            os.environ.pop("FAKE_GH_NO_DIGEST")
            self.assertEqual(box.publish()[0], 0)

    def test_notes_without_the_fixed_line_fail_even_when_the_digest_matches(self) -> None:
        with pretend() as box:
            self.assertEqual(box.publish()[0], 0)
            state = json.loads(box.state.read_text(encoding="utf-8"))
            state[TAG]["body"] = f"{publish_release.ASSET} sha256: {'f' * 64}"
            box.state.write_text(json.dumps(state), encoding="utf-8")
            code, _, err = box.publish()
            self.assertEqual(code, 1)
            self.assertIn("the release notes do not carry the line", err)

    def test_a_tag_that_does_not_name_the_commit_or_is_malformed_is_refused_before_any_call(self) -> None:
        with pretend() as box:
            for tag, target in (("guardrails-ffffffffffff", TARGET), ("v1.0.0", TARGET), (TAG, "abc")):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    code = publish_release.main(["--repo", REPO, "--tag", tag, "--zip", str(box.zip),
                                                 "--target", target, "--gh", FAKE_GH])
                self.assertEqual(code, 1, tag)
            self.assertEqual(box.calls(), [])

    def test_a_read_failure_that_is_not_not_found_is_an_error_and_creates_nothing(self) -> None:
        with pretend() as box:
            self.state_is_garbage(box)
            code, _, err = box.publish()
            self.assertEqual(code, 1)
            self.assertEqual([c for c in box.calls() if c.startswith("release create")], [])
            self.assertTrue(err.startswith("STOP: "), err)

    def state_is_garbage(self, box: Pretend) -> None:
        box.state.write_text("not json", encoding="utf-8")

    def test_the_publisher_never_calls_upload_edit_delete_or_clobber(self) -> None:
        text = Path(publish_release.__file__).read_text(encoding="utf-8")
        code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith(("#", '"""')))
        for word in ("upload", "edit", "delete", "clobber"):
            self.assertNotIn(f'"{word}"', code)
            self.assertNotIn(f"--{word}", code)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Tests for tools/check_release_tag.py: which release tags may publish (branchLeft/workspace#4521).

judge() is tested on facts directly; fetch() is tested against a fake GitHub that
answers the REST endpoints the tool reads, so no test contacts GitHub.
Run: python3 -m unittest discover -s tools/tests -p test_check_release_tag.py
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from check_release_tag import TagFacts, Unreadable, fetch, judge

APP_NAME = "branchleft-release[bot]"
APP_EMAIL = "1234+branchleft-release[bot]@users.noreply.github.com"
AGENT_EMAIL = "agent@example.org"

GOOD_APP_TAG = TagFacts(
    annotated=True,
    tag_signed=False,
    tag_reason="unsigned",
    tagger_name=APP_NAME,
    tagger_email=APP_EMAIL,
    commit_verified=True,
    on_main=True,
)


def replace(**changes: Any) -> TagFacts:
    return TagFacts(**{**GOOD_APP_TAG.__dict__, **changes})


class JudgeTests(unittest.TestCase):
    def test_signed_annotated_tag_is_accepted(self) -> None:
        facts = TagFacts(True, True, "valid", "Rob", AGENT_EMAIL, False, False)
        self.assertTrue(judge(facts).accepted)

    def test_app_created_tag_on_verified_main_commit_is_accepted(self) -> None:
        self.assertTrue(judge(GOOD_APP_TAG).accepted)

    def test_lightweight_tag_is_refused_even_on_verified_main_commit(self) -> None:
        facts = TagFacts(False, False, "", "", "", True, True)
        verdict = judge(facts)
        self.assertFalse(verdict.accepted)
        self.assertIn("lightweight", verdict.message)

    def test_unverified_commit_is_refused_for_app_tag(self) -> None:
        self.assertFalse(judge(replace(commit_verified=False)).accepted)

    def test_commit_not_on_main_is_refused_for_app_tag(self) -> None:
        self.assertFalse(judge(replace(on_main=False)).accepted)

    def test_unsigned_tag_by_another_tagger_is_refused(self) -> None:
        self.assertFalse(
            judge(replace(tagger_name="Rob", tagger_email=AGENT_EMAIL)).accepted
        )

    def test_app_name_with_foreign_email_is_refused(self) -> None:
        # The name alone is not the App: the noreply address carries the App's id.
        self.assertFalse(judge(replace(tagger_email=AGENT_EMAIL)).accepted)

    def test_app_tag_with_failed_signature_is_still_judged_on_identity(self) -> None:
        # An unverified tag is accepted only through the App path, never through the signature.
        self.assertFalse(judge(replace(tagger_name="", tagger_email="")).accepted)


class FakeGitHub:
    """Answers the endpoints fetch() reads; records each call."""

    def __init__(self, answers: dict[str, dict[str, Any]]) -> None:
        self.answers = answers
        self.calls: list[str] = []

    def __call__(self, endpoint: str) -> dict[str, Any]:
        self.calls.append(endpoint)
        if endpoint not in self.answers:
            raise Unreadable(f"no answer for {endpoint}")
        return self.answers[endpoint]


REPO = "branchLeft/standards"
TAG = "v9.9.9"
TAG_SHA = "a" * 40
COMMIT_SHA = "b" * 40


def app_tag_answers(**overrides: Any) -> dict[str, dict[str, Any]]:
    tag_object: dict[str, Any] = {
        "verification": {"verified": False, "reason": "unsigned"},
        "tagger": {"name": APP_NAME, "email": APP_EMAIL},
        "object": {"sha": COMMIT_SHA, "type": "commit"},
    }
    tag_object.update(overrides.pop("tag_object", {}))
    commit: dict[str, Any] = {"commit": {"verification": {"verified": True}}}
    commit.update(overrides.pop("commit", {}))
    comparison: dict[str, Any] = {"status": "behind"}
    comparison.update(overrides.pop("comparison", {}))
    return {
        f"repos/{REPO}/git/ref/tags/{TAG}": {"object": {"type": "tag", "sha": TAG_SHA}},
        f"repos/{REPO}/git/tags/{TAG_SHA}": tag_object,
        f"repos/{REPO}/commits/{COMMIT_SHA}": commit,
        f"repos/{REPO}/compare/main...{COMMIT_SHA}": comparison,
    }


class FetchTests(unittest.TestCase):
    def test_app_tag_on_verified_main_commit_is_accepted_end_to_end(self) -> None:
        facts = fetch(REPO, TAG, FakeGitHub(app_tag_answers()))
        self.assertTrue(judge(facts).accepted)

    def test_identical_to_main_counts_as_on_main(self) -> None:
        facts = fetch(
            REPO, TAG, FakeGitHub(app_tag_answers(comparison={"status": "identical"}))
        )
        self.assertTrue(facts.on_main)

    def test_diverged_commit_is_not_on_main(self) -> None:
        facts = fetch(
            REPO, TAG, FakeGitHub(app_tag_answers(comparison={"status": "diverged"}))
        )
        self.assertFalse(judge(facts).accepted)

    def test_unverified_commit_is_refused_end_to_end(self) -> None:
        facts = fetch(
            REPO,
            TAG,
            FakeGitHub(
                app_tag_answers(
                    commit={"commit": {"verification": {"verified": False}}}
                )
            ),
        )
        self.assertFalse(judge(facts).accepted)

    def test_lightweight_tag_stops_before_reading_the_commit(self) -> None:
        answers = {
            f"repos/{REPO}/git/ref/tags/{TAG}": {
                "object": {"type": "commit", "sha": COMMIT_SHA}
            }
        }
        fake = FakeGitHub(answers)
        facts = fetch(REPO, TAG, fake)
        self.assertFalse(judge(facts).accepted)
        self.assertEqual(fake.calls, [f"repos/{REPO}/git/ref/tags/{TAG}"])

    def test_tag_pointing_at_a_tag_is_not_on_main(self) -> None:
        answers = app_tag_answers(
            tag_object={"object": {"sha": COMMIT_SHA, "type": "tag"}}
        )
        facts = fetch(REPO, TAG, FakeGitHub(answers))
        self.assertFalse(judge(facts).accepted)

    def test_signed_tag_is_accepted_without_app_identity(self) -> None:
        answers = app_tag_answers(
            tag_object={
                "verification": {"verified": True, "reason": "valid"},
                "tagger": {"name": "Rob", "email": AGENT_EMAIL},
            }
        )
        facts = fetch(REPO, TAG, FakeGitHub(answers))
        self.assertTrue(judge(facts).accepted)

    def test_unreadable_tag_raises(self) -> None:
        with self.assertRaises(Unreadable):
            fetch(REPO, TAG, FakeGitHub({}))


if __name__ == "__main__":
    unittest.main()

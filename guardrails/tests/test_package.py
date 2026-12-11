"""Tests for what the package says: the managed settings (held to a golden copy), the owner's fixed
command, the pinned rtk release, and the workflow that builds, rehearses and publishes it."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Dict, List

GUARDRAILS = Path(__file__).resolve().parent.parent
REPO = GUARDRAILS.parent
sys.path.insert(0, str(GUARDRAILS / "install"))
import fetch_rtk  # noqa: E402
import install  # noqa: E402

WORKFLOW = REPO / ".github" / "workflows" / "guardrails-package.yml"
OWNER_COMMAND = GUARDRAILS / "install" / "owner-command.txt"


def load(path: Path) -> Dict[str, object]:
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


class ManagedSettings(unittest.TestCase):
    def test_it_is_exactly_the_golden_copy(self) -> None:
        # A change to the managed file is a change to the golden in the same pull request.
        self.assertEqual((GUARDRAILS / "managed-settings.json").read_bytes(),
                         (GUARDRAILS / "tests" / "golden" / "managed-settings.json").read_bytes())

    def test_it_is_a_json_object_with_exactly_env_and_hooks(self) -> None:
        settings = load(GUARDRAILS / "managed-settings.json")
        self.assertEqual(sorted(settings), ["env", "hooks"])

    def test_the_two_settings_left_off_on_purpose_are_not_there(self) -> None:
        text = (GUARDRAILS / "managed-settings.json").read_text(encoding="utf-8")
        self.assertNotIn("allowManagedHooksOnly", text)  # checkout hooks are still needed
        self.assertNotIn("disableBypassPermissionsMode", text)  # a later tightening

    def test_the_env_turns_the_rtk_history_and_tee_files_off(self) -> None:
        env = load(GUARDRAILS / "managed-settings.json")["env"]
        self.assertEqual(env, {"RTK_DB_PATH": "/dev/null", "RTK_TEE": "0"})

    def test_the_hooks_run_the_installed_copies_by_their_full_paths(self) -> None:
        hooks = load(GUARDRAILS / "managed-settings.json")["hooks"]
        assert isinstance(hooks, dict)
        self.assertEqual(sorted(hooks), ["PreToolUse"])
        entries = hooks["PreToolUse"]
        assert isinstance(entries, list)
        self.assertEqual([entry["matcher"] for entry in entries], ["Bash|Write|Edit|MultiEdit|Read", "Bash"])
        tripwire, rtk = (entry["hooks"] for entry in entries)
        self.assertEqual(len(tripwire), 1)
        self.assertEqual(len(rtk), 1)
        self.assertEqual(tripwire[0]["type"], "command")
        self.assertEqual(tripwire[0]["timeout"], 10)
        self.assertEqual(
            tripwire[0]["command"],
            'BRANCHLEFT_TRIPWIRE_MODE=observe BRANCHLEFT_HOOK_FIRES_FILE="$CLAUDE_PROJECT_DIR/.claude/.hook-fires.jsonl" '
            f"{install.CLT_PYTHON} -I -B {install.DEFAULT_DEST}/tripwire.py || exit 1")
        self.assertEqual(rtk[0]["command"], f"{install.DEFAULT_DEST}/bin/rtk hook claude")
        self.assertEqual(rtk[0]["timeout"], 10)

    def test_the_tripwire_stays_in_observe_mode(self) -> None:
        self.assertIn("BRANCHLEFT_TRIPWIRE_MODE=observe", (GUARDRAILS / "managed-settings.json").read_text())

    def test_it_is_the_file_the_installer_installs_where_it_installs_it(self) -> None:
        item = [i for i in install.PAYLOAD if i.name == install.MANAGED_NAME]
        self.assertEqual([(i.where, i.mode) for i in item], [("managed", 0o644)])
        self.assertEqual(install.DEFAULT_MANAGED, f"/Library/Application Support/ClaudeCode/{install.MANAGED_NAME}")


class OwnerCommand(unittest.TestCase):
    def body(self) -> str:
        return OWNER_COMMAND.read_text(encoding="utf-8")

    def readme_command(self) -> str:
        readme = (GUARDRAILS / "README.md").read_text(encoding="utf-8")
        found = re.search(r"```bash\n(read -r TAG; .*?)\n```", readme, re.S)
        assert found is not None, "the README must carry the owner's command in a bash block"
        return found.group(1)

    def test_the_readme_carries_the_command_character_for_character(self) -> None:
        expected = "read -r TAG; read -r SUM; sudo /bin/sh -c '" + self.body() + "' sh \"$TAG\" \"$SUM\""
        self.assertEqual(self.readme_command(), expected)

    def test_it_reads_exactly_two_values_and_nothing_else_from_the_owner(self) -> None:
        command = self.readme_command()
        self.assertEqual(len(re.findall(r"\bread -r\b", command)), 2)
        self.assertEqual(len(re.findall(r"\bread\b", command)), 2)

    def test_the_script_can_sit_inside_single_quotes(self) -> None:
        self.assertNotIn("'", self.body())

    def test_the_script_starts_from_a_fixed_environment_before_it_reads_either_value(self) -> None:
        lines = self.body().splitlines()
        want = ["set -eu", "PATH=/usr/bin:/bin:/usr/sbin:/sbin", "HOME=/var/root", "LC_ALL=C",
                "export PATH HOME LC_ALL",
                "unset IFS CURL_HOME CURL_CA_BUNDLE SSL_CERT_FILE SSL_CERT_DIR ENV BASH_ENV CDPATH", "umask 077"]
        self.assertEqual(lines[:len(want)], want)
        self.assertEqual(lines[len(want)], "tag=$1")

    def test_both_values_are_checked_for_shape_before_anything_is_made_or_fetched(self) -> None:
        lines = self.body().splitlines()
        first_work = min(i for i, line in enumerate(lines) if line.startswith(("t=$(", "/usr/bin/curl")))
        checks = [i for i, line in enumerate(lines) if line.startswith("case $") or line.startswith("[ \"${#")]
        self.assertEqual(len(checks), 5)
        self.assertTrue(all(i < first_work for i in checks))
        self.assertIn("set -eu", lines[0])

    def test_the_shape_checks_refuse_every_other_value_and_accept_the_real_shape(self) -> None:
        good_tag, good_sum = "guardrails-0123456789ab", "0123456789abcdef" * 4
        refused = [
            ("latest", good_sum, "the release tag"), ("guardrails-0123456789a", good_sum, "the release tag"),
            ("guardrails-0123456789abc", good_sum, "the release tag"), ("guardrails-0123456789aB", good_sum, "the release tag"),
            ("GUARDRAILS-0123456789ab", good_sum, "the release tag"), ("guardrails-", good_sum, "the release tag"),
            (good_tag + "\nguardrails-0123456789ab", good_sum, "the release tag"),
            (good_tag, "123", "the digest"), (good_tag, good_sum[:-1], "the digest"), (good_tag, good_sum + "0", "the digest"),
            (good_tag, good_sum.upper(), "the digest"), (good_tag, good_sum[:60] + "\n" + good_sum[:3], "the digest"),
            (good_tag, "", "the digest"),
        ]
        for tag, digest, what in refused:
            with self.subTest(tag=tag, digest=digest):
                done = subprocess.run(["/bin/sh", str(OWNER_COMMAND), tag, digest], capture_output=True, text=True,
                                      check=False, cwd=tempfile.gettempdir())
                self.assertEqual(done.returncode, 1)
                self.assertEqual(done.stderr.strip(), f"STOP: {what} is not in the expected shape")
        done = subprocess.run(["/bin/sh", str(OWNER_COMMAND), good_tag, good_sum, "--force"], capture_output=True,
                              text=True, check=False, cwd=tempfile.gettempdir())
        self.assertEqual(done.stderr.strip(), "STOP: only --adopt may follow the digest")

    def test_the_download_goes_to_a_root_only_folder_and_is_removed(self) -> None:
        body = self.body()
        self.assertIn("/usr/bin/mktemp -d /private/var/root/", body)
        self.assertIn("trap ", body)
        self.assertIn("\numask 077\n", body)
        self.assertNotIn("umask 022", body)

    def test_nothing_is_unpacked_or_run_before_the_digest_matches(self) -> None:
        lines = self.body().splitlines()

        def at(prefix: str) -> int:
            hits = [i for i, line in enumerate(lines) if line.startswith(prefix)]
            self.assertEqual(len(hits), 1, prefix)
            return hits[0]

        curl, check = at("/usr/bin/curl "), at('printf "%s  %s\\n" "$sum"')
        unzip, plan = at("/usr/bin/unzip "), at('"$py" -I -B "$t/package/install.py" plan')
        apply = at('"$py" -I -B "$t/package/install.py" apply')
        self.assertLess(curl, check)
        self.assertLess(check, unzip)
        self.assertLess(unzip, plan)
        self.assertLess(plan, apply)
        self.assertIn("/usr/bin/shasum -a 256 -c -", lines[check])
        self.assertEqual([i for i, line in enumerate(lines) if "$py" in line and i < unzip and "py=" not in line], [])

    def test_the_download_ignores_curl_configuration_is_https_only_and_capped(self) -> None:
        curl = [line for line in self.body().splitlines() if line.startswith("/usr/bin/curl ")][0]
        self.assertTrue(curl.startswith("/usr/bin/curl -q --proto =https "), "-q must be curl's first argument")
        for flag in ("--proto =https", "--proto-redir =https", "--tlsv1.2", "--fail", "--max-filesize", "--max-redirs 5",
                     "--max-time 300"):
            self.assertIn(flag, curl)
        self.assertEqual(curl.count(" -q "), 1)
        self.assertIn('"https://github.com/branchLeft/standards/releases/download/$tag/branchleft-guardrails.zip"', curl)

    def test_it_uses_no_gh_no_secret_and_names_every_program_by_its_full_path(self) -> None:
        body = self.body()
        self.assertNotRegex(body, r"\bgh\b")
        self.assertNotRegex(body, r"(?i)token|password|secret")
        self.assertNotIn("sudo", body)
        self.assertIn(install.CLT_PYTHON, body)
        for program in re.findall(r"(?:^|[|(;&] *|\$\()(/[\w/.-]+)", body, re.M):
            self.assertTrue(program.startswith(("/usr/bin/", "/bin/", "/Library/Developer/")), program)
        bare = re.findall(r"(?<![/\w.$-])(curl|shasum|unzip|mktemp|rm|cut|grep|cp|ditto|python3?(?:\.\d+)?|sh|bash)\b", body)
        self.assertEqual(bare, [], "every program is called by its absolute path")

    def test_only_the_adopt_flag_may_follow_the_digest(self) -> None:
        self.assertIn('case "$extra" in "" | --adopt) ;;', self.body())

    def test_the_default_interpreter_in_the_script_is_the_installers(self) -> None:
        self.assertIn(f"py={install.CLT_PYTHON}", self.body())


class RtkLock(unittest.TestCase):
    def test_the_lock_names_the_asset_the_workflow_fetches(self) -> None:
        lock = fetch_rtk.read_lock(GUARDRAILS / "rtk.lock")
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("fetch_rtk.py --lock guardrails/rtk.lock", text)
        self.assertEqual(lock["asset"], "rtk-aarch64-apple-darwin.tar.gz")  # the owner's Mac is arm64
        self.assertEqual(lock["licence"], "Apache-2.0")


class Workflow(unittest.TestCase):
    def jobs(self) -> Dict[str, str]:
        text = WORKFLOW.read_text(encoding="utf-8")
        head, _, rest = text.partition("\njobs:\n")
        pieces = re.split(r"(?m)^  ([a-z][a-z-]*):\n", rest)
        return {pieces[i]: pieces[i + 1] for i in range(1, len(pieces) - 1, 2)}

    def test_it_has_a_build_a_rehearsal_and_a_publish_job(self) -> None:
        self.assertEqual(sorted(self.jobs()), ["build", "publish", "rehearse"])

    def test_every_action_is_pinned_by_a_full_commit_sha(self) -> None:
        uses = re.findall(r"(?m)^\s*(?:- )?uses: (\S+)", WORKFLOW.read_text(encoding="utf-8"))
        self.assertGreater(len(uses), 0)
        for use in uses:
            self.assertRegex(use, r"^[\w./-]+@[0-9a-f]{40}$", use)

    def test_the_default_permission_is_read_only_and_only_publish_may_write(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        top = text.partition("\njobs:\n")[0]
        self.assertRegex(top, r"(?m)^permissions:\n  contents: read\n")
        self.assertEqual(text.count("contents: write"), 1)
        self.assertIn("contents: write", self.jobs()["publish"])
        for name in ("build", "rehearse"):
            self.assertNotRegex(self.jobs()[name], r"(?m)^    permissions:\n(?:      .*\n)*      contents: write")

    def test_publish_runs_only_on_a_push_to_main_after_the_rehearsal(self) -> None:
        publish = self.jobs()["publish"]
        self.assertIn("if: github.event_name == 'push' && github.ref == 'refs/heads/main'", publish)
        self.assertRegex(publish, r"needs: \[build, rehearse\]")
        text = WORKFLOW.read_text(encoding="utf-8")
        for name in ("build", "rehearse", "publish"):
            self.assertNotIn("gh " + "release", self.jobs()[name])  # the publisher script is the only caller
        # The real publisher runs once, in publish; the build job runs it only against the pretend gh.
        runs = re.findall(r"(?m)^\s*(?:python3 -I -B )?guardrails/install/publish_release\.py.*$", text)
        self.assertEqual(len([r for r in runs if "--gh" not in r]), 1)
        self.assertIn("publish_release.py --repo", self.jobs()["publish"])
        self.assertNotIn("publish_release.py", self.jobs()["rehearse"])
        for line in re.findall(r"(?m)^.*publish_release\.py.*$", self.jobs()["build"]):
            self.assertIn("--gh guardrails/tests/fake_gh.py", line)

    def test_the_rehearsal_has_a_red_and_a_green_for_each_thing_the_review_found(self) -> None:
        rehearse = self.jobs()["rehearse"]
        for words in ("curl does not read the invoking user's ~/.curlrc", "runs nothing it finds through the invoking user's PATH",
                      "folder above Claude Code's that a group can write", "drop-in file beside the managed file",
                      "Claude Code folder at 0700", "drop-in that appears after the install",
                      "no history and no tee log"):
            self.assertIn(words, rehearse)
        build = self.jobs()["build"]
        for words in ("A licence that does not match its pinned digest", "without the licence or the source note",
                      "cannot replace the asset"):
            self.assertIn(words, build)

    def test_the_curl_in_the_publish_job_also_ignores_curl_configuration(self) -> None:
        for line in re.findall(r"(?m)^\s*curl .*$", WORKFLOW.read_text(encoding="utf-8")):
            self.assertTrue(line.strip().startswith("curl -q "), line)

    def test_no_secret_beyond_the_workflow_token_and_no_pull_request_target(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        for found in re.findall(r"secrets\.(\w+)", text):
            self.assertEqual(found, "GITHUB_TOKEN")
        self.assertNotIn("pull_request_target", text)
        self.assertNotIn("workflow_run", text)

    def test_the_rehearsal_runs_the_owners_command_file_and_the_unit_tests_run_the_real_rtk_check(self) -> None:
        rehearse = self.jobs()["rehearse"]
        self.assertIn("guardrails/install/owner-command.txt", rehearse)
        self.assertIn("RTK_PROGRAM", rehearse)
        self.assertIn("runs-on: macos-15", rehearse)

    def test_each_job_has_a_timeout(self) -> None:
        for name, body in self.jobs().items():
            self.assertRegex(body, r"(?m)^    timeout-minutes: \d+$", name)

    def test_the_old_workflow_is_gone_and_the_new_one_is_owned_by_the_admin_team(self) -> None:
        self.assertFalse((REPO / ".github" / "workflows" / "guardrails-install.yml").exists())
        owners = (REPO / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
        self.assertIn("/.github/workflows/guardrails-package.yml  @branchLeft/branchleft-admin", owners)
        self.assertNotIn("guardrails-install.yml", owners)
        lines: List[str] = [line for line in owners.splitlines() if line.startswith("/guardrails/")]
        self.assertEqual(len(lines), 1)


if __name__ == "__main__":
    unittest.main()

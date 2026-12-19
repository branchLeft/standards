"""Tests for what the package says: the managed settings (held to a golden copy), the owner's fixed
command, the pinned rtk release, and the workflow that rehearses it."""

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
            'BRANCHLEFT_HOOK_FIRES_FILE="$CLAUDE_PROJECT_DIR/.claude/.hook-fires.jsonl" '
            f"{install.CLT_PYTHON} -I -B {install.DEFAULT_DEST}/tripwire.py || exit 1")
        self.assertEqual(rtk[0]["command"], f"{install.DEFAULT_DEST}/bin/rtk hook claude")
        self.assertEqual(rtk[0]["timeout"], 10)

    def test_the_tripwire_refuses_and_keeps_its_fire_log(self) -> None:
        text = (GUARDRAILS / "managed-settings.json").read_text(encoding="utf-8")
        self.assertNotIn("BRANCHLEFT_TRIPWIRE_MODE", text)  # unset means enforce
        self.assertIn("BRANCHLEFT_HOOK_FIRES_FILE=", text)

    def test_it_is_the_file_the_installer_installs_where_it_installs_it(self) -> None:
        item = [i for i in install.PAYLOAD if i.name == install.MANAGED_NAME]
        self.assertEqual([(i.where, i.mode) for i in item], [("managed", 0o644)])
        self.assertEqual(install.DEFAULT_MANAGED, f"/Library/Application Support/ClaudeCode/{install.MANAGED_NAME}")


class OwnerCommand(unittest.TestCase):
    def body(self) -> str:
        return OWNER_COMMAND.read_text(encoding="utf-8")

    def lines(self) -> List[str]:
        return self.body().splitlines()

    def readme_command(self) -> str:
        readme = (GUARDRAILS / "README.md").read_text(encoding="utf-8")
        found = re.search(r"```bash\n(sudo /bin/sh -c .*?)\n```", readme, re.S)
        assert found is not None, "the README must carry the owner's command in a bash block"
        return found.group(1)

    def at(self, prefix: str) -> int:
        hits = [i for i, line in enumerate(self.lines()) if line.startswith(prefix)]
        self.assertEqual(len(hits), 1, prefix)
        return hits[0]

    def test_the_readme_carries_the_command_character_for_character(self) -> None:
        self.assertEqual(self.readme_command(), "sudo /bin/sh -c '" + self.body().rstrip("\n") + "' sh")

    def test_the_owner_types_no_value(self) -> None:
        self.assertNotRegex(self.readme_command(), r"\bread\b")
        self.assertNotIn("$2", self.body())
        self.assertIn("extra=${1:-}", self.body())  # the one optional word, --adopt

    def test_the_script_can_sit_inside_single_quotes(self) -> None:
        self.assertNotIn("'", self.body())

    def test_the_script_starts_from_a_fixed_environment(self) -> None:
        want = ["set -eu", "PATH=/usr/bin:/bin:/usr/sbin:/sbin", "HOME=/var/root", "LC_ALL=C",
                "export PATH HOME LC_ALL",
                "unset IFS CURL_HOME CURL_CA_BUNDLE SSL_CERT_FILE SSL_CERT_DIR ENV BASH_ENV CDPATH "
                "http_proxy https_proxy all_proxy no_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY NO_PROXY",
                "umask 077"]
        self.assertEqual(self.lines()[:len(want)], want)
        self.assertEqual(self.lines()[len(want)], "ref=refs/heads/main")

    def test_the_ref_is_one_line_and_names_the_branch_main(self) -> None:
        self.assertEqual([line for line in self.lines() if line.startswith("ref=")], ["ref=refs/heads/main"])
        self.assertEqual(len([line for line in self.lines() if "$ref" in line or "${ref" in line]), 2)  # the address, the folder

    def test_there_is_one_download_and_no_call_to_the_rest_api(self) -> None:
        self.assertNotIn("api.github.com", self.body())
        self.assertNotRegex(self.body(), r"(?i)authorization|token|password|secret|\bgh\b|netrc|vnd\.github")
        self.assertEqual(len([line for line in self.lines() if line.startswith("get ")]), 1)
        self.assertNotIn("$sha", self.body())  # the commit id is read from the archive by the installer, not by the shell

    def test_the_folder_must_be_named_for_the_ref_before_anything_is_unpacked(self) -> None:
        tarball = self.lines()[self.at("get --max-filesize 60000000")]
        self.assertTrue(tarball.endswith('"https://codeload.github.com/branchLeft/standards/tar.gz/$ref"'))
        order = [self.at("get --max-filesize 60000000"), self.at("top=standards-${ref#refs/heads/}"), self.at('/usr/bin/tar -tzf'),
                 self.at('[ "$(/usr/bin/head -n 1'), self.at("/usr/bin/tar -xzf")]
        self.assertEqual(order, sorted(order))
        self.assertIn('= "$top/"', self.lines()[order[3]])
        self.assertIn('bad "the folder name in the download"', self.lines()[order[3]])

    def test_exactly_the_six_files_the_installer_reads_are_unpacked_and_nothing_else(self) -> None:
        extract = self.lines()[self.at("/usr/bin/tar -xzf")]
        self.assertIn("--strip-components 1 --no-same-owner --no-same-permissions", extract)
        named = re.findall(r'"\$top/([^"]+)"', extract)
        self.assertEqual(sorted(named), sorted(install.TREE_MEMBERS))
        self.assertEqual(len(re.findall(r'"\$top/', extract)), len(install.TREE_MEMBERS))

    def test_nothing_runs_before_the_commit_is_checked_and_the_installer_comes_from_the_unpacked_tree(self) -> None:
        extract, assemble = self.at("/usr/bin/tar -xzf"), self.at('"$py" -I -B "$t/tree/guardrails/install/install.py" assemble')
        plan, apply = self.at('"$py" -I -B "$t/package/install.py" plan'), self.at('"$py" -I -B "$t/package/install.py" apply')
        self.assertLess(extract, assemble)
        self.assertLess(assemble, plan)
        self.assertLess(plan, apply)
        self.assertEqual([i for i, line in enumerate(self.lines()) if "$py" in line and "py=" not in line],
                         [assemble, plan, apply])
        self.assertIn('--archive "$t/tree.tgz"', self.lines()[assemble])
        self.assertNotIn("--commit", self.lines()[assemble])

    def test_the_extra_word_is_checked_before_anything_is_made_or_fetched(self) -> None:
        self.assertIn('case "$extra" in "" | --adopt) ;;', self.body())
        self.assertLess(self.at('case "$extra"'), self.at("t=$(/usr/bin/mktemp"))

    def test_the_download_goes_to_a_root_only_folder_and_is_removed(self) -> None:
        body = self.body()
        self.assertIn("/usr/bin/mktemp -d /private/var/root/", body)
        self.assertIn("trap ", body)
        self.assertIn("\numask 077\n", body)
        self.assertNotIn("umask 022", body)

    def test_every_download_ignores_curl_configuration_is_https_only_and_capped(self) -> None:
        function = self.lines()[self.at("get() {")]
        self.assertIn("/usr/bin/curl -q --proto =https ", function)
        for flag in ("--proto =https", "--proto-redir =https", "--tlsv1.2", "--fail", "--max-redirs 5", "--max-time 300"):
            self.assertIn(flag, function)
        self.assertEqual([line for line in self.lines() if "/usr/bin/curl" in line], [function])
        self.assertEqual(len([line for line in self.lines() if line.startswith("get --max-filesize ")]), 1)

    def test_it_names_every_program_by_its_full_path(self) -> None:
        body = self.body()
        self.assertNotIn("sudo", body)
        self.assertIn(install.CLT_PYTHON, body)
        for program in re.findall(r"(?:^|[|(;&] *|\$\()(/[\w/.-]+)", body, re.M):
            self.assertTrue(program.startswith(("/usr/bin/", "/bin/", "/Library/Developer/")), program)
        bare = re.findall(r"(?<![/\w.$-])(curl|shasum|unzip|mktemp|rm|cut|grep|cp|cat|head|tar|mkdir|ditto|python3?(?:\.\d+)?|sh|bash)\b",
                          re.sub(r'"[^"]*"', "", body))
        self.assertEqual(bare, [], "every program is called by its absolute path")

    def test_the_shape_checks_stop_a_bad_extra_word_before_the_network_is_touched(self) -> None:
        for word in ("--force", "adopt", "x y", ""):
            if not word:
                continue
            with self.subTest(word=word):
                done = subprocess.run(["/bin/sh", str(OWNER_COMMAND), word], capture_output=True, text=True, check=False,
                                      cwd=tempfile.gettempdir())
                self.assertEqual(done.returncode, 1)
                self.assertEqual(done.stderr.strip(), "STOP: only --adopt may follow")
                self.assertEqual(done.stdout, "")

    def test_the_default_interpreter_in_the_script_is_the_installers(self) -> None:
        self.assertIn(f"py={install.CLT_PYTHON}", self.body())

    def test_the_repository_and_host_names_are_this_repositorys_and_githubs(self) -> None:
        urls = re.findall(r"https://[^\"/ ]+/[^\" ]*", self.body())
        self.assertEqual(sorted(u.split("/")[2] for u in urls), ["codeload.github.com"])
        for url in urls:
            self.assertIn("/branchLeft/standards/", url)


class RtkLock(unittest.TestCase):
    def test_the_lock_is_valid_and_pins_the_arm64_asset_the_owners_mac_needs(self) -> None:
        lock = install.read_lock((GUARDRAILS / "rtk.lock").read_bytes())
        self.assertEqual(lock["asset"], "rtk-aarch64-apple-darwin.tar.gz")
        self.assertEqual(lock["licence"], "Apache-2.0")


class Workflow(unittest.TestCase):
    def text(self) -> str:
        return WORKFLOW.read_text(encoding="utf-8")

    def jobs(self) -> Dict[str, str]:
        head, _, rest = self.text().partition("\njobs:\n")
        pieces = re.split(r"(?m)^  ([a-z][a-z-]*):\n", rest)
        return {pieces[i]: pieces[i + 1] for i in range(1, len(pieces) - 1, 2)}

    def test_it_has_one_rehearsal_job_and_no_publish_job(self) -> None:
        self.assertEqual(sorted(self.jobs()), ["rehearse"])
        for gone in ("publish_release", "fake_gh", "gh " + "release", "upload-artifact", "download-artifact",
                     "build_manifest", "fetch_rtk", "branchleft-guardrails.zip"):
            self.assertNotIn(gone, self.text())
        for name in ("publish_release.py", "build_manifest.py", "fetch_rtk.py"):
            self.assertFalse((GUARDRAILS / "install" / name).exists(), name)
        self.assertFalse((GUARDRAILS / "tests" / "fake_gh.py").exists())

    def test_every_action_is_pinned_by_a_full_commit_sha(self) -> None:
        uses = re.findall(r"(?m)^\s*(?:- )?uses: (\S+)", self.text())
        self.assertGreater(len(uses), 0)
        for use in uses:
            self.assertRegex(use, r"^[\w./-]+@[0-9a-f]{40}$", use)

    def test_nothing_in_it_can_write_to_the_repository(self) -> None:
        top = self.text().partition("\njobs:\n")[0]
        self.assertRegex(top, r"(?m)^permissions:\n  contents: read\n")
        self.assertNotIn("contents: write", self.text())
        self.assertNotRegex(self.text(), r"(?m)^\s*(?:permissions:\n\s+)?\w+: write$")

    def test_the_rehearsal_changes_only_the_ref_and_the_runner_reader_of_the_owners_command(self) -> None:
        """The rehearsal's copy differs from the owner's command in two lines: the ref, and the reader account on the
        apply line (the runner stands in for `agent`, which the CI Mac lacks). Sabotage: drop the reader sed and this
        goes red."""
        rehearse = self.jobs()["rehearse"]
        self.assertIn('-e "s|^ref=refs/heads/main\\$|ref=$HEAD_SHA|"', rehearse)
        self.assertIn('--bell-reader $RUNNER_USER --source ', rehearse)
        self.assertIn("grep -c '^<')\" = 2", rehearse)
        self.assertIn("grep -c '^>')\" = 2", rehearse)
        self.assertIn("github.event.pull_request.head.sha || github.sha", self.text())
        self.assertIn("guardrails/install/owner-command.txt", rehearse)

    def test_the_rehearsal_has_a_red_and_a_green_for_each_thing_the_review_found(self) -> None:
        rehearse = self.jobs()["rehearse"]
        for words in ("curl does not read the invoking user's ~/.curlrc", "runs nothing it finds through the invoking user's PATH",
                      "does not use a proxy the invoking user set",
                      "folder above Claude Code's that a group can write", "drop-in file beside the managed file",
                      "Claude Code folder at 0700", "drop-in that appears after the install",
                      "no history and no tee log"):
            self.assertIn(words, rehearse)

    def test_the_rehearsal_has_a_red_for_each_thing_the_redesign_adds(self) -> None:
        rehearse = self.jobs()["rehearse"]
        for words in ("carries no commit id", "commit id that is not 40 hex digits",
                      "top folder is not named for the ref",
                      "rtk.lock pins another digest, or another licence digest", "a lower serial is then refused", "must come with a serial higher than main's",
                      "a changed commit record in the install makes verify fail",
                      "a file, a folder or a link beyond the eight", "the serial was not bumped with them"):
            self.assertIn(words, rehearse)

    def test_every_curl_in_the_workflow_ignores_curl_configuration(self) -> None:
        for line in re.findall(r"(?m)^\s*curl .*$", self.text()):
            self.assertTrue(line.strip().startswith("curl -q "), line)

    def test_no_secret_and_no_pull_request_target(self) -> None:
        self.assertNotIn("secrets.", self.text())
        self.assertNotIn("pull_request_target", self.text())
        self.assertNotIn("workflow_run", self.text())

    def test_the_unit_tests_run_the_real_rtk_check_on_the_installed_program(self) -> None:
        rehearse = self.jobs()["rehearse"]
        self.assertIn("RTK_PROGRAM", rehearse)
        self.assertIn("runs-on: macos-15", rehearse)

    def test_each_job_has_a_timeout(self) -> None:
        for name, body in self.jobs().items():
            self.assertRegex(body, r"(?m)^    timeout-minutes: \d+$", name)

    def test_the_workflow_is_owned_by_the_admin_team_and_so_is_everything_root_reads(self) -> None:
        self.assertFalse((REPO / ".github" / "workflows" / "guardrails-install.yml").exists())
        owners = (REPO / ".github" / "CODEOWNERS").read_text(encoding="utf-8")
        self.assertIn("/.github/workflows/guardrails-package.yml  @branchLeft/branchleft-admin", owners)
        self.assertNotIn("guardrails-install.yml", owners)
        lines: List[str] = [line for line in owners.splitlines() if line.startswith("/guardrails/")]
        self.assertEqual(lines, ["/guardrails/                         @branchLeft/branchleft-admin"])


if __name__ == "__main__":
    unittest.main()

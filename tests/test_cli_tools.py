"""Tests for `oktt cli` detection, official installers, and global rule symlinks."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "client"))
import cli_tools  # noqa: E402


class CliToolsTests(unittest.TestCase):
    def setUp(self):
        (ROOT / ".tmp").mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=ROOT / ".tmp")
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.env = {
            "HOME": str(self.home),
            "PATH": str(self.home / ".local/bin") + os.pathsep + os.environ.get("PATH", ""),
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def test_semver_parsing_and_prerelease_comparison(self):
        self.assertEqual(cli_tools.compare_semver("0.174.0-alpha.17", "0.175.0"), -1)
        self.assertEqual(cli_tools.compare_semver("0.176.0-alpha.1", "0.175.0"), 1)
        self.assertEqual(cli_tools.compare_semver("0.2.2-rc.5", "0.2.2-rc.5"), 0)
        self.assertEqual(cli_tools.compare_semver("1.5.26", "1.5.27"), -1)
        self.assertEqual(cli_tools.compare_semver("2.1.340", "2.1.340"), 0)

    def test_batch_selection_upgrade_only_and_upgrade_and_install(self):
        specs = {s.key: s for s in cli_tools.CLI_SPECS}
        selectable = [
            cli_tools.CliStatus(specs["codex"], "/bin/codex", "0.174.0-alpha.17", "0.175.0"),
            cli_tools.CliStatus(specs["antigravity"], "", "", "1.5.27"),
            cli_tools.CliStatus(specs["grok"], "/bin/grok", "1.0.100", "1.0.106"),
            cli_tools.CliStatus(specs["kimi"], "", "", "2.9.1"),
        ]
        self.assertEqual(cli_tools._parse_selection("5", selectable), [0, 2])
        self.assertEqual(cli_tools._parse_selection("u", selectable), [0, 2])
        self.assertEqual(cli_tools._parse_selection("6", selectable), [0, 1, 2, 3])
        self.assertEqual(cli_tools._parse_selection("a", selectable), [0, 1, 2, 3])
        self.assertEqual(cli_tools._parse_selection("all", selectable), [0, 1, 2, 3])
        self.assertEqual(cli_tools._parse_selection("", selectable), [])

    def test_cli_command_checks_installs_curl_first_and_verifies_progress(self):
        specs = {s.key: s for s in cli_tools.CLI_SPECS}
        statuses = [
            cli_tools.CliStatus(specs["claude"], "/bin/claude", "2.1.340", "2.1.340"),
            cli_tools.CliStatus(specs["codex"], "/bin/codex", "0.174.0-alpha.17", "0.175.0"),
            cli_tools.CliStatus(specs["antigravity"], "", "", "1.5.27"),
            cli_tools.CliStatus(specs["grok"], "", "", "1.0.106"),
            cli_tools.CliStatus(specs["kimi"], "", "", "2.9.1"),
            cli_tools.CliStatus(specs["deepseek"], "", "", "0.2.2-rc.5"),
        ]
        versions_after = {
            "codex": ("/bin/codex", "0.175.0"),
            "antigravity": ("/bin/agy", "1.5.27"),
        }
        curl_installed = {"done": False}
        executed = []

        def fake_find(cmd, home=None):
            if cmd == "curl":
                return "/usr/bin/curl" if curl_installed["done"] else ""
            return f"/bin/{cmd}" if cmd in ("bash", "sh") else ""

        def fake_run(cmd, **kwargs):
            executed.append((cmd, kwargs.get("input")))
            if cmd[:2] == ["brew", "install"] and cmd[2] == "curl":
                curl_installed["done"] = True
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:2] == ["/usr/bin/curl", "-fsSL"]:
                return subprocess.CompletedProcess(cmd, 0, "#!/bin/sh\necho installing\n", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        def fake_detect(spec, home=None):
            return versions_after.get(spec.key, ("", ""))

        logs = []
        answers = iter(["1,2,5"])  # codex (updatable), antigravity (curl install), deepseek (manual hint)
        with patch.object(cli_tools, "check_all_clis", return_value=statuses), \
             patch.object(cli_tools, "find_cli_binary", side_effect=fake_find), \
             patch.object(cli_tools, "_curl_install_command", return_value=["brew", "install", "curl"]), \
             patch.object(cli_tools.subprocess, "run", side_effect=fake_run), \
             patch.object(cli_tools, "detect_local_version", side_effect=fake_detect), \
             patch.object(cli_tools, "sync_global_rules", return_value=0):
            rc = cli_tools.run_cli_command([], home=self.home, environ=self.env, input_fn=lambda _: next(answers), print_fn=logs.append)

        self.assertEqual(rc, 0)
        joined = "\n".join(logs)
        self.assertIn("Claude Code (claude) 版本 2.1.340 已是最新版本", joined)
        self.assertIn("1. Codex (codex)  0.174.0-alpha.17 -> 0.175.0（可升级）", joined)
        self.assertIn("2. Antigravity (agy)  未安装（可安装最新版本 1.5.27）", joined)
        self.assertEqual(executed[0][0], ["brew", "install", "curl"])
        self.assertEqual(executed[1][0], ["/bin/codex", "update"])
        self.assertEqual(executed[2][0], ["/usr/bin/curl", "-fsSL", "https://antigravity.google/cli/install.sh"])
        self.assertEqual(executed[3][0], ["/bin/bash", "-s"])
        self.assertIn("✓ Codex 已更新至 0.175.0", joined)
        self.assertIn("✓ Antigravity 已更新至 1.5.27", joined)
        self.assertIn("npm install -g @deepseek-ai/dsh@latest", joined)

    def test_wget_fallback_when_curl_unavailable(self):
        spec = next(s for s in cli_tools.CLI_SPECS if s.key == "claude")
        item = cli_tools.CliStatus(spec, "", "", "2.1.340")
        executed = []

        def fake_find(cmd, home=None):
            if cmd == "curl":
                return ""
            if cmd == "wget":
                return "/usr/bin/wget"
            return "/bin/bash" if cmd == "bash" else ""

        def fake_run(cmd, **kwargs):
            executed.append(cmd)
            if cmd[0] == "/usr/bin/wget":
                return subprocess.CompletedProcess(cmd, 0, "#!/bin/bash\necho ok\n", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        logs = []
        with patch.object(cli_tools, "find_cli_binary", side_effect=fake_find), \
             patch.object(cli_tools, "_curl_install_command", return_value=None), \
             patch.object(cli_tools.subprocess, "run", side_effect=fake_run), \
             patch.object(cli_tools, "detect_local_version", return_value=("/bin/claude", "2.1.340")):
            manual = cli_tools.execute_cli_actions([item], home=self.home, print_fn=logs.append)
        self.assertEqual(manual, [])
        self.assertIn(["/usr/bin/wget", "-qO-", "https://claude.ai/install.sh"], executed)
        self.assertIn("✓ Claude Code 已更新至 2.1.340", "\n".join(logs))

    def test_rules_sync_reuses_agents_md_discovers_isolated_dirs_and_cleans_backup(self):
        source = self.home / ".agents/AGENTS.md"
        source.parent.mkdir(parents=True)
        source.write_text("# Global Rules\nUse strict verification.\n", encoding="utf-8")

        codex_ok = self.home / ".codex-ok"
        codex_ok.mkdir()
        (codex_ok / "auth.json").write_text('{"secret":"keep-me"}')
        agy_work = self.home / ".agy-work"
        agy_work.mkdir()
        claude_work = self.home / ".claude-work"
        claude_work.mkdir()
        (claude_work / "CLAUDE.md").write_text("# Global Rules\nUse strict verification.\n", encoding="utf-8")

        one = self.home / "Library/Application Support/One/settings.json"
        one.parent.mkdir(parents=True)
        one.write_text(json.dumps({
            "agent_accounts": [
                {"agent_kind": "codex", "config_dir": str(codex_ok)},
                {"agent_kind": "agy", "config_dir": str(agy_work)},
                {"agent_kind": "kimi", "config_dir": str(self.home / ".kimi-code")},
            ]
        }))

        logs = []
        rc = cli_tools.sync_global_rules(home=self.home, environ=self.env, input_fn=lambda _: "", print_fn=logs.append)
        self.assertEqual(rc, 0, "\n".join(logs))

        expected_targets = [
            self.home / ".gemini/GEMINI.md",
            self.home / ".agy-ok/GEMINI.md",
            self.home / ".codex/AGENTS.md",
            self.home / ".claude/CLAUDE.md",
            self.home / ".grok/AGENTS.md",
            self.home / ".config/opencode/AGENTS.md",
            self.home / ".dsh/AGENTS.md",
            codex_ok / "AGENTS.md",
            agy_work / "GEMINI.md",
            claude_work / "CLAUDE.md",
        ]
        for target in expected_targets:
            self.assertTrue(target.is_symlink(), f"missing symlink: {target}")
            self.assertEqual(target.resolve(), source.resolve())
            self.assertEqual(target.read_text(encoding="utf-8"), "# Global Rules\nUse strict verification.\n")

        self.assertFalse((self.home / ".kimi-code/AGENTS.md").exists())
        self.assertEqual((codex_ok / "auth.json").read_text(), '{"secret":"keep-me"}')
        backups = list((self.home / ".cache/oktt").glob("rules-backup-*"))
        self.assertEqual(backups, [])

    def test_rules_sync_conflict_selection_and_rollback_on_failure(self):
        source = self.home / ".agents/AGENTS.md"
        source.parent.mkdir(parents=True)
        source.write_text("source v1\n", encoding="utf-8")

        claude_md = self.home / ".claude/CLAUDE.md"
        claude_md.parent.mkdir(parents=True)
        claude_md.write_text("claude custom v2\n", encoding="utf-8")

        gemini_md = self.home / ".gemini/GEMINI.md"
        gemini_md.parent.mkdir(parents=True)
        os.symlink("/nonexistent/old-link", gemini_md)

        prompts = []
        def pick_second(prompt):
            prompts.append(prompt)
            return "2"

        real_symlink = os.symlink
        def failing_symlink(src, dst):
            if str(dst).endswith(".grok/AGENTS.md"):
                raise OSError("disk full")
            return real_symlink(src, dst)

        logs = []
        with patch("cli_tools.os.symlink", side_effect=failing_symlink):
            rc = cli_tools.sync_global_rules(home=self.home, environ=self.env, input_fn=pick_second, print_fn=logs.append)

        self.assertEqual(rc, 1)
        self.assertTrue(prompts)
        self.assertEqual(source.read_text(), "source v1\n")
        self.assertFalse(claude_md.is_symlink())
        self.assertEqual(claude_md.read_text(), "claude custom v2\n")
        self.assertTrue(gemini_md.is_symlink())
        self.assertEqual(os.readlink(gemini_md), "/nonexistent/old-link")
        backups = list((self.home / ".cache/oktt").glob("rules-backup-*"))
        self.assertEqual(len(backups), 1)

    def test_installed_oktt_cli_rejects_extra_args(self):
        subprocess.run([sys.executable, str(ROOT / "client/install.py")], env=self.env, check=True, capture_output=True)
        bad = subprocess.run(["oktt", "cli", "extra"], env=self.env, capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("不接受额外参数", bad.stderr)

    def test_packaged_client_zip_installs_and_runs_cli_command(self):
        archive = self.home / "oktt-client.zip"
        if (ROOT / "ops/package_release.py").is_file():
            spec = importlib.util.spec_from_file_location("package_release", ROOT / "ops/package_release.py")
            package = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(package)
            package.build_client(archive)
        else:
            spec = importlib.util.spec_from_file_location("package_client", ROOT / "ops/package_client.py")
            package = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(package)
            package.build(archive)
        install_res = subprocess.run([sys.executable, str(archive)], env=self.env, capture_output=True, text=True)
        self.assertEqual(install_res.returncode, 0, install_res.stdout + install_res.stderr)
        self.assertTrue((self.home / ".local/share/oktt/cli_tools.py").is_file())
        bad = subprocess.run(["oktt", "cli", "extra"], env=self.env, capture_output=True, text=True)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn("不接受额外参数", bad.stderr)
        uninstall_res = subprocess.run([sys.executable, str(archive), "--uninstall"], env=self.env, capture_output=True, text=True)
        self.assertEqual(uninstall_res.returncode, 0, uninstall_res.stdout + uninstall_res.stderr)
        self.assertFalse((self.home / ".local/share/oktt").exists())


if __name__ == "__main__":
    unittest.main()

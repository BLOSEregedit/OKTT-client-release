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
            cli_tools.CliStatus(specs["minimax"], "", "", "0.9.3"),
            cli_tools.CliStatus(specs["qoder"], "", "", "1.2.7"),
            cli_tools.CliStatus(specs["trae"], "", "", "0.226.0"),
        ]
        versions_after = {
            "codex": ("/bin/codex", "0.175.0"),
            "antigravity": ("/bin/agy", "1.5.27"),
            "minimax": (str(self.home / ".minimax-code/bin/mcode"), "0.9.3"),
            "qoder": (str(self.home / ".local/bin/qoder"), "1.2.7"),
            "trae": (str(self.home / ".local/bin/traecli"), "0.226.0"),
        }
        curl_installed = {"done": False}
        executed = []

        def fake_find(cmd, home=None):
            if cmd == "curl":
                return "/usr/bin/curl" if curl_installed["done"] else ""
            return f"/bin/{cmd}" if cmd in ("bash", "sh") else ""

        def fake_run(cmd, **kwargs):
            executed.append((cmd, kwargs.get("input"), kwargs.get("env")))
            if cmd[:2] == ["brew", "install"] and cmd[2] == "curl":
                curl_installed["done"] = True
                return subprocess.CompletedProcess(cmd, 0, "", "")
            if cmd[:2] == ["/usr/bin/curl", "-fsSL"]:
                return subprocess.CompletedProcess(cmd, 0, "#!/bin/sh\necho installing\n", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        def fake_detect(spec, home=None):
            return versions_after.get(spec.key, ("", ""))

        logs = []
        answers = iter(["1,2,5,6,7"])  # codex, antigravity, minimax, qoder, trae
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
        self.assertIn("5. MiniMax Code (mcode)  未安装（可安装最新版本 0.9.3）", joined)
        self.assertIn("6. Qoder (qoder)  未安装（可安装最新版本 1.2.7）", joined)
        self.assertIn("7. TRAE CLI (traecli)  未安装（可安装最新版本 0.226.0）", joined)
        self.assertEqual(executed[0][0], ["brew", "install", "curl"])
        self.assertEqual(executed[1][0], ["/bin/codex", "update"])
        self.assertEqual(executed[2][0], ["/usr/bin/curl", "-fsSL", "https://antigravity.google/cli/install.sh"])
        self.assertEqual(executed[3][0], ["/bin/bash", "-s"])
        self.assertEqual(executed[4][0], ["/usr/bin/curl", "-fsSL", "https://filecdn.minimax.chat/public/install.sh"])
        self.assertEqual(executed[5][0], ["/bin/bash", "-s"])
        self.assertEqual(executed[6][0], ["/usr/bin/curl", "-fsSL", "https://qoder.com/install"])
        self.assertEqual(executed[7][0], ["/bin/bash", "-s"])
        self.assertEqual(executed[8][0], ["/usr/bin/curl", "-fsSL", "https://trae.cn/trae-cli/install.sh"])
        self.assertEqual(executed[9][0], ["/bin/sh", "-s"])
        self.assertEqual(executed[9][2]["TRAECLI_INSTALL_ASSUME_YES"], "1")
        self.assertIn("✓ Codex 已更新至 0.175.0", joined)
        self.assertIn("✓ Antigravity 已更新至 1.5.27", joined)
        self.assertIn("✓ MiniMax Code 已更新至 0.9.3", joined)
        self.assertIn("✓ Qoder 已更新至 1.2.7", joined)
        self.assertIn("✓ TRAE CLI 已更新至 0.226.0", joined)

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
        minimax_work = self.home / ".minimax-work"
        minimax_work.mkdir()
        (self.home / ".minimax-code").mkdir()
        (self.home / ".minimax-code-install-logs").mkdir()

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
            self.home / ".minimax/AGENTS.md",
            self.home / ".qoder/AGENTS.md",
            self.home / ".trae/AGENTS.md",
            codex_ok / "AGENTS.md",
            agy_work / "GEMINI.md",
            claude_work / "CLAUDE.md",
            minimax_work / "AGENTS.md",
        ]
        for target in expected_targets:
            self.assertTrue(target.is_symlink(), f"missing symlink: {target}")
            self.assertEqual(target.resolve(), source.resolve())
            self.assertEqual(target.read_text(encoding="utf-8"), "# Global Rules\nUse strict verification.\n")

        self.assertFalse((self.home / ".kimi-code/AGENTS.md").exists())
        self.assertFalse((self.home / ".minimax-code/AGENTS.md").exists())
        self.assertFalse((self.home / ".minimax-code-install-logs/AGENTS.md").exists())
        self.assertFalse((self.home / ".dsh/AGENTS.md").exists())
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

    def test_desktop_codex_switches_to_standalone_with_backup(self):
        codex_bin = self.home / ".local/bin/codex"
        codex_bin.parent.mkdir(parents=True, exist_ok=True)
        wrapper_text = '#!/bin/sh\nexec "/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex" "$@"\n'
        codex_bin.write_text(wrapper_text, encoding="utf-8")
        codex_bin.chmod(0o755)
        self.assertEqual(cli_tools._inspect_codex_install(str(codex_bin)), "desktop")

        spec = next(s for s in cli_tools.CLI_SPECS if s.key == "codex")
        statuses = [
            cli_tools.CliStatus(spec, str(codex_bin), "0.174.0-alpha.17", "0.175.0", install_kind="desktop"),
        ]
        calls = []

        def fake_find(cmd, home=None):
            if cmd == "curl":
                return "/usr/bin/curl"
            return "/bin/sh" if cmd == "sh" else ""

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs.get("env")))
            if cmd[:2] == ["/usr/bin/curl", "-fsSL"]:
                return subprocess.CompletedProcess(cmd, 0, "#!/bin/sh\necho standalone\n", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        logs = []
        answers = iter(["1"])
        with patch.object(cli_tools, "check_all_clis", return_value=statuses), \
             patch.object(cli_tools, "find_cli_binary", side_effect=fake_find), \
             patch.object(cli_tools.subprocess, "run", side_effect=fake_run), \
             patch.object(cli_tools, "detect_local_version", return_value=(str(codex_bin), "0.175.0")), \
             patch.object(cli_tools, "sync_global_rules", return_value=0):
            rc = cli_tools.run_cli_command([], home=self.home, environ=self.env, input_fn=lambda _: next(answers), print_fn=logs.append)

        self.assertEqual(rc, 0)
        joined = "\n".join(logs)
        self.assertIn("桌面端托管，升级将切换为独立 CLI", joined)
        self.assertIn("✓ Codex 已更新至 0.175.0", joined)
        backup = self.home / ".cache/oktt/codex-desktop-wrapper.bak"
        self.assertEqual(backup.read_text(encoding="utf-8"), wrapper_text)
        self.assertEqual(calls[0][0], ["/usr/bin/curl", "-fsSL", "https://chatgpt.com/codex/install.sh"])
        self.assertEqual(calls[1][0], ["/bin/sh", "-s"])
        self.assertEqual(calls[1][1]["CODEX_NON_INTERACTIVE"], "true")
        self.assertEqual(calls[1][1]["CODEX_INSTALL_DIR"], str(codex_bin.parent))

    def test_kimi_staged_upgrade_falls_back_to_official_curl_and_completes(self):
        kimi_bin = self.home / ".kimi-code/bin/kimi"
        kimi_bin.parent.mkdir(parents=True, exist_ok=True)
        kimi_bin.write_text("#!/bin/sh\necho 2.3.3\n", encoding="utf-8")
        kimi_bin.chmod(0o755)
        spec = next(s for s in cli_tools.CLI_SPECS if s.key == "kimi")
        item = cli_tools.CliStatus(spec, str(kimi_bin), "2.3.3", "2.9.1")
        calls = []

        def fake_find(cmd, home=None):
            if cmd == "curl":
                return "/usr/bin/curl"
            return "/bin/bash" if cmd == "bash" else ""

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs.get("env")))
            if cmd[:2] == ["/usr/bin/curl", "-fsSL"]:
                return subprocess.CompletedProcess(cmd, 0, "#!/usr/bin/env bash\necho ok\n", "")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        versions = iter([(str(kimi_bin), "2.3.3"), (str(kimi_bin), "2.9.1")])
        logs = []
        with patch.object(cli_tools, "find_cli_binary", side_effect=fake_find), \
             patch.object(cli_tools.subprocess, "run", side_effect=fake_run), \
             patch.object(cli_tools, "detect_local_version", side_effect=lambda *a, **kw: next(versions)):
            manual = cli_tools.execute_cli_actions([item], home=self.home, print_fn=logs.append)

        self.assertEqual(manual, [])
        joined = "\n".join(logs)
        self.assertIn("自更新未立即替换当前版本", joined)
        self.assertIn("✓ Kimi Code 已更新至 2.9.1", joined)
        self.assertEqual(calls[0][0], [str(kimi_bin), "upgrade"])
        self.assertEqual(calls[1][0], ["/usr/bin/curl", "-fsSL", "https://code.kimi.com/kimi-code/install.sh"])
        self.assertEqual(calls[2][0], ["/bin/bash", "-s"])
        self.assertEqual(calls[2][1]["KIMI_INSTALL_DIR"], str(self.home / ".kimi-code"))
        self.assertEqual(calls[2][1]["KIMI_NO_MODIFY_PATH"], "1")

    def test_keyboard_interrupt_cancels_cleanly_without_traceback(self):
        spec = next(s for s in cli_tools.CLI_SPECS if s.key == "codex")
        statuses = [cli_tools.CliStatus(spec, "", "", "0.175.0")]
        logs = []

        def raise_interrupt(_prompt):
            raise KeyboardInterrupt

        with patch.object(cli_tools, "check_all_clis", return_value=statuses):
            rc = cli_tools.run_cli_command([], home=self.home, environ=self.env, input_fn=raise_interrupt, print_fn=logs.append)
        self.assertEqual(rc, 130)
        self.assertIn("已取消。", "\n".join(logs))

    def test_oktt_version_comparison_handles_tt_and_post_releases(self):
        self.assertEqual(cli_tools.compare_oktt_versions("1.0.1-tt0.5.9", "1.0.2-tt0.5.9"), -1)
        self.assertEqual(cli_tools.compare_oktt_versions("1.0.1-tt0.5.9", "1.0.1-tt0.5.10"), -1)
        self.assertEqual(cli_tools.compare_oktt_versions("0.5.9.post1", "1.0.0-tt0.5.9"), -1)
        self.assertEqual(cli_tools.compare_oktt_versions("1.0.2-tt0.5.9", "v1.0.2-tt0.5.9"), 0)
        self.assertEqual(cli_tools.compare_oktt_versions("1.1.0-tt0.6.0", "1.0.9-tt0.5.9"), 1)

    def test_oktt_update_checks_sha256_and_upgrades_in_place(self):
        import hashlib
        spec_path = ROOT / ("ops/package_release.py" if (ROOT / "ops/package_release.py").is_file() else "ops/package_client.py")
        mod_spec = importlib.util.spec_from_file_location("pkg_mod", spec_path)
        pkg_mod = importlib.util.module_from_spec(mod_spec)
        mod_spec.loader.exec_module(pkg_mod)
        archive = self.home / "oktt-client.zip"
        if hasattr(pkg_mod, "build_client"):
            pkg_mod.build_client(archive)
        else:
            pkg_mod.build(archive)
        digest = hashlib.sha256(archive.read_bytes()).hexdigest()

        # Install into self.home/.local/share/oktt first, simulate an older current_version running update.
        subprocess.run([sys.executable, str(ROOT / "client/install.py")], env=self.env, check=True, capture_output=True)
        prefix = self.home / ".local/share/oktt"
        state_file = prefix / "instances.json"
        state_file.write_text('{"records": {"keep": {"path": "/tmp/x"}}}')

        def fake_download(url, dest, timeout=120):
            data = archive.read_bytes()
            Path(dest).write_bytes(data)
            return digest

        # 1. --check only reports update without modifying install
        check_logs = []
        with patch.object(cli_tools, "fetch_latest_oktt_release", return_value=("v1.0.2-tt0.5.9", "https://example.invalid/releases/tag/v1.0.2-tt0.5.9")):
            rc = cli_tools.run_oktt_update(prefix, "1.0.1-tt0.5.9", ["--check"], home=self.home, print_fn=check_logs.append)
        self.assertEqual(rc, 0)
        self.assertIn("发现新版本：1.0.1-tt0.5.9 -> 1.0.2-tt0.5.9", "\n".join(check_logs))

        # 2. Bad SHA256SUMS aborts before installing
        with patch.object(cli_tools, "fetch_latest_oktt_release", return_value=("v1.0.2-tt0.5.9", "https://example.invalid/releases/tag/v1.0.2-tt0.5.9")), \
             patch.object(cli_tools, "_fetch_text", return_value=("0" * 64 + "  oktt-client.zip\n")), \
             patch.object(cli_tools, "_download_binary", side_effect=fake_download):
            with self.assertRaises(ValueError):
                cli_tools.run_oktt_update(prefix, "1.0.1-tt0.5.9", [], home=self.home, print_fn=lambda _: None)

        # 3. Matching SHA256SUMS upgrades in place directly without interactive confirmation
        update_logs = []
        orig_run = subprocess.run

        def isolated_run(cmd, **kwargs):
            kwargs.setdefault("env", self.env)
            return orig_run(cmd, **kwargs)

        with patch.object(cli_tools, "fetch_latest_oktt_release", return_value=("v1.0.2-tt0.5.9", "https://example.invalid/releases/tag/v1.0.2-tt0.5.9")), \
             patch.object(cli_tools, "_fetch_text", return_value=(digest + "  oktt-client.zip\n")), \
             patch.object(cli_tools, "_download_binary", side_effect=fake_download), \
             patch.object(cli_tools.subprocess, "run", side_effect=isolated_run), \
             patch("builtins.input", side_effect=AssertionError("update should not prompt")):
            rc = cli_tools.run_oktt_update(prefix, "1.0.1-tt0.5.9", [], home=self.home, print_fn=update_logs.append)
        self.assertEqual(rc, 0, "\n".join(update_logs))
        joined_update = "\n".join(update_logs)
        self.assertIn("当前版本：1.0.1-tt0.5.9", joined_update)
        self.assertIn("最新版本：1.0.2-tt0.5.9", joined_update)
        self.assertIn("✓ OKTT 已升级到 1.0.2-tt0.5.9。", joined_update)
        self.assertIn('"keep"', state_file.read_text())

        # 4. Already up to date prints confirmation without hitting download
        up_logs = []
        with patch.object(cli_tools, "fetch_latest_oktt_release", return_value=("v1.0.2-tt0.5.9", "https://example.invalid/releases/tag/v1.0.2-tt0.5.9")):
            rc = cli_tools.run_oktt_update(prefix, "1.0.2-tt0.5.9", [], home=self.home, print_fn=up_logs.append)
        self.assertEqual(rc, 0)
        self.assertIn("已是最新版本", "\n".join(up_logs))

        for bad_opt in ("-y", "--unknown"):
            bad = orig_run(["oktt", "update", bad_opt], env=self.env, capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("不支持参数", bad.stderr)

    def test_windows_powershell_installer_and_hardlink_copy_fallbacks(self):
        spec = next(s for s in cli_tools.CLI_SPECS if s.key == "claude")
        executed = []
        captured_script = {}

        def fake_ps_run(cmd, **kwargs):
            executed.append((cmd, kwargs.get("env")))
            script_file = Path(cmd[-1])
            captured_script["exists_during_run"] = script_file.is_file()
            captured_script["bytes"] = script_file.read_bytes()
            return subprocess.CompletedProcess(cmd, 0, "", "")

        logs = []
        with patch.object(cli_tools, "_is_windows", return_value=True), \
             patch.object(cli_tools.sys, "platform", "win32"), \
             patch.object(cli_tools, "find_cli_binary", side_effect=lambda c, home=None: "C:\\Windows\\pwsh.exe" if c == "pwsh" else ""), \
             patch.object(cli_tools, "_fetch_text", return_value="Write-Host 'ok'\n"), \
             patch.object(cli_tools.subprocess, "run", side_effect=fake_ps_run):
            self.assertTrue(cli_tools._antigravity_platform().startswith("windows_"))
            ok, reason = cli_tools._run_official_installer(spec, "", home=self.home, print_fn=logs.append)
        self.assertTrue(ok, reason)
        self.assertTrue(captured_script["exists_during_run"])
        self.assertTrue(captured_script["bytes"].startswith(b"\xef\xbb\xbfWrite-Host"))
        self.assertEqual(executed[0][0][:4], ["C:\\Windows\\pwsh.exe", "-NoProfile", "-ExecutionPolicy", "Bypass"])
        self.assertFalse(Path(executed[0][0][-1]).exists())

        # Windows rule sync: when symlink fails with WinError 1314, fall back to NTFS hardlink.
        source = self.home / ".agents/AGENTS.md"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("# Win Global Rules\n", encoding="utf-8")
        appdata = self.home / "AppData/Roaming"
        one = appdata / "One/settings.json"
        one.parent.mkdir(parents=True, exist_ok=True)
        iso_codex = self.home / ".codex-win"
        iso_codex.mkdir()
        one.write_text(json.dumps({"agent_accounts": [{"agent_kind": "codex", "config_dir": str(iso_codex)}]}), encoding="utf-8")
        win_env = {**self.env, "APPDATA": str(appdata)}

        hl_logs = []
        with patch.object(cli_tools, "_is_windows", return_value=True), \
             patch("cli_tools.os.symlink", side_effect=OSError(1314, "privilege not held")):
            rc = cli_tools.sync_global_rules(home=self.home, environ=win_env, input_fn=lambda _: "", print_fn=hl_logs.append)
        self.assertEqual(rc, 0, "\n".join(hl_logs))
        self.assertIn("硬链接", "\n".join(hl_logs))
        self.assertTrue(os.path.samefile(iso_codex / "AGENTS.md", source))
        self.assertTrue(os.path.samefile(self.home / ".claude/CLAUDE.md", source))

        # When both symlink and hardlink fail (cross-drive), fall back to copy cleanly.
        copy_target = self.home / ".agy-copy"
        copy_target.mkdir()
        copy_logs = []
        with patch.object(cli_tools, "_is_windows", return_value=True), \
             patch("cli_tools.os.symlink", side_effect=OSError(1314, "privilege not held")), \
             patch("cli_tools.os.link", side_effect=OSError(18, "cross-device link")):
            rc2 = cli_tools.sync_global_rules(home=self.home, environ=win_env, input_fn=lambda _: "", print_fn=copy_logs.append)
        self.assertEqual(rc2, 0, "\n".join(copy_logs))
        self.assertIn("文件复制", "\n".join(copy_logs))
        self.assertEqual((copy_target / "GEMINI.md").read_text(encoding="utf-8"), "# Win Global Rules\n")

    def test_new_cli_specs_versions_qoder_fallback_and_installer_options(self):
        keys = [s.key for s in cli_tools.CLI_SPECS]
        self.assertEqual(keys, ["claude", "codex", "antigravity", "grok", "kimi", "minimax", "qoder", "trae"])
        self.assertNotIn("deepseek", keys)
        self.assertNotIn("zcode", keys)
        for spec in cli_tools.CLI_SPECS:
            self.assertTrue(spec.install_url.startswith("https://"), spec.key)
            self.assertTrue(spec.win_install_url.startswith("https://"), spec.key)
            self.assertTrue(spec.update_cmd, spec.key)

        specs = {s.key: s for s in cli_tools.CLI_SPECS}
        payloads = {
            "https://registry.npmjs.org/@minimax-ai/code/latest": '{"version":"0.9.3"}',
            "https://qoder-ide.oss-accelerate.aliyuncs.com/qodercli/channels/manifest.json": '{"latest":"1.2.7"}',
            "https://lf-cdn.trae.com.cn/obj/trae-com-cn/trae-cli/v2/public/stable/latest.json": '{"version":"0.226.0"}',
        }
        with patch.object(cli_tools, "_fetch_text", side_effect=lambda url, **kw: payloads[url]):
            self.assertEqual(cli_tools.fetch_remote_version(specs["minimax"]), "0.9.3")
            self.assertEqual(cli_tools.fetch_remote_version(specs["qoder"]), "1.2.7")
            self.assertEqual(cli_tools.fetch_remote_version(specs["trae"]), "0.226.0")

        # Qoder detection ignores Desktop IDE wrapper and falls back to qodercli.
        ide_qoder = self.home / ".local/bin/qoder"
        ide_qoder.parent.mkdir(parents=True, exist_ok=True)
        ide_qoder.write_text('#!/bin/sh\nexec "/Applications/Qoder.app/Contents/Resources/app/bin/qoder" "$@"\n', encoding="utf-8")
        ide_qoder.chmod(0o755)
        cli_qoder = self.home / ".qoder/bin/qodercli"
        cli_qoder.parent.mkdir(parents=True, exist_ok=True)
        cli_qoder.write_text("#!/bin/sh\necho 1.2.6\n", encoding="utf-8")
        cli_qoder.chmod(0o755)

        def fake_find_qoder(cmd, home=None):
            if cmd == "qoder":
                return str(ide_qoder)
            if cmd == "qodercli":
                return str(cli_qoder)
            return ""

        with patch.object(cli_tools, "find_cli_binary", side_effect=fake_find_qoder), \
             patch.object(cli_tools.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "qodercli 1.2.6\n", "")):
            found_bin, found_ver = cli_tools.detect_local_version(specs["qoder"], home=self.home)
        self.assertEqual(found_bin, str(cli_qoder))
        self.assertEqual(found_ver, "1.2.6")

        # MiniMax preserves managed install prefix only when install.json exists.
        mcode_root = self.home / ".minimax-code"
        mcode_bin = mcode_root / "bin/mcode"
        mcode_bin.parent.mkdir(parents=True, exist_ok=True)
        mcode_bin.write_text("#!/bin/sh\n", encoding="utf-8")
        env_no_receipt, _ = cli_tools._installer_options(specs["minimax"], binary_path=str(mcode_bin), home=self.home)
        self.assertEqual(env_no_receipt.get("MCODE_NO_MODIFY_PATH"), "1")
        self.assertNotIn("MCODE_INSTALL_DIR", env_no_receipt)
        (mcode_root / "install.json").write_text('{"product":"minimax-code"}', encoding="utf-8")
        env_with_receipt, _ = cli_tools._installer_options(specs["minimax"], binary_path=str(mcode_bin), home=self.home)
        self.assertEqual(env_with_receipt.get("MCODE_INSTALL_DIR"), str(mcode_root))
        env_fresh, _ = cli_tools._installer_options(specs["minimax"], binary_path="", home=self.home)
        self.assertNotIn("MCODE_NO_MODIFY_PATH", env_fresh)

        # TRAE requires curl (no wget fallback) and passes non-interactive + install dir env vars.
        trae_bin = self.home / ".local/bin/traecli"
        trae_bin.write_text("#!/bin/sh\n", encoding="utf-8")
        trae_env, _ = cli_tools._installer_options(specs["trae"], binary_path=str(trae_bin), home=self.home)
        self.assertEqual(trae_env.get("TRAECLI_INSTALL_ASSUME_YES"), "1")
        self.assertEqual(trae_env.get("TRAECLI_INSTALL_DIR"), str(trae_bin.parent))

        ok, reason = cli_tools._run_official_installer(specs["trae"], "", home=self.home, print_fn=lambda _: None)
        self.assertFalse(ok)
        self.assertIn("需要 curl", reason)

        # Windows search dirs include MiniMax, Qoder, and TRAE default locations.
        with patch.object(cli_tools, "_is_windows", return_value=True), \
             patch.dict(os.environ, {"LOCALAPPDATA": str(self.home / "AppData/Local")}, clear=False):
            win_dirs = cli_tools._search_dirs(home=self.home)
        self.assertIn(self.home / ".minimax-code", win_dirs)
        self.assertIn(self.home / ".qoder/bin", win_dirs)
        self.assertIn(self.home / "AppData/Local/Programs/TraeCLI/bin", win_dirs)


if __name__ == "__main__":
    unittest.main()

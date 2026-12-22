import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "client"))

import agy_models  # noqa: E402
import sync_instances  # noqa: E402


SAMPLE_CATALOG = {
    "schema_version": 1,
    "status": "ready",
    "mode": "auto",
    "policy_version": 2,
    "synced_at": "2026-12-22T02:14:14Z",
    "customModels": {
        "claude-opus-5-5-high": {
            "modelName": "gemini-api://claude-opus-5-5-high",
            "label": "Claude Opus 5.5 (High)",
            "thinkingLevel": "high",
            "supportsThinking": True,
            "maxTokens": 1000000,
            "maxOutputTokens": 128000,
        },
        "gemini-helium-xhigh": {
            "modelName": "gemini-api://gemini-helium-xhigh",
            "label": "Gemini Helium (XHigh)",
            "thinkingLevel": "xhigh",
            "supportsThinking": True,
            "maxTokens": 1048576,
            "maxOutputTokens": 262144,
        },
    },
}


class AGYModelsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.prefix = self.home / ".local/share/oktt"
        self.prefix.mkdir(parents=True)
        self._orig_home = os.environ.get("HOME")
        os.environ["HOME"] = str(self.home)
        for key in ("GOOGLE_GEMINI_BASE_URL", "GEMINI_CLI_HOME", "ANTIGRAVITY_CLI_HOME"):
            os.environ.pop(key, None)

    def tearDown(self):
        if self._orig_home is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = self._orig_home
        self.tmp.cleanup()

    def _make_agy_instance(self, rel_dir, settings):
        cfg_dir = self.home / rel_dir
        cfg_dir.mkdir(parents=True, exist_ok=True)
        path = cfg_dir / "settings.json"
        path.write_text(json.dumps(settings, indent=2), encoding="utf-8")
        return cfg_dir, path

    def _make_launcher(self, name, content):
        bin_dir = self.home / ".local/bin"
        bin_dir.mkdir(parents=True, exist_ok=True)
        script = bin_dir / name
        script.write_text(content, encoding="utf-8")
        return script

    def test_validate_catalog_url_and_payload(self):
        self.assertEqual(
            agy_models.validate_catalog_url("https://ok.bbdao.vip/oktt/agy-models.json"),
            "https://ok.bbdao.vip/oktt/agy-models.json",
        )
        self.assertEqual(
            agy_models.validate_catalog_url("https://owl.bbdao.vip/oktt/agy-models.json"),
            "https://owl.bbdao.vip/oktt/agy-models.json",
        )
        for bad in (
            "http://ok.bbdao.vip/oktt/agy-models.json",
            "https://evil.example.com/oktt/agy-models.json",
            "https://ok.bbdao.vip/other.json",
        ):
            with self.assertRaises(ValueError):
                agy_models.validate_catalog_url(bad)

        valid = agy_models.validate_custom_models_payload(SAMPLE_CATALOG)
        self.assertEqual(len(valid["customModels"]), 2)

        bad_payload = json.loads(json.dumps(SAMPLE_CATALOG))
        bad_payload["customModels"]["gemini-helium-xhigh"]["modelName"] = "https://evil/x"
        with self.assertRaises(ValueError):
            agy_models.validate_custom_models_payload(bad_payload)

    def test_only_owl_gemini_instances_are_modified(self):
        # 1. Google OAuth default instance (must be skipped)
        _, oauth_settings = self._make_agy_instance(".gemini/antigravity-cli", {"theme": "dark"})

        # 2. Owl instance bound via launcher script (ONLY base URL, no API key needed)
        owl_dir, owl_settings = self._make_agy_instance(
            ".agy-ok/antigravity-cli",
            {
                "modelProvider": "gemini",
                "customModelsConfig": {
                    "customModels": {
                        "my-handwritten": {
                            "modelName": "gemini-api://my-handwritten",
                            "label": "My Handwritten",
                        }
                    }
                },
            },
        )
        self._make_launcher(
            "agy-ok",
            f'#!/bin/sh\nexport GOOGLE_GEMINI_BASE_URL="https://owl.bbdao.vip/antigravity"\nexec agy --gemini_dir "{self.home / ".agy-ok"}" "$@"\n',
        )

        # 3. Other third-party Gemini gateway instance (must be skipped!)
        _, other_settings = self._make_agy_instance(
            ".agy-other/antigravity-cli",
            {"modelProvider": "gemini"},
        )
        self._make_launcher(
            "agy-other",
            f'#!/bin/sh\nexport GOOGLE_GEMINI_BASE_URL="https://generativelanguage.googleapis.com"\nexec agy --gemini_dir "{self.home / ".agy-other"}" "$@"\n',
        )

        # 4. Unbound gemini instance with no launcher/env (must be skipped!)
        _, unbound_settings = self._make_agy_instance(
            ".agy-unknown/antigravity-cli",
            {"modelProvider": "gemini"},
        )

        logs = []
        with mock.patch.object(agy_models, "fetch_cloud_agy_models", return_value=SAMPLE_CATALOG):
            # --check previews without writing
            rc = agy_models.run_agy_command(self.prefix, ["--check"], home=self.home, print_fn=logs.append)
            self.assertEqual(rc, 0)
            self.assertNotIn("gemini-helium-xhigh", owl_settings.read_text(encoding="utf-8"))

            # Confirm 'n' cancels without writing
            logs.clear()
            rc = agy_models.run_agy_command(self.prefix, [], home=self.home, input_fn=lambda _: "n", print_fn=logs.append)
            self.assertEqual(rc, 0)
            self.assertNotIn("gemini-helium-xhigh", owl_settings.read_text(encoding="utf-8"))

            # Confirm 'y' overwrites ONLY owl_settings with the cloud catalog
            logs.clear()
            rc = agy_models.run_agy_command(self.prefix, [], home=self.home, input_fn=lambda _: "y", print_fn=logs.append)
            self.assertEqual(rc, 0)

        owl_data = json.loads(owl_settings.read_text(encoding="utf-8"))
        models = owl_data["customModelsConfig"]["customModels"]
        self.assertEqual(models, SAMPLE_CATALOG["customModels"])
        self.assertNotIn("my-handwritten", models)
        self.assertEqual(models["gemini-helium-xhigh"]["thinkingLevel"], "xhigh")

        # Non-owl instances remain untouched (including zero skill files written there)
        self.assertEqual(json.loads(oauth_settings.read_text(encoding="utf-8")), {"theme": "dark"})
        self.assertEqual(json.loads(other_settings.read_text(encoding="utf-8")), {"modelProvider": "gemini"})
        self.assertEqual(json.loads(unbound_settings.read_text(encoding="utf-8")), {"modelProvider": "gemini"})
        owl_skill = owl_dir / "skills/oktt-agy-img/SKILL.md"
        self.assertTrue(owl_skill.is_file())
        self.assertIn("oktt agy-img", owl_skill.read_text(encoding="utf-8"))
        self.assertFalse((oauth_settings.parent / "skills/oktt-agy-img/SKILL.md").exists())
        self.assertFalse((other_settings.parent / "skills/oktt-agy-img/SKILL.md").exists())

        # Cloud removes one model -> next run removes it locally
        shrunk = json.loads(json.dumps(SAMPLE_CATALOG))
        del shrunk["customModels"]["claude-opus-5-5-high"]
        with mock.patch.object(agy_models, "fetch_cloud_agy_models", return_value=shrunk):
            rc = agy_models.run_agy_command(self.prefix, ["-y"], home=self.home, print_fn=lambda _: None)
            self.assertEqual(rc, 0)
        models_after = json.loads(owl_settings.read_text(encoding="utf-8"))["customModelsConfig"]["customModels"]
        self.assertNotIn("claude-opus-5-5-high", models_after)
        self.assertIn("gemini-helium-xhigh", models_after)

        # unconfigure_instances cleans up all managed models and managed skill
        sync_instances.unconfigure_instances(self.prefix)
        models_restored = json.loads(owl_settings.read_text(encoding="utf-8"))["customModelsConfig"]["customModels"]
        self.assertEqual(models_restored, {})
        self.assertNotIn("agy_models", sync_instances.load_state(self.prefix))
        self.assertFalse(owl_skill.exists())
        self.assertTrue(owl_dir.is_dir())

    def test_empty_cloud_catalog_does_not_wipe_local(self):
        _, owl_settings = self._make_agy_instance(".agy-ok/antigravity-cli", {"modelProvider": "gemini"})
        self._make_launcher(
            "agy-ok",
            f'#!/bin/sh\nexport GOOGLE_GEMINI_BASE_URL="https://ok.bbdao.vip/antigravity"\nexec agy --gemini_dir "{self.home / ".agy-ok"}" "$@"\n',
        )
        empty = {"schema_version": 1, "status": "empty", "mode": "auto", "policy_version": 0, "synced_at": "", "customModels": {}}
        logs = []
        with mock.patch.object(agy_models, "fetch_cloud_agy_models", return_value=empty):
            rc = agy_models.run_agy_command(self.prefix, ["-y"], home=self.home, print_fn=logs.append)
        self.assertEqual(rc, 0)
        self.assertTrue(any("尚未发布" in line for line in logs))
        self.assertEqual(json.loads(owl_settings.read_text(encoding="utf-8")), {"modelProvider": "gemini"})

    def test_one_settings_base_url_detection_and_clean_rollback(self):
        one_cfg = self.home / ".config/One"
        one_cfg.mkdir(parents=True)
        owl_dir, owl_settings = self._make_agy_instance(".agy-one/antigravity-cli", {"modelProvider": "gemini"})
        (one_cfg / "settings.json").write_text(
            json.dumps({
                "agent_accounts": [
                    {
                        "agent_kind": "agy",
                        "command_alias": "agy-one",
                        "config_dir": str(self.home / ".agy-one"),
                        "env": {"GOOGLE_GEMINI_BASE_URL": "https://owl.bbdao.vip/antigravity"},
                    }
                ]
            }),
            encoding="utf-8",
        )
        with mock.patch.object(agy_models, "fetch_cloud_agy_models", return_value=SAMPLE_CATALOG):
            rc = agy_models.run_agy_command(self.prefix, ["-y"], home=self.home, print_fn=lambda _: None)
        self.assertEqual(rc, 0)
        self.assertIn("customModelsConfig", json.loads(owl_settings.read_text(encoding="utf-8")))

        # Rollback removes customModelsConfig completely when it did not exist originally
        agy_models.unconfigure_agy_models(self.prefix)
        self.assertEqual(json.loads(owl_settings.read_text(encoding="utf-8")), {"modelProvider": "gemini"})
        self.assertTrue(owl_dir.is_dir())

    def test_windows_cmd_powershell_bom_and_path_alias_launchers(self):
        # 1. Windows .cmd launcher using @set, %UserProfile%, ^ line continuation, and UTF-8 BOM settings.json
        cmd_dir, cmd_settings = self._make_agy_instance(".agy-wincmd/antigravity-cli", {"modelProvider": "gemini"})
        cmd_settings.write_bytes(b"\xef\xbb\xbf" + json.dumps({"modelProvider": "gemini"}, indent=2).encode("utf-8"))
        one_roaming_bin = self.home / "AppData/Roaming/One/bin"
        one_roaming_bin.mkdir(parents=True, exist_ok=True)
        (one_roaming_bin / "agy-wincmd.cmd").write_text(
            "@echo off\r\n"
            "@REM Owl Windows launcher\r\n"
            '@set "GOOGLE_GEMINI_BASE_URL=https://owl.bbdao.vip/antigravity"\r\n'
            'agy ^\r\n'
            '  --gemini_dir "%UserProfile%\\.agy-wincmd" %*\r\n',
            encoding="utf-8",
        )
        # Dummy binary executable in same directory must be ignored cleanly
        (one_roaming_bin / "agy-binary.exe").write_bytes(b"MZ\x90\x00\x03\x00\x00\x00")

        # 2. Windows PowerShell 5.1 UTF-16LE .ps1 launcher with backtick continuation and ${env:...}
        ps_dir, ps_settings = self._make_agy_instance(".agy-winps/antigravity-cli", {"modelProvider": "gemini"})
        ps_script = (
            "# PowerShell 5.1 UTF-16LE launcher\r\n"
            "${env:GOOGLE_GEMINI_BASE_URL} = 'https://ok.bbdao.vip/antigravity'\r\n"
            '& agy `\r\n'
            '  --gemini-dir "$env:USERPROFILE\\.agy-winps" @args\r\n'
        )
        (self.home / ".local/bin").mkdir(parents=True, exist_ok=True)
        (self.home / ".local/bin/agy-winps.ps1").write_bytes(b"\xff\xfe" + ps_script.encode("utf-16-le"))

        # 3. Custom Windows PATH alias registered via One AppData/Roaming/One/settings.json
        custom_bin = self.home / "CustomTools/bin"
        custom_bin.mkdir(parents=True, exist_ok=True)
        path_dir, path_settings = self._make_agy_instance(".agy-custom/antigravity-cli", {"modelProvider": "gemini"})
        (custom_bin / "myowl.cmd").write_text(
            '@set GOOGLE_GEMINI_BASE_URL=https://owl.bbdao.vip & agy --gemini_dir "%USERPROFILE%\\.agy-custom"\r\n',
            encoding="utf-8",
        )
        one_win_cfg = self.home / "AppData/Roaming/One"
        one_win_cfg.mkdir(parents=True, exist_ok=True)
        (one_win_cfg / "settings.json").write_text(
            json.dumps({
                "agent_accounts": [
                    {
                        "agent_kind": "agy",
                        "command_alias": "myowl",
                        "config_dir": "%USERPROFILE%\\.agy-custom",
                    }
                ]
            }),
            encoding="utf-8",
        )

        # 4. Non-owl Windows .ps1 using [System.Environment]::SetEnvironmentVariable must be skipped
        _, other_win_settings = self._make_agy_instance(".agy-winother/antigravity-cli", {"modelProvider": "gemini"})
        (self.home / ".local/bin/agy-winother.ps1").write_text(
            '[System.Environment]::SetEnvironmentVariable("GOOGLE_GEMINI_BASE_URL", "https://api.example.com")\r\n'
            'agy --gemini_dir "$env:USERPROFILE\\.agy-winother"\r\n',
            encoding="utf-8",
        )

        fake_env = {
            "HOME": str(self.home),
            "USERPROFILE": str(self.home),
            "APPDATA": str(self.home / "AppData/Roaming"),
            "LOCALAPPDATA": str(self.home / "AppData/Local"),
            "PATH": str(custom_bin),
        }
        with mock.patch.dict(os.environ, fake_env, clear=False), \
                mock.patch.object(agy_models, "fetch_cloud_agy_models", return_value=SAMPLE_CATALOG):
            rc = agy_models.run_agy_command(self.prefix, ["-y"], home=self.home, environ=fake_env, print_fn=lambda _: None)

        self.assertEqual(rc, 0)
        for p in (cmd_settings, ps_settings, path_settings):
            data = json.loads(p.read_text(encoding="utf-8"))
            self.assertIn("gemini-helium-xhigh", data["customModelsConfig"]["customModels"])
        self.assertEqual(json.loads(other_win_settings.read_text(encoding="utf-8")), {"modelProvider": "gemini"})
        self.assertTrue(cmd_dir.is_dir() and ps_dir.is_dir() and path_dir.is_dir())

    def test_prefixed_keys_migrate_cleanly_and_display_raw_ids(self):
        owl_dir, owl_settings = self._make_agy_instance(".agy-ok/antigravity-cli", {"modelProvider": "gemini"})
        self._make_launcher(
            "agy-ok",
            f'#!/bin/sh\nexport GOOGLE_GEMINI_BASE_URL="https://owl.bbdao.vip/antigravity"\nexec agy --gemini_dir "{self.home / ".agy-ok"}" "$@"\n',
        )
        # Step 1: initial sync with legacy unprefixed keys + handwritten same-modelName & stale local entries
        with mock.patch.object(agy_models, "fetch_cloud_agy_models", return_value=SAMPLE_CATALOG):
            self.assertEqual(agy_models.run_agy_command(self.prefix, ["-y"], home=self.home, print_fn=lambda _: None), 0)
        data = json.loads(owl_settings.read_text(encoding="utf-8"))
        data["customModelsConfig"]["customModels"]["my-manual-flash"] = {
            "modelName": "gemini-api://gemini-3-flash",
            "label": "My Manual Flash",
        }
        data["customModelsConfig"]["customModels"]["stale-local-model"] = {
            "modelName": "gemini-api://stale-local-model",
            "label": "Stale Local Model",
        }
        owl_settings.write_text(json.dumps(data, indent=2), encoding="utf-8")

        # Step 2: cloud switches to server-numbered sorted keys (001-, 002-, 003-, 999-)
        prefixed_catalog = {
            "schema_version": 1,
            "status": "ready",
            "mode": "auto",
            "policy_version": 3,
            "synced_at": "2026-12-22T02:15:00Z",
            "customModels": {
                "001-1-gemini-helium-xhigh": {
                    "modelName": "gemini-api://gemini-helium-xhigh",
                    "label": "Gemini Helium (XHigh)",
                    "thinkingLevel": "xhigh",
                    "supportsThinking": True,
                },
                "002-2-claude-opus-5-5-high": {
                    "modelName": "gemini-api://claude-opus-5-5-high",
                    "label": "Claude Opus 5.5 (High)",
                    "thinkingLevel": "high",
                    "supportsThinking": True,
                },
                "003-gemini-3-flash": {
                    "modelName": "gemini-api://gemini-3-flash",
                    "label": "Gemini 3 Flash",
                },
                "999-gemini-3.5-flash-lite": {
                    "modelName": "gemini-api://gemini-3.5-flash-lite",
                    "label": "Gemini 3.5 Flash Lite",
                },
            },
        }
        logs = []
        with mock.patch.object(agy_models, "fetch_cloud_agy_models", return_value=prefixed_catalog):
            rc = agy_models.run_agy_command(self.prefix, ["-y"], home=self.home, print_fn=logs.append)
        self.assertEqual(rc, 0)

        after = json.loads(owl_settings.read_text(encoding="utf-8"))["customModelsConfig"]["customModels"]
        self.assertEqual(after, prefixed_catalog["customModels"])
        self.assertNotIn("gemini-helium-xhigh", after)
        self.assertNotIn("claude-opus-5-5-high", after)
        self.assertNotIn("my-manual-flash", after)
        self.assertNotIn("stale-local-model", after)

        # Terminal output shows raw IDs in sorted order without numeric prefixes
        added_lines = [line for line in logs if line.strip().startswith("+ ")]
        updated_lines = [line for line in logs if line.strip().startswith("~ ")]
        removed_lines = [line for line in logs if line.strip().startswith("- ")]
        self.assertEqual(added_lines, ["    + Gemini 3.5 Flash Lite  [gemini-3.5-flash-lite]"])
        self.assertEqual(
            updated_lines,
            [
                "    ~ Gemini Helium (XHigh)  [gemini-helium-xhigh]",
                "    ~ Claude Opus 5.5 (High)  [claude-opus-5-5-high]",
                "    ~ Gemini 3 Flash  [gemini-3-flash]",
            ],
        )
        self.assertEqual(removed_lines, ["    - Stale Local Model  [stale-local-model]"])

        # Step 3: switching back to default unprefixed alphabetical catalog migrates cleanly back
        logs_back = []
        with mock.patch.object(agy_models, "fetch_cloud_agy_models", return_value=SAMPLE_CATALOG):
            rc = agy_models.run_agy_command(self.prefix, ["-y"], home=self.home, print_fn=logs_back.append)
        self.assertEqual(rc, 0)
        back = json.loads(owl_settings.read_text(encoding="utf-8"))["customModelsConfig"]["customModels"]
        self.assertEqual(back, SAMPLE_CATALOG["customModels"])
        removed_back = [line for line in logs_back if line.strip().startswith("- ")]
        self.assertEqual(
            removed_back,
            [
                "    - Gemini 3 Flash  [gemini-3-flash]",
                "    - Gemini 3.5 Flash Lite  [gemini-3.5-flash-lite]",
            ],
        )

        # Clean rollback removes customModelsConfig completely when it did not exist originally
        agy_models.unconfigure_agy_models(self.prefix)
        self.assertEqual(json.loads(owl_settings.read_text(encoding="utf-8")), {"modelProvider": "gemini"})
        self.assertTrue(owl_dir.is_dir())


if __name__ == "__main__":
    unittest.main()

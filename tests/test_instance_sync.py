"""Exercise the installed command without touching the operator's CLI settings."""
import json
from datetime import datetime, timezone
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class InstanceSyncTests(unittest.TestCase):
    def setUp(self):
        (ROOT / '.tmp').mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=ROOT / '.tmp')
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.prefix = self.home / '.local/share/oktt'
        self.cwd = self.home / 'arbitrary-project'
        self.cwd.mkdir()
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ('CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'GEMINI_CLI_HOME',
                                   'ANTIGRAVITY_CLI_HOME', 'XDG_CONFIG_HOME')}
        self.env.update(HOME=str(self.home), PYTHONDONTWRITEBYTECODE='1',
                        PATH=str(self.home / '.local/bin') + os.pathsep + os.environ['PATH'])
        self.one = self.home / 'Library/Application Support/One/settings.json'
        self.one.parent.mkdir(parents=True)
        prices = self.home / '.cache/token-tracker/pricing_cache.json'
        prices.parent.mkdir(parents=True)
        prices.write_text('{}')

    def run_command(self, command, check=True):
        result = subprocess.run(command, cwd=self.cwd, env=self.env,
                                text=True, capture_output=True)
        if check:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def install(self, *args):
        return self.run_command([sys.executable, str(ROOT / 'client/install.py'), *args])

    def instance(self, name):
        directory = self.home / ('.' + name)
        directory.mkdir()
        (directory / 'config.toml').write_text('model_provider = "openai"\n')
        (directory / 'hooks.json').write_text(json.dumps({
            'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'one-hook'}]}]},
            'other_setting': 'preserved',
        }))
        return directory

    def registry(self, *directories):
        self.one.write_text(json.dumps({'agent_accounts': [
            {'agent_kind': 'codex', 'command_alias': path.name.lstrip('.'),
             'config_dir': str(path)} for path in directories
        ]}))

    def commands(self, directory):
        value = json.loads((directory / 'hooks.json').read_text())
        return [hook.get('command', '') for group in value.get('hooks', {}).get('Stop', [])
                for hook in group.get('hooks', [])]

    def test_installed_command_discovers_new_instances_and_is_idempotent(self):
        first = self.instance('codex-ok')
        self.registry(first)
        self.install()
        self.run_command(['oktt'])
        self.assertEqual(sum('oktt.py' in command for command in self.commands(first)), 1)
        self.assertIn('one-hook', self.commands(first))
        original = (first / 'hooks.json').read_bytes()
        self.run_command(['oktt'])
        self.assertEqual((first / 'hooks.json').read_bytes(), original)
        second = self.instance('codex-12')
        self.registry(first, second)
        self.run_command(['oktt'])
        self.assertEqual(sum('oktt.py' in command for command in self.commands(second)), 1)
        self.assertIn('one-hook', self.commands(second))
        self.assertEqual((first / 'hooks.json').read_bytes(), original)

    def test_no_arguments_syncs_then_renders_daily_without_tt_setup(self):
        default = self.instance('codex')
        isolated = self.instance('codex-ok')
        self.registry(isolated)
        now = datetime.now(timezone.utc).isoformat()
        sessions = default / 'sessions'
        sessions.mkdir()
        usage = {'input_tokens': 10000, 'output_tokens': 2000,
                 'cached_input_tokens': 0, 'total_tokens': 12000}
        rows = [
            {'timestamp': now, 'type': 'session_meta', 'payload': {
                'id': 'daily-fixture', 'timestamp': now, 'cwd': str(self.cwd),
                'model_provider': 'openai'}},
            {'timestamp': now, 'type': 'turn_context', 'payload': {'model': 'gpt-4o'}},
            {'timestamp': now, 'type': 'event_msg', 'payload': {
                'type': 'token_count', 'info': {'total_token_usage': usage,
                                              'last_token_usage': usage}}},
        ]
        (sessions / 'fixture.jsonl').write_text(''.join(json.dumps(row) + '\n' for row in rows))
        self.install()
        result = self.run_command(['oktt'])
        self.assertIn('Last 12 months', result.stdout)
        self.assertIn('12.0K', result.stdout)
        self.assertLess(result.stdout.index('codex-ok'), result.stdout.index('Last 12 months'))
        for directory in (default, isolated):
            commands = self.commands(directory)
            self.assertEqual(sum('oktt.py' in command for command in commands), 1)
            self.assertFalse(any('codex-statusline.py' in command for command in commands))
        self.assertFalse((self.home / '.config/token-tracker/codex-statusline.py').exists())
        before = (default / 'hooks.json').read_bytes()
        self.run_command(['oktt'])
        self.assertEqual((default / 'hooks.json').read_bytes(), before)

    def test_missing_daily_runtime_reports_failure_after_sync(self):
        directory = self.instance('codex')
        self.install()
        (self.prefix / 'daily_runtime.zip').unlink()
        result = self.run_command(['oktt'], check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sum('oktt.py' in command for command in self.commands(directory)), 1)
        self.assertTrue(result.stderr.strip())
        self.assertNotIn('OKTT 命令', result.stdout)

    def test_first_run_without_sessions_also_shows_command_guide(self):
        self.install()
        daily = self.run_command(['oktt', 'daily']).stdout.strip()
        self.assertTrue(daily)
        bare = self.run_command(['oktt']).stdout
        self.assertLess(bare.index(daily), bare.index('OKTT 命令'))
        self.assertIn('oktt --help', bare)

    def test_invalid_daily_runtime_reports_failure_after_sync(self):
        directory = self.instance('codex')
        self.install()
        (self.prefix / 'daily_runtime.zip').write_bytes(b'invalid fixture')
        result = self.run_command(['oktt'], check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(sum('oktt.py' in command for command in self.commands(directory)), 1)
        self.assertIn('daily', result.stderr)

    def test_manual_removal_remains_disabled_through_upgrade(self):
        directory = self.instance('codex-ok')
        self.registry(directory)
        self.install()
        self.run_command(['oktt'])
        config = directory / 'hooks.json'
        value = json.loads(config.read_text())
        value['hooks']['Stop'] = [
            group for group in value['hooks']['Stop']
            if not any('oktt.py' in hook.get('command', '') for hook in group['hooks'])
        ]
        config.write_text(json.dumps(value))
        self.run_command(['oktt'])
        self.install()
        self.run_command(['oktt'])
        self.assertEqual(self.commands(directory), ['one-hook'])

    def test_uninstall_preserves_hooks_added_after_enable(self):
        directory = self.instance('codex-ok')
        self.registry(directory)
        self.install()
        self.run_command(['oktt'])
        config = directory / 'hooks.json'
        value = json.loads(config.read_text())
        value['hooks']['Stop'].append({'hooks': [{'type': 'command', 'command': 'later-hook'}]})
        config.write_text(json.dumps(value))
        self.install('--uninstall')
        self.assertEqual(self.commands(directory), ['one-hook', 'later-hook'])
        self.assertEqual(json.loads(config.read_text())['other_setting'], 'preserved')
        self.assertFalse((self.home / '.local/bin/oktt').exists())

    def test_bad_registry_fails_without_changing_existing_instance(self):
        directory = self.instance('codex-ok')
        before = (directory / 'hooks.json').read_bytes()
        self.one.write_text('{invalid')
        self.install()
        result = self.run_command(['oktt'], check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((directory / 'hooks.json').read_bytes(), before)

    def test_two_instances_coexist_with_tt_and_render_independently(self):
        script = self.home / '.config/token-tracker/codex-statusline.py'
        script.parent.mkdir(parents=True)
        script.write_text('raise AssertionError("OKTT must not execute external TT hook")\n')
        command = shlex.join([sys.executable, str(script)])
        first = self.instance('codex-ok')
        second = self.instance('codex-12')
        self.registry(first, second)
        for directory in (first, second):
            config = directory / 'hooks.json'
            value = json.loads(config.read_text())
            value['hooks']['Stop'][0]['hooks'].append({'type': 'command', 'command': command})
            config.write_text(json.dumps(value))
        self.install()
        self.run_command(['oktt'])
        for directory in (first, second):
            self.assertIn(command, self.commands(directory))
            self.assertEqual(sum('oktt.py' in cmd for cmd in self.commands(directory)), 1)
            transcript = directory / 'session.jsonl'
            now = datetime.now(timezone.utc).isoformat()
            transcript.write_text('\n'.join(json.dumps(r) for r in [
                {'timestamp': now, 'type': 'session_meta', 'payload': {'id': directory.name, 'cwd': str(self.cwd), 'model_provider': 'openai'}},
                {'timestamp': now, 'type': 'turn_context', 'payload': {'turn_id': 't1', 'model': 'gpt-4o', 'effort': 'medium'}},
                {'timestamp': now, 'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
                    'model_context_window': 200000,
                    'last_token_usage': {'input_tokens': 40000},
                    'total_token_usage': {'input_tokens': 40000, 'output_tokens': 1000, 'total_tokens': 41000},
                }}},
            ]))
            result = subprocess.run(
                [sys.executable, str(self.prefix / 'oktt.py'), '--cli', 'codex'],
                input=json.dumps({'transcript_path': str(transcript), 'turn_id': 't1'}),
                env={**self.env, 'CODEX_HOME': str(directory)},
                cwd=self.cwd, text=True, capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            message = json.loads(result.stdout)['systemMessage']
            self.assertTrue(message.startswith('\n'))
            self.assertIn('Total: 41k', message)
            self.assertIn('Model: gpt-4o medium', message)
            self.assertIn('200k Ctx', message)
            self.assertIn('20%', message)
            self.assertNotIn('20.0%', message)
            config = directory / 'hooks.json'
            value = json.loads(config.read_text())
            value['hooks']['Stop'].append({'hooks': [{'type': 'command', 'command': 'later-hook'}]})
            config.write_text(json.dumps(value))
        self.install('--uninstall')
        for directory in (first, second):
            self.assertCountEqual(self.commands(directory), ['one-hook', command, 'later-hook'])

    def test_tt_named_custom_script_is_preserved(self):
        directory = self.instance('codex-ok')
        self.registry(directory)
        custom = self.home / 'custom/codex-statusline.py'
        custom.parent.mkdir()
        custom.write_text('print("custom")\n')
        command = shlex.join([sys.executable, str(custom)])
        config = directory / 'hooks.json'
        value = json.loads(config.read_text())
        value['hooks']['Stop'].append({'hooks': [{'type': 'command', 'command': command}]})
        config.write_text(json.dumps(value))
        self.install()
        self.run_command(['oktt'])
        self.assertIn(command, self.commands(directory))

    def test_sync_discovers_claude_and_agy_including_isolated_dirs(self):
        codex = self.instance('codex')
        claude = self.home / '.claude'
        claude.mkdir()
        (claude / 'settings.json').write_text(json.dumps({'theme': 'dark'}))
        claude_iso = self.home / '.claude-work'
        claude_iso.mkdir()
        (claude_iso / 'settings.json').write_text(json.dumps({'custom': 1}))
        agy_default = self.home / '.gemini/antigravity-cli'
        agy_default.mkdir(parents=True)
        (agy_default / 'settings.json').write_text(json.dumps({'padding': 0}))
        # Bare ~/.gemini with only GEMINI.md must not receive a bogus settings.json.
        (self.home / '.gemini/GEMINI.md').write_text('# rule\n')
        agy_ok = self.home / '.agy-ok/antigravity-cli'
        agy_ok.mkdir(parents=True)
        (agy_ok / 'settings.json').write_text(json.dumps({'padding': 1}))
        agy_home = self.home / '.agy-home/.gemini/antigravity-cli'
        agy_home.mkdir(parents=True)
        agy_direct = self.home / '.agy-direct'
        agy_direct.mkdir()
        (agy_direct / 'settings.json').write_text(json.dumps({'direct': True}))
        agy_uninit = self.home / '.agy-uninit'
        agy_uninit.mkdir()
        (agy_uninit / 'GEMINI.md').write_text('# uninit\n')

        self.install()
        result = self.run_command(['oktt'])
        self.assertIn('已启用 Codex', result.stdout)
        self.assertIn('已启用 Claude', result.stdout)
        self.assertIn('已启用 AGY', result.stdout)
        self.assertIn('已启用 agy-ok', result.stdout)

        self.assertEqual(sum('oktt.py' in cmd for cmd in self.commands(codex)), 1)
        for path in (claude / 'settings.json', claude_iso / 'settings.json'):
            data = json.loads(path.read_text())
            self.assertEqual(data['statusLine']['type'], 'command')
            self.assertIn('--cli claude', data['statusLine']['command'])
            res = subprocess.run(
                data['statusLine']['command'], shell=True, cwd=self.cwd, env=self.env,
                input=json.dumps({'model': {'display_name': 'Claude-4'}}), text=True, capture_output=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn('Claude-4', res.stdout)

        for path in (
            agy_default / 'settings.json',
            agy_ok / 'settings.json',
            agy_home / 'settings.json',
            agy_direct / 'settings.json',
        ):
            data = json.loads(path.read_text())
            self.assertEqual(data['statusLine']['type'], 'command')
            self.assertIn('--cli agy', data['statusLine']['command'])
            res = subprocess.run(
                data['statusLine']['command'], shell=True, cwd=self.cwd, env=self.env,
                input=json.dumps({'model': {'display_name': 'Gemini-3'}}), text=True, capture_output=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn('Gemini-3', res.stdout)

        self.assertFalse((self.home / '.gemini/settings.json').exists())
        self.assertFalse((agy_uninit / 'settings.json').exists())

        snapshots = {
            path: path.read_bytes()
            for path in (
                claude / 'settings.json', claude_iso / 'settings.json',
                agy_default / 'settings.json', agy_ok / 'settings.json',
                agy_home / 'settings.json', agy_direct / 'settings.json',
            )
        }
        self.run_command(['oktt'])
        for path, expected in snapshots.items():
            self.assertEqual(path.read_bytes(), expected)

        # Unsetup restores statusLine and preserves unrelated settings, setup re-enables.
        self.run_command(['oktt', 'unsetup'])
        self.assertEqual(json.loads((claude / 'settings.json').read_text()), {'theme': 'dark'})
        self.assertEqual(json.loads((agy_default / 'settings.json').read_text()), {'padding': 0})
        self.assertEqual(json.loads((agy_direct / 'settings.json').read_text()), {'direct': True})
        self.run_command(['oktt'])
        self.assertNotIn('statusLine', json.loads((claude / 'settings.json').read_text()))

        self.run_command(['oktt', 'setup'])
        self.assertIn('--cli claude', json.loads((claude / 'settings.json').read_text())['statusLine']['command'])
        self.assertIn('--cli agy', json.loads((agy_ok / 'settings.json').read_text())['statusLine']['command'])

        # Manual removal on one isolated AGY keeps it opted out.
        manual = json.loads((agy_direct / 'settings.json').read_text())
        del manual['statusLine']
        (agy_direct / 'settings.json').write_text(json.dumps(manual))
        self.run_command(['oktt'])
        self.run_command(['oktt', 'setup'])
        self.assertNotIn('statusLine', json.loads((agy_direct / 'settings.json').read_text()))

        self.install('--uninstall')
        self.assertEqual(json.loads((claude / 'settings.json').read_text()), {'theme': 'dark'})
        self.assertEqual(json.loads((agy_ok / 'settings.json').read_text()), {'padding': 1})
        self.assertEqual(json.loads((agy_home / 'settings.json').read_text()), {})

    def test_sync_preserves_existing_non_oktt_or_other_oktt_statusline(self):
        claude = self.home / '.claude'
        claude.mkdir()
        custom_sl = {'type': 'command', 'command': 'custom-statusline'}
        (claude / 'settings.json').write_text(json.dumps({'statusLine': custom_sl}))
        agy = self.home / '.gemini/antigravity-cli'
        agy.mkdir(parents=True)
        other_oktt = {'type': 'command', 'command': 'python3 /other/oktt.py --cli agy'}
        (agy / 'settings.json').write_text(json.dumps({'statusLine': other_oktt}))

        self.install()
        result = self.run_command(['oktt'])
        self.assertIn('已有其他 statusLine 配置', result.stdout)
        self.assertIn('已有其他 OKTT 配置', result.stdout)
        self.assertEqual(json.loads((claude / 'settings.json').read_text())['statusLine'], custom_sl)
        self.assertEqual(json.loads((agy / 'settings.json').read_text())['statusLine'], other_oktt)


if __name__ == '__main__':
    unittest.main()

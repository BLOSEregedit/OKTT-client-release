"""Verify installed OKTT retains TT reports and command arguments."""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]


class TTCommandTests(unittest.TestCase):
    def setUp(self):
        (ROOT / '.tmp').mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=ROOT / '.tmp')
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        self.env = {
            key: value for key, value in os.environ.items()
            if key not in ('CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'GEMINI_CLI_HOME', 'ANTIGRAVITY_CLI_HOME', 'XDG_CONFIG_HOME')
        }
        self.env.update({
            'HOME': str(self.home),
            'PATH': str(self.home / '.local/bin') + os.pathsep + os.environ['PATH'],
            'LANG': 'en_US.UTF-8', 'TT_LANG': 'en', 'TERM': 'xterm-256color',
            'COLUMNS': '124', 'PYTHONDONTWRITEBYTECODE': '1',
        })
        self.codex = self.home / '.codex'
        sessions = self.codex / 'sessions'
        sessions.mkdir(parents=True)
        prices = self.home / '.cache/token-tracker/pricing_cache.json'
        prices.parent.mkdir(parents=True)
        prices.write_text('{}')
        settings = self.home / '.config/token-tracker/config.json'
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({'lang': 'en', 'theme': 'mocha'}))
        for index, days in enumerate((0, 1)):
            start = datetime.now(timezone.utc) - timedelta(days=days, minutes=10)
            end = start + timedelta(minutes=6)
            usage = {'input_tokens': 10000 + index * 1000, 'output_tokens': 2000,
                     'cached_input_tokens': 0, 'total_tokens': 12000 + index * 1000}
            rows = [
                {'timestamp': start.isoformat(), 'type': 'session_meta', 'payload': {
                    'id': f'command-fixture-{index}', 'timestamp': start.isoformat(),
                    'cwd': str(self.home), 'model_provider': 'openai'}},
                {'timestamp': start.isoformat(), 'type': 'turn_context',
                 'payload': {'model': 'gpt-4o'}},
                {'timestamp': end.isoformat(), 'type': 'event_msg', 'payload': {
                    'type': 'token_count', 'info': {'total_token_usage': usage,
                                                  'last_token_usage': usage}}},
            ]
            (sessions / f'{index}.jsonl').write_text(
                ''.join(json.dumps(row) + '\n' for row in rows))
        self.run_process([sys.executable, str(ROOT / 'client/install.py')])

    def run_process(self, command, success=True):
        result = subprocess.run(command, env=self.env, cwd=self.home,
                                capture_output=True, text=True, timeout=20)
        if success:
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result

    def command(self, *args, success=True):
        return self.run_process(['oktt', *args], success=success)

    def reference(self, *args):
        script = (
            'import sys; sys.path.insert(0, sys.argv.pop(1)); '
            'from token_tracker import cli; '
            'cli._ensure_data_ready = lambda: None; cli.main()'
        )
        return self.run_process([sys.executable, '-B', '-S', '-c', script,
                                 str(ROOT / 'client/daily_runtime.zip'), *args])

    def visible(self, text):
        return re.sub(r'\x1b\[[0-9;]*m', '', text).replace('Token Tracker', 'OKTT')

    def test_help_aliases_list_commands_and_bare_daily_ends_with_same_guide(self):
        help_text = self.command('--help').stdout
        self.assertEqual(self.command('-h').stdout, help_text)
        self.assertEqual(self.command('help').stdout, help_text)
        guide, options = help_text.split('\n\n常用参数\n')
        rows = dict(re.split(r' {2,}', row.strip(), maxsplit=1)
                    for row in guide.splitlines()[1:])
        self.assertEqual(set(rows), {
            'oktt', 'oktt daily', 'oktt weekly', 'oktt monthly', 'oktt status',
            'oktt dashboard', 'oktt sessions [N]', 'oktt sidebar', 'oktt sidebar --once',
            'oktt theme', 'oktt agy', 'oktt agy-img', 'oktt cli', 'oktt update', 'oktt setup', 'oktt unsetup',
            'oktt --version', 'oktt --help',
        })
        self.assertTrue(all(rows.values()))
        self.assertIn('--sort FIELD', options)
        self.assertFalse((self.codex / 'hooks.json').exists())
        for args in [('daily',), ('daily', '--codex'), ('--codex',), ('status',)]:
            self.assertNotIn(guide, self.command(*args).stdout)
        bare = self.command().stdout
        self.assertIn('Last 12 months', bare)
        self.assertTrue(bare.endswith('\n\n' + guide + '\n'))

    def test_report_subcommands_preserve_upstream_arguments_and_values(self):
        commands = [
            ('daily', '--codex', '--sort', 'time', '--asc'),
            ('weekly', '--codex', '--sort', 'tokens', '--desc'),
            ('monthly', '--codex', '--theme', 'nord'),
            ('sessions', '1', '--codex', '--sort', 'tokens', '--asc'),
        ]
        for args in commands:
            with self.subTest(args=args):
                expected = self.reference(*args)
                actual = self.command(*args)
                self.assertEqual(self.visible(actual.stdout), self.visible(expected.stdout))
        self.assertFalse((self.codex / 'hooks.json').exists())
        self.assertFalse((self.home / '.config/token-tracker/codex-statusline.py').exists())

    def test_status_and_dashboard_alias_preserve_report(self):
        status = self.command('status', '--codex')
        dashboard = self.command('dashboard', '--codex')
        expected = self.reference('status', '--codex')
        self.assertEqual(self.visible(status.stdout), self.visible(dashboard.stdout))
        self.assertEqual(self.visible(status.stdout), self.visible(expected.stdout))
        self.assertFalse((self.codex / 'hooks.json').exists())

    def test_sidebar_once_uses_upstream_noninteractive_output(self):
        actual = self.command('sidebar', '--once', '--codex')
        expected = self.reference('sidebar', '--once', '--codex')
        self.assertEqual(self.visible(actual.stdout), self.visible(expected.stdout))
        self.assertFalse((self.codex / 'hooks.json').exists())

    def test_version_aliases_name_oktt_and_upstream_version(self):
        for flag in ('--version', '-v', '-V'):
            with self.subTest(flag=flag):
                output = self.command(flag).stdout.lower()
                self.assertIn('oktt 1.2.1-tt0.5.9', output)
                self.assertIn('token tracker 0.5.9 by stormzhang', output)
        self.assertFalse((self.codex / 'hooks.json').exists())

    def test_status_uses_fresh_quota_for_selected_oktt_identity(self):
        base, key = 'https://ok.bbdao.vip/v1', 'synthetic-command-key'
        (self.codex / 'config.toml').write_text(
            'model_provider = "owl"\n[model_providers.owl]\n'
            'base_url = "' + base + '"\nenv_key = "FIXTURE_KEY"\n')
        self.env['FIXTURE_KEY'] = key
        cache = self.home / '.cache/oktt'
        cache.mkdir()
        name = hashlib.sha256((base + '\0' + key).encode()).hexdigest() + '.json'
        (cache / name).write_text(json.dumps({
            'sampled_at': time.time(), 'quota': {'source': 'ok', 'status': 'ready',
                'windows': [{'minutes': 1440, 'used_percent': 23.4,
                             'resets_at': time.time() + 10000}]}}))
        for path in (self.codex / 'sessions').glob('*.jsonl'):
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            rows[0]['payload']['model_provider'] = 'owl'
            rows[-1]['payload']['rate_limits'] = {
                'limit_id': 'codex', 'primary': {'used_percent': 88,
                    'window_minutes': 300, 'resets_at': time.time() + 10000}}
            path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        output = self.command('status', '--codex').stdout
        self.assertIn('23.4', output)
        self.assertNotIn('88%', output)
        self.assertNotIn(key, output)

    def test_official_default_omits_native_quota_from_other_provider(self):
        (self.codex / 'config.toml').write_text('model_provider = "openai"\n')
        for path in (self.codex / 'sessions').glob('*.jsonl'):
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            rows[0]['payload']['model_provider'] = 'owl'
            rows[-1]['payload']['rate_limits'] = {
                'limit_id': 'codex', 'primary': {'used_percent': 88,
                    'window_minutes': 300, 'resets_at': time.time() + 10000}}
            path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
        self.assertIn('88%', self.visible(self.reference('status', '--codex').stdout))
        output = self.visible(self.command('status', '--codex').stdout)
        self.assertNotIn('88%', output)

    def test_setup_unsetup_restore_other_hooks_and_keep_opt_out(self):
        hooks = self.codex / 'hooks.json'
        original = {'hooks': {'Stop': [{'hooks': [
            {'type': 'command', 'command': 'one-hook'}]}]}, 'custom': True}
        hooks.write_text(json.dumps(original))
        self.command('setup')
        groups = json.loads(hooks.read_text())['hooks']['Stop']
        commands = [hook['command'] for group in groups for hook in group['hooks']]
        self.assertIn('one-hook', commands)
        self.assertEqual(sum('oktt.py' in command for command in commands), 1)
        self.command('unsetup')
        self.assertEqual(json.loads(hooks.read_text()), original)
        self.command()
        self.assertEqual(json.loads(hooks.read_text()), original)
        self.command('setup')
        groups = json.loads(hooks.read_text())['hooks']['Stop']
        self.assertEqual(sum('oktt.py' in hook['command']
                             for group in groups for hook in group['hooks']), 1)

    def test_theme_mutation_preserves_oktt_hooks(self):
        self.command('setup')
        hooks = self.codex / 'hooks.json'
        before = hooks.read_bytes()
        self.command('theme', 'set', 'nord')
        settings = self.home / '.config/token-tracker/config.json'
        self.assertEqual(json.loads(settings.read_text())['theme'], 'nord')
        self.assertEqual(hooks.read_bytes(), before)
        self.command('theme', 'dracula')
        self.assertEqual(json.loads(settings.read_text())['theme'], 'dracula')
        self.assertEqual(hooks.read_bytes(), before)
        self.assertFalse((self.home / '.config/token-tracker/codex-statusline.py').exists())

    def test_theme_show_list_and_preview_preserve_upstream_rendering(self):
        for args in (('theme',), ('theme', 'list'), ('theme', 'preview', 'nord')):
            with self.subTest(args=args):
                self.assertEqual(self.visible(self.command(*args).stdout),
                                 self.visible(self.reference(*args).stdout))
        self.assertFalse((self.codex / 'hooks.json').exists())

    def test_invalid_sort_preserves_upstream_fallback(self):
        args = ('daily', '--sort', 'invalid')
        self.assertEqual(self.visible(self.command(*args).stdout),
                         self.visible(self.reference(*args).stdout))

    def test_invalid_command_filter_and_limit_fail_without_hook_changes(self):
        for args in (('unknown-command',), ('daily', '--claude', '--codex'),
                     ('sessions', '0')):
            with self.subTest(args=args):
                result = self.command(*args, success=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(result.stdout or result.stderr)
        self.assertFalse((self.codex / 'hooks.json').exists())


if __name__ == '__main__':
    unittest.main()

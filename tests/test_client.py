import importlib.util
import io
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('oktt_client', ROOT / 'client/oktt.py')
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


class ClientTests(unittest.TestCase):
    def setUp(self):
        # Keep all renderer configuration reads away from the operator's HOME.
        temporary = tempfile.TemporaryDirectory(dir=ROOT / '.tmp')
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name)
        environment = patch.dict(os.environ, {
            'HOME': str(self.home), 'CODEX_HOME': str(self.home / 'codex'),
            'PATH': os.environ.get('PATH', ''),
        }, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        # Keep Codex binary version probing isolated from host binaries unless a test provides one.
        codex_probe = patch.object(client, '_find_codex_binary', return_value='')
        codex_probe.start()
        self.addCleanup(codex_probe.stop)

    def make_codex_config(self, text, auth=None):
        home = Path(os.environ['CODEX_HOME'])
        home.mkdir(parents=True, exist_ok=True)
        (home / 'config.toml').write_text(text)
        if auth is not None:
            (home / 'auth.json').write_text(json.dumps(auth))
        return home

    def test_codex_selected_profile_env_key_and_standard_api_key(self):
        self.make_codex_config('profile="work"\n[profiles.work]\nmodel_provider="owl"\n[model_providers.owl]\nbase_url="https://owl.bbdao.vip/v1"\nenv_key="WORK_KEY"\n')
        with patch.dict(os.environ, {'WORK_KEY': 'synthetic-work', 'OPENAI_API_KEY': 'unrelated'}):
            identity = client.codex_source({})
        self.assertEqual(identity['kind'], 'owl')
        self.assertEqual(identity['key'], 'synthetic-work')
        self.assertFalse(identity['native_bound'])
        self.make_codex_config('model_provider="owl"\n[model_providers.owl]\nbase_url="https://owl.bbdao.vip"\nrequires_openai_auth=true\n', {'OPENAI_API_KEY': 'synthetic-auth', 'auth_mode': 'apikey'})
        self.assertEqual(client.codex_source({})['key'], 'synthetic-auth')
        (Path(os.environ['CODEX_HOME']) / 'config.toml').unlink()
        with patch.dict(os.environ, {'OPENAI_BASE_URL': 'https://owl.bbdao.vip/v1', 'OPENAI_API_KEY': 'synthetic-env'}):
            self.assertEqual(client.codex_source({})['key'], 'synthetic-env')

    def test_codex_oauth_unknown_and_mismatched_sources_never_query(self):
        payload = {'model': 'model', 'rate_limits': {'primary': {'used_percent': 91}}}
        for text, auth in [
            ('model_provider="other"\n[model_providers.other]\nbase_url="https://third-party.invalid/v1"\nenv_key="THIRD_KEY"\n', {}),
            ('model_provider="owl"\n[model_providers.owl]\nbase_url="https://owl.bbdao.vip"\nrequires_openai_auth=true\n', {'auth_mode':'chatgpt','OPENAI_API_KEY':'stale-key','tokens':{'access_token':'synthetic-oauth'}}),
            ('model_provider="missing"', {}),
            ('model_provider="owl"\n[model_providers.owl]\nbase_url="https://owl.bbdao.vip"\nenv_key="MISSING_KEY"\n', {}),
        ]:
            with self.subTest(text=text):
                self.make_codex_config(text, auth)
                with patch.object(client, 'owl_quota', side_effect=AssertionError('must not query')), patch.dict(os.environ, {'THIRD_KEY':'third-party-secret'}):
                    self.assertNotIn('Limit:', client.render(payload, 'codex'))
        identity = client.codex_source({'_session_provider': 'other'})
        self.assertEqual(identity['kind'], 'unknown')
        self.make_codex_config('model_provider="openai"', {'tokens':{'access_token':'synthetic-official'}})
        with patch.object(client, 'owl_quota', side_effect=AssertionError('official must not query')):
            self.assertIn('91%', client.render(payload, 'codex'))

    def test_codex_owl_rule_ready_overrides_native_and_identity_switches(self):
        self.make_codex_config('model_provider="owl"\n[model_providers.owl]\nbase_url="https://owl.bbdao.vip/v1"\nenv_key="WORK_KEY"\n')
        payload={'model':'model','rate_limits':{'primary':{'used_percent':91}}}
        for key in ('synthetic-one', 'synthetic-two'):
            with patch.dict(os.environ, {'WORK_KEY': key}), patch.object(client,'owl_quota',return_value={'source':'ok','status':'ready','windows':[{'minutes':10080,'used_percent':12.8}]}) as query:
                output=client.render(payload,'codex')
                self.assertIn('12.8%',output)
                self.assertNotIn('91%',output)
                query.assert_called_once_with('https://owl.bbdao.vip/v1',key)
        with patch.dict(os.environ, {'WORK_KEY':'synthetic-one'}):
            for quota in ({}, {'source':'ok','status':'unavailable'}, {'source':'upstream','status':'scheduled'}):
                with patch.object(client,'owl_quota',return_value=quota):
                    self.assertNotIn('Limit:', client.render(payload,'codex'))
            with patch.object(client,'owl_quota',return_value={'source':'upstream','status':'ready','windows':[{'minutes':300,'used_percent':24}]}):
                result=client.render(payload,'codex')
                self.assertIn('24%',result)
                self.assertNotIn('91%',result)

    def test_codex_owl_schedules_refresh_over_stdin_and_reads_completed_cache(self):
        self.make_codex_config('model_provider="owl"\n[model_providers.owl]\nbase_url="https://owl.bbdao.vip/v1"\nenv_key="WORK_KEY"\n')
        class CaptureInput(io.BytesIO):
            def close(self):
                self.captured = self.getvalue()
                super().close()
        class Process:
            stdin = CaptureInput()
        payload={'model':'model','rate_limits':{'primary':{'used_percent':91}}}
        with patch.dict(os.environ, {'WORK_KEY':'synthetic-background'}), patch.object(client.subprocess,'Popen',return_value=Process()) as spawn:
            self.assertNotIn('Limit:',client.render(payload,'codex'))
            command=spawn.call_args.args[0]
            self.assertEqual(command[-1],'--refresh')
            self.assertNotIn('synthetic-background',repr(command))
            self.assertEqual(json.loads(Process.stdin.captured)['key'],'synthetic-background')
        received=[]
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):
                pass
            def do_GET(self):
                received.append((self.path,self.headers.get('Authorization')))
                body=json.dumps({'oktt':{'source':'ok','status':'ready','windows':[{'minutes':10080,'used_percent':12.8}]}}).encode()
                self.send_response(200)
                self.send_header('Content-Length',str(len(body)))
                self.end_headers()
                self.wfile.write(body)
        with ThreadingHTTPServer(('127.0.0.1',0),Handler) as server:
            thread=threading.Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                with patch.object(client,'usage_url',return_value=f'http://127.0.0.1:{server.server_port}/v1/usage'):
                    client.refresh('https://owl.bbdao.vip/v1','synthetic-background')
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(received,[('/v1/usage','Bearer synthetic-background')])
        with patch.dict(os.environ, {'WORK_KEY':'synthetic-background'}), patch.object(client.subprocess,'Popen',side_effect=AssertionError('fresh cache must not spawn')):
            output=client.render(payload,'codex')
            self.assertIn('12.8%',output)
            self.assertNotIn('91%',output)
        cached=next((self.home/'.cache/oktt').glob('*.json')).read_text()
        self.assertNotIn('synthetic-background',cached)

    def test_codex_scheduled_native_requires_current_turn_provider_and_unchanged_config(self):
        home=self.make_codex_config('model_provider="owl"\n[model_providers.owl]\nbase_url="https://owl.bbdao.vip"\nenv_key="WORK_KEY"\n')
        started=client.time.time()+1
        transcript=home/'session.jsonl'
        transcript.write_text('\n'.join(json.dumps(row) for row in [
            {'type':'session_meta','payload':{'model_provider':'owl'}},
            {'type':'turn_context','timestamp':datetime.fromtimestamp(started,timezone.utc).isoformat(),'payload':{'turn_id':'one','model':'model'}},
            {'type':'event_msg','payload':{'type':'token_count','rate_limits':{'primary':{'used_percent':91}}}},
        ]))
        payload={'transcript_path':str(transcript),'turn_id':'one'}
        with patch.dict(os.environ, {'WORK_KEY':'synthetic'}), patch.object(client,'owl_quota',return_value={'source':'upstream','status':'scheduled'}):
            self.assertIn('91%',client.render(payload,'codex'))
            os.utime(home/'config.toml',(started+2,started+2))
            self.assertNotIn('Limit:',client.render(payload,'codex'))
            self.assertNotIn('Limit:',client.render({**payload,'turn_id':'missing'},'codex'))

    def test_format_and_expired_window(self):
        self.assertEqual(client._parse_semver('codex-cli 0.174.0-alpha.17'), (0, 174, 0))
        self.assertEqual(client._parse_semver('codex-cli 0.161.9'), (0, 161, 9))
        self.assertIsNone(client._parse_semver('unknown'))
        fake_codex = self.home / 'codex-bin'
        fake_codex.write_text('#!/bin/sh\necho "codex-cli 0.161.9"\n')
        fake_codex.chmod(0o755)
        with patch.object(client, '_find_codex_binary', return_value=str(fake_codex)):
            self.assertFalse(client._codex_supports_ansi())
            fake_codex.write_text('#!/bin/sh\necho "codex-cli 0.174.0-alpha.17"\n')
            self.assertTrue(client._codex_supports_ansi())
            with patch.object(client.subprocess, 'run', side_effect=AssertionError('cached caps must not spawn')):
                self.assertTrue(client._codex_supports_ansi())
        self.assertEqual(client.fmt_pct(0), '0%')
        self.assertEqual(client.fmt_pct(0.04), '0%')
        self.assertEqual(client.fmt_pct(20.0), '20%')
        self.assertEqual(client.fmt_pct(19.96), '20%')
        self.assertEqual(client.fmt_pct(12.3), '12.3%')
        self.assertEqual(client.fmt_window_duration(3 * 3600 + 9 * 60), '3h9m')
        self.assertEqual(client.fmt_window_duration(6 * 86400 + 3 * 3600), '6d3h')
        self.assertEqual(client.windows_text([{'minutes':10080,'used_percent':12.8,'resets_at': 100 + 86400 * 3 + 11 * 3600}],100), '7d █░░░░░░░ 12.8% (3d11h)')
        self.assertEqual(client.windows_text([{'minutes':300,'used_percent':0,'resets_at':99}],100),'')
        self.assertEqual(client.windows_text([{'minutes':300,'used_percent':float('nan')}],100),'')

    def test_dual_pool(self):
        native = client.native_quota({'quota':{'gemini-5h':{'remaining_fraction':1},'3p-weekly':{'remaining_fraction':.75}}})
        lines = client.quota_text(native,100)
        self.assertIn('Gemini 5h',lines[0])
        self.assertIn('0%',lines[0])
        self.assertIn('Claude 7d',lines[1])
        self.assertIn('25%',lines[1])

    def test_missing_window_never_searches_other_turn(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory:
            path = Path(directory)/'session.jsonl'
            path.write_text('\n'.join(json.dumps(e) for e in [
                {'type':'turn_context','payload':{'turn_id':'a','model':'old'}},
                {'type':'event_msg','payload':{'type':'token_count','rate_limits':{'primary':{'used_percent':88}}}},
                {'type':'turn_context','payload':{'turn_id':'b','model':'new'}},
                {'type':'event_msg','payload':{'type':'token_count','rate_limits':None}},
            ]))
            result=client.codex_payload({'transcript_path':str(path),'turn_id':'b'})
            self.assertEqual(result['rate_limits'],{})
            self.assertEqual(result['model'],'new')
            self.assertEqual(client.codex_payload({'transcript_path':str(path)}),{'transcript_path':str(path)})

    def test_url_boundary(self):
        for base in ('https://owl.bbdao.vip','https://owl.bbdao.vip/v1'):
            self.assertEqual(client.usage_url(base),'https://owl.bbdao.vip/v1/usage')
        self.assertEqual(client.usage_url('https://owl.bbdao.vip/antigravity'),'https://owl.bbdao.vip/antigravity/v1/usage')
        for base in ('http://owl.bbdao.vip','https://owl.bbdao.vip.evil.test','https://user@owl.bbdao.vip','https://owl.bbdao.vip?key=x','https://owl.bbdao.vip:9000'):
            with self.assertRaises(ValueError): client.usage_url(base)

    def test_provider_environment(self):
        self.assertEqual(client.provider('claude',{'ANTHROPIC_BASE_URL':'https://owl.bbdao.vip','ANTHROPIC_AUTH_TOKEN':'test'}),('https://owl.bbdao.vip','test'))
        self.assertEqual(client.provider('agy',{'GOOGLE_GEMINI_BASE_URL':'','ANTHROPIC_BASE_URL':'https://owl.bbdao.vip/antigravity','ANTHROPIC_AUTH_TOKEN':'tk'}),('https://owl.bbdao.vip/antigravity','tk'))
        self.assertEqual(client.provider('agy',{'GOOGLE_GEMINI_BASE_URL':'https://owl.bbdao.vip/antigravity','GOOGLE_API_KEY':'gk'}),('https://owl.bbdao.vip/antigravity','gk'))

    def test_ssl_context_falls_back_to_system_ca_bundle_and_records_safe_error_tag(self):
        import ssl
        import urllib.error
        real_create = ssl.create_default_context
        def fake_create(purpose=ssl.Purpose.SERVER_AUTH, *, cafile=None, capath=None, cadata=None):
            if cafile is None and capath is None and cadata is None:
                return ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            return real_create(purpose, cafile=cafile, capath=capath, cadata=cadata)
        with patch.object(client.ssl, 'create_default_context', side_effect=fake_create):
            ctx = client._ssl_context()
            self.assertGreater(ctx.cert_store_stats().get('x509_ca', 0), 0)
        class FailOpener:
            def open(self, req, timeout=3):
                raise urllib.error.URLError(ssl.SSLCertVerificationError('missing cert'))
        with patch.object(client.urllib.request, 'build_opener', return_value=FailOpener()), patch.object(client, '_curl_fetch_quota', return_value=None):
            client.refresh('https://owl.bbdao.vip/antigravity', 'synthetic-secret-key')
        cached = json.loads(client.cache_path('https://owl.bbdao.vip/antigravity', 'synthetic-secret-key').read_text())
        self.assertEqual(cached['quota'], {'status': 'unavailable', 'error': 'SSLCertVerificationError'})
        self.assertNotIn('synthetic-secret-key', json.dumps(cached))

    def test_curl_fallback_transfers_key_over_stdin_and_recovers_quota(self):
        import ssl
        import urllib.error
        class FailOpener:
            def open(self, req, timeout=3):
                raise urllib.error.URLError(ssl.SSLCertVerificationError('missing cert'))
        captured = {}
        class FakeCompleted:
            returncode = 0
            stdout = json.dumps({'oktt': {'source': 'ok', 'status': 'ready', 'windows': [{'minutes': 300, 'used_percent': 33.5}]}}) + '\n200\n'
            stderr = ''
        def fake_run(args, input=None, **kwargs):
            captured['args'] = args
            captured['input'] = input
            return FakeCompleted()
        with patch.object(client.urllib.request, 'build_opener', return_value=FailOpener()), \
             patch.object(client.shutil, 'which', return_value='/usr/bin/curl'), \
             patch.object(client.subprocess, 'run', side_effect=fake_run):
            client.refresh('https://owl.bbdao.vip/antigravity', 'synthetic-curl-secret')
        self.assertNotIn('synthetic-curl-secret', repr(captured['args']))
        self.assertEqual(captured['input'], 'header = "Authorization: Bearer synthetic-curl-secret"\n')
        cached = json.loads(client.cache_path('https://owl.bbdao.vip/antigravity', 'synthetic-curl-secret').read_text())
        self.assertEqual(cached['quota']['status'], 'ready')
        self.assertEqual(cached['quota']['windows'][0]['used_percent'], 33.5)
        class Http401Opener:
            def open(self, req, timeout=3):
                raise urllib.error.HTTPError(req.full_url, 401, 'Unauthorized', {}, None)
        with patch.object(client.urllib.request, 'build_opener', return_value=Http401Opener()), \
             patch.object(client, '_curl_fetch_quota', side_effect=AssertionError('HTTPError must not fallback to curl')):
            client.refresh('https://owl.bbdao.vip/antigravity', 'synthetic-http-401')
        err_cached = json.loads(client.cache_path('https://owl.bbdao.vip/antigravity', 'synthetic-http-401').read_text())
        self.assertEqual(err_cached['quota'], {'status': 'unavailable', 'error': 'HTTP 401'})

    def test_cache_identity(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory, patch.object(Path,'home',return_value=Path(directory)):
            one=client.cache_path('https://owl.bbdao.vip','test-one')
            two=client.cache_path('https://owl.bbdao.vip','test-two')
            self.assertNotEqual(one,two)
            self.assertNotIn('test-one',str(one))

    def test_install_uninstall_and_refuse_overwrite(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory:
            prefix=Path(directory)/'installed'
            command=[sys.executable,str(ROOT/'client/install.py'),'--prefix',str(prefix)]
            self.assertEqual(subprocess.run(command,capture_output=True).returncode,0)
            self.assertNotEqual(subprocess.run(command,capture_output=True).returncode,0)
            payload={'model':{'display_name':'Claude'},'rate_limits':{'five_hour':{'used_percentage':20}}}
            result=subprocess.run([sys.executable,str(prefix/'oktt.py'),'--cli','claude'],input=json.dumps(payload),text=True,capture_output=True,env={'PATH':os.environ['PATH']})
            self.assertEqual(result.returncode,0)
            self.assertIn('Model: Claude',result.stdout)
            self.assertIn('20%',result.stdout)
            self.assertNotIn('20.0%',result.stdout)
            self.assertEqual(subprocess.run(command+['--uninstall'],capture_output=True).returncode,0)
            self.assertFalse(prefix.exists())

    def test_configure_three_cli_and_restore_other_settings(self):
        for cli in ('codex','claude','agy'):
            with self.subTest(cli=cli), tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory:
                prefix=Path(directory)/'installed'
                config_home=Path(directory)/'home'
                config_home.mkdir()
                config=config_home/('hooks.json' if cli=='codex' else 'settings.json')
                config.write_text(json.dumps({'unrelated':True}))
                command=[sys.executable,str(ROOT/'client/install.py'),'--prefix',str(prefix),'--configure',cli,'--config-home',str(config_home)]
                result=subprocess.run(command,capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stderr)
                data=json.loads(config.read_text())
                setting=data['hooks']['Stop'][0]['hooks'][0] if cli=='codex' else data['statusLine']
                sample={'model':{'display_name':'mock-model'}}
                execution=subprocess.run(setting['command'],shell=True,input=json.dumps(sample),capture_output=True,text=True,env={'PATH':os.environ['PATH']})
                self.assertEqual(execution.returncode,0,execution.stderr)
                self.assertIn('mock-model',execution.stdout)
                self.assertEqual(subprocess.run(command+['--uninstall'],capture_output=True).returncode,0)
                self.assertEqual(json.loads(config.read_text()),{'unrelated':True})

    def test_configure_refuses_existing_handler_without_creating_install(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory:
            prefix=Path(directory)/'installed'
            config=Path(directory)/'settings.json'
            original=json.dumps({'statusLine':{'type':'command','command':'existing'}})
            config.write_text(original)
            command=[sys.executable,str(ROOT/'client/install.py'),'--prefix',str(prefix),'--configure','claude','--config-home',directory]
            self.assertNotEqual(subprocess.run(command,capture_output=True).returncode,0)
            self.assertEqual(config.read_text(),original)
            self.assertFalse(prefix.exists())

    def test_configure_succeeds_on_existing_installation_for_multiple_clis(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory:
            home = Path(directory) / 'fake-home'
            home.mkdir()
            env = {
                key: value for key, value in os.environ.items()
                if key not in ('CODEX_HOME', 'CLAUDE_CONFIG_DIR', 'GEMINI_CLI_HOME',
                               'ANTIGRAVITY_CLI_HOME', 'XDG_CONFIG_HOME')
            }
            env.update(HOME=str(home), PATH=str(home / '.local/bin') + os.pathsep + os.environ['PATH'])
            claude_home = Path(directory) / 'claude-cfg'
            claude_home.mkdir()
            (claude_home / 'settings.json').write_text(json.dumps({'theme': 'nord'}))
            agy_home = Path(directory) / 'agy-cfg'
            agy_home.mkdir()
            (agy_home / 'settings.json').write_text(json.dumps({'padding': 2}))
            existing_home = Path(directory) / 'agy-existing'
            existing_home.mkdir()
            (existing_home / 'settings.json').write_text(json.dumps({
                'statusLine': {'type': 'command', 'command': 'old-bar'},
            }))

            installer = [sys.executable, str(ROOT / 'client/install.py')]
            self.assertEqual(subprocess.run(installer, env=env, capture_output=True, text=True).returncode, 0)
            installed_installer = [sys.executable, str(home / '.local/share/oktt/install.py')]

            r1 = subprocess.run(installed_installer + ['--configure', 'claude', '--config-home', str(claude_home)], env=env, capture_output=True, text=True)
            self.assertEqual(r1.returncode, 0, r1.stderr)
            r2 = subprocess.run(installed_installer + ['--configure', 'agy', '--config-home', str(agy_home)], env=env, capture_output=True, text=True)
            self.assertEqual(r2.returncode, 0, r2.stderr)
            # Re-running same configure is idempotent without losing previous settings.
            r2_again = subprocess.run(installed_installer + ['--configure', 'agy', '--config-home', str(agy_home)], env=env, capture_output=True, text=True)
            self.assertEqual(r2_again.returncode, 0, r2_again.stderr)

            # Without --replace-existing, existing third-party statusLine is refused without breaking install.
            r_refused = subprocess.run(installed_installer + ['--configure', 'agy', '--config-home', str(existing_home)], env=env, capture_output=True, text=True)
            self.assertNotEqual(r_refused.returncode, 0)
            self.assertEqual(json.loads((existing_home / 'settings.json').read_text())['statusLine']['command'], 'old-bar')

            # With --replace-existing, third-party statusLine is replaced and tracked.
            r3 = subprocess.run(installed_installer + ['--configure', 'agy', '--config-home', str(existing_home), '--replace-existing'], env=env, capture_output=True, text=True)
            self.assertEqual(r3.returncode, 0, r3.stderr)
            self.assertIn('--cli claude', json.loads((claude_home / 'settings.json').read_text())['statusLine']['command'])
            self.assertIn('--cli agy', json.loads((agy_home / 'settings.json').read_text())['statusLine']['command'])
            self.assertIn('--cli agy', json.loads((existing_home / 'settings.json').read_text())['statusLine']['command'])

            # unsetup / setup manage all configured targets, and uninstall restores all original values.
            self.assertEqual(subprocess.run(['oktt', 'unsetup'], env=env, capture_output=True, text=True).returncode, 0)
            self.assertEqual(json.loads((claude_home / 'settings.json').read_text()), {'theme': 'nord'})
            self.assertEqual(json.loads((agy_home / 'settings.json').read_text()), {'padding': 2})
            self.assertEqual(json.loads((existing_home / 'settings.json').read_text())['statusLine']['command'], 'old-bar')

            self.assertEqual(subprocess.run(['oktt', 'setup'], env=env, capture_output=True, text=True).returncode, 0)
            self.assertIn('--cli claude', json.loads((claude_home / 'settings.json').read_text())['statusLine']['command'])
            self.assertIn('--cli agy', json.loads((existing_home / 'settings.json').read_text())['statusLine']['command'])

            self.assertEqual(subprocess.run(installer + ['--uninstall'], env=env, capture_output=True, text=True).returncode, 0)
            self.assertEqual(json.loads((claude_home / 'settings.json').read_text()), {'theme': 'nord'})
            self.assertEqual(json.loads((agy_home / 'settings.json').read_text()), {'padding': 2})
            self.assertEqual(json.loads((existing_home / 'settings.json').read_text())['statusLine']['command'], 'old-bar')

    def test_windows_install_cmd_launcher_list2cmdline_and_msvcrt_lock(self):
        import types
        spec = importlib.util.spec_from_file_location('install_win', ROOT / 'client/install.py')
        inst = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(inst)

        lock_events = []

        class FakeMsvcrt:
            LK_LOCK = 1
            LK_NBLCK = 2
            LK_UNLCK = 3

            @staticmethod
            def locking(fd, mode, nbytes):
                lock_events.append((mode, nbytes))

        with tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory:
            fake_home = Path(directory) / 'win-home'
            fake_home.mkdir()
            claude_dir = fake_home / '.claude dir'
            claude_dir.mkdir()
            (claude_dir / 'settings.json').write_text(json.dumps({'theme': 'mocha'}), encoding='utf-8')
            prefix = fake_home / '.local/share/oktt'
            launcher = fake_home / '.local/bin/oktt.cmd'

            with patch.object(inst, '_is_windows', return_value=True), \
                 patch.object(inst, 'msvcrt', FakeMsvcrt), \
                 patch.object(inst, 'fcntl', None), \
                 patch.object(Path, 'home', return_value=fake_home):
                with inst.install_lock(prefix.parent):
                    pass
                self.assertEqual(lock_events, [(FakeMsvcrt.LK_NBLCK, 1), (FakeMsvcrt.LK_UNLCK, 1)])

                args = types.SimpleNamespace(prefix=prefix, uninstall=False, configure=None, config_home=None, replace_existing=False)
                inst.perform_install(args)
                self.assertTrue((prefix / 'oktt.cmd').is_file())
                self.assertTrue(launcher.is_file())
                self.assertFalse(launcher.is_symlink())
                cmd_bytes = launcher.read_bytes()
                self.assertTrue(cmd_bytes.startswith(b'@echo off\r\n'))
                cmd_text = cmd_bytes.decode('utf-8')
                self.assertIn('sync_instances.py', cmd_text)
                self.assertIn('%*', cmd_text)
                inst.installed_manifest(prefix)

                cfg_args = types.SimpleNamespace(prefix=prefix, uninstall=False, configure='claude', config_home=claude_dir, replace_existing=False)
                inst.perform_install(cfg_args)
                sl_cmd = json.loads((claude_dir / 'settings.json').read_text(encoding='utf-8'))['statusLine']['command']
                self.assertIn('--cli claude', sl_cmd)
                self.assertNotIn("'", sl_cmd)

                # Foreign oktt.cmd must be refused.
                launcher.write_text('@echo off\r\necho foreign\r\n', encoding='utf-8')
                with self.assertRaises(ValueError):
                    inst.check_launcher(launcher, prefix)
                # Restore managed oktt.cmd and verify clean uninstall.
                inst.install_managed_launcher(launcher, prefix)
                un_args = types.SimpleNamespace(prefix=prefix, uninstall=True, configure=None, config_home=None, replace_existing=False)
                inst.perform_install(un_args)
                self.assertFalse(prefix.exists())
                self.assertFalse(launcher.exists())
                self.assertEqual(json.loads((claude_dir / 'settings.json').read_text(encoding='utf-8')), {'theme': 'mocha'})

        # Verify oktt.py msvcrt fallback lock & unlock path.
        oktt_events = []

        class FakeOkttMsvcrt:
            LK_LOCK = 1
            LK_NBLCK = 2
            LK_UNLCK = 3

            @staticmethod
            def locking(fd, mode, nbytes):
                oktt_events.append(mode)

        with tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory:
            lock_file = Path(directory) / 'test.lock'
            with patch.object(client, 'fcntl', None), patch.object(client, 'msvcrt', FakeOkttMsvcrt):
                with open(lock_file, 'a+', encoding='utf-8') as stream:
                    client._acquire_file_lock(stream, nonblocking=True)
                    client._release_file_lock(stream)
            self.assertEqual(oktt_events, [FakeOkttMsvcrt.LK_NBLCK, FakeOkttMsvcrt.LK_UNLCK])

    def test_codex_current_turn_wins_over_shared_member_cache(self):
        with tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory:
            path=Path(directory)/'session.jsonl'
            rows=[]
            for turn,pct in [('a',20),('b',75),('c',None)]:
                rows.append({'type':'turn_context','payload':{'turn_id':turn,'model':'mock-model'}})
                rate={'primary':{'used_percent':pct}} if pct is not None else {}
                rows.append({'type':'event_msg','payload':{'type':'token_count','rate_limits':rate}})
            path.write_text('\n'.join(json.dumps(row) for row in rows))
            with patch.object(client,'provider',return_value=('https://owl.bbdao.vip','same-key')), patch.object(client,'owl_quota',side_effect=AssertionError('Codex must use current response')):
                for turn,pct in [('a',20),('b',75),('c',None)]:
                    output=client.render({'transcript_path':str(path),'turn_id':turn},'codex')
                    self.assertIn('Model: mock-model',output)
                    if pct is None:self.assertNotIn('Limit:',output)
                    else:self.assertIn(str(pct)+'%',output)

    def test_replacement_preserves_codex_tt_and_restores_other_hooks(self):
        for cli in ('codex', 'claude'):
            with self.subTest(cli=cli), tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory:
                home = Path(directory) / 'home'; home.mkdir()
                config = home / ('hooks.json' if cli == 'codex' else 'settings.json')
                old = {'hooks': {'Stop': [{'hooks': [{'type': 'command', 'command': 'python3 token-tracker/codex-statusline.py'}, {'type': 'command', 'command': 'business-hook'}]}]}} if cli == 'codex' else {'statusLine': {'type': 'command', 'command': 'python3 token-tracker/claude-statusline.py'}}
                config.write_text(json.dumps(old))
                prefix = Path(directory) / 'installed'
                command = [sys.executable, str(ROOT / 'client/install.py'), '--prefix', str(prefix), '--configure', cli, '--config-home', str(home), '--replace-existing']
                result = subprocess.run(command, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                if cli == 'codex':
                    text = config.read_text()
                    self.assertIn('business-hook', text)
                    self.assertIn('token-tracker/codex-statusline.py', text)
                    self.assertIn('oktt.py', text)
                self.assertEqual(subprocess.run(command + ['--uninstall'], capture_output=True).returncode, 0)
                self.assertEqual(json.loads(config.read_text()), old)

    def test_import_template_has_only_placeholder_key_and_default_usage_config(self):
        from urllib.parse import urlsplit, parse_qs
        import html, re, base64
        with tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory:
            output = Path(directory) / 'import.html'
            command = [sys.executable, str(ROOT / 'client/import_card.py'), '--app', 'codex', '--model', 'gpt-5.4', '--output', str(output)]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            link = html.unescape(re.search(r'href="([^"]+)"', output.read_text()).group(1))
            params = parse_qs(urlsplit(link).query)
            self.assertEqual(params['apiKey'], ['REPLACE_IN_CC_SWITCH'])
            self.assertEqual(params['usageEnabled'], ['true'])
            self.assertNotIn('usageApiKey', params)
            self.assertNotIn('usageBaseUrl', params)
            self.assertEqual(base64.b64decode(params['usageScript'][0]).decode(), (ROOT / 'client/cc-switch.js').read_text())

    def test_codex_renders_independent_tt_layout_with_decimal_pct_and_no_reset(self):
        import shutil
        with tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory:
            home = Path(directory) / 'home'; home.mkdir()
            (home / 'config.toml').write_text('model_provider="owl"\n[model_providers.owl]\nbase_url="https://owl.bbdao.vip"\nenv_key="WORK_KEY"\n')
            project = Path(directory) / 'sample-proj'; project.mkdir()
            started = client.time.time() + 1
            transcript = home / 'session.jsonl'
            rows = [
                {'timestamp': datetime.fromtimestamp(started, timezone.utc).isoformat(), 'type': 'session_meta',
                 'payload': {'id': 'sess-1', 'timestamp': datetime.fromtimestamp(started, timezone.utc).isoformat(), 'cwd': str(project), 'model_provider': 'owl'}},
                {'timestamp': datetime.fromtimestamp(started, timezone.utc).isoformat(), 'type': 'turn_context',
                 'payload': {'turn_id': 't1', 'model': 'gpt-4o', 'effort': 'high'}},
                {'timestamp': datetime.fromtimestamp(started, timezone.utc).isoformat(), 'type': 'event_msg',
                 'payload': {'type': 'token_count', 'info': {
                     'model_context_window': 272000,
                     'last_token_usage': {'input_tokens': 33456},
                     'total_token_usage': {'input_tokens': 12000, 'output_tokens': 2000, 'cached_input_tokens': 0, 'total_tokens': 14000},
                 }}},
            ]
            transcript.write_text('\n'.join(json.dumps(r) for r in rows))
            prefix = Path(directory) / 'installed'
            subprocess.run([sys.executable, str(ROOT / 'client/install.py'), '--prefix', str(prefix)], check=True, capture_output=True)
            prices = self.home / '.cache/token-tracker/pricing_cache.json'
            prices.parent.mkdir(parents=True, exist_ok=True)
            prices.write_text(json.dumps({'gpt-4o': {'input_cost_per_token': 2.5e-6, 'output_cost_per_token': 1e-5}}))
            cache = self.home / '.cache/oktt'
            cache.mkdir(parents=True, exist_ok=True)
            import hashlib
            cache_file = cache / (hashlib.sha256(('https://owl.bbdao.vip\0synthetic').encode()).hexdigest() + '.json')
            cache_file.write_text(json.dumps({
                'sampled_at': client.time.time(),
                'quota': {'source': 'ok', 'status': 'ready', 'windows': [{'minutes': 43200, 'used_percent': 0.0, 'resets_at': client.time.time() + 30 * 86400 - 60}]},
            }))
            payload = {'transcript_path': str(transcript), 'turn_id': 't1'}
            bin_dir = Path(directory) / 'bin'; bin_dir.mkdir()
            fake_codex = bin_dir / 'codex'
            fake_codex.write_text('#!/bin/sh\necho "codex-cli 0.161.9"\n')
            fake_codex.chmod(0o755)
            env = {'HOME': str(self.home), 'CODEX_HOME': str(home), 'WORK_KEY': 'synthetic', 'PATH': f'{bin_dir}:{os.environ["PATH"]}'}
            plain_res = subprocess.run([sys.executable, str(prefix / 'oktt.py'), '--cli', 'codex'], input=json.dumps(payload), capture_output=True, text=True, env=env)
            self.assertEqual(plain_res.returncode, 0, plain_res.stderr)
            plain_text = json.loads(plain_res.stdout)['systemMessage']
            self.assertNotIn('\x1b[', plain_text)
            self.assertTrue(plain_text.startswith('\n'), repr(plain_text))
            lines = plain_text.lstrip('\n').splitlines()
            self.assertEqual(len(lines), 2, lines)
            self.assertIn('[sample-proj]', lines[0])
            self.assertIn('Total: 14k', lines[0])
            self.assertIn('Cost: $0.05', lines[0])
            self.assertIn('Model: gpt-4o high', lines[0])
            self.assertIn('Limit: 30d ', lines[1])
            self.assertIn('0% (29d23h)', lines[1])
            self.assertNotIn('0.0%', lines[1])
            self.assertNotIn('reset', lines[1].lower())
            self.assertIn(' | 272k Ctx ', lines[1])
            self.assertIn('12.3%', lines[1])
            fake_codex.write_text('#!/bin/sh\necho "codex-cli 0.174.0-alpha.17"\n')
            color_res = subprocess.run([sys.executable, str(prefix / 'oktt.py'), '--cli', 'codex'], input=json.dumps(payload), capture_output=True, text=True, env={**env, 'COLORTERM': 'truecolor'})
            self.assertEqual(color_res.returncode, 0, color_res.stderr)
            color_text = json.loads(color_res.stdout)['systemMessage']
            self.assertIn('\x1b[38;2;', color_text)
            import re
            self.assertEqual(re.sub(r'\x1b\[[0-9;]*m', '', color_text), plain_text)

    def test_claude_and_agy_render_full_statusline_with_decimal_pct_and_no_reset(self):
        import re
        project = self.home / 'my-app'; project.mkdir()
        transcript = self.home / 'cc.jsonl'
        transcript.write_text(json.dumps({
            'type': 'assistant', 'requestId': 'r1',
            'message': {'id': 'm1', 'usage': {'input_tokens': 5000, 'output_tokens': 1000, 'cache_read_input_tokens': 2000}},
        }) + '\n')
        claude_payload = {
            'session_id': 'cc-1',
            'workspace': {'project_dir': str(project)},
            'transcript_path': str(transcript),
            'cost': {'total_cost_usd': 1.23, 'total_duration_ms': 125000, 'total_lines_added': 12, 'total_lines_removed': 3},
            'context_window': {
                'context_window_size': 200000,
                'used_percentage': 12.3,
                'total_input_tokens': 5000,
                'total_output_tokens': 1000,
                'current_usage': {'input_tokens': 24600, 'cache_read_input_tokens': 2000},
            },
            'model': {'display_name': 'Claude Sonnet 4.6 (1M context)'},
            'effort': {'level': 'high'},
            'fast_mode': False,
        }
        quota = {'source': 'ok', 'status': 'ready', 'windows': [{'minutes': 300, 'used_percent': 4.5, 'resets_at': client.time.time() + 7500}]}
        with patch.object(client, 'provider', return_value=('https://owl.bbdao.vip', 'same-key')), patch.object(client, 'owl_quota', return_value=quota), patch.dict(os.environ, {'COLUMNS': '124'}):
            rendered = client.render(claude_payload, 'claude')
        plain = re.sub(r'\x1b\[[0-9;]*m', '', rendered)
        lines = plain.splitlines()
        self.assertEqual(len(lines), 4, lines)
        self.assertIn('[my-app]', lines[0])
        self.assertIn('Total: 8k', lines[0])
        self.assertIn('Cost: $1.23', lines[0])
        self.assertIn('Code: +12 -3', lines[0])
        self.assertIn('Limit: 5h:', lines[1])
        self.assertIn('4.5%', lines[1])
        self.assertNotIn('reset', lines[1].lower())
        self.assertIn('200k Ctx:', lines[1])
        self.assertIn('12.3%', lines[1])
        self.assertIn('Tokens: in 5k, out 1k, cache 2k', lines[2])
        self.assertIn('Model: Claude Sonnet 4.6/high/nofast', lines[3])
        self.assertIn('Duration: 2min', lines[3])
        agy_payload = {'model': {'display_name': 'Gemini'}, 'quota': {'gemini-5h': {'remaining_fraction': 0.875, 'reset_time': client.time.time() + 7200}}, 'context_window': {'context_window_size': 1000000, 'used_percentage': 5.5}}
        with patch.object(client, 'provider', return_value=('', '')), patch.dict(os.environ, {'COLUMNS': '124'}):
            agy_plain = re.sub(r'\x1b\[[0-9;]*m', '', client.render(agy_payload, 'agy'))
        self.assertIn('Gemini 5h:', agy_plain)
        self.assertIn('12.5%', agy_plain)
        self.assertIn('1.0M Ctx:', agy_plain)
        self.assertIn('5.5%', agy_plain)
        self.assertNotIn('reset', agy_plain.lower())
        dual_quota = {
            'source': 'ok', 'status': 'ready',
            'pools': {
                'Gemini': [
                    {'minutes': 300, 'used_percent': 0, 'resets_at': client.time.time() + 4 * 3600 + 49 * 60 + 30},
                    {'minutes': 10080, 'used_percent': 15, 'resets_at': client.time.time() + 6 * 86400 + 3 * 3600 + 120},
                ],
                'Claude': [
                    {'minutes': 300, 'used_percent': 20, 'resets_at': client.time.time() + 3 * 3600 + 9 * 60 + 30},
                    {'minutes': 10080, 'used_percent': 42.5, 'resets_at': client.time.time() + 4 * 86400 + 8 * 3600 + 120},
                ],
            },
        }
        with patch.object(client, 'provider', return_value=('https://owl.bbdao.vip', 'k')), patch.object(client, 'owl_quota', return_value=dual_quota), patch.dict(os.environ, {'COLUMNS': '124'}):
            dual_lines = re.sub(r'\x1b\[[0-9;]*m', '', client.render({'model': {'display_name': 'Gemini'}, 'context_window': {'context_window_size': 1000000, 'used_percentage': 5.5}}, 'agy')).splitlines()
        gem_line, claude_line = dual_lines[0], dual_lines[1]
        self.assertIn('(3h9m)', claude_line)
        self.assertIn('(6d3h)', gem_line)
        self.assertEqual(gem_line.index('('), claude_line.index('('))
        self.assertEqual(gem_line.index(' | '), claude_line.index(' | '))
        self.assertEqual(gem_line.index('7d:'), claude_line.index('7d:'))

    def test_claude_and_agy_upstream_uses_current_callback_while_ok_omits_it(self):
        for cli in ('claude','agy'):
            payload={'model':{'display_name':'mock'},'rate_limits':{'five_hour':{'used_percentage':20}}} if cli=='claude' else {'model':{'display_name':'mock'},'quota':{'gemini-5h':{'remaining_fraction':.8}}}
            with self.subTest(cli=cli), patch.object(client,'provider',return_value=('https://owl.bbdao.vip','same-key')):
                with patch.object(client,'owl_quota',return_value={'source':'upstream','status':'scheduled'}):
                    self.assertIn('20%',client.render(payload,cli))
                    self.assertNotIn('20%',client.render({'model':'mock'},cli))
                with patch.object(client,'owl_quota',return_value={'source':'ok','status':'unavailable'}):
                    self.assertNotIn('20%',client.render(payload,cli))
                with patch.object(client,'owl_quota',return_value={'source':'upstream','status':'unauthorized'}):
                    self.assertNotIn('20%',client.render(payload,cli))
                with patch.object(client,'owl_quota',return_value={}):
                    self.assertNotIn('20%',client.render(payload,cli))
                with patch.object(client,'owl_quota',return_value={'source':'ok','status':'ready','windows':[{'minutes':10080,'used_percent':12.8}]}):
                    rendered=client.render(payload,cli)
                    self.assertIn('12.8%',rendered)
                    self.assertNotIn('20%',rendered)

    def test_ready_balance_in_codex_hook_is_usd_without_percentage_window(self):
        payload={'model':'mock'}
        source={'kind':'owl','base':'https://owl.bbdao.vip','key':'synthetic-test','native_bound':True}
        balance={'source':'ok','status':'ready','kind':'balance','remaining_usd':12.34,'unit':'USD','windows':[]}
        with patch.object(client,'codex_source',return_value=source), patch.object(client,'owl_quota',return_value=balance):
            output=client.render(payload,'codex')
        self.assertIn('Balance: $12.34',output)
        self.assertNotIn('%',output)
        self.assertNotIn('Limit:',output)
        for invalid in ({**balance,'unit':'%'},{**balance,'source':'upstream'},{**balance,'remaining_usd':float('nan')}):
            self.assertEqual(client.quota_text(invalid,0),[])

    def test_ready_upstream_current_turn_beats_older_independent_snapshot(self):
        home=self.make_codex_config('model_provider="owl"\n[model_providers.owl]\nbase_url="https://owl.bbdao.vip"\nenv_key="WORK_KEY"\n')
        started=client.time.time()+1
        transcript=home/'current.jsonl'
        rows=[{'type':'session_meta','payload':{'model_provider':'owl'}},
              {'type':'turn_context','timestamp':datetime.fromtimestamp(started,timezone.utc).isoformat(),'payload':{'turn_id':'current','model':'mock'}},
              {'type':'event_msg','payload':{'type':'token_count','rate_limits':{'primary':{'used_percent':79}}}}]
        transcript.write_text('\n'.join(json.dumps(row) for row in rows))
        cached={'source':'upstream','status':'ready','windows':[{'minutes':300,'used_percent':37}]}
        with patch.dict(os.environ,{'WORK_KEY':'same-synthetic-key'}),patch.object(client,'owl_quota',return_value=cached):
            result=client.render({'transcript_path':str(transcript),'turn_id':'current'},'codex')
            self.assertIn('79%',result)
            self.assertNotIn('37%',result)
            # Independent queries retain their separately observed snapshot.
            self.assertIn('37%',client.quota_text(cached,client.time.time())[0])
            os.utime(home/'config.toml',(started+2,started+2))
            guarded=client.render({'transcript_path':str(transcript),'turn_id':'current'},'codex')
            self.assertIn('37%',guarded)
            self.assertNotIn('79%',guarded)

    def test_codex_experimental_bearer_token_and_safe_http_headers(self):
        home=self.make_codex_config(
            'model_provider="OpenAI"\n'
            '[model_providers.OpenAI]\n'
            'base_url="https://owl.bbdao.vip/v1"\n'
            'requires_openai_auth=false\n'
            'experimental_bearer_token="synthetic-bearer-key"\n'
            '[model_providers.OpenAI.http_headers]\n'
            'x-openai-actor-authorization="actor-token"\n'
            '[model_providers.OpenAI.env_http_headers]\n'
            'x-custom-trace="TRACE_ID"\n'
        )
        started=client.time.time()+1
        transcript=home/'bearer.jsonl'
        rows=[{'type':'session_meta','payload':{'model_provider':'OpenAI'}},
              {'type':'turn_context','timestamp':datetime.fromtimestamp(started,timezone.utc).isoformat(),'payload':{'turn_id':'t1','model':'gpt-6.2-sol'}},
              {'type':'event_msg','payload':{'type':'token_count','rate_limits':{'secondary':{'used_percent':0.4,'window_minutes':10080}}}}]
        transcript.write_text('\n'.join(json.dumps(row) for row in rows))
        identity=client.codex_source({'_session_provider':'OpenAI','_current_turn':True,'_turn_started_at':started})
        self.assertEqual(identity['kind'],'owl')
        self.assertEqual(identity['key'],'synthetic-bearer-key')
        self.assertTrue(identity['native_bound'])
        with patch.object(client,'owl_quota',return_value={'source':'upstream','status':'scheduled'}):
            rendered=client.render({'transcript_path':str(transcript),'turn_id':'t1'},'codex')
        self.assertIn('7d',rendered)
        self.assertIn('0.4%',rendered)

        for bad_config in (
            'model_provider="OpenAI"\n[model_providers.OpenAI]\nbase_url="https://owl.bbdao.vip/v1"\nexperimental_bearer_token=""\n',
            'model_provider="OpenAI"\n[model_providers.OpenAI]\nbase_url="https://owl.bbdao.vip/v1"\nenv_key="WORK_KEY"\nexperimental_bearer_token="synthetic-bearer-key"\n',
            'model_provider="OpenAI"\n[model_providers.OpenAI]\nbase_url="https://owl.bbdao.vip/v1"\nrequires_openai_auth=true\nexperimental_bearer_token="synthetic-bearer-key"\n',
            'model_provider="OpenAI"\n[model_providers.OpenAI]\nbase_url="https://owl.bbdao.vip/v1"\nexperimental_bearer_token="synthetic-bearer-key"\n[model_providers.OpenAI.http_headers]\nAuthorization="Bearer other"\n',
            'model_provider="OpenAI"\n[model_providers.OpenAI]\nbase_url="https://owl.bbdao.vip/v1"\nexperimental_bearer_token="synthetic-bearer-key"\n[model_providers.OpenAI.http_headers]\nX-Api-Key="other"\n',
            'model_provider="OpenAI"\n[model_providers.OpenAI]\nbase_url="https://owl.bbdao.vip/v1"\nexperimental_bearer_token="synthetic-bearer-key"\n[model_providers.OpenAI.env_http_headers]\nx-goog-api-key="OTHER_KEY"\n',
        ):
            with self.subTest(bad_config=bad_config):
                self.make_codex_config(bad_config)
                self.assertEqual(client.codex_source({}),{'kind':'unknown'})

    def test_daily_runtime_pricing_for_gpt_6_2_models(self):
        self.assertTrue(client._ensure_daily_runtime())
        from token_tracker.adapters.types import UsageEntry, UsageSegment
        from token_tracker.analyzer import cost as tt_cost
        fallback=tt_cost._fallback_pricing()
        self.assertIn('gpt-6.2-sol',fallback)
        self.assertIn('gpt-6.2-astra',fallback)
        now=datetime.now(timezone.utc)
        stderr_buf=io.StringIO()
        with patch.object(tt_cost,'_pricing',fallback), patch.object(tt_cost,'_model_key_cache',{}), patch.object(tt_cost,'_warned_unknown_models',set()), patch('sys.stderr',stderr_buf):
            sol_short=tt_cost.calculate_cost(UsageEntry(
                timestamp=now,session_id='',message_id='',request_id='',
                model='gpt-6.2-sol',input_tokens=100_000,output_tokens=100_000,
                cache_creation_tokens=0,cache_read_tokens=100_000,cost_usd=None,project='',agent_id='codex',
            ))
            astra_short=tt_cost.calculate_cost(UsageEntry(
                timestamp=now,session_id='',message_id='',request_id='',
                model='gpt-6.2-astra',input_tokens=100_000,output_tokens=100_000,
                cache_creation_tokens=0,cache_read_tokens=100_000,cost_usd=None,project='',agent_id='codex',
            ))
            long_seg=UsageSegment(
                timestamp=now,input_tokens=300_000,output_tokens=100_000,
                cache_creation_tokens=0,cache_read_tokens=100_000,
            )
            sol_long=tt_cost.calculate_cost(UsageEntry(
                timestamp=now,session_id='',message_id='',request_id='',
                model='gpt-6.2-sol',input_tokens=300_000,output_tokens=100_000,
                cache_creation_tokens=0,cache_read_tokens=100_000,cost_usd=None,project='',agent_id='codex',
                pricing_segments=(long_seg,),
            ))
            astra_long=tt_cost.calculate_cost(UsageEntry(
                timestamp=now,session_id='',message_id='',request_id='',
                model='gpt-6.2-astra',input_tokens=300_000,output_tokens=100_000,
                cache_creation_tokens=0,cache_read_tokens=100_000,cost_usd=None,project='',agent_id='codex',
                pricing_segments=(long_seg,),
            ))
        self.assertAlmostEqual(sol_short, 0.2 + 1.0 + 0.01, places=6)
        self.assertAlmostEqual(astra_short, 0.8 + 4.0 + 0.04, places=6)
        self.assertAlmostEqual(sol_long, 1.2 + 1.5 + 0.02, places=6)
        self.assertAlmostEqual(astra_long, 4.8 + 6.0 + 0.08, places=6)
        self.assertEqual(stderr_buf.getvalue(), '')

    def test_cold_cache_waits_briefly_for_refresh_while_warm_cache_stays_async(self):
        self.make_codex_config('model_provider="owl"\n[model_providers.owl]\nbase_url="https://owl.bbdao.vip/v1"\nenv_key="WORK_KEY"\n')
        base, key = 'https://owl.bbdao.vip/v1', 'synthetic-cold-key'
        cpath = client.cache_path(base, key)
        payload = {'model': 'gpt-6.2-sol'}

        # 1. Cold cache (missing): waits up to COLD_REFRESH_WAIT_SECONDS and shows quota on the first turn.
        waited = []
        class ColdProcess:
            stdin = io.BytesIO()
            def wait(self, timeout=None):
                waited.append(timeout)
                cpath.write_text(json.dumps({
                    'sampled_at': client.time.time(),
                    'quota': {'source': 'ok', 'status': 'ready', 'windows': [{'minutes': 10080, 'used_percent': 12.5}]},
                }))
                return 0
        with patch.dict(os.environ, {'WORK_KEY': key}), patch.object(client.subprocess, 'Popen', return_value=ColdProcess()):
            output = client.render(payload, 'codex')
        self.assertEqual(waited, [client.COLD_REFRESH_WAIT_SECONDS])
        self.assertIn('12.5%', output)

        # 2. Warm cache (30s <= age < 120s): spawns refresh in background without waiting.
        cpath.write_text(json.dumps({
            'sampled_at': client.time.time() - 60,
            'quota': {'source': 'ok', 'status': 'ready', 'windows': [{'minutes': 10080, 'used_percent': 12.5}]},
        }))
        class WarmProcess:
            stdin = io.BytesIO()
            def wait(self, timeout=None):
                raise AssertionError('warm cache must not block on wait')
        with patch.dict(os.environ, {'WORK_KEY': key}), patch.object(client.subprocess, 'Popen', return_value=WarmProcess()) as spawn:
            output = client.render(payload, 'codex')
        spawn.assert_called_once()
        self.assertIn('12.5%', output)

        # 3. Expired cache (>120s) with refresh timeout: degrades gracefully by omitting quota.
        cpath.write_text(json.dumps({
            'sampled_at': client.time.time() - 180,
            'quota': {'source': 'ok', 'status': 'ready', 'windows': [{'minutes': 10080, 'used_percent': 12.5}]},
        }))
        class SlowProcess:
            stdin = io.BytesIO()
            def wait(self, timeout=None):
                raise client.subprocess.TimeoutExpired(cmd='oktt --refresh', timeout=timeout)
        with patch.dict(os.environ, {'WORK_KEY': key}), patch.object(client.subprocess, 'Popen', return_value=SlowProcess()):
            output = client.render(payload, 'codex')
        self.assertNotIn('Limit:', output)


if __name__ == '__main__': unittest.main()

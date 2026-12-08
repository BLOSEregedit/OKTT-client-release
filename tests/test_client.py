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
        (ROOT / ".tmp").mkdir(exist_ok=True)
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
            self.assertIn('91.0%', client.render(payload, 'codex'))

    def test_codex_owl_rule_ready_overrides_native_and_identity_switches(self):
        self.make_codex_config('model_provider="owl"\n[model_providers.owl]\nbase_url="https://owl.bbdao.vip/v1"\nenv_key="WORK_KEY"\n')
        payload={'model':'model','rate_limits':{'primary':{'used_percent':91}}}
        for key in ('synthetic-one', 'synthetic-two'):
            with patch.dict(os.environ, {'WORK_KEY': key}), patch.object(client,'owl_quota',return_value={'source':'ok','status':'ready','windows':[{'minutes':10080,'used_percent':12.8}]}) as query:
                output=client.render(payload,'codex')
                self.assertIn('12.8%',output)
                self.assertNotIn('91.0%',output)
                query.assert_called_once_with('https://owl.bbdao.vip/v1',key)
        with patch.dict(os.environ, {'WORK_KEY':'synthetic-one'}):
            for quota in ({}, {'source':'ok','status':'unavailable'}, {'source':'upstream','status':'scheduled'}):
                with patch.object(client,'owl_quota',return_value=quota):
                    self.assertNotIn('Limit:', client.render(payload,'codex'))
            with patch.object(client,'owl_quota',return_value={'source':'upstream','status':'ready','windows':[{'minutes':300,'used_percent':24}]}):
                result=client.render(payload,'codex')
                self.assertIn('24.0%',result)
                self.assertNotIn('91.0%',result)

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
            self.assertNotIn('91.0%',output)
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
            self.assertIn('91.0%',client.render(payload,'codex'))
            os.utime(home/'config.toml',(started+2,started+2))
            self.assertNotIn('Limit:',client.render(payload,'codex'))
            self.assertNotIn('Limit:',client.render({**payload,'turn_id':'missing'},'codex'))

    def test_format_and_expired_window(self):
        self.assertEqual(client.windows_text([{'minutes':10080,'used_percent':12.8,'resets_at': 100 + 86400 * 3 + 11 * 3600}],100), '7d █░░░░░░░ 12.8% (3d11h)')
        self.assertEqual(client.windows_text([{'minutes':300,'used_percent':0,'resets_at':99}],100),'')
        self.assertEqual(client.windows_text([{'minutes':300,'used_percent':float('nan')}],100),'')

    def test_dual_pool(self):
        native = client.native_quota({'quota':{'gemini-5h':{'remaining_fraction':1},'3p-weekly':{'remaining_fraction':.75}}})
        lines = client.quota_text(native,100)
        self.assertIn('Gemini 5h',lines[0])
        self.assertIn('Claude 7d',lines[1])
        self.assertIn('25.0%',lines[1])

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
            self.assertIn('20.0%',result.stdout)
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
                    else:self.assertIn(str(pct)+'.0%',output)

    def test_replacement_restores_existing_tt_and_preserves_other_hooks(self):
        for cli in ('codex','claude'):
            with self.subTest(cli=cli), tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory:
                home=Path(directory)/'home';home.mkdir()
                config=home/('hooks.json' if cli=='codex' else 'settings.json')
                old={'hooks':{'Stop':[{'hooks':[{'type':'command','command':'python3 token-tracker/codex-statusline.py'},{'type':'command','command':'business-hook'}]}]}} if cli=='codex' else {'statusLine':{'type':'command','command':'python3 token-tracker/claude-statusline.py'}}
                config.write_text(json.dumps(old))
                prefix=Path(directory)/'installed'
                command=[sys.executable,str(ROOT/'client/install.py'),'--prefix',str(prefix),'--configure',cli,'--config-home',str(home),'--replace-existing']
                result=subprocess.run(command,capture_output=True,text=True)
                self.assertEqual(result.returncode,0,result.stderr)
                if cli=='codex':
                    text=config.read_text()
                    self.assertIn('business-hook',text)
                    self.assertNotIn('token-tracker/codex-statusline.py',text)
                self.assertEqual(subprocess.run(command+['--uninstall'],capture_output=True).returncode,0)
                self.assertEqual(json.loads(config.read_text()),old)

    def test_import_template_has_only_placeholder_key_and_default_usage_config(self):
        from urllib.parse import urlsplit,parse_qs
        import html,re,base64
        with tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory:
            output=Path(directory)/'import.html'
            command=[sys.executable,str(ROOT/'client/import_card.py'),'--app','codex','--model','gpt-5.4','--output',str(output)]
            result=subprocess.run(command,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            link=html.unescape(re.search(r'href="([^"]+)"',output.read_text()).group(1))
            params=parse_qs(urlsplit(link).query)
            self.assertEqual(params['apiKey'],['REPLACE_IN_CC_SWITCH'])
            self.assertEqual(params['usageEnabled'],['true'])
            self.assertNotIn('usageApiKey',params)
            self.assertNotIn('usageBaseUrl',params)
            self.assertEqual(base64.b64decode(params['usageScript'][0]).decode(),(ROOT/'client/cc-switch.js').read_text())

    def test_replaced_tt_retains_base_stats_and_replaces_quota(self):
        import shlex
        with tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as directory:
            home=Path(directory)/'home';home.mkdir()
            renderer=Path(directory)/'codex-statusline.py'
            renderer.write_text('import json; print(json.dumps({"systemMessage":"Project | Total: 100 | Cost: $0.01 | Model: TT\\nLimit: 5h 88% | Ctx 12%"}))')
            old={'hooks':{'Stop':[{'hooks':[{'type':'command','command':shlex.join([sys.executable,str(renderer)])}]}]}}
            (home/'hooks.json').write_text(json.dumps(old))
            prefix=Path(directory)/'installed'
            subprocess.run([sys.executable,str(ROOT/'client/install.py'),'--prefix',str(prefix),'--configure','codex','--config-home',str(home),'--replace-existing'],check=True,capture_output=True)
            payload={'model':'mock','rate_limits':{'primary':{'used_percent':20}}}
            result=subprocess.run([sys.executable,str(prefix/'oktt.py'),'--cli','codex'],input=json.dumps(payload),capture_output=True,text=True,env={'PATH':os.environ['PATH']})
            text=json.loads(result.stdout)['systemMessage']
            self.assertIn('Cost: $0.01',text)
            self.assertIn('Total: 100',text)
            self.assertIn('Ctx 12%',text)
            self.assertNotIn('88%',text)
            self.assertIn('20.0%',text)

    def test_claude_and_agy_upstream_uses_current_callback_while_ok_omits_it(self):
        for cli in ('claude','agy'):
            payload={'model':{'display_name':'mock'},'rate_limits':{'five_hour':{'used_percentage':20}}} if cli=='claude' else {'model':{'display_name':'mock'},'quota':{'gemini-5h':{'remaining_fraction':.8}}}
            with self.subTest(cli=cli), patch.object(client,'provider',return_value=('https://owl.bbdao.vip','same-key')):
                with patch.object(client,'owl_quota',return_value={'source':'upstream','status':'scheduled'}):
                    self.assertIn('20.0%',client.render(payload,cli))
                    self.assertNotIn('20.0%',client.render({'model':'mock'},cli))
                with patch.object(client,'owl_quota',return_value={'source':'ok','status':'unavailable'}):
                    self.assertNotIn('20.0%',client.render(payload,cli))
                with patch.object(client,'owl_quota',return_value={'source':'upstream','status':'unauthorized'}):
                    self.assertNotIn('20.0%',client.render(payload,cli))
                with patch.object(client,'owl_quota',return_value={}):
                    self.assertNotIn('20.0%',client.render(payload,cli))
                with patch.object(client,'owl_quota',return_value={'source':'ok','status':'ready','windows':[{'minutes':10080,'used_percent':12.8}]}):
                    rendered=client.render(payload,cli)
                    self.assertIn('12.8%',rendered)
                    self.assertNotIn('20.0%',rendered)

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
            self.assertIn('79.0%',result)
            self.assertNotIn('37.0%',result)
            # Independent queries retain their separately observed snapshot.
            self.assertIn('37.0%',client.quota_text(cached,client.time.time())[0])
            os.utime(home/'config.toml',(started+2,started+2))
            guarded=client.render({'transcript_path':str(transcript),'turn_id':'current'},'codex')
            self.assertIn('37.0%',guarded)
            self.assertNotIn('79.0%',guarded)


if __name__ == '__main__': unittest.main()

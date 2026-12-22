#!/usr/bin/env python3
"""Run Token Tracker commands and synchronize CLI hooks and status lines for OKTT."""
import copy
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from contextlib import contextmanager, nullcontext
from zipimport import zipimporter

try:
    import fcntl
except ImportError:
    fcntl = None
try:
    import msvcrt
except ImportError:
    msvcrt = None


def _is_windows():
    return os.name == 'nt'


def join_command(argv):
    return subprocess.list2cmdline(argv) if _is_windows() else shlex.join(argv)


def write_json(path, data):
    if path.is_symlink():
        raise ValueError('configuration symlink refused')
    fd, temporary = tempfile.mkstemp(prefix='.oktt-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def instance_lock(prefix):
    prefix.parent.mkdir(parents=True, exist_ok=True)
    if not _is_windows() and fcntl is not None:
        fd = os.open(prefix.parent, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)
        return
    lock_path = prefix.parent / '.oktt.lock'
    with open(lock_path, 'a+b') as stream:
        if msvcrt is not None:
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b'0')
                stream.flush()
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            if msvcrt is not None:
                try:
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass


def _sanitize_label(label):
    return ''.join(c for c in str(label) if c.isprintable())[:80]


def _one_settings_paths(home):
    candidates = [
        home / 'Library/Application Support/One/settings.json',
        home / '.config/One/settings.json',
        home / 'AppData/Roaming/One/settings.json',
    ]
    for env_key in ('APPDATA', 'LOCALAPPDATA'):
        val = os.environ.get(env_key)
        if val:
            candidates.append(Path(val).expanduser() / 'One/settings.json')
    unique = []
    seen = set()
    for path in candidates:
        key = os.path.normcase(os.path.abspath(str(path)))
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def _load_one_accounts(home):
    accounts = []
    for settings in _one_settings_paths(home):
        if not settings.exists():
            continue
        value = json.loads(settings.read_text(encoding='utf-8'))
        if not isinstance(value, dict):
            raise ValueError('invalid One settings')
        items = value.get('agent_accounts', [])
        if not isinstance(items, list):
            raise ValueError('invalid One accounts')
        for account in items:
            if isinstance(account, dict):
                accounts.append(account)
    return accounts


def _resolve_claude_config_dir(candidate):
    if not candidate.is_dir():
        return None
    nested = candidate / '.claude'
    if nested.is_dir() and not (candidate / 'settings.json').is_file() and not (candidate / 'CLAUDE.md').exists():
        return nested.resolve()
    return candidate.resolve()


def _resolve_agy_config_dir(candidate):
    if not candidate.is_dir():
        return None
    nested_home = candidate / '.gemini' / 'antigravity-cli'
    if nested_home.is_dir():
        return nested_home.resolve()
    nested_cli = candidate / 'antigravity-cli'
    if nested_cli.is_dir():
        return nested_cli.resolve()
    if candidate.name == 'antigravity-cli' or (candidate / 'settings.json').is_file():
        return candidate.resolve()
    return None


def _iter_isolated_dirs(home, prefixes):
    entries = []
    try:
        items = sorted(home.iterdir())
    except OSError:
        return entries
    for entry in items:
        if any(entry.name.startswith(prefix) for prefix in prefixes) and not entry.is_symlink() and entry.is_dir():
            entries.append((str(entry), entry.name.lstrip('.')))
    return entries


def discover_instances():
    home = Path.home()
    codex_env = os.environ.get('CODEX_HOME') or str(home / '.codex')
    if not Path(codex_env).expanduser().is_absolute():
        raise ValueError('CODEX_HOME must be absolute')
    candidates = [('codex', codex_env, 'Codex')]

    claude_env = os.environ.get('CLAUDE_CONFIG_DIR')
    if claude_env:
        if not Path(claude_env).expanduser().is_absolute():
            raise ValueError('CLAUDE_CONFIG_DIR must be absolute')
        candidates.append(('claude', claude_env, 'Claude'))

    for env_key in ('GEMINI_CLI_HOME', 'ANTIGRAVITY_CLI_HOME'):
        agy_env = os.environ.get(env_key)
        if agy_env:
            if not Path(agy_env).expanduser().is_absolute():
                raise ValueError(f'{env_key} must be absolute')
            candidates.append(('agy', agy_env, 'AGY'))

    kind_map = {
        'codex': 'codex',
        'claude': 'claude',
        'claude-code': 'claude',
        'agy': 'agy',
        'antigravity': 'agy',
        'gemini': 'agy',
    }
    for account in _load_one_accounts(home):
        cli_kind = kind_map.get(str(account.get('agent_kind') or '').lower())
        if not cli_kind:
            continue
        directory = account.get('config_dir')
        if isinstance(directory, str):
            expanded_dir = os.path.expandvars(directory)
            if '%USERPROFILE%' in expanded_dir.upper():
                expanded_dir = expanded_dir.replace('%USERPROFILE%', str(home)).replace('%userprofile%', str(home)).replace('\\', os.sep)
            if Path(expanded_dir).expanduser().is_absolute():
                label = account.get('command_alias') or Path(expanded_dir).name
                candidates.append((cli_kind, expanded_dir, label))

    # The default directories remain discoverable with an environment override.
    candidates.append(('codex', str(home / '.codex'), 'Codex'))
    for directory, label in _iter_isolated_dirs(home, ('.codex-',)):
        candidates.append(('codex', directory, label))

    candidates.append(('claude', str(home / '.claude'), 'Claude'))
    for directory, label in _iter_isolated_dirs(home, ('.claude-',)):
        candidates.append(('claude', directory, label))

    candidates.append(('agy', str(home / '.gemini/antigravity-cli'), 'AGY'))
    for directory, label in _iter_isolated_dirs(home, ('.agy-', '.gemini-')):
        candidates.append(('agy', directory, label))

    resolvers = {
        'codex': lambda p: p.resolve() if p.is_dir() else None,
        'claude': _resolve_claude_config_dir,
        'agy': _resolve_agy_config_dir,
    }
    result = []
    seen = set()
    for cli_kind, directory, label in candidates:
        path = resolvers[cli_kind](Path(directory).expanduser())
        if path is None:
            continue
        key = (cli_kind, os.path.normcase(str(path)))
        if key in seen:
            continue
        seen.add(key)
        result.append((cli_kind, str(path), _sanitize_label(label)))
    return result


def read_hooks(path):
    if path.is_symlink():
        raise ValueError('configuration symlink refused')
    data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
    if not isinstance(data, dict) or not isinstance(data.get('hooks', {}), dict):
        raise ValueError('invalid hooks')
    stops = data.get('hooks', {}).get('Stop', [])
    if not isinstance(stops, list):
        raise ValueError('invalid Stop hooks')
    for group in stops:
        if not isinstance(group, dict) or not isinstance(group.get('hooks'), list):
            raise ValueError('invalid Stop group')
        for handler in group['hooks']:
            if not isinstance(handler, dict) or not isinstance(handler.get('command', ''), str):
                raise ValueError('invalid Stop command')
    return data, stops


def read_settings(path):
    if path.is_symlink():
        raise ValueError('configuration symlink refused')
    data = json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
    if not isinstance(data, dict):
        raise ValueError('invalid settings')
    return data


def statusline_digest(value, exists):
    return hashlib.sha256(json.dumps({'exists': exists, 'value': value}, sort_keys=True).encode()).hexdigest()


def digest(stops):
    return hashlib.sha256(json.dumps(stops, sort_keys=True).encode()).hexdigest()


def restore_tt(stops, removed, exact):
    result = copy.deepcopy(stops)
    for item in removed:
        if exact:
            if item['whole']:
                result.insert(item['index'], {**item['metadata'], 'hooks': [h for _, h in item['handlers']]})
            else:
                group = result[item['index']]
                for index, handler in item['handlers']:
                    group['hooks'].insert(index, handler)
        else:
            existing = [h for g in result for h in g['hooks']]
            handlers = [h for _, h in item['handlers'] if h not in existing]
            if handlers:
                result.append({**item['metadata'], 'hooks': handlers})
    return result


def without_handlers(stops, predicate, unconditional_only=False):
    result = []
    for group in stops:
        if not group['hooks'] or (unconditional_only and group.get('matcher')):
            result.append(group)
            continue
        handlers = [h for h in group['hooks'] if not predicate(h)]
        if handlers:
            result.append({**group, 'hooks': handlers})
    return result


def load_state(prefix):
    path = prefix / 'instances.json'
    if path.is_symlink():
        raise ValueError('instance state symlink refused')
    state = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {'records': {}}
    if not isinstance(state, dict) or not isinstance(state.get('records'), dict):
        raise ValueError('invalid instance state')
    return state


def _sync_codex_instance(prefix, state, directory, label):
    path = Path(directory) / 'hooks.json'
    try:
        data, stops = read_hooks(path)
        record = state['records'].get(directory)
        if record:
            own = record['handler']
            present = any(h == own for g in stops for h in g['hooks'])
            if record.get('disabled'):
                print(f'{label} 已停用，跳过。')
                return 0
            if present:
                if record.get('pending'):
                    record['pending'] = False
                    write_json(prefix / 'instances.json', state)
                return 0
            if not record.get('pending') or digest(stops) != record['previous_hash']:
                record['disabled'] = True
                write_json(prefix / 'instances.json', state)
                print(f'{label} 的 Hook 已更改或移除，跳过。')
                return 0
        else:
            command = join_command([sys.executable, str(prefix / 'oktt.py'), '--cli', 'codex'])
            handler = {'type': 'command', 'command': command, 'timeout': 10}
            if any(h == handler for g in stops for h in g['hooks']):
                return 0
            # An unmanaged OKTT hook must not be duplicated or adopted.
            if any('oktt.py' in h.get('command', '') for g in stops for h in g['hooks']):
                print(f'{label} 已有其他 OKTT 配置，跳过。')
                return 0
            installed = stops + [{'hooks': [handler]}]
            record = {'path': str(path), 'removed': [], 'previous_hash': digest(stops),
                      'previous_exists': 'Stop' in data.get('hooks', {}),
                      'installed_hash': digest(installed), 'handler': handler, 'pending': True}
            state['records'][directory] = record
            # Persist recovery information before touching the agent config.
            write_json(prefix / 'instances.json', state)
        current, current_stops = read_hooks(path)
        if current != data:
            print(f'{label} 配置正在变化，请重跑 oktt。', file=sys.stderr)
            return 1
        current.setdefault('hooks', {})['Stop'] = current_stops + [{'hooks': [record['handler']]}]
        write_json(path, current)
        record['pending'] = False
        write_json(prefix / 'instances.json', state)
        print(f'已启用 {label}。')
    except (OSError, ValueError, KeyError, TypeError):
        print(f'{label} 配置无法处理，请检查配置后重跑 oktt。', file=sys.stderr)
        return 1
    return 0


def _sync_statusline_instance(prefix, state, cli, directory, label):
    record_key = f'{cli}:{directory}'
    path = Path(directory) / 'settings.json'
    try:
        data = read_settings(path)
        record = state['records'].get(record_key)
        if record:
            own = record['installed']
            current_sl = data.get('statusLine')
            present = current_sl == own
            if record.get('disabled'):
                print(f'{label} 已停用，跳过。')
                return 0
            if present:
                if record.get('pending'):
                    record['pending'] = False
                    write_json(prefix / 'instances.json', state)
                return 0
            if not record.get('pending') or statusline_digest(current_sl, 'statusLine' in data) != record['previous_hash']:
                record['disabled'] = True
                write_json(prefix / 'instances.json', state)
                print(f'{label} 的 statusLine 已更改或移除，跳过。')
                return 0
        else:
            command = join_command([sys.executable, str(prefix / 'oktt.py'), '--cli', cli])
            handler = {'type': 'command', 'command': command}
            if 'statusLine' in data:
                existing = data.get('statusLine')
                if existing == handler:
                    return 0
                if isinstance(existing, dict) and 'oktt.py' in str(existing.get('command', '')):
                    print(f'{label} 已有其他 OKTT 配置，跳过。')
                    return 0
                print(f'{label} 已有其他 statusLine 配置，跳过。')
                return 0
            record = {
                'cli': cli,
                'key': 'statusLine',
                'path': str(path),
                'previous_exists': False,
                'previous': None,
                'previous_hash': statusline_digest(None, False),
                'installed': handler,
                'pending': True,
            }
            state['records'][record_key] = record
            # Persist recovery information before touching the agent config.
            write_json(prefix / 'instances.json', state)
        current = read_settings(path)
        if current != data:
            print(f'{label} 配置正在变化，请重跑 oktt。', file=sys.stderr)
            return 1
        current['statusLine'] = record['installed']
        write_json(path, current)
        record['pending'] = False
        write_json(prefix / 'instances.json', state)
        print(f'已启用 {label}。')
    except (OSError, ValueError, KeyError, TypeError):
        print(f'{label} 配置无法处理，请检查配置后重跑 oktt。', file=sys.stderr)
        return 1
    return 0


def sync_instances(prefix, *, enable=False, locked=False):
    prefix = Path(prefix).resolve()
    with nullcontext() if locked else instance_lock(prefix):
        state = load_state(prefix)
        if state.get('enabled') is False:
            if not enable:
                return 0
            state['enabled'] = True
            write_json(prefix / 'instances.json', state)
        discovered = discover_instances()
        if not discovered:
            print('未发现可接入的 Codex、Claude Code 或 AGY 实例。')
            return 0
        for cli_kind, directory, label in discovered:
            if cli_kind == 'codex':
                rc = _sync_codex_instance(prefix, state, directory, label)
            else:
                rc = _sync_statusline_instance(prefix, state, cli_kind, directory, label)
            if rc != 0:
                return rc
        return 0


def _unconfigure_codex_record(prefix, state, record_key, record, keep_disabled):
    path = Path(record['path'])
    present = False
    if path.exists():
        data, stops = read_hooks(path)
        own = record['handler']
        present = any(h == own for g in stops for h in g['hooks'])
        if not present and any(str(prefix / 'oktt.py') in h.get('command', '') for g in stops for h in g['hooks']):
            raise ValueError('owned Hook was modified; restore it before uninstall')
        if present:
            restored = restore_tt(without_handlers(stops, lambda h: h == own),
                                  record['removed'], digest(stops) == record['installed_hash'])
            hooks = data['hooks']
            if restored or record['previous_exists']:
                hooks['Stop'] = restored
            else:
                hooks.pop('Stop', None)
            if not hooks:
                data.pop('hooks', None)
            if keep_disabled:
                record['restoring'] = True
                write_json(prefix / 'instances.json', state)
            write_json(path, data)
    if keep_disabled and not present and not record.get('pending') and not record.get('restoring'):
        record['disabled'] = True
        write_json(prefix / 'instances.json', state)
        return
    del state['records'][record_key]
    write_json(prefix / 'instances.json', state)


def _unconfigure_statusline_record(prefix, state, record_key, record, keep_disabled):
    path = Path(record['path'])
    present = False
    if path.exists():
        data = read_settings(path)
        own = record['installed']
        current = data.get('statusLine')
        present = current == own
        if not present and isinstance(current, dict) and str(prefix / 'oktt.py') in str(current.get('command', '')):
            raise ValueError('owned statusLine was modified; restore it before uninstall')
        if present:
            if record.get('previous_exists'):
                data['statusLine'] = record['previous']
            else:
                data.pop('statusLine', None)
            if keep_disabled:
                record['restoring'] = True
                write_json(prefix / 'instances.json', state)
            write_json(path, data)
    if keep_disabled and not present and not record.get('pending') and not record.get('restoring'):
        record['disabled'] = True
        write_json(prefix / 'instances.json', state)
        return
    del state['records'][record_key]
    write_json(prefix / 'instances.json', state)


def unconfigure_instances(prefix, locked=False, *, keep_disabled=False):
    prefix = Path(prefix).resolve()
    with nullcontext() if locked else instance_lock(prefix):
        state = load_state(prefix)
        for record_key, record in list(state['records'].items()):
            if record.get('key') == 'statusLine' or record.get('cli') in ('claude', 'agy'):
                _unconfigure_statusline_record(prefix, state, record_key, record, keep_disabled)
            else:
                _unconfigure_codex_record(prefix, state, record_key, record, keep_disabled)
        try:
            from agy_models import unconfigure_agy_models
            unconfigure_agy_models(prefix, locked=True)
        except ImportError:
            pass


def show_status(cli, agents):
    from oktt import codex_source, owl_quota, provider, quota_text
    from time import time
    from urllib.parse import urlsplit

    # Keep the upstream report, but select its quota sources by configured
    # account. A CODEX_HOME can contain sessions from several providers.
    original_loaders = cli.RATE_LIMIT_LOADERS
    loaders = original_loaders.copy()
    quota_lines = []
    for agent in agents:
        if agent.id == 'codex':
            source = codex_source({})
            if source['kind'] == 'official':
                loaders['codex'] = lambda: cli.codex.load_rate_limits(provider='openai')
                continue
            base, key = source.get('base', ''), source.get('key', '')
        elif agent.id == 'claude-code':
            base, key = provider('claude')
            try:
                origin = urlsplit(base)
            except ValueError:
                loaders.pop(agent.id, None)
                continue
            if not base or (origin.scheme == 'https' and origin.netloc in
                            ('api.anthropic.com', 'api.anthropic.com:443')):
                continue
        else:
            continue
        loaders.pop(agent.id, None)
        if base and key:
            try:
                lines = quota_text(owl_quota(base, key), time())
                quota_lines.extend(f'{agent.name}  {line}' for line in lines)
            except (OSError, ValueError):
                continue
    cli.RATE_LIMIT_LOADERS = loaders
    try:
        data = cli._build_status_data(agents)
    finally:
        cli.RATE_LIMIT_LOADERS = original_loaders
    if data:
        cli.render_status(**data)
    elif not quota_lines:
        cli.get_console().print(cli.t('no_token_data'), style='yellow')
    for line in quota_lines:
        cli.get_console().print(line, markup=False)


OKTT_VERSION = '1.2.2-tt0.5.9'

COMMAND_GUIDE = f"""OKTT 命令 (v{OKTT_VERSION})
  oktt                 自动接入 Codex、Claude、AGY 实例并显示日报
  oktt daily           查看每日用量和年度热力图
  oktt weekly          按周查看用量
  oktt monthly         按月查看用量
  oktt status          查看今日用量、最近会话和可用额度
  oktt dashboard       同 oktt status
  oktt sessions [N]    查看最近 N 个会话，默认 20 个
  oktt sidebar         打开实时会话侧边栏，按 q 退出
  oktt sidebar --once  打印一次侧边栏快照
  oktt theme           查看当前主题
  oktt agy             从云端同步猫头鹰 AGY 模型与生图触发配置
  oktt agy-img         使用猫头鹰生图（默认 banana3，支持 --model / --ar / --size / --ref）
  oktt cli             检测并升级主流 AI CLI，同步全局规则软链接
  oktt update          检测并从 GitHub 升级 OKTT 客户端
  oktt setup           启用 OKTT 状态栏和实例自动接入
  oktt unsetup         恢复此前的状态栏配置，暂停自动接入
  oktt --version       查看版本
  oktt --help          查看命令和常用参数"""


def run_command(prefix, cli, argv):
    if '--mock' in argv:
        cli._load_local_mock()
        argv = [arg for arg in argv if arg != '--mock']
    args, agent_filter = cli._extract_agent_arg(argv)
    args, theme = cli._extract_theme_arg(args)
    cli._apply_theme_override(theme)
    command, options = (args[0], args[1:]) if args else ('daily', [])
    if command in ('--version', '-v', '-V'):
        print(f'OKTT {OKTT_VERSION} (Token Tracker {cli._get_version()} by stormzhang)')
        print('https://github.com/stormzhang/token-tracker')
        return 0
    if command in ('--help', '-h', 'help'):
        print(COMMAND_GUIDE)
        print("""
常用参数
  --claude / --codex / --kimi   仅查看选定工具的数据，三选一
  --sort FIELD                  按指定字段排序，例如 tokens、cost 或 time
  --asc / --desc                按升序或降序排列
  --theme NAME                  本次使用指定主题

主题示例
  oktt theme list               列出可用主题
  oktt theme preview nord       预览 nord 主题
  oktt theme set nord           将 nord 设为默认主题""")
        return 0
    if command in ('setup', 'unsetup', 'theme'):
        from tt_setup import run_management
        return run_management(prefix, cli, command, options)
    agents = cli._select_agents(agent_filter)
    if command in ('status', 'dashboard'):
        show_status(cli, agents)
    elif command == 'sidebar':
        cli._cmd_sidebar(agents, options)
    else:
        cli._run_report_command(command, options, agents, agent_filter)
    return 0


def main():
    if _is_windows():
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding='utf-8', errors='replace')
            except (AttributeError, OSError):
                pass
    prefix = Path(__file__).resolve().parent
    argv = sys.argv[1:]
    sync_status = 0
    if argv and argv[0] == 'cli':
        try:
            from cli_tools import run_cli_command
            return run_cli_command(argv[1:])
        except (OSError, ValueError) as error:
            print(f'OKTT：{error}', file=sys.stderr)
            return 1
    if argv and argv[0] == 'agy':
        try:
            from agy_models import run_agy_command
            return run_agy_command(prefix, argv[1:])
        except (OSError, ValueError) as error:
            print(f'OKTT：{error}', file=sys.stderr)
            return 1
    if argv and argv[0] == 'agy-img':
        try:
            from agy_image import run_agy_img_command
            return run_agy_img_command(prefix, argv[1:])
        except (OSError, ValueError) as error:
            print(f'OKTT：{error}', file=sys.stderr)
            return 1
    if argv and argv[0] == 'update':
        try:
            from cli_tools import run_oktt_update
            return run_oktt_update(prefix, OKTT_VERSION, argv[1:])
        except (OSError, ValueError) as error:
            print(f'OKTT：{error}', file=sys.stderr)
            return 1
    if not argv:
        try:
            sync_status = sync_instances(prefix)
        except (OSError, ValueError, TypeError):
            print('无法读取实例清单，请检查 One 配置后重跑 oktt。', file=sys.stderr)
            sync_status = 1
    runtime = prefix / 'daily_runtime.zip'
    if not runtime.is_file():
        print('缺少 daily 报表组件，请用新版安装包重新安装。', file=sys.stderr)
        return 1
    try:
        if zipimporter(str(runtime)).find_spec('token_tracker') is None:
            raise ImportError('missing bundled Token Tracker')
        sys.path.insert(0, str(runtime))
        from token_tracker import cli
    except ImportError:
        print('无法加载 daily 报表组件，请用新版安装包重新安装。', file=sys.stderr)
        return 1
    # The upstream entry point also installs TT hooks before rendering reports.
    # Dispatch the same reports here, keeping setup explicit and owned by OKTT.
    try:
        result = run_command(prefix, cli, argv)
    except (OSError, ValueError) as error:
        print(f'OKTT：{error}', file=sys.stderr)
        return 1
    if not argv:
        print()
        print(COMMAND_GUIDE)
    return result or sync_status


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (KeyboardInterrupt, EOFError):
        print('\n已取消。', file=sys.stderr)
        raise SystemExit(130)

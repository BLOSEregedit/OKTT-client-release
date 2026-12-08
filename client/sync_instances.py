#!/usr/bin/env python3
"""Run Token Tracker commands and synchronize Codex hooks for OKTT."""
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile
from contextlib import contextmanager, nullcontext
from zipimport import zipimporter


def write_json(path, data):
    if path.is_symlink():
        raise ValueError('configuration symlink refused')
    fd, temporary = tempfile.mkstemp(prefix='.oktt-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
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
    fd = os.open(prefix.parent, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def discover_instances():
    home = Path.home()
    selected = os.environ.get('CODEX_HOME') or str(home / '.codex')
    if not Path(selected).expanduser().is_absolute():
        raise ValueError('CODEX_HOME must be absolute')
    candidates = [(selected, 'Codex')]
    settings = home / 'Library/Application Support/One/settings.json'
    if settings.exists():
        value = json.loads(settings.read_text())
        if not isinstance(value, dict):
            raise ValueError('invalid One settings')
        accounts = value.get('agent_accounts', [])
        if not isinstance(accounts, list):
            raise ValueError('invalid One accounts')
        for account in accounts:
            if not isinstance(account, dict) or account.get('agent_kind') != 'codex':
                continue
            directory = account.get('config_dir')
            if isinstance(directory, str) and Path(directory).expanduser().is_absolute():
                label = account.get('command_alias') or Path(directory).name
                candidates.append((directory, label))
    # The default directory remains discoverable with an environment override.
    candidates.append((str(home / '.codex'), 'Codex'))
    result = {}
    for directory, label in candidates:
        path = Path(directory).expanduser().resolve()
        if path.is_dir():
            result[str(path)] = ''.join(c for c in str(label) if c.isprintable())[:80]
    return result


def read_hooks(path):
    if path.is_symlink():
        raise ValueError('configuration symlink refused')
    data = json.loads(path.read_text()) if path.exists() else {}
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


def is_tt(handler):
    try:
        words = shlex.split(handler.get('command', ''))
    except ValueError:
        return False
    script = Path.home() / '.config/token-tracker/codex-statusline.py'
    return (len(words) == 2 and Path(words[0]).name.startswith('python')
            and Path(words[1]).expanduser() == script
            and not any(c in handler.get('command', '') for c in (';', '|', '&', '$', '`', '\n')))


def digest(stops):
    return hashlib.sha256(json.dumps(stops, sort_keys=True).encode()).hexdigest()


def removed_tt(stops):
    removed = []
    for index, group in enumerate(stops):
        if group.get('matcher'):
            continue
        handlers = [(i, h) for i, h in enumerate(group['hooks']) if is_tt(h)]
        if handlers:
            removed.append({'index': index, 'metadata': {k: v for k, v in group.items() if k != 'hooks'},
                            'handlers': handlers, 'whole': len(handlers) == len(group['hooks'])})
    return removed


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
    state = json.loads(path.read_text()) if path.exists() else {'records': {}}
    if not isinstance(state, dict) or not isinstance(state.get('records'), dict):
        raise ValueError('invalid instance state')
    return state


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
            print('未发现 Codex 实例。')
            return 0
        for directory, label in discovered.items():
            path = Path(directory) / 'hooks.json'
            try:
                data, stops = read_hooks(path)
                record = state['records'].get(directory)
                if record:
                    own = record['handler']
                    present = any(h == own for g in stops for h in g['hooks'])
                    if record.get('disabled'):
                        print(f'{label} 已停用，跳过。')
                        continue
                    if present:
                        if record.get('pending'):
                            record['pending'] = False
                            write_json(prefix / 'instances.json', state)
                        continue
                    if not record.get('pending') or digest(stops) != record['previous_hash']:
                        record['disabled'] = True
                        write_json(prefix / 'instances.json', state)
                        print(f'{label} 的 Hook 已更改或移除，跳过。')
                        continue
                else:
                    command = shlex.join([sys.executable, str(prefix / 'oktt.py'), '--cli', 'codex'])
                    handler = {'type': 'command', 'command': command, 'timeout': 10}
                    # An unmanaged OKTT hook must not be duplicated or adopted.
                    if any('oktt.py' in h.get('command', '') for g in stops for h in g['hooks']):
                        print(f'{label} 已有其他 OKTT 配置，跳过。')
                        continue
                    installed = without_handlers(stops, is_tt, unconditional_only=True) + [{'hooks': [handler]}]
                    removed = removed_tt(stops)
                    record = {'path': str(path), 'removed': removed, 'previous_hash': digest(stops),
                              'previous_exists': 'Stop' in data.get('hooks', {}),
                              'installed_hash': digest(installed), 'handler': handler, 'pending': True}
                    if removed:
                        record['tt_command'] = removed[0]['handlers'][0][1]['command']
                    state['records'][directory] = record
                    # Persist recovery information before touching the agent config.
                    write_json(prefix / 'instances.json', state)
                current, current_stops = read_hooks(path)
                if current != data:
                    print(f'{label} 配置正在变化，请重跑 oktt。', file=sys.stderr)
                    return 1
                current.setdefault('hooks', {})['Stop'] = without_handlers(
                    current_stops, is_tt, unconditional_only=True) + [{'hooks': [record['handler']]}]
                write_json(path, current)
                record['pending'] = False
                write_json(prefix / 'instances.json', state)
                print(f'已启用 {label}。')
            except (OSError, ValueError, KeyError, TypeError):
                print(f'{label} 配置无法处理，请检查配置后重跑 oktt。', file=sys.stderr)
                return 1
        return 0


def unconfigure_instances(prefix, locked=False, *, keep_disabled=False):
    prefix = Path(prefix).resolve()
    with nullcontext() if locked else instance_lock(prefix):
        state = load_state(prefix)
        for directory, record in list(state['records'].items()):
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
                continue
            del state['records'][directory]
            write_json(prefix / 'instances.json', state)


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


COMMAND_GUIDE = """OKTT 命令
  oktt                 接入 One 新增的 Codex 实例，显示日报和命令清单
  oktt daily           查看每日用量和年度热力图
  oktt weekly          按周查看用量
  oktt monthly         按月查看用量
  oktt status          查看今日用量、最近会话和可用额度
  oktt dashboard       同 oktt status
  oktt sessions [N]    查看最近 N 个会话，默认 20 个
  oktt sidebar         打开实时会话侧边栏，按 q 退出
  oktt sidebar --once  打印一次侧边栏快照
  oktt theme           查看当前主题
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
        print(f'OKTT 0.5.9.post1 (Token Tracker {cli._get_version()} by stormzhang)')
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
    prefix = Path(__file__).resolve().parent
    argv = sys.argv[1:]
    sync_status = 0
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
    raise SystemExit(main())

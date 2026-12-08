"""OKTT configuration commands and upstream theme controls."""
import json
from pathlib import Path

from sync_instances import (
    instance_lock, load_state, sync_instances, unconfigure_instances, write_json,
)


def configuration_value(record):
    path = Path(record['path'])
    value = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(value, dict):
        raise ValueError('invalid CLI configuration')
    container = value.get('hooks', {}) if record['key'] == 'Stop' else value
    if not isinstance(container, dict):
        raise ValueError('invalid CLI configuration')
    return container.get(record['key'])


def restore_explicit(prefix, manifest):
    record = manifest.get('configuration')
    if not record or record.get('active') is False:
        return
    from install import unconfigure
    expected = record.get('previous') if record.get('previous_exists') else None
    if configuration_value(record) != expected:
        unconfigure(record)
    record['active'] = False
    write_json(prefix / 'manifest.json', manifest)


def enable_explicit(prefix, manifest):
    record = manifest.get('configuration')
    if not record or record.get('active') is not False:
        return
    expected = record.get('previous') if record.get('previous_exists') else None
    current = configuration_value(record)
    if current == record['installed']:
        record['active'] = True
        write_json(prefix / 'manifest.json', manifest)
        return
    if current != expected:
        raise ValueError('原状态栏配置已更改，请先核对后重新配置。')
    path = Path(record['path'])
    value = json.loads(path.read_text()) if path.exists() else {}
    container = value.setdefault('hooks', {}) if record['key'] == 'Stop' else value
    container[record['key']] = record['installed']
    write_json(path, value)
    record['active'] = True
    write_json(prefix / 'manifest.json', manifest)


def run_management(prefix, cli, command, args):
    """Handle setup/unsetup and theme without invoking upstream Hook mutation."""
    prefix = Path(prefix).resolve()
    if command == 'theme':
        name = None
        if args and args[0] in cli.themes.THEMES:
            name = args[0]
        elif len(args) >= 2 and args[0] == 'set':
            name = args[1]
        if name is None:
            cli.cmd_theme(args)
            return 0
        if name not in cli.themes.THEMES:
            raise ValueError(cli.t('theme_unknown', name=name))
        cli.config.save_theme(name)
        cli.theme.set_active_theme(name)
        cli.get_console().print(cli.t('theme_set_ok', name=name))
        if cli.config.resolve_theme() != name:
            cli.get_console().print(cli.t('theme_env_override'))
        return 0
    if args:
        raise ValueError(f'{command} 不接受额外参数。')
    with instance_lock(prefix):
        manifest = json.loads((prefix / 'manifest.json').read_text())
        if command == 'unsetup':
            state = load_state(prefix)
            state['enabled'] = False
            write_json(prefix / 'instances.json', state)
            unconfigure_instances(prefix, locked=True, keep_disabled=True)
            restore_explicit(prefix, manifest)
            print('已停用 OKTT 状态栏并恢复此前配置。')
            return 0
        if command != 'setup':
            raise ValueError('未知配置命令。')
        enable_explicit(prefix, manifest)
        return sync_instances(prefix, enable=True, locked=True)

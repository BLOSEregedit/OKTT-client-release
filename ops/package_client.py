#!/usr/bin/env python3
"""Build a deterministic OKTT client ZIP from the public source tree."""
import argparse
import hashlib
from pathlib import Path
import zipfile


ROOT = Path(__file__).resolve().parents[1]
FILES = (
    'LICENSE', 'THIRD_PARTY_NOTICES.md',
    'client/README.md', 'client/__main__.py', 'client/install.py',
    'client/oktt.py', 'client/sync_instances.py', 'client/cc-switch.js',
    'client/import_card.py', 'client/daily_runtime.zip', 'client/tt_setup.py',
    'client/cli_tools.py', 'client/agy_models.py', 'client/agy_image.py',
)


def build(output):
    entries = {}
    for name in FILES:
        path = ROOT / name
        if path.is_symlink() or not path.is_file():
            raise ValueError('Missing regular release input: ' + name)
        data = path.read_bytes()
        if not data:
            raise ValueError('Empty release input: ' + name)
        entries[name] = data
    output.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive_name = '__main__.py' if name == 'client/__main__.py' else name
            info = zipfile.ZipInfo(archive_name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    return hashlib.sha256(output.read_bytes()).hexdigest()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'dist/oktt-client.zip')
    args = parser.parse_args()
    print(build(args.output) + '  ' + args.output.name)

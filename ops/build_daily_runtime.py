#!/usr/bin/env python3
"""Build the pinned, offline TT 0.5.9 daily runtime from official PyPI wheels."""
import argparse
import hashlib
import io
from pathlib import Path
import subprocess
import zipfile


# Official wheel URLs and SHA-256 values from each version's PyPI JSON metadata.
WHEELS = (
    (
        'linkify_it_py', '2.2.0',
        'https://files.pythonhosted.org/packages/13/d4/1152d1c7ab42d8b908be64fd200ddc870dc9d4925e951198702084aa1a7d/linkify_it_py-2.2.0-py3-none-any.whl',
        '3adc40eb5af300b2605fcfdb968c24e1d780a90f1f2221af7c15e5111e94d443',
    ),
    (
        'markdown_it_py', '4.3.0',
        'https://files.pythonhosted.org/packages/c9/31/5f0ac2f1a1c67423c995c731a11cd4ad05d081a2be969d74f868bdb9cc70/markdown_it_py-4.3.0-py3-none-any.whl',
        '7aa1511a46c39138de78d9eba92ce47e63124d8003fc98b3a351909e04239efa',
    ),
    (
        'mdit_py_plugins', '0.7.0',
        'https://files.pythonhosted.org/packages/4d/d3/d07e61326f150944ead0da9d0b39fb20d7fa367bbc951b10fca6bb1c7382/mdit_py_plugins-0.7.0-py3-none-any.whl',
        '7f8e30403f3dd8bfe3afcdcbc6e61066d3f2e714167507b9c26eb385ec399353',
    ),
    (
        'mdurl', '0.1.2',
        'https://files.pythonhosted.org/packages/b3/38/89ba8ad64ae25be8de66a6d463314cf1eb366222074cfda9ee839c56a4b4/mdurl-0.1.2-py3-none-any.whl',
        '84008a41e51615a49fc9966191ff91509e3c40b939176e643fd50a5c2196b8f8',
    ),
    (
        'platformdirs', '4.14.5',
        'https://files.pythonhosted.org/packages/7c/ae/ecbbbfd0e4343a6a521d49b3c8656fb4643dee2a4f6eaf941cf3280391a8/platformdirs-4.14.5-py3-none-any.whl',
        '8e778c6fa421516f4d3369449f8df3b0e1b72c0e0005fe88e3ec772d0a14e750',
    ),
    (
        'prompt_toolkit', '3.0.53',
        'https://files.pythonhosted.org/packages/54/6f/84908cad2d6aa5144abcf7b42709fe4fdb459bc640ec7ac5786e7693dabc/prompt_toolkit-3.0.53-py3-none-any.whl',
        '01c0891d7f9237d5e339f7d3e42cdae80b7534abb1c7c0e3352efba6231492f2',
    ),
    (
        'pygments', '2.21.0',
        'https://files.pythonhosted.org/packages/71/46/17f022dd3e953bf20a04a028a21ec746d942f8d2af30fa0f124fa0e6a684/pygments-2.21.0-py3-none-any.whl',
        '2363c69b61c4a97c838da3b130dcd6468f4848992b21a82f2a63ec34377137d9',
    ),
    (
        'questionary', '2.1.1',
        'https://files.pythonhosted.org/packages/3c/26/1062c7ec1b053db9e499b4d2d5bc231743201b74051c973dadeac80a8f43/questionary-2.1.1-py3-none-any.whl',
        'a51af13f345f1cdea62347589fbb6df3b290306ab8930713bfae4d475a7d4a59',
    ),
    (
        'rich', '15.0.0',
        'https://files.pythonhosted.org/packages/82/3b/64d4899d73f91ba49a8c18a8ff3f0ea8f1c1d75481760df8c68ef5235bf5/rich-15.0.0-py3-none-any.whl',
        '33bd4ef74232fb73fe9279a257718407f169c09b78a87ad3d296f548e27de0bb',
    ),
    (
        'textual', '8.2.8',
        'https://files.pythonhosted.org/packages/fb/be/35261223d9416a0751cdff1c7b4a6f881387218a12d439fe22fefebc8c04/textual-8.2.8-py3-none-any.whl',
        '267375fd402dc8d981457212efa71f0e3365fd17bba144ba9bb3ed7563cb374a',
    ),
    (
        'token_tracker', '0.5.9',
        'https://files.pythonhosted.org/packages/c1/cd/d3df97e15677d483b14732d27e794fac769daa56a7f6907c42bedb6da071/token_tracker-0.5.9-py3-none-any.whl',
        '904f109767f3abbae6f5ea884edab9b580e5698b3a0158e0ec19acc4858264dd',
    ),
    (
        'typing_extensions', '4.16.0',
        'https://files.pythonhosted.org/packages/49/d3/b8441a820a491ddfc024b0b0cf0393375b75ea13866d9c66727e54c2fc80/typing_extensions-4.16.0-py3-none-any.whl',
        '481caa481374e813c1b176ada14e97f1f67a4539ce9cfeb3f350d78d6370c2e8',
    ),
    (
        'wcwidth', '0.9.4',
        'https://files.pythonhosted.org/packages/6f/0c/309b1813b230d1dbbd6f2c2ab2bb21ef68992358977605d9ef289bbfedcc/wcwidth-0.9.4-py3-none-any.whl',
        '901eace6d2dd25ebb917d0ce5db18e5c537e1504c905cf32f0d006c12098b05d',
    ),
)


def customize_display(path, data):
    replacements = {
        'token_tracker/i18n.py': (
            (b'Tips: tt sessions <N>', b'Tips: oktt sessions <N>', 2),
            ('用法: tt theme '.encode(), '用法: oktt theme '.encode(), 1),
            (b'Usage: tt theme ', b'Usage: oktt theme ', 1),
        ),
        'token_tracker/ui/sidebar.py': (
            ('header.append("✳ tt sidebar",'.encode(),
             'header.append("✳ oktt sidebar",'.encode(), 1),
        ),
        'token_tracker/analyzer/cost.py': (
            (
                b'        # https://developers.openai.com/api/docs/models/gpt-6.1-sol\n',
                (
                    b'        # https://developers.openai.com/api/docs/models/gpt-6.2-astra\n'
                    b'        "gpt-6.2-astra": {\n'
                    b'            **_usd(8, 40, 0.4),\n'
                    b'            "cache_creation_input_token_cost": 10e-6,\n'
                    b'            "input_cost_per_token_above_272k_tokens": 16e-6,\n'
                    b'            "output_cost_per_token_above_272k_tokens": 60e-6,\n'
                    b'            "cache_creation_input_token_cost_above_272k_tokens": 20e-6,\n'
                    b'            "cache_read_input_token_cost_above_272k_tokens": 0.8e-6,\n'
                    b'        },\n'
                    b'        # https://developers.openai.com/api/docs/models/gpt-6.2-sol\n'
                    b'        "gpt-6.2-sol": {\n'
                    b'            **_usd(2, 10, 0.1),\n'
                    b'            "cache_creation_input_token_cost": 2.5e-6,\n'
                    b'            "input_cost_per_token_above_272k_tokens": 4e-6,\n'
                    b'            "output_cost_per_token_above_272k_tokens": 15e-6,\n'
                    b'            "cache_creation_input_token_cost_above_272k_tokens": 5e-6,\n'
                    b'            "cache_read_input_token_cost_above_272k_tokens": 0.2e-6,\n'
                    b'        },\n'
                    b'        # https://developers.openai.com/api/docs/models/gpt-6.1-sol\n'
                ),
                1,
            ),
        ),
    }
    for original, replacement, count in replacements.get(path, ()):
        if data.count(original) != count:
            raise ValueError('upstream display text changed: ' + path)
        data = data.replace(original, replacement)
    return data


def build(output):
    entries = {}
    for name, version, url, checksum in WHEELS:
        payload = subprocess.check_output(['curl', '--fail', '--silent', '--show-error',
                                           '--location', '--proto', '=https',
                                           '--max-time', '60', '--retry', '2', url])
        if hashlib.sha256(payload).hexdigest() != checksum:
            raise ValueError('wheel checksum mismatch: ' + name)
        with zipfile.ZipFile(io.BytesIO(payload)) as wheel:
            names = wheel.namelist()
            if not any('license' in path.lower() or 'copying' in path.lower() for path in names):
                raise ValueError('wheel lacks license: ' + name)
            for path in names:
                if path.endswith('/'):
                    continue
                if path in entries:
                    raise ValueError('duplicate wheel path: ' + path)
                entries[path] = customize_display(path, wheel.read(path))
    with zipfile.ZipFile(output, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        for path, data in sorted(entries.items()):
            member = zipfile.ZipInfo(path, date_time=(1980, 1, 1, 0, 0, 0))
            member.external_attr = 0o100644 << 16
            member.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(member, data)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1] / 'client/daily_runtime.zip')
    args = parser.parse_args()
    build(args.output)

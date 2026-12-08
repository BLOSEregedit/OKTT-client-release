#!/usr/bin/env python3
"""Create a secret-free CC Switch import link with the fixed OKTT usage adapter."""
import argparse
import base64
import html
from pathlib import Path
from urllib.parse import urlencode

from oktt import usage_url


def import_link(app, base, name, model):
    usage_url(base)
    script = Path(__file__).with_name('cc-switch.js').read_text()
    values = {
        'resource': 'provider', 'app': app, 'name': name,
        'endpoint': base, 'homepage': 'https://ok.bbdao.vip',
        'apiKey': 'REPLACE_IN_CC_SWITCH', 'model': model,
        'usageEnabled': 'true', 'usageAutoInterval': '30',
        'usageScript': base64.b64encode(script.encode()).decode(),
    }
    return 'ccswitch://v1/import?' + urlencode(values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--app', choices=('codex','claude','gemini'), required=True)
    parser.add_argument('--base-url', default='https://owl.bbdao.vip')
    parser.add_argument('--name', default='猫头鹰 OKTT')
    parser.add_argument('--model', required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    link = import_link(args.app, args.base_url, args.name, args.model)
    with args.output.open('x', encoding='utf-8') as stream:
        stream.write('<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>导入 OKTT 卡片</title><h1>导入 OKTT 卡片</h1><p>在 CC Switch 的导入确认页填写默认 API Key，再确认导入。用量查询会跟随卡片默认地址和 Key。</p><a href="'+html.escape(link,quote=True)+'">在 CC Switch 中打开</a></html>')


if __name__ == '__main__':
    main()

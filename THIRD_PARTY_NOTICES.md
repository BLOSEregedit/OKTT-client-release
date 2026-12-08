# 第三方软件声明

OKTT 客户端 v0.5.9.post1 基于 stormzhang 的 Token Tracker v0.5.9 定制开发。原作者的版权声明为 `Copyright (c) 2026 stormzhang`。上游 MIT 许可证允许使用、修改和再分发，要求分发副本或实质性部分时保留版权声明与许可声明。[原版 TT](https://github.com/stormzhang/token-tracker) · [v0.5.9 许可原文](https://github.com/stormzhang/token-tracker/blob/v0.5.9/LICENSE)

OKTT 自有改动使用根目录的 [MIT 许可证](LICENSE)。打包工具将下列上游 wheel 文件合并为可离线导入的 `client/daily_runtime.zip`，保留第三方源文件、版权声明、作者名单及许可证。安装后，这些文件也保存在安装目录的 `daily_runtime.zip` 内。

| 组件和版本 | 主要许可证 | 运行库内的原文路径 |
| --- | --- | --- |
| [linkify-it-py](https://pypi.org/project/linkify-it-py/2.2.0/) 2.2.0 | MIT | `linkify_it_py-2.2.0.dist-info/licenses/LICENSE` |
| [markdown-it-py](https://pypi.org/project/markdown-it-py/4.3.0/) 4.3.0 | MIT | `markdown_it_py-4.3.0.dist-info/licenses/LICENSE`、`markdown_it_py-4.3.0.dist-info/licenses/LICENSE.markdown-it` |
| [mdit-py-plugins](https://pypi.org/project/mdit-py-plugins/0.7.0/) 0.7.0 | MIT | `mdit_py_plugins-0.7.0.dist-info/licenses/LICENSE` |
| [mdurl](https://pypi.org/project/mdurl/0.1.2/) 0.1.2 | MIT | `mdurl-0.1.2.dist-info/LICENSE` |
| [platformdirs](https://pypi.org/project/platformdirs/4.14.5/) 4.14.5 | MIT | `platformdirs-4.14.5.dist-info/licenses/LICENSE` |
| [prompt_toolkit](https://pypi.org/project/prompt_toolkit/3.0.53/) 3.0.53 | BSD-3-Clause | `prompt_toolkit-3.0.53.dist-info/licenses/AUTHORS.rst`、`prompt_toolkit-3.0.53.dist-info/licenses/LICENSE` |
| [Pygments](https://pypi.org/project/Pygments/2.21.0/) 2.21.0 | BSD-2-Clause | `pygments-2.21.0.dist-info/licenses/AUTHORS`、`pygments-2.21.0.dist-info/licenses/LICENSE` |
| [questionary](https://pypi.org/project/questionary/2.1.1/) 2.1.1 | MIT | `questionary-2.1.1.dist-info/LICENSE`、`questionary-2.1.1.dist-info/NOTICE` |
| [rich](https://pypi.org/project/rich/15.0.0/) 15.0.0 | MIT | `rich-15.0.0.dist-info/licenses/LICENSE` |
| [textual](https://pypi.org/project/textual/8.2.8/) 8.2.8 | MIT | `textual-8.2.8.dist-info/licenses/LICENSE` |
| [token-tracker](https://pypi.org/project/token-tracker/0.5.9/) 0.5.9 | MIT | `token_tracker-0.5.9.dist-info/licenses/LICENSE` |
| [typing_extensions](https://pypi.org/project/typing_extensions/4.16.0/) 4.16.0 | PSF-2.0，含附加声明 | `typing_extensions-4.16.0.dist-info/licenses/LICENSE` |
| [wcwidth](https://pypi.org/project/wcwidth/0.9.4/) 0.9.4 | MIT，含 Markus Kuhn 附加授权 | `wcwidth-0.9.4.dist-info/licenses/LICENSE` |

mdit-py-plugins 的各插件还保留包内的独立 LICENSE。wcwidth 的许可文件包含 Markus Kuhn 的附加授权；typing_extensions 的许可文件包含 Python 历史和其他组件的附加许可。各组件完整条款以随包原文为准。

OKTT 对内置 TT 的两处用户可见文字做了精确定制。`token_tracker/i18n.py` 中的 sessions 和 theme 命令提示，以及 `token_tracker/ui/sidebar.py` 中的侧边栏标题使用 `oktt` 命令名。其他上游源码、作者署名和版权文本保留，构建脚本按固定片段检查并应用这些替换。

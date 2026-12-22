# OKTT 客户端

OKTT 是基于 **stormzhang 的 Token Tracker（TT）** 开发的独立定制客户端。当前客户端版本为 `v1.2.2-tt0.5.9`，基于上游 `v0.5.9`，单包跨平台支持 macOS、Linux 与 Windows 10/11。安装包内置上游的报表与侧边栏代码，沿用其用量统计、主题和年度热力图。[原版 TT 仓库](https://github.com/stormzhang/token-tracker) · [上游版本源码](https://github.com/stormzhang/token-tracker/tree/v0.5.9) · [PyPI 发行文件](https://pypi.org/project/token-tracker/0.5.9/#files)

OKTT 新增 Codex（含新版真彩支持）、Claude Code 和 AGY 的独立状态栏与额度展示、CC Switch 用量卡片、三端及隔离实例自动接入、`oktt agy` 云端猫头鹰 AGY 扩展模型同步、`oktt agy-img` 猫头鹰零常驻按需生图、`oktt cli` 主流 AI CLI 检测升级与全局规则软链同步，以及 `oktt update` 客户端原地升级。运行 `oktt` 会先自动发现并接入 Codex、Claude Code 和 AGY 新实例，再显示原版 daily；报表沿用当前环境的数据范围。客户端版本号采用 `X.Y.Z-tt<基线版本>` 规则，前半段随 OKTT 自有功能独立演进，后半段绑定实际采用并通过验证的 TT 基线版本。

## 安装与升级

适用于 macOS、Linux 和 Windows 10/11（Windows 建议配合 Windows Terminal），需要 Python 3.11 或更高版本。三端共用同一份 `oktt-client.zip`，在下载目录任选一行运行；装好后升级可直接执行 `oktt update`。[正式发行包和 SHA-256 校验文件](https://github.com/BLOSEregedit/OKTT-client-release/releases/latest)

macOS / Linux（curl）：

```sh
curl -fL -o oktt-client.zip https://github.com/BLOSEregedit/OKTT-client-release/releases/latest/download/oktt-client.zip && python3 oktt-client.zip
```

macOS / Linux（wget）：

```sh
wget -O oktt-client.zip https://github.com/BLOSEregedit/OKTT-client-release/releases/latest/download/oktt-client.zip && python3 oktt-client.zip
```

Windows 10/11（PowerShell）：

```powershell
Invoke-WebRequest -Uri https://github.com/BLOSEregedit/OKTT-client-release/releases/latest/download/oktt-client.zip -OutFile oktt-client.zip; python oktt-client.zip
```

## 使用

安装后在任意目录运行 `oktt`，即可自动为 Codex、Claude Code 和 AGY（含默认、环境变量、One 与 `~/.agy-ok` 等隔离目录）接入 OKTT；已有第三方 `statusLine` 会保留不覆盖。如果终端找不到命令，可以直接运行 `~/.local/bin/oktt`。Codex 提示审阅新 Hook 时，在对应实例中打开 `/hooks` 确认。以后新增实例，再运行一次 `oktt` 即可。

安装包内的 `client/README.md` 包含非默认目录指定、覆盖已有 `statusLine` 和 CC Switch 卡片的使用说明。卸载时运行 `python3 oktt-client.zip --uninstall`。

## 命令

本节对应 `v1.2.2-tt0.5.9` 客户端。将原版命令开头的 `tt` 换成 `oktt` 即可。

| 命令 | 用途 |
| --- | --- |
| `oktt` | 自动接入 Codex、Claude Code 与 AGY 实例，显示 daily 和命令清单 |
| `oktt daily` | 查看每日用量与年度热力图 |
| `oktt status` | 查看今日用量、费用、会话与当前账号额度 |
| `oktt dashboard` | 与 `oktt status` 相同 |
| `oktt weekly` | 查看每周用量 |
| `oktt monthly` | 查看每月用量 |
| `oktt sessions 20` | 查看最近 20 个会话，可替换条数 |
| `oktt sidebar` | 打开实时侧边栏，按 `q` 退出 |
| `oktt sidebar --once` | 打印一帧侧边栏后退出 |
| `oktt theme` | 查看当前主题 |
| `oktt theme list` | 列出可用主题 |
| `oktt theme preview nord` | 预览指定主题 |
| `oktt theme set nord` | 保存指定主题 |
| `oktt agy` | 从云端同步猫头鹰 AGY 扩展模型与生图触发配置（支持 `--check` 预览与 `-y`） |
| `oktt agy-img` | 使用猫头鹰按需生图（默认 `banana3`，支持 `--model` / `--ar` / `--size` / `--ref` / `--list`） |
| `oktt cli` | 检测并按官方脚本升级/安装主流 AI CLI，同步全局规则软链 |
| `oktt update` | 检测并校验 SHA-256 后从 GitHub Releases 原地升级 OKTT |
| `oktt setup` | 启用 OKTT 接入 |
| `oktt unsetup` | 停用 OKTT 接入并恢复此前配置 |
| `oktt --version` | 查看 OKTT 和上游 TT 版本 |
| `oktt --help` | 查看命令及说明，也支持 `oktt -h`、`oktt help` |

直接输入 `oktt`，会在 daily 报表下方显示同一份命令清单。输入 `oktt --help`、`oktt -h` 或 `oktt help` 可单独查看帮助。`oktt daily` 单独显示报表。

显式执行 `oktt status` 等查询命令时，直接显示相应结果。日、周、月和会话统计沿用上游的数据读取、计价与聚合逻辑，支持原版的 `--claude`、`--codex`、`--kimi` 筛选、`--theme NAME` 临时主题，以及报表适用的 `--sort FIELD`、`--asc`、`--desc` 参数。

`oktt status` 和 `oktt dashboard` 保留原版状态面板，并按当前接入配置显示 OKTT 额度。官方直登继续使用原版额度，猫头鹰入口采用成员接口的已完成结果。首次查询或快照缺失时，相应额度可能暂时省略，后台刷新后再次查询即可。

`oktt setup` 启用 Codex、Claude Code 和 AGY 的默认、环境变量、One 登记与隔离目录接入，并恢复本安装显式登记的状态栏配置。`oktt unsetup` 撤销本安装登记的 Hook 和状态栏，恢复此前配置，并暂停后续无参数运行的自动接入。再次执行 `oktt setup` 可重新启用，单独手动停用的实例仍保持停用。完整卸载使用安装包的 `--uninstall`。

主题设置沿用 TT 的主题配置与预览，影响后续报表。`oktt sidebar` 提供原版侧边栏面板；原版 `$tt-sidebar` 分屏技能和交互式安装向导仍属于原版 TT 的可选配置流程，当前 `oktt setup` 提供上述 OKTT 接入操作。指定非默认目录或覆盖已有配置的方法见 [客户端指南](client/README.md)。

## 源码与许可证

客户端源码位于 [client](client/)，定向测试位于 [tests](tests/)，安装包与报表依赖的构建工具位于 [ops](ops/)。

在仓库根目录执行以下命令测试客户端并重建发行包：

```sh
python3 -B -m unittest discover -s tests -v
python3 ops/package_client.py --output dist/oktt-client.zip
```

OKTT 自有代码采用 MIT 许可证。原版 TT 的版权归 stormzhang，随包保留其原始 MIT 许可和版权声明。其他第三方组件按各自许可证分发，完整原文随运行库提供。[OKTT 许可证](LICENSE) · [上游原始许可证](https://github.com/stormzhang/token-tracker/blob/v0.5.9/LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md)

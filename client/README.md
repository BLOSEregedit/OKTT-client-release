# OKTT 客户端

OKTT v1.2.3-tt0.5.9 基于 stormzhang 的 Token Tracker v0.5.9 定制，支持 macOS、Linux 与 Windows 10/11，复用其报表、主题与侧边栏，增加 OKTT 额度展示、Codex／Claude Code／AGY 三端自动接入、`oktt agy` 云端扩展模型同步、`oktt agy-img` 猫头鹰按需生图、CC Switch 卡片、`oktt cli` 工具管理及 `oktt update` 客户端自升级。OKTT 自有代码采用 MIT，随包保留原版 TT 的版权声明和第三方依赖许可。[原版 TT](https://github.com/stormzhang/token-tracker) · [上游 v0.5.9 许可证](https://github.com/stormzhang/token-tracker/blob/v0.5.9/LICENSE)

## 安装与升级

macOS、Linux 和 Windows 10/11 均使用同一份安装包，需要 Python 3.11 或更新版本（Windows 建议配合 Windows Terminal 使用）。拿到安装包后，在文件所在目录运行：

```sh
# macOS / Linux
python3 oktt-client.zip

# Windows (PowerShell / CMD)
python oktt-client.zip
```

升级时可直接运行 `oktt update`，或用新版安装包重跑安装命令。程序装在 `~/.local/share/oktt`，各实例共用一份。终端命令在 macOS／Linux 装在 `~/.local/bin/oktt`，在 Windows 装在 `%USERPROFILE%\.local\bin\oktt.cmd`；若终端找不到 `oktt`，可直接使用该路径，或将对应 `.local/bin` 目录加入 `PATH`。

## 接入新实例并查看 daily 报表

安装后，从任意目录运行：

```sh
oktt
```

命令先扫描 Codex（默认 `~/.codex`、`$CODEX_HOME`、One 账号与 `~/.codex-*`）、Claude Code（默认 `~/.claude`、`$CLAUDE_CONFIG_DIR`、One 账号与 `~/.claude-*`）以及 AGY（`~/.gemini/antigravity-cli`、`$GEMINI_CLI_HOME`／`$ANTIGRAVITY_CLI_HOME`、One 账号与 `~/.agy-*`／`~/.gemini-*`），为尚未配置状态栏的新实例自动接入 OKTT，随后显示 TT 的 daily 用量报表。即使没有新增实例，也会显示报表。Codex 会保留原版 TT、One 和其他业务 Hook；Claude Code 与 AGY 若已存在第三方 `statusLine`，默认跳过不覆盖，同时跳过已接入或已手动移除 OKTT 的实例。Codex 提示审阅时，在对应实例中打开 `/hooks` 确认。

安装包自带 TT 0.5.9 的报表组件，无需另装 TT。daily 沿用原版的主题、统计口径和热力图。Codex 用量来自当前 `CODEX_HOME`（默认 `~/.codex`）；One 的实例清单用于接入 Hook。要单独查看某个 Codex 实例的数据，可以在该实例的环境里运行 `oktt`。

## 命令

原版的报表与侧边栏命令可将 `tt` 替换为 `oktt` 使用。常用入口如下。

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
| `oktt update` | 从 GitHub Releases 比对版本并校验 SHA-256 后原地升级 OKTT |
| `oktt setup` | 启用 OKTT 接入 |
| `oktt unsetup` | 停用 OKTT 接入并恢复此前配置 |
| `oktt --version` | 查看 OKTT 和上游 TT 版本 |
| `oktt --help` | 查看命令及说明，也支持 `oktt -h`、`oktt help` |

直接输入 `oktt`，会在 daily 报表下方显示同一份命令清单。输入 `oktt --help`、`oktt -h` 或 `oktt help` 可单独查看帮助。`oktt daily` 单独显示报表。

显式执行 `oktt status` 等查询命令时，直接显示相应结果。日、周、月和会话统计沿用上游的数据读取、计价与聚合逻辑，支持原版的 `--claude`、`--codex`、`--kimi` 筛选、`--theme NAME` 临时主题，以及报表适用的 `--sort FIELD`、`--asc`、`--desc` 参数。

`oktt status` 和 `oktt dashboard` 保留原版状态面板，并按当前接入配置显示 OKTT 额度。官方直登继续使用原版额度，猫头鹰入口采用成员接口的已完成结果。首次查询或快照缺失时，相应额度可能暂时省略，后台刷新后再次查询即可。

`oktt setup` 启用 Codex、Claude Code 和 AGY 的默认、环境变量、One 登记与隔离实例目录接入，并恢复本安装显式登记的状态栏配置。`oktt unsetup` 撤销本安装登记的 Hook 和状态栏，恢复此前配置，并暂停后续无参数运行的自动接入。再次执行 `oktt setup` 可重新启用，单独手动停用的实例仍保持停用。完整卸载使用安装包的 `--uninstall`。

`oktt agy` 从云端 `https://ok.bbdao.vip/oktt/agy-models.json` 获取猫头鹰 AGY 扩展模型清单，扫描本机 AGY 实例并严格仅处理 `modelProvider` 为 `"gemini"` 且明确指向猫头鹰地址（`owl.bbdao.vip` / `ok.bbdao.vip`）的实例，绝不触碰 Google OAuth 直登或其他地址的实例，也不读取任何 API Key。展示变更预览并经确认后原子写入 `customModelsConfig.customModels` 并在该猫头鹰实例目录内自动写入 `skills/oktt-agy-img/SKILL.md`（不污染全局目录），完整保留用户手写项，并在 `oktt unsetup` 或卸载时自动回滚托管项。

`oktt agy-img` 为零常驻进程、随用随开、用完即退的猫头鹰生图命令：默认采用云端最新生图模型（当前为 `gemini-nano-banana-3`），通过本地热缓存瞬时发起生成并在后台静默刷新云端模型清单；支持通过 `--model` 按别名（如 `banana3`、`flash-image`）或完整模型 ID 切换模型，支持 `--ar` 宽高比、`--size` 分辨率（`1K`/`2K`/`4K`）及 `--ref` 多参考图改图。运行期仅读取当前猫头鹰会话环境变量中的 `GOOGLE_GEMINI_BASE_URL`（严格校验猫头鹰域名白名单）与 `GEMINI_API_KEY`，不落盘明文凭据。

`oktt cli` 并发检测 `claude`、`codex`、`antigravity`（`agy`）、`grok`、`kimi`、`minimax`（`mcode`）、`qoder`、`trae`（`traecli`）的本地与官方最新版本，列出可升级和未安装项供选择：已安装走各自官方升级命令，若检测到桌面端托管 `codex` 则先备份包装脚本并切换为官方独立 CLI；若用户目录下的工具自更新失败或暂存未立即生效（如 `kimi upgrade`），自动回退到带原目录环境变量的官方脚本（macOS／Linux 走 `curl`，Windows 走 PowerShell `.ps1`）升级并复检；未安装按平台走官方安装脚本；最后按事务备份方式将全部默认及隔离 CLI 目录的规则文件同步至 `~/.agents/AGENTS.md`（Kimi Code 原生直读不建链接；Windows 无软链权限时自动降级为 NTFS 硬链接或复制），校验有效后自动删除本次临时备份。

`oktt update` 直接检测 `OKTT-client-release` 最新发布版本（支持 `--check` 仅检测与 `-y` 自动确认），核对 `SHA256SUMS` 一致后调用官方安装包原地升级，保留已有 `instances.json` 与三端配置记录。

主题设置沿用 TT 的主题配置与预览，影响后续报表。`oktt sidebar` 提供原版侧边栏面板；原版 `$tt-sidebar` 分屏技能和交互式安装向导仍属于原版 TT 的可选配置流程，当前 `oktt setup` 提供上述 OKTT 接入操作。如需单独指定非默认目录或覆盖已有 `statusLine`，见下文手动配置说明。

## 源码安装与手动配置

在仓库根目录也可以安装或升级默认客户端：

```sh
python3 client/install.py
```

Claude 和 AGY 状态栏命令分别使用 `python3 ~/.local/share/oktt/oktt.py --cli claude` 和 `python3 ~/.local/share/oktt/oktt.py --cli agy`。如需为指定目录手动或覆盖配置，无论是否已安装 OKTT，均可运行 `python3 ~/.local/share/oktt/install.py --configure claude --config-home <配置目录>`（也可换为 `--configure agy`、`--configure codex`，或通过源码 `python3 client/install.py`／`--prefix <目录>` 执行）。已有 Stop Hook 或 statusLine 时默认拒绝接管；显式追加 `--replace-existing` 可接管并记录原值。Codex 会保留原有 TT 和其他业务 Stop Hook，两个产品独立并存显示。原设置保存在权限为 600 的本地安装清单，卸载时逐项恢复原字段并保留其他设置。

Codex Stop Hook 使用 `python3 ~/.local/share/oktt/oktt.py --cli codex`。OKTT 基于随包内置的 TT 运行时独立渲染项目、Git、Total、Cost、Model、上下文与 OKTT 额度，不依赖也不调用外部 TT 脚本。Codex 新增 Hook 首次启动后需要在 `/hooks` 中审阅并信任该确切命令，CLI 自身的信任确认无法由安装器跳过。

```sh
python3 client/install.py --uninstall
```

使用安装包的用户可运行 `python3 oktt-client.zip --uninstall`。卸载检查安装清单、撤销登记的配置，并移除本次安装的命令。自定义 `--prefix` 仍要求新目录。

Codex 从当前 `CODEX_HOME/config.toml` 读取默认 `model_provider`，支持文件中选定的 `profile`。猫头鹰 provider 使用自己的 `base_url` 和 `env_key` 或 `experimental_bearer_token`（与 `env_key`、`requires_openai_auth=true` 互斥，且允许不冲突鉴权头的 `http_headers`／`env_http_headers`）；声明 `requires_openai_auth=true` 的 API Key 模式可读取 `OPENAI_API_KEY` 或该配置目录的 `auth.json`。标准 OpenAI provider 的 `openai_base_url`／`OPENAI_BASE_URL` 指向猫头鹰时也按同一规则识别。不会遍历其他 provider 的凭据。Claude 使用 `ANTHROPIC_BASE_URL` 和 `ANTHROPIC_AUTH_TOKEN` 或 `ANTHROPIC_API_KEY`。AGY 使用 `GOOGLE_GEMINI_BASE_URL` 和 `GEMINI_API_KEY`。只向 HTTPS 的 `owl.bbdao.vip` 或 `ok.bbdao.vip` 请求默认地址下的 `/v1/usage`，不跟随重定向。

猫头鹰路径以成员接口返回为准。`ready` 直接采用该接口窗口，包括已获准的固定上游快照；无授权或无快照时省略额度。只有接口明确为 `source=upstream`、`status=scheduled`，且 Codex 指定本轮、会话 provider 与当前配置一致、配置及凭据文件未晚于本轮开始时，才采用本轮原生额度。官方 OpenAI 直登继续显示本轮原生额度。

查询只解析落盘默认配置，不解析命令行临时 `-c`／`--profile` 覆盖。会话 provider 与文件选择不符时省略额度。同名 provider 的临时地址覆盖无法从 Hook 输入确认，使用这种接入方式须先将默认接入配置落盘。命令鉴权、OAuth 和密钥链凭据不用于猫头鹰查询。未知 provider、缺失 Key 和登录方式变化时省略相应额度。无法确认选定身份时不会回退读取其他身份的 Key。后台只请求已确认的猫头鹰 HTTPS 地址，原始 Key 经子进程 stdin 传递，不进入命令参数、缓存或日志。

猫头鹰入口按地址和 Key 的摘要隔离缓存。30 秒内直接读取缓存；30--120 秒内立即返回已有缓存并在后台异步刷新；无缓存或超过 120 秒过期时最多同步等待 2.5 秒完成首轮刷新，超时或失败则安全省略额度。官方入口只读当前回调或 Codex 指定 turn_id 的会话文件。CC Switch 导入卡片可使用同目录 `cc-switch.js`，地址和凭据取当前卡片默认值。

上游模式下，身份和本轮归属已核验的模型响应额度优先于独立查询快照。独立查询仍使用自己的最近快照。后台规则和快照在客户端缓存刷新后生效，断网或已落盘的旧显示无法追溯改写。

真实 Codex Stop、Claude 与 AGY statusLine 已在隔离 HOME 触发验证。猫头鹰成员接口和双池状态已经过 staging 响应联调。CC Switch 的最终导入确认仍需在目标客户端验收。


## CC Switch 导入与已有卡迁移

```sh
python3 client/import_card.py --app codex --model gpt-5.4 --output import-oktt.html
open import-oktt.html
```

模板使用占位 Key。打开 CC Switch 的导入确认框后填写该卡默认 Key，确认导入即可。真实 Key 不进入生成文件或深链接。脚本不设置单独的 usageApiKey 或 usageBaseUrl。

已有卡可保留默认地址与 Key，在 CC Switch 的「配置用量查询」中启用自定义脚本，粘贴 `client/cc-switch.js` 并测试保存。若旧卡还设置过独立查询地址或查询 Key，请在卡片中清空这两个覆盖项。迁移只涉及用量配置，实际默认地址、Key、模型不需要重复填写。本工具不直接修改 CC Switch 数据库。

导入字段已对照 CC Switch v4.0.47 的 [parser.rs](https://github.com/farion1231/cc-switch/blob/v4.0.47/src-tauri/src/deeplink/parser.rs) 和 [provider.rs](https://github.com/farion1231/cc-switch/blob/v4.0.47/src-tauri/src/deeplink/provider.rs)。

配置格式已核对 Codex 官方 [config.schema.json](https://github.com/openai/codex/blob/main/codex-rs/core/config.schema.json) 的 `model_provider`、`profile`、`ModelProviderInfo.env_key/base_url`，及 [AuthDotJson](https://github.com/openai/codex/blob/main/codex-rs/login/src/auth/storage.rs) 的 `OPENAI_API_KEY`、`auth_mode` 和 `tokens`。配置来源与本轮身份无法关联时，原生上游回退会被省略。

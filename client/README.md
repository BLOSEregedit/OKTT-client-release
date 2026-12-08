# OKTT 客户端

本版基于 stormzhang 的 Token Tracker v0.5.9 定制，复用其 daily 报表，为 OKTT 增加额度状态栏、One 实例接入及 CC Switch 卡片适配。OKTT 自有代码采用 MIT；原版 TT 的 MIT 版权声明和第三方依赖许可随包保留。[原版 TT](https://github.com/stormzhang/token-tracker) · [上游 v0.5.9 许可证](https://github.com/stormzhang/token-tracker/blob/v0.5.9/LICENSE)

## 安装与升级

macOS 和 Linux 需要 Python 3.11 或更新版本。拿到本版客户端安装包后，在文件所在目录运行：

```sh
python3 oktt-client.zip
```

升级时用新版安装包重跑同一命令。程序装在 `~/.local/share/oktt`，各实例共用一份。终端命令装在 `~/.local/bin/oktt`；若 shell 找不到 `oktt`，可直接使用此路径，或将 `~/.local/bin` 加入 `PATH`。

## 接入新实例并查看 daily 报表

安装后，从任意目录运行：

```sh
oktt
```

命令先检查默认 Codex 目录、当前的 `CODEX_HOME` 和 One 登记的 Codex 实例，给新实例接入 OKTT，随后显示 TT 的 daily 用量报表。即使没有新增实例，也会显示报表。程序保留 One 和其他业务 Hook，跳过已接入或已手动移除 OKTT Hook 的实例。Codex 提示审阅时，在对应实例中打开 `/hooks` 确认。

安装包自带 TT 0.5.9 的报表组件，无需另装 TT。daily 沿用原版的主题、统计口径和热力图。Codex 用量来自当前 `CODEX_HOME`（默认 `~/.codex`）；One 的实例清单用于接入 Hook。要单独查看某个 Codex 实例的数据，可以在该实例的环境里运行 `oktt`。

## 源码安装与手动配置

在仓库根目录也可以安装或升级默认客户端：

```sh
python3 client/install.py
```

Claude 和 AGY 状态栏命令分别使用 `python3 ~/.local/share/oktt/oktt.py --cli claude` 和 `python3 ~/.local/share/oktt/oktt.py --cli agy`。显式安装并配置时，使用 `python3 client/install.py --prefix <新目录> --configure codex --config-home <Codex 配置目录>`。Claude 和 AGY 分别替换为 `--configure claude`、`--configure agy` 并指定对应配置目录。已有 Stop Hook 或 statusLine 时默认拒绝接管。显式追加 `--replace-existing` 可接管现有 TT 状态栏；Codex 会保留其他业务 Stop Hook。原设置保存在权限为 600 的本地安装清单，卸载时恢复原字段。卸载会撤销本安装登记的配置字段，保留其他设置。

Codex Stop Hook 使用 `python3 ~/.local/share/oktt/oktt.py --cli codex`。安装前保存原状态栏或 Hook 设置，卸载后恢复原命令。显式接管已有 TT 时复用其基础统计与主题输出，额度由 OKTT 替换。原 TT 计算超过 8 秒时回退到模型和上下文基本信息。Codex 新增 Hook 首次启动后需要在 `/hooks` 中审阅并信任该确切命令，CLI 自身的信任确认无法由安装器跳过。

```sh
python3 client/install.py --uninstall
```

使用安装包的用户可运行 `python3 oktt-client.zip --uninstall`。卸载检查安装清单、撤销登记的配置，并移除本次安装的命令。自定义 `--prefix` 仍要求新目录。

Codex 从当前 `CODEX_HOME/config.toml` 读取默认 `model_provider`，支持文件中选定的 `profile`。猫头鹰 provider 使用自己的 `base_url` 和 `env_key`；声明 `requires_openai_auth=true` 的 API Key 模式可读取 `OPENAI_API_KEY` 或该配置目录的 `auth.json`。标准 OpenAI provider 的 `openai_base_url`／`OPENAI_BASE_URL` 指向猫头鹰时也按同一规则识别。不会遍历其他 provider 的凭据。Claude 使用 `ANTHROPIC_BASE_URL` 和 `ANTHROPIC_AUTH_TOKEN` 或 `ANTHROPIC_API_KEY`。AGY 使用 `GOOGLE_GEMINI_BASE_URL` 和 `GEMINI_API_KEY`。只向 HTTPS 的 `owl.bbdao.vip` 或 `ok.bbdao.vip` 请求默认地址下的 `/v1/usage`，不跟随重定向。

猫头鹰路径以成员接口返回为准。`ready` 直接采用该接口窗口，包括已获准的固定上游快照；无授权或无快照时省略额度。只有接口明确为 `source=upstream`、`status=scheduled`，且 Codex 指定本轮、会话 provider 与当前配置一致、配置及凭据文件未晚于本轮开始时，才采用本轮原生额度。官方 OpenAI 直登继续显示本轮原生额度。

查询只解析落盘默认配置，不解析命令行临时 `-c`／`--profile` 覆盖。会话 provider 与文件选择不符时省略额度。同名 provider 的临时地址覆盖无法从 Hook 输入确认，使用这种接入方式须先将默认接入配置落盘。命令鉴权、OAuth 和密钥链凭据不用于猫头鹰查询。未知 provider、缺失 Key 和登录方式变化时省略相应额度。无法确认选定身份时不会回退读取其他身份的 Key。后台只请求已确认的猫头鹰 HTTPS 地址，原始 Key 经子进程 stdin 传递，不进入命令参数、缓存或日志。

猫头鹰入口异步刷新按地址和 Key 的摘要隔离缓存。Hook 读取 120 秒内的已完成结果，后台每 30 秒最多刷新一次，无有效结果时省略额度。官方入口只读当前回调或 Codex 指定 turn_id 的会话文件。CC Switch 导入卡片可使用同目录 `cc-switch.js`，地址和凭据取当前卡片默认值。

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

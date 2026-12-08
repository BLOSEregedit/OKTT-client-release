# OKTT 客户端

OKTT 是基于 **stormzhang 的 Token Tracker（TT）** 开发的独立定制客户端。首版 `v0.5.9` 对应上游 `v0.5.9`。安装包内置上游发行包中的 daily 报表代码，沿用其用量统计、主题和年度热力图。[原版 TT 仓库](https://github.com/stormzhang/token-tracker) · [上游版本源码](https://github.com/stormzhang/token-tracker/tree/v0.5.9) · [PyPI 发行文件](https://pypi.org/project/token-tracker/0.5.9/#files)

OKTT 新增 Codex、Claude Code 和 AGY 的额度展示、CC Switch 用量卡片，以及 One 隔离实例的 Hook 接入。运行 `oktt` 会先处理新增的 Codex 实例，再显示原版 daily；报表沿用当前环境的数据范围。客户端版本号跟随实际引入并验证的 TT 版本。

## 安装与升级

适用于 macOS 和 Linux，需要 Python 3.11 或更高版本。在下载目录任选一行运行，升级时重跑同一行。下载文件名为 `oktt-client.zip`。[正式发行包和 SHA-256 校验文件](https://github.com/BLOSEregedit/OKTT-client-release/releases/latest)

使用 curl：

```sh
curl -fL -o oktt-client.zip https://github.com/BLOSEregedit/OKTT-client-release/releases/latest/download/oktt-client.zip && python3 oktt-client.zip
```

使用 wget：

```sh
wget -O oktt-client.zip https://github.com/BLOSEregedit/OKTT-client-release/releases/latest/download/oktt-client.zip && python3 oktt-client.zip
```

## 使用

安装后在任意目录运行 `oktt`。如果终端找不到命令，可以直接运行 `~/.local/bin/oktt`。Codex 提示审阅新 Hook 时，在对应实例中打开 `/hooks` 确认。以后在 One 新增 Codex 实例，再运行一次 `oktt` 即可。

安装包内的 `client/README.md` 包含 Claude Code、AGY 配置和 CC Switch 卡片的使用说明。卸载时运行 `python3 oktt-client.zip --uninstall`。

## 源码与许可证

客户端源码位于 [client](client/)，定向测试位于 [tests](tests/)，安装包与报表依赖的构建工具位于 [ops](ops/)。

在仓库根目录执行以下命令测试客户端并重建发行包：

```sh
python3 -B -m unittest discover -s tests -v
python3 ops/package_client.py --output dist/oktt-client.zip
```

OKTT 自有代码采用 MIT 许可证。原版 TT 的版权归 stormzhang，随包保留其原始 MIT 许可和版权声明。其他第三方组件按各自许可证分发，完整原文随运行库提供。[OKTT 许可证](LICENSE) · [上游原始许可证](https://github.com/stormzhang/token-tracker/blob/v0.5.9/LICENSE) · [第三方声明](THIRD_PARTY_NOTICES.md)

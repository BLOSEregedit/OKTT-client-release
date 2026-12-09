#!/usr/bin/env python3
"""Check and update AI CLIs using official installers, and link global agent rules."""

from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

from oktt import _ssl_context


SEMVER_RE = re.compile(r"\bv?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?")


@dataclass(frozen=True)
class CliSpec:
    key: str
    name: str
    command: str
    version_kind: str
    update_cmd: tuple[str, ...]
    install_url: str
    install_shell: str
    supports_wget: bool
    manual_url: str
    manual_hint: str


CLI_SPECS = (
    CliSpec(
        key="claude",
        name="Claude Code",
        command="claude",
        version_kind="claude",
        update_cmd=("claude", "update"),
        install_url="https://claude.ai/install.sh",
        install_shell="bash",
        supports_wget=True,
        manual_url="https://claude.ai/install.sh",
        manual_hint="curl -fsSL https://claude.ai/install.sh | bash",
    ),
    CliSpec(
        key="codex",
        name="Codex",
        command="codex",
        version_kind="codex",
        update_cmd=("codex", "update"),
        install_url="https://chatgpt.com/codex/install.sh",
        install_shell="sh",
        supports_wget=False,
        manual_url="https://github.com/openai/codex/releases",
        manual_hint="curl -fsSL https://chatgpt.com/codex/install.sh | sh",
    ),
    CliSpec(
        key="antigravity",
        name="Antigravity",
        command="agy",
        version_kind="antigravity",
        update_cmd=("agy", "update"),
        install_url="https://antigravity.google/cli/install.sh",
        install_shell="bash",
        supports_wget=True,
        manual_url="https://antigravity.google/cli/install.sh",
        manual_hint="curl -fsSL https://antigravity.google/cli/install.sh | bash  # 已安装请运行 agy update",
    ),
    CliSpec(
        key="grok",
        name="Grok",
        command="grok",
        version_kind="grok",
        update_cmd=("grok", "update"),
        install_url="https://x.ai/cli/install.sh",
        install_shell="bash",
        supports_wget=True,
        manual_url="https://x.ai/cli/install.sh",
        manual_hint="curl -fsSL https://x.ai/cli/install.sh | bash",
    ),
    CliSpec(
        key="kimi",
        name="Kimi Code",
        command="kimi",
        version_kind="kimi",
        update_cmd=("kimi", "upgrade"),
        install_url="https://code.kimi.com/kimi-code/install.sh",
        install_shell="bash",
        supports_wget=False,
        manual_url="https://github.com/MoonshotAI/kimi-code",
        manual_hint="curl -fsSL https://code.kimi.com/kimi-code/install.sh | bash",
    ),
    CliSpec(
        key="deepseek",
        name="DeepSeek",
        command="dsh",
        version_kind="deepseek",
        update_cmd=(),
        install_url="",
        install_shell="",
        supports_wget=False,
        manual_url="https://github.com/deepseek-ai/deepseek-harness",
        manual_hint="npm install -g @deepseek-ai/dsh@latest",
    ),
)


@dataclass
class CliStatus:
    spec: CliSpec
    binary: str
    local_version: str
    remote_version: str
    remote_error: str = ""

    @property
    def state(self):
        if not self.binary:
            return "not_installed"
        if not self.remote_version or not self.local_version:
            return "unknown"
        cmp = compare_semver(self.local_version, self.remote_version)
        if cmp is None:
            return "unknown"
        return "up_to_date" if cmp >= 0 else "updatable"


def parse_semver(text):
    match = SEMVER_RE.search(text or "")
    if not match:
        return None
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    pre = match.group(4) or ""
    raw = f"{major}.{minor}.{patch}" + (f"-{pre}" if pre else "")
    pre_parts = []
    for part in pre.split(".") if pre else []:
        pre_parts.append((0, int(part)) if part.isdigit() else (1, part))
    return (major, minor, patch, 1 if not pre else 0, tuple(pre_parts)), raw


def compare_semver(local_text, remote_text):
    local_parsed = parse_semver(local_text)
    remote_parsed = parse_semver(remote_text)
    if not local_parsed or not remote_parsed:
        return None
    a, b = local_parsed[0], remote_parsed[0]
    return -1 if a < b else 1 if a > b else 0


def _search_dirs(home=None):
    base = Path(home or Path.home()).expanduser()
    return (
        base / ".local/bin",
        base / ".kimi-code/bin",
        base / ".dsh/bin",
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        Path("/usr/bin"),
    )


def find_cli_binary(command, home=None):
    found = shutil.which(command)
    if found:
        return found
    for directory in _search_dirs(home):
        candidate = directory / command
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return ""


def detect_local_version(spec, home=None):
    binary = find_cli_binary(spec.command, home=home)
    if not binary:
        return "", ""
    try:
        res = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=4)
        parsed = parse_semver(res.stdout + "\n" + res.stderr)
        return binary, (parsed[1] if parsed else "")
    except (OSError, subprocess.SubprocessError):
        return binary, ""


def _grok_channel(home=None):
    base = Path(home or Path.home()).expanduser() / ".grok"
    settings = base / "user-settings.json"
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(settings.read_text(encoding="utf-8"))
        ch = data.get("channel") if isinstance(data, dict) else None
        if ch in ("stable", "alpha", "enterprise"):
            return ch
    config_toml = base / "config.toml"
    with contextlib.suppress(OSError):
        match = re.search(r'^\s*channel\s*=\s*"([^"]+)"', config_toml.read_text(encoding="utf-8"), re.M)
        if match and match.group(1) in ("stable", "alpha", "enterprise"):
            return match.group(1)
    return "stable"


def _antigravity_platform():
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "amd64"
    if sys.platform == "darwin":
        return f"darwin_{arch}"
    musl = any(Path(f"/lib/libc.musl-{a}.so.1").exists() for a in ("x86_64", "aarch64"))
    return f"linux_{arch}_musl" if musl else f"linux_{arch}"


def _fetch_text(url, timeout=6):
    req = urllib.request.Request(url, headers={"User-Agent": "oktt-cli"})
    try:
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_ssl_context()))
        with opener.open(req, timeout=timeout) as resp:
            return resp.read(131072).decode("utf-8", "replace")
    except (urllib.error.URLError, ssl.SSLError, OSError) as exc:
        if isinstance(exc, urllib.error.HTTPError):
            raise
        curl_bin = find_cli_binary("curl")
        if not curl_bin:
            raise
        res = subprocess.run(
            [curl_bin, "--silent", "--show-error", "--fail", "--location", "--proto", "=https", "--max-time", str(timeout), url],
            capture_output=True, text=True, timeout=timeout + 2,
        )
        if res.returncode != 0:
            raise OSError(res.stderr.strip() or f"curl {res.returncode}")
        return res.stdout


def fetch_remote_version(spec, home=None):
    kind = spec.version_kind
    if kind == "claude":
        parsed = parse_semver(_fetch_text("https://downloads.claude.ai/claude-code-releases/latest"))
        return parsed[1] if parsed else ""
    if kind == "codex":
        data = json.loads(_fetch_text("https://releases.openai.com/codex/channels/latest"))
        parsed = parse_semver(data.get("tag_name", ""))
        return parsed[1] if parsed else ""
    if kind == "antigravity":
        plat = _antigravity_platform()
        data = json.loads(_fetch_text(f"https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests/{plat}.json"))
        parsed = parse_semver(data.get("version", ""))
        return parsed[1] if parsed else ""
    if kind == "grok":
        ch = _grok_channel(home)
        for url in (
            f"https://x.ai/cli/{ch}",
            f"https://storage.googleapis.com/grok-build-public-artifacts/cli/{ch}",
        ):
            with contextlib.suppress(OSError, urllib.error.URLError, ValueError):
                parsed = parse_semver(_fetch_text(url))
                if parsed:
                    return parsed[1]
        raise OSError("failed to resolve grok version")
    if kind == "kimi":
        parsed = parse_semver(_fetch_text("https://code.kimi.com/kimi-code/latest"))
        return parsed[1] if parsed else ""
    if kind == "deepseek":
        data = json.loads(_fetch_text("https://registry.npmjs.org/@deepseek-ai/dsh/latest"))
        parsed = parse_semver(data.get("version", ""))
        return parsed[1] if parsed else ""
    return ""


def check_all_clis(home=None):
    def inspect(spec):
        binary, local_ver = detect_local_version(spec, home=home)
        remote_ver, err = "", ""
        try:
            remote_ver = fetch_remote_version(spec, home=home)
        except Exception as exc:
            err = type(exc).__name__
        return CliStatus(spec=spec, binary=binary, local_version=local_ver, remote_version=remote_ver, remote_error=err)

    with ThreadPoolExecutor(max_workers=len(CLI_SPECS)) as pool:
        return list(pool.map(inspect, CLI_SPECS))


def _curl_install_command():
    if sys.platform == "darwin":
        if shutil.which("brew"):
            return ["brew", "install", "curl"]
        return None
    sudo = ["sudo"] if (hasattr(os, "geteuid") and os.geteuid() != 0 and shutil.which("sudo")) else []
    for mgr, args in (
        ("apt-get", ["sh", "-c", "apt-get update && apt-get install -y curl"]),
        ("dnf", ["dnf", "install", "-y", "curl"]),
        ("yum", ["yum", "install", "-y", "curl"]),
        ("pacman", ["pacman", "-S", "--noconfirm", "curl"]),
        ("apk", ["apk", "add", "--no-cache", "curl"]),
    ):
        if shutil.which(mgr):
            if mgr == "apt-get" and sudo:
                return ["sh", "-c", "sudo apt-get update && sudo apt-get install -y curl"]
            return sudo + args
    return None


def ensure_curl_available(print_fn=print):
    curl_bin = find_cli_binary("curl")
    if curl_bin:
        return curl_bin
    print_fn("未检测到 curl，正在优先安装 curl...")
    cmd = _curl_install_command()
    if not cmd:
        print_fn("✗ 未找到可用的系统包管理器安装 curl，将尝试 wget 或给出官方安装地址。")
        return ""
    print_fn(f"执行: {' '.join(cmd)}")
    try:
        res = subprocess.run(cmd)
    except OSError:
        return ""
    if res.returncode == 0:
        curl_bin = find_cli_binary("curl")
        if curl_bin:
            print_fn(f"✓ curl 已安装 ({curl_bin})")
            return curl_bin
    print_fn("✗ curl 安装未成功。")
    return ""


def _run_official_installer(spec, curl_bin, print_fn=print):
    wget_bin = find_cli_binary("wget") if spec.supports_wget else ""
    downloader = None
    if curl_bin:
        downloader = [curl_bin, "-fsSL", spec.install_url]
    elif wget_bin:
        downloader = [wget_bin, "-qO-", spec.install_url]
    else:
        return False, "缺少 curl" + (" 且该官方脚本需要 curl" if not spec.supports_wget else " 与 wget")
    shell_bin = find_cli_binary(spec.install_shell) or spec.install_shell
    tool_label = Path(downloader[0]).name
    print_fn(f"执行官方安装脚本: {tool_label} -fsSL {spec.install_url} | {spec.install_shell}")
    try:
        dl = subprocess.run(downloader, capture_output=True, text=True, timeout=30)
        if dl.returncode != 0 or not dl.stdout.strip():
            return False, (dl.stderr.strip() or f"{tool_label} 下载脚本失败 (exit {dl.returncode})")
        inst = subprocess.run([shell_bin, "-s"], input=dl.stdout, text=True)
        if inst.returncode != 0:
            return False, f"官方安装脚本返回非零状态 ({inst.returncode})"
        return True, ""
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def _run_official_update(item, print_fn=print):
    cmd = [item.binary, *item.spec.update_cmd[1:]]
    print_fn(f"执行官方更新命令: {' '.join(cmd)}")
    try:
        res = subprocess.run(cmd)
        if res.returncode != 0:
            return False, f"更新命令退出码 {res.returncode}"
        return True, ""
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


def execute_cli_actions(selected_items, home=None, print_fn=print):
    if not selected_items:
        return []
    curl_bin = ensure_curl_available(print_fn=print_fn)
    manual_items = []
    for item in selected_items:
        spec = item.spec
        print_fn(f"\n==> 处理 {spec.name} ({spec.command}) ...")
        if not spec.install_url and not spec.update_cmd:
            print_fn(f"✗ {spec.name} 官方仅提供手动安装方式，请在最后按官方指引处理。")
            manual_items.append(item)
            continue
        if item.binary:
            ok, reason = _run_official_update(item, print_fn=print_fn)
        else:
            ok, reason = _run_official_installer(spec, curl_bin, print_fn=print_fn)
        if not ok:
            print_fn(f"✗ {spec.name} 处理失败：{reason}")
            manual_items.append(item)
            continue
        new_bin, new_ver = detect_local_version(spec, home=home)
        if not new_bin:
            print_fn(f"✗ {spec.name} 完成后未检测到可执行命令")
            manual_items.append(item)
            continue
        if item.remote_version and new_ver:
            cmp = compare_semver(new_ver, item.remote_version)
            if cmp is not None and cmp >= 0:
                print_fn(f"✓ {spec.name} 已更新至 {new_ver}")
            else:
                print_fn(f"! {spec.name} 当前版本为 {new_ver}（官方最新 {item.remote_version}）")
                manual_items.append(item)
        else:
            print_fn(f"✓ {spec.name} 已就绪 ({new_ver or new_bin})")
    return manual_items


def _parse_selection(raw, selectable):
    text = (raw or "").strip().lower()
    if not text or text in ("q", "quit", "n", "no"):
        return []
    count = len(selectable)
    upgrade_opt = str(count + 1)
    both_opt = str(count + 2)
    if text in ("u", "upgrade", upgrade_opt):
        return [i for i, item in enumerate(selectable) if item.state == "updatable"]
    if text in ("a", "all", both_opt):
        return list(range(count))
    chosen = []
    for token in re.split(r"[\s,]+", text):
        if not token.isdigit():
            raise ValueError(f"无效编号: {token}")
        idx = int(token) - 1
        if not (0 <= idx < count):
            raise ValueError(f"编号超出范围: {token}")
        if idx not in chosen:
            chosen.append(idx)
    return chosen


def discover_rule_targets(home=None, environ=None):
    base = Path(home or Path.home()).expanduser()
    env = os.environ if environ is None else environ
    candidates = [
        base / ".gemini/GEMINI.md",
        base / ".agy-ok/GEMINI.md",
        base / ".codex/AGENTS.md",
        base / ".claude/CLAUDE.md",
        base / ".grok/AGENTS.md",
        base / ".config/opencode/AGENTS.md",
        base / ".dsh/AGENTS.md",
    ]
    kind_to_file = {
        "claude": "CLAUDE.md",
        "claude-code": "CLAUDE.md",
        "agy": "GEMINI.md",
        "antigravity": "GEMINI.md",
        "gemini": "GEMINI.md",
        "codex": "AGENTS.md",
        "grok": "AGENTS.md",
        "dsh": "AGENTS.md",
        "deepseek": "AGENTS.md",
        "opencode": "AGENTS.md",
    }
    for settings_path in (
        base / "Library/Application Support/One/settings.json",
        base / ".config/One/settings.json",
    ):
        if not settings_path.is_file():
            continue
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(settings_path.read_text(encoding="utf-8"))
            accounts = data.get("agent_accounts") if isinstance(data, dict) else None
            if isinstance(accounts, list):
                for acc in accounts:
                    if not isinstance(acc, dict):
                        continue
                    kind = str(acc.get("agent_kind") or "").lower()
                    if kind == "kimi":
                        continue
                    fname = kind_to_file.get(kind)
                    cfg_dir = acc.get("config_dir")
                    if fname and isinstance(cfg_dir, str) and cfg_dir:
                        candidates.append(Path(cfg_dir).expanduser() / fname)

    for env_key, fname in (("CODEX_HOME", "AGENTS.md"), ("CLAUDE_CONFIG_DIR", "CLAUDE.md"), ("DSH_HOME", "AGENTS.md")):
        val = env.get(env_key)
        if val:
            candidates.append(Path(val).expanduser() / fname)

    for prefix, fname in (
        (".codex-", "AGENTS.md"),
        (".claude-", "CLAUDE.md"),
        (".agy-", "GEMINI.md"),
        (".gemini-", "GEMINI.md"),
        (".grok-", "AGENTS.md"),
        (".dsh-", "AGENTS.md"),
    ):
        with contextlib.suppress(OSError):
            for entry in sorted(base.iterdir()):
                if entry.name.startswith(prefix) and not entry.is_symlink() and entry.is_dir():
                    candidates.append(entry / fname)

    unique = []
    seen = set()
    for path in candidates:
        norm = os.path.abspath(str(path))
        if norm not in seen:
            seen.add(norm)
            unique.append(Path(norm))
    return unique


def _file_digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _is_valid_target_link(target, source):
    if not target.is_symlink():
        return False
    try:
        return target.resolve() == source.resolve() and target.is_file()
    except OSError:
        return False


def _choose_rule_source(source, targets, home, input_fn, print_fn):
    source_exists = source.is_file() and not source.is_symlink() and source.stat().st_size > 0
    if source.is_symlink() and source.exists() and source.stat().st_size > 0:
        source_exists = True
    if source_exists:
        src_digest = _file_digest(source)
        conflicts = []
        seen_digests = {src_digest}
        for target in targets:
            if _is_valid_target_link(target, source):
                continue
            if os.path.lexists(target) and target.is_file():
                data = target.read_bytes()
                if data:
                    dig = hashlib.sha256(data).hexdigest()
                    if dig not in seen_digests:
                        seen_digests.add(dig)
                        conflicts.append(target)
        if not conflicts:
            return source, False
        options = [source] + conflicts
        print_fn("\n检测到 ~/.agents/AGENTS.md 与以下既有规则文件内容存在冲突：")
    else:
        candidates = []
        seen_digests = set()
        for cand in list(targets) + [home / ".kimi-code/AGENTS.md"]:
            if os.path.lexists(cand) and cand.is_file():
                data = cand.read_bytes()
                if data:
                    dig = hashlib.sha256(data).hexdigest()
                    if dig not in seen_digests:
                        seen_digests.add(dig)
                        candidates.append(cand)
        if not candidates:
            print_fn(f"\n未找到可用的全局规则源文件（{source} 不存在，各 CLI 目录也无规则文件），跳过软链同步。")
            return None, False
        options = candidates
        print_fn(f"\n未找到 {source}，请从以下现有规则文件中选择一份作为全局源：")

    for idx, opt in enumerate(options, 1):
        size = opt.stat().st_size
        preview = opt.read_text(encoding="utf-8", errors="replace").splitlines()[:2]
        snippet = " / ".join(line.strip() for line in preview if line.strip())[:60]
        tag = " (默认复用)" if opt == source else ""
        print_fn(f"  {idx}. {opt}{tag} [{size}B] {snippet}")
    raw = input_fn("请选择作为标准源的编号（直接回车复用 1，输入 q 跳过软链同步）：").strip().lower()
    if raw in ("q", "quit", "n", "no"):
        return None, False
    if not raw:
        return options[0], True
    if not raw.isdigit() or not (1 <= int(raw) <= len(options)):
        raise ValueError("无效的规则源选择")
    return options[int(raw) - 1], True


def _snapshot_path(path, backup_root, index):
    if not os.path.lexists(path):
        return {"path": path, "kind": "absent"}
    if path.is_symlink():
        return {"path": path, "kind": "symlink", "link_target": os.readlink(path)}
    backup_file = backup_root / f"item-{index}"
    shutil.copy2(path, backup_file)
    return {"path": path, "kind": "file", "backup": backup_file}


def _restore_snapshot(records):
    for rec in reversed(records):
        path = rec["path"]
        with contextlib.suppress(OSError):
            if os.path.lexists(path):
                path.unlink()
            if rec["kind"] == "file":
                path.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(rec["backup"], path)
            elif rec["kind"] == "symlink":
                path.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(rec["link_target"], path)


def sync_global_rules(home=None, environ=None, input_fn=input, print_fn=print):
    base = Path(home or Path.home()).expanduser()
    source = base / ".agents/AGENTS.md"
    targets = discover_rule_targets(home=base, environ=environ)

    if source.exists() and all(_is_valid_target_link(t, source) for t in targets):
        print_fn(f"\n✓ 全局规则软链已全部就绪（{len(targets)} 处均指向 {source}；Kimi Code 原生直读）")
        return 0

    chosen, needs_confirm_msg = _choose_rule_source(source, targets, base, input_fn, print_fn)
    if chosen is None:
        return 0

    source_bytes = chosen.read_bytes()
    backup_root = base / f".cache/oktt/rules-backup-{int(time.time())}-{os.getpid()}"
    backup_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    records = []
    try:
        idx = 0
        needs_source_write = (
            not os.path.lexists(source)
            or source.is_symlink()
            or chosen.resolve() != source.resolve()
        )
        if needs_source_write:
            records.append(_snapshot_path(source, backup_root, idx))
            idx += 1
            source.parent.mkdir(parents=True, exist_ok=True)
            if os.path.lexists(source):
                source.unlink()
            fd, tmp = tempfile.mkstemp(prefix=".agents-", dir=source.parent)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(source_bytes)
                os.replace(tmp, source)
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)

        for target in targets:
            if _is_valid_target_link(target, source):
                continue
            records.append(_snapshot_path(target, backup_root, idx))
            idx += 1
            target.parent.mkdir(parents=True, exist_ok=True)
            if os.path.lexists(target):
                target.unlink()
            os.symlink(str(source), str(target))

        # Validate every target symlink before removing the temporary backup.
        expected = source.read_bytes()
        for target in targets:
            if not _is_valid_target_link(target, source) or target.read_bytes() != expected:
                raise OSError(f"软链校验失败: {target}")

        shutil.rmtree(backup_root)
        print_fn(f"\n✓ 全局规则软链已同步并校验通过（{len(targets)} 处指向 {source}，已清理临时备份；Kimi Code 原生直读）")
        for target in targets:
            print_fn(f"  ✓ {target} -> {source}")
        return 0
    except Exception as exc:
        _restore_snapshot(records)
        print_fn(f"\n✗ 全局规则软链同步失败并已回滚: {exc}（备份保留在 {backup_root}）")
        return 1


def run_cli_command(options, home=None, environ=None, input_fn=input, print_fn=print):
    if options:
        raise ValueError("cli 不接受额外参数。")
    print_fn("正在检测本地 CLI 与官方最新版本...")
    statuses = check_all_clis(home=home)
    up_to_date = [s for s in statuses if s.state == "up_to_date"]
    selectable = [s for s in statuses if s.state != "up_to_date"]

    if up_to_date:
        print_fn("\n已是最新版本：")
        for item in up_to_date:
            print_fn(f"  ✓ {item.spec.name} ({item.spec.command}) 版本 {item.local_version} 已是最新版本")

    if selectable:
        print_fn("\n可选择更新 / 安装：")
        for idx, item in enumerate(selectable, 1):
            if item.state == "updatable":
                desc = f"{item.local_version} -> {item.remote_version}（可升级）"
            elif item.state == "not_installed":
                ver_info = f"可安装最新版本 {item.remote_version}" if item.remote_version else f"官方版本查询失败 ({item.remote_error})"
                desc = f"未安装（{ver_info}）"
            else:
                local_s = item.local_version or "版本未知"
                remote_s = item.remote_version or f"查询失败 ({item.remote_error})"
                desc = f"当前 {local_s} / 官方 {remote_s}"
            print_fn(f"  {idx}. {item.spec.name} ({item.spec.command})  {desc}")
        upgrade_opt = len(selectable) + 1
        both_opt = len(selectable) + 2
        print_fn(f"  {upgrade_opt}. 仅升级，不新装（快捷 u）")
        print_fn(f"  {both_opt}. 既升级又新装（快捷 a）")

        raw = input_fn(f"\n请输入要处理的编号（如 1 或 1,3，{upgrade_opt}/u 仅升级，{both_opt}/a 既升级又新装，回车跳过）：")
        indices = _parse_selection(raw, selectable)
        if not indices and (raw or "").strip().lower() in ("u", "upgrade", str(upgrade_opt)):
            print_fn("当前没有可升级的已安装 CLI。")
        if indices:
            chosen = [selectable[i] for i in indices]
            manual_items = execute_cli_actions(chosen, home=home, print_fn=print_fn)
            if manual_items:
                print_fn("\n以下工具未能通过官方脚本自动完成，请使用官方地址/命令自行处理：")
                for item in manual_items:
                    print_fn(f"  - {item.spec.name}: {item.spec.manual_hint}  ({item.spec.manual_url})")

    return sync_global_rules(home=home, environ=environ, input_fn=input_fn, print_fn=print_fn)

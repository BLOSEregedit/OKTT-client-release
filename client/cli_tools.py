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
import urllib.parse
import urllib.request
import zipfile

from oktt import _ssl_context


SEMVER_RE = re.compile(r"\bv?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?")


def _is_windows():
    return os.name == "nt" or sys.platform == "win32"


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
    win_install_url: str = ""
    win_manual_hint: str = ""
    fallback_commands: tuple[str, ...] = ()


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
        win_install_url="https://claude.ai/install.ps1",
        win_manual_hint="irm https://claude.ai/install.ps1 | iex",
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
        win_install_url="https://chatgpt.com/codex/install.ps1",
        win_manual_hint='powershell -ExecutionPolicy Bypass -c "irm https://chatgpt.com/codex/install.ps1 | iex"',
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
        win_install_url="https://antigravity.google/cli/install.ps1",
        win_manual_hint="irm https://antigravity.google/cli/install.ps1 | iex  # 已安装请运行 agy update",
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
        win_install_url="https://x.ai/cli/install.ps1",
        win_manual_hint="irm https://x.ai/cli/install.ps1 | iex",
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
        win_install_url="https://code.kimi.com/kimi-code/install.ps1",
        win_manual_hint="irm https://code.kimi.com/kimi-code/install.ps1 | iex",
    ),
    CliSpec(
        key="minimax",
        name="MiniMax Code",
        command="mcode",
        version_kind="minimax",
        update_cmd=("mcode", "update"),
        install_url="https://filecdn.minimax.chat/public/install.sh",
        install_shell="bash",
        supports_wget=True,
        manual_url="https://github.com/MiniMax-AI/minimax-code",
        manual_hint="curl -fsSL https://filecdn.minimax.chat/public/install.sh | bash",
        win_install_url="https://filecdn.minimax.chat/public/install.ps1",
        win_manual_hint="irm https://filecdn.minimax.chat/public/install.ps1 | iex",
    ),
    CliSpec(
        key="qoder",
        name="Qoder",
        command="qoder",
        version_kind="qoder",
        update_cmd=("qoder", "update"),
        install_url="https://qoder.com/install",
        install_shell="bash",
        supports_wget=True,
        manual_url="https://docs.qoder.com/cli/installation",
        manual_hint="curl -fsSL https://qoder.com/install | bash",
        win_install_url="https://qoder.com/install.ps1",
        win_manual_hint="irm https://qoder.com/install.ps1 | iex",
        fallback_commands=("qodercli",),
    ),
    CliSpec(
        key="trae",
        name="TRAE CLI",
        command="traecli",
        version_kind="trae",
        update_cmd=("traecli", "update"),
        install_url="https://trae.cn/trae-cli/install.sh",
        install_shell="sh",
        supports_wget=False,
        manual_url="https://trae.cn/trae-cli/install.sh",
        manual_hint='sh -c "$(curl -fsSL https://trae.cn/trae-cli/install.sh)"',
        win_install_url="https://trae.cn/trae-cli/install.ps1",
        win_manual_hint="irm https://trae.cn/trae-cli/install.ps1 | iex",
    ),
)


@dataclass
class CliStatus:
    spec: CliSpec
    binary: str
    local_version: str
    remote_version: str
    remote_error: str = ""
    install_kind: str = ""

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
    if _is_windows():
        dirs = [
            base / ".local/bin",
            base / ".kimi-code/bin",
            base / ".grok/bin",
            base / ".minimax-code",
            base / ".minimax-code/bin",
            base / ".qoder/bin",
        ]
        localappdata = os.environ.get("LOCALAPPDATA")
        if localappdata:
            dirs.append(Path(localappdata) / "Programs/TraeCLI/bin")
        dirs.append(base / "AppData/Local/Programs/TraeCLI/bin")
        appdata = os.environ.get("APPDATA")
        if appdata:
            dirs.append(Path(appdata) / "npm")
        return tuple(dirs)
    return (
        base / ".local/bin",
        base / ".kimi-code/bin",
        base / ".grok/bin",
        base / ".minimax-code/bin",
        base / ".qoder/bin",
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
        Path("/usr/bin"),
    )


def find_cli_binary(command, home=None):
    found = shutil.which(command)
    if found:
        return found
    suffixes = (".exe", ".cmd", ".bat", "") if _is_windows() else ("",)
    for directory in _search_dirs(home):
        for suffix in suffixes:
            candidate = directory / (command + suffix)
            if candidate.is_file() and (_is_windows() or os.access(candidate, os.X_OK)):
                return str(candidate)
    return ""


def _is_qoder_desktop_binary(binary_path):
    if not binary_path:
        return False
    path = Path(binary_path).expanduser()
    resolved = str(path)
    with contextlib.suppress(OSError):
        resolved = str(path.resolve())
    norm = resolved.replace("\\", "/")
    if "Qoder.app" in norm or "/Qoder/resources/app/bin/" in norm:
        return True
    with contextlib.suppress(OSError):
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= 8192:
            head = path.read_text(encoding="utf-8", errors="ignore")
            if "Qoder.app" in head or "Qoder/resources/app" in head:
                return True
    return False


def detect_local_version(spec, home=None):
    binary = ""
    for cmd in (spec.command, *spec.fallback_commands):
        candidate = find_cli_binary(cmd, home=home)
        if not candidate:
            continue
        if spec.key == "qoder" and cmd == "qoder" and _is_qoder_desktop_binary(candidate):
            continue
        binary = candidate
        break
    if not binary:
        return "", ""
    try:
        res = subprocess.run([binary, "--version"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4)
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
    if sys.platform == "win32":
        return f"windows_{arch}"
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
    if kind == "minimax":
        data = json.loads(_fetch_text("https://registry.npmjs.org/@minimax-ai/code/latest"))
        parsed = parse_semver(data.get("version", ""))
        return parsed[1] if parsed else ""
    if kind == "qoder":
        data = json.loads(_fetch_text("https://qoder-ide.oss-accelerate.aliyuncs.com/qodercli/channels/manifest.json"))
        parsed = parse_semver(data.get("latest", ""))
        return parsed[1] if parsed else ""
    if kind == "trae":
        data = json.loads(_fetch_text("https://lf-cdn.trae.com.cn/obj/trae-com-cn/trae-cli/v2/public/stable/latest.json"))
        parsed = parse_semver(data.get("version", ""))
        return parsed[1] if parsed else ""
    return ""


def _inspect_codex_install(binary_path):
    if not binary_path:
        return ""
    path = Path(binary_path).expanduser()
    resolved = str(path)
    with contextlib.suppress(OSError):
        resolved = str(path.resolve())
    resolved_norm = resolved.replace("\\", "/")
    path_norm = str(path).replace("\\", "/")
    if "/packages/standalone/" in resolved_norm:
        return "standalone"
    if "/Applications/ChatGPT.app" in resolved_norm or "CodexCLI.app" in resolved_norm:
        return "desktop"
    if any(part in resolved_norm or part in path_norm for part in ("/opt/homebrew", "/usr/local/Cellar", "node_modules")):
        return "package_manager"
    with contextlib.suppress(OSError):
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= 8192:
            head = path.read_text(encoding="utf-8", errors="ignore")
            if "ChatGPT.app" in head or "CodexCLI.app" in head:
                return "desktop"
    return "unknown"


def _is_user_owned_binary(binary_path, home=None):
    if not binary_path:
        return False
    base = Path(home or Path.home()).expanduser().resolve()
    candidate = Path(binary_path).expanduser()
    if not candidate.is_absolute():
        return False
    # Accept symlinks inside $HOME unless their target belongs to a global package manager.
    try:
        parent_in_home = candidate.parent.resolve().is_relative_to(base)
    except OSError:
        return False
    if not parent_in_home:
        return False
    with contextlib.suppress(OSError):
        resolved = str(candidate.resolve())
        if any(part in resolved for part in ("/opt/homebrew", "/usr/local/Cellar", "node_modules")):
            return False
    return True


def _backup_codex_wrapper(binary_path, home=None, print_fn=print):
    path = Path(binary_path).expanduser()
    with contextlib.suppress(OSError):
        if path.is_file() and not path.is_symlink() and path.stat().st_size <= 65536:
            cache_dir = Path(home or Path.home()).expanduser() / ".cache/oktt"
            cache_dir.mkdir(parents=True, exist_ok=True)
            backup = cache_dir / "codex-desktop-wrapper.bak"
            shutil.copy2(path, backup)
            print_fn(f"已备份原 Codex 包装脚本到 {backup}")
            return str(backup)
    return ""


def _installer_options(spec, binary_path="", home=None):
    env = os.environ.copy()
    extra_args = []
    base = Path(home or Path.home()).expanduser().resolve()
    in_home = _is_user_owned_binary(binary_path, home=home)
    bin_parent = Path(binary_path).expanduser().parent if binary_path else None
    if spec.key == "codex":
        env["CODEX_NON_INTERACTIVE"] = "true"
        if in_home and bin_parent is not None:
            env["CODEX_INSTALL_DIR"] = str(bin_parent)
    elif spec.key == "kimi":
        env["KIMI_NO_MODIFY_PATH"] = "1"
        if in_home and bin_parent is not None and bin_parent.name == "bin":
            env["KIMI_INSTALL_DIR"] = str(bin_parent.parent)
    elif spec.key == "grok":
        if in_home and bin_parent is not None:
            env["GROK_BIN_DIR"] = str(bin_parent)
    elif spec.key == "antigravity":
        if in_home and bin_parent is not None and bin_parent.resolve() != (base / ".local/bin"):
            extra_args = ["--", "--dir", str(bin_parent)]
    elif spec.key == "minimax":
        if binary_path:
            env["MCODE_NO_MODIFY_PATH"] = "1"
        if in_home and bin_parent is not None:
            candidate_root = bin_parent.parent if bin_parent.name == "bin" else bin_parent
            if (candidate_root / "install.json").is_file():
                env["MCODE_INSTALL_DIR"] = str(candidate_root)
    elif spec.key == "trae":
        env["TRAECLI_INSTALL_ASSUME_YES"] = "1"
        if in_home and bin_parent is not None:
            env["TRAECLI_INSTALL_DIR"] = str(bin_parent)
    return env, extra_args


def check_all_clis(home=None):
    def inspect(spec):
        binary, local_ver = detect_local_version(spec, home=home)
        install_kind = _inspect_codex_install(binary) if spec.key == "codex" and binary else ""
        remote_ver, err = "", ""
        try:
            remote_ver = fetch_remote_version(spec, home=home)
        except Exception as exc:
            err = type(exc).__name__
        return CliStatus(
            spec=spec,
            binary=binary,
            local_version=local_ver,
            remote_version=remote_ver,
            remote_error=err,
            install_kind=install_kind,
        )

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
    if curl_bin or _is_windows():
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


def _run_windows_installer(spec, binary_path="", home=None, print_fn=print):
    if not spec.win_install_url:
        return False, "该工具暂无官方 Windows 自动脚本"
    ps_bin = find_cli_binary("pwsh") or find_cli_binary("powershell") or "powershell.exe"
    env, _ = _installer_options(spec, binary_path=binary_path, home=home)
    print_fn(f"执行官方 PowerShell 安装脚本: irm {spec.win_install_url} | iex")
    tmp_path = None
    try:
        script_text = _fetch_text(spec.win_install_url, timeout=30)
        if not script_text.strip():
            return False, "官方安装脚本内容为空"
        fd, tmp_path = tempfile.mkstemp(prefix="oktt-inst-", suffix=".ps1")
        with os.fdopen(fd, "w", encoding="utf-8-sig") as stream:
            stream.write(script_text)
        inst = subprocess.run([ps_bin, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", tmp_path], env=env)
        if inst.returncode != 0:
            return False, f"官方安装脚本返回非零状态 ({inst.returncode})"
        return True, ""
    except (OSError, urllib.error.URLError, ssl.SSLError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            with contextlib.suppress(OSError):
                os.unlink(tmp_path)


def _run_official_installer(spec, curl_bin, binary_path="", home=None, print_fn=print):
    if _is_windows():
        return _run_windows_installer(spec, binary_path=binary_path, home=home, print_fn=print_fn)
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
    env, extra_args = _installer_options(spec, binary_path=binary_path, home=home)
    print_fn(f"执行官方安装脚本: {tool_label} -fsSL {spec.install_url} | {spec.install_shell}")
    try:
        dl = subprocess.run(downloader, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
        if dl.returncode != 0 or not dl.stdout.strip():
            return False, (dl.stderr.strip() or f"{tool_label} 下载脚本失败 (exit {dl.returncode})")
        inst = subprocess.run([shell_bin, "-s", *extra_args], input=dl.stdout, text=True, env=env)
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
        installer_url = spec.win_install_url if _is_windows() else spec.install_url
        print_fn(f"\n==> 处理 {spec.name} ({spec.command}) ...")
        if not installer_url and not spec.update_cmd:
            print_fn(f"✗ {spec.name} 官方仅提供手动安装方式，请在最后按官方指引处理。")
            manual_items.append(item)
            continue
        if item.binary:
            if spec.key == "codex" and item.install_kind == "desktop":
                _backup_codex_wrapper(item.binary, home=home, print_fn=print_fn)
                print_fn("检测到桌面端托管 Codex，正在通过官方安装脚本切换为独立 CLI...")
                ok, reason = _run_official_installer(spec, curl_bin, binary_path=item.binary, home=home, print_fn=print_fn)
            else:
                ok, reason = _run_official_update(item, print_fn=print_fn)
                if not ok and installer_url and _is_user_owned_binary(item.binary, home=home):
                    print_fn(f"官方自更新未完成（{reason}），改用官方安装脚本原地升级...")
                    ok, reason = _run_official_installer(spec, curl_bin, binary_path=item.binary, home=home, print_fn=print_fn)
                elif ok and installer_url and item.remote_version and _is_user_owned_binary(item.binary, home=home):
                    _, mid_ver = detect_local_version(spec, home=home)
                    mid_cmp = compare_semver(mid_ver, item.remote_version) if mid_ver else None
                    if mid_cmp is not None and mid_cmp < 0:
                        print_fn(f"{spec.name} 自更新未立即替换当前版本（仍为 {mid_ver}），改用官方安装脚本直接升级...")
                        ok, reason = _run_official_installer(spec, curl_bin, binary_path=item.binary, home=home, print_fn=print_fn)
        else:
            ok, reason = _run_official_installer(spec, curl_bin, home=home, print_fn=print_fn)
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
        base / ".minimax/AGENTS.md",
        base / ".qoder/AGENTS.md",
        base / ".trae/AGENTS.md",
    ]
    kind_to_file = {
        "claude": "CLAUDE.md",
        "claude-code": "CLAUDE.md",
        "agy": "GEMINI.md",
        "antigravity": "GEMINI.md",
        "gemini": "GEMINI.md",
        "codex": "AGENTS.md",
        "grok": "AGENTS.md",
        "opencode": "AGENTS.md",
        "minimax": "AGENTS.md",
        "minimax-code": "AGENTS.md",
        "mcode": "AGENTS.md",
        "qoder": "AGENTS.md",
        "qodercli": "AGENTS.md",
        "trae": "AGENTS.md",
        "traecli": "AGENTS.md",
        "trae-cli": "AGENTS.md",
    }
    one_paths = [
        base / "Library/Application Support/One/settings.json",
        base / ".config/One/settings.json",
        base / "AppData/Roaming/One/settings.json",
    ]
    for env_key in ("APPDATA", "LOCALAPPDATA"):
        val = env.get(env_key)
        if val:
            one_paths.append(Path(val).expanduser() / "One/settings.json")
    for settings_path in one_paths:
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

    for env_key, fname in (
        ("CODEX_HOME", "AGENTS.md"),
        ("CLAUDE_CONFIG_DIR", "CLAUDE.md"),
        ("MINIMAX_DATA_DIR", "AGENTS.md"),
        ("QODER_CONFIG_DIR", "AGENTS.md"),
        ("TRAE_HOME", "AGENTS.md"),
    ):
        val = env.get(env_key)
        if val:
            candidates.append(Path(val).expanduser() / fname)

    excluded_dirs = {".minimax-code", ".minimax-code-install-logs"}
    for prefix, fname in (
        (".codex-", "AGENTS.md"),
        (".claude-", "CLAUDE.md"),
        (".agy-", "GEMINI.md"),
        (".gemini-", "GEMINI.md"),
        (".grok-", "AGENTS.md"),
        (".minimax-", "AGENTS.md"),
        (".qoder-", "AGENTS.md"),
        (".trae-", "AGENTS.md"),
    ):
        with contextlib.suppress(OSError):
            for entry in sorted(base.iterdir()):
                if entry.name in excluded_dirs:
                    continue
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


def _is_valid_target_link(target, source, *, allow_copy=False):
    if target.is_symlink():
        try:
            return target.resolve() == source.resolve() and target.is_file()
        except OSError:
            return False
    if _is_windows() and target.is_file():
        with contextlib.suppress(OSError):
            if os.path.samefile(target, source):
                return True
        if allow_copy:
            with contextlib.suppress(OSError):
                return target.read_bytes() == source.read_bytes()
    return False


def _link_rule_target(source, target):
    try:
        os.symlink(str(source), str(target))
        return "symlink"
    except OSError:
        if not _is_windows():
            raise
    try:
        os.link(str(source), str(target))
        return "hardlink"
    except OSError:
        shutil.copy2(source, target)
        return "copy"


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

        modes = {}
        for target in targets:
            if _is_valid_target_link(target, source):
                continue
            records.append(_snapshot_path(target, backup_root, idx))
            idx += 1
            target.parent.mkdir(parents=True, exist_ok=True)
            if os.path.lexists(target):
                target.unlink()
            modes[target] = _link_rule_target(source, target)

        # Validate every target before removing the temporary backup.
        expected = source.read_bytes()
        for target in targets:
            allow_copy = modes.get(target) == "copy"
            if not _is_valid_target_link(target, source, allow_copy=allow_copy) or target.read_bytes() != expected:
                raise OSError(f"软链校验失败: {target}")

        shutil.rmtree(backup_root)
        mode_note = ""
        if "copy" in modes.values():
            mode_note = "；Windows 无软链权限已退化为文件复制（建议开启开发者模式）"
        elif "hardlink" in modes.values():
            mode_note = "；Windows 已通过硬链接同步（无需管理员权限，修改源文件即时生效）"
        print_fn(f"\n✓ 全局规则已同步并校验通过（{len(targets)} 处指向 {source}，已清理临时备份；Kimi Code 原生直读{mode_note}）")
        for target in targets:
            print_fn(f"  ✓ {target} -> {source}")
        return 0
    except KeyboardInterrupt:
        _restore_snapshot(records)
        raise
    except Exception as exc:
        _restore_snapshot(records)
        print_fn(f"\n✗ 全局规则软链同步失败并已回滚: {exc}（备份保留在 {backup_root}）")
        return 1


def run_cli_command(options, home=None, environ=None, input_fn=input, print_fn=print):
    if options:
        raise ValueError("cli 不接受额外参数。")
    try:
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
                    if item.spec.key == "codex" and item.install_kind == "desktop":
                        desc = f"{item.local_version} -> {item.remote_version}（桌面端托管，升级将切换为独立 CLI）"
                    else:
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
                        hint = item.spec.win_manual_hint if _is_windows() and item.spec.win_manual_hint else item.spec.manual_hint
                        print_fn(f"  - {item.spec.name}: {hint}  ({item.spec.manual_url})")

            return sync_global_rules(home=home, environ=environ, input_fn=input_fn, print_fn=print_fn)
    except (KeyboardInterrupt, EOFError):
        print_fn("\n已取消。")
        return 130


OKTT_RELEASE_REPO = "https://github.com/BLOSEregedit/OKTT-client-release"
OKTT_VERSION_RE = re.compile(
    r"^\s*v?(\d+)\.(\d+)\.(\d+)(?:\.post(\d+))?(?:-tt(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?)?\s*$"
)
SHA256_LINE_RE = re.compile(r"^([a-fA-F0-9]{64})\s+\*?(.+)$")


def parse_oktt_version(text):
    match = OKTT_VERSION_RE.match(text or "")
    if not match:
        return None
    major, minor, patch = int(match.group(1)), int(match.group(2)), int(match.group(3))
    post = int(match.group(4) or 0)
    if match.group(5) is not None:
        tt_ver = (int(match.group(5)), int(match.group(6)), int(match.group(7)))
    else:
        tt_ver = (major, minor, patch)
    pre = match.group(8) or ""
    pre_parts = []
    for part in pre.split(".") if pre else []:
        pre_parts.append((0, int(part)) if part.isdigit() else (1, part))
    key = ((major, minor, patch, post), (*tt_ver, 1 if not pre else 0, tuple(pre_parts)))
    raw = f"{major}.{minor}.{patch}" + (f".post{post}" if post else "")
    if match.group(5) is not None:
        raw += f"-tt{tt_ver[0]}.{tt_ver[1]}.{tt_ver[2]}" + (f"-{pre}" if pre else "")
    return key, raw


def compare_oktt_versions(local_text, remote_text):
    local_parsed = parse_oktt_version(local_text)
    remote_parsed = parse_oktt_version(remote_text)
    if not local_parsed or not remote_parsed:
        return None
    a, b = local_parsed[0], remote_parsed[0]
    return -1 if a < b else 1 if a > b else 0


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_latest_oktt_release(repo_url=OKTT_RELEASE_REPO, timeout=10):
    base = repo_url.rstrip("/")
    latest_url = f"{base}/releases/latest"
    tag_prefix = f"{base}/releases/tag/"
    final_url = ""
    try:
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_ssl_context()), _NoRedirect())
        req = urllib.request.Request(latest_url, method="HEAD", headers={"User-Agent": "oktt-updater"})
        try:
            with opener.open(req, timeout=timeout) as resp:
                final_url = resp.geturl()
        except urllib.error.HTTPError as err:
            location = err.headers.get("Location") if err.headers else None
            if err.code in (301, 302, 303, 307, 308) and location:
                final_url = urllib.parse.urljoin(latest_url, location)
            else:
                raise
    except (urllib.error.URLError, ssl.SSLError, OSError) as exc:
        if isinstance(exc, urllib.error.HTTPError):
            raise
        curl_bin = find_cli_binary("curl")
        if not curl_bin:
            raise
        res = subprocess.run(
            [curl_bin, "-fsSL", "-I", "-o", os.devnull, "-w", "%{url_effective}", "--proto", "=https", "--max-time", str(timeout), latest_url],
            capture_output=True, text=True, timeout=timeout + 2,
        )
        if res.returncode != 0:
            raise OSError(res.stderr.strip() or f"curl {res.returncode}")
        final_url = res.stdout.strip()
    if not final_url.startswith(tag_prefix):
        raise ValueError(f"无法解析最新发布标签: {final_url or latest_url}")
    tag = urllib.parse.unquote(final_url[len(tag_prefix):].split("?", 1)[0].split("#", 1)[0].strip("/"))
    if not parse_oktt_version(tag):
        raise ValueError(f"无效的 OKTT 发布版本号: {tag}")
    return tag, f"{tag_prefix}{urllib.parse.quote(tag, safe='')}"


def _parse_sha256sums(text, filename="oktt-client.zip"):
    for line in (text or "").splitlines():
        match = SHA256_LINE_RE.match(line.strip())
        if match and match.group(2).strip() == filename:
            return match.group(1).lower()
    raise ValueError(f"SHA256SUMS 缺少 {filename} 校验项")


def _download_binary(url, dest_path, timeout=120):
    req = urllib.request.Request(url, headers={"User-Agent": "oktt-updater"})
    try:
        opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=_ssl_context()))
        hasher = hashlib.sha256()
        with opener.open(req, timeout=timeout) as resp, open(dest_path, "wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                hasher.update(chunk)
                out.write(chunk)
        return hasher.hexdigest()
    except (urllib.error.URLError, ssl.SSLError, OSError) as exc:
        if isinstance(exc, urllib.error.HTTPError):
            raise
        curl_bin = find_cli_binary("curl")
        if not curl_bin:
            raise
        res = subprocess.run(
            [curl_bin, "-fsSL", "--proto", "=https", "--max-time", str(timeout), "-o", str(dest_path), url],
            capture_output=True, text=True, timeout=timeout + 5,
        )
        if res.returncode != 0:
            raise OSError(res.stderr.strip() or f"curl {res.returncode}")
        hasher = hashlib.sha256()
        with open(dest_path, "rb") as stream:
            while True:
                chunk = stream.read(65536)
                if not chunk:
                    break
                hasher.update(chunk)
        return hasher.hexdigest()


def run_oktt_update(prefix, current_version, options, *, home=None, input_fn=input, print_fn=print, repo_url=OKTT_RELEASE_REPO):
    check_only = False
    auto_yes = False
    for opt in options:
        if opt == "--check":
            check_only = True
        elif opt in ("-y", "--yes"):
            auto_yes = True
        else:
            raise ValueError(f"update 不支持参数: {opt}")
    try:
        print_fn("正在检测 OKTT 最新版本...")
        tag, release_url = fetch_latest_oktt_release(repo_url=repo_url)
        remote_parsed = parse_oktt_version(tag)
        remote_ver = remote_parsed[1] if remote_parsed else tag.lstrip("v")
        print_fn(f"当前版本：{current_version}")
        print_fn(f"最新版本：{remote_ver}")
        cmp = compare_oktt_versions(current_version, remote_ver)
        if cmp is not None and cmp >= 0:
            print_fn(f"✓ OKTT {current_version} 已是最新版本。")
            return 0
        print_fn(f"发现新版本：{current_version} -> {remote_ver} ({release_url})")
        if check_only:
            print_fn("可执行 oktt update 立即下载并升级。")
            return 0

        base_home = Path(home or Path.home()).expanduser().resolve()
        expected_prefix = (base_home / ".local/share/oktt").resolve()
        prefix_path = Path(prefix).resolve()
        if not (prefix_path / "manifest.json").is_file() or prefix_path != expected_prefix:
            print_fn(f"当前运行目录并非标准安装路径 ({expected_prefix})，请手动下载新版安装包升级：{release_url}")
            return 1

        if not auto_yes:
            ans = input_fn("是否立即下载、校验并升级？[Y/n]：").strip().lower()
            if ans and ans not in ("y", "yes"):
                print_fn("已取消。")
                return 0

        asset_base = f"{repo_url.rstrip('/')}/releases/download/{urllib.parse.quote(tag, safe='')}"
        sums_text = _fetch_text(f"{asset_base}/SHA256SUMS")
        expected_sha = _parse_sha256sums(sums_text)

        with tempfile.TemporaryDirectory(prefix="oktt-update-") as tmpdir:
            zip_path = Path(tmpdir) / "oktt-client.zip"
            print_fn(f"正在下载 {tag} 安装包...")
            actual_sha = _download_binary(f"{asset_base}/oktt-client.zip", zip_path)
            if actual_sha != expected_sha:
                raise ValueError(f"安装包 SHA-256 校验失败（期望 {expected_sha}，实际 {actual_sha}）")
            try:
                with zipfile.ZipFile(zip_path) as archive:
                    names = set(archive.namelist())
                    if "__main__.py" not in names or "client/install.py" not in names:
                        raise ValueError("安装包缺少安装入口文件")
            except zipfile.BadZipFile as exc:
                raise ValueError("下载的安装包格式无效") from exc

            print_fn("SHA-256 校验通过，正在原地升级...")
            res = subprocess.run([sys.executable, str(zip_path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
            if res.returncode != 0:
                detail = (res.stderr or res.stdout or "").strip()
                raise OSError(detail or f"安装程序退出码 {res.returncode}")
        print_fn(f"✓ OKTT 已升级到 {remote_ver}。")
        return 0
    except (KeyboardInterrupt, EOFError):
        print_fn("\n已取消。")
        return 130

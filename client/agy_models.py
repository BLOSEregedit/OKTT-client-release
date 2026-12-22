#!/usr/bin/env python3
"""Synchronize cloud-managed AGY customModelsConfig into Owl/OK AGY instances."""

import contextlib
from contextlib import nullcontext
import copy
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request

from oktt import NoRedirect, OWL_HOSTS, _ssl_context


DEFAULT_MODELS_URL = "https://ok.bbdao.vip/oktt/agy-models.json"
MAX_RESPONSE_BYTES = 262144
MAX_LAUNCHER_BYTES = 65536
MAX_CUSTOM_MODELS = 100

MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
VALID_THINKING_LEVELS = {"low", "medium", "high", "xhigh", "max"}


def _norm_path(path):
    return os.path.normcase(os.path.abspath(str(Path(path).expanduser().resolve())))


def is_owl_url(raw_url):
    if not isinstance(raw_url, str):
        return False
    text = raw_url.strip()
    if not text:
        return False
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and parsed.hostname in OWL_HOSTS
        and not parsed.username
        and not parsed.password
        and parsed.port in (None, 443)
        and not parsed.query
        and not parsed.fragment
    )


def validate_catalog_url(raw_url):
    if not is_owl_url(raw_url):
        raise ValueError("不支持的 AGY 模型清单地址")
    parsed = urllib.parse.urlsplit(raw_url.strip())
    if parsed.path != "/oktt/agy-models.json":
        raise ValueError("不支持的 AGY 模型清单路径")
    return raw_url.strip()


def validate_custom_models_payload(payload):
    if not isinstance(payload, dict):
        raise ValueError("云端 AGY 模型清单格式无效")
    if payload.get("schema_version") != 1:
        raise ValueError("不支持的云端 AGY 模型清单 schema 版本")
    status = payload.get("status", "ready")
    if status not in ("ready", "empty"):
        raise ValueError("云端 AGY 模型清单状态无效")
    raw_models = payload.get("customModels")
    if not isinstance(raw_models, dict):
        raise ValueError("云端 AGY 模型清单缺少 customModels")
    if len(raw_models) > MAX_CUSTOM_MODELS:
        raise ValueError("云端 AGY 模型数量超出上限")

    cleaned = {}
    for key in sorted(raw_models):
        entry = raw_models[key]
        if not isinstance(key, str) or not MODEL_ID_RE.fullmatch(key):
            raise ValueError(f"云端模型 ID 非法: {key}")
        if not isinstance(entry, dict):
            raise ValueError(f"云端模型条目格式无效: {key}")
        model_name = entry.get("modelName")
        if not isinstance(model_name, str) or not model_name.startswith("gemini-api://") or len(model_name) > 160:
            raise ValueError(f"云端模型 modelName 非法: {key}")
        suffix = model_name[len("gemini-api://"):]
        if not MODEL_ID_RE.fullmatch(suffix):
            raise ValueError(f"云端模型 modelName 后缀非法: {key}")
        label = entry.get("label")
        if not isinstance(label, str) or not label.strip() or len(label) > 120 or not all(ch.isprintable() for ch in label):
            raise ValueError(f"云端模型 label 非法: {key}")
        item = {"modelName": model_name, "label": label.strip()}
        thinking_level = entry.get("thinkingLevel")
        if thinking_level is not None and thinking_level != "":
            if not isinstance(thinking_level, str) or thinking_level not in VALID_THINKING_LEVELS:
                raise ValueError(f"云端模型 thinkingLevel 非法: {key}")
            item["thinkingLevel"] = thinking_level
        supports_thinking = entry.get("supportsThinking")
        if supports_thinking is not None:
            if not isinstance(supports_thinking, bool):
                raise ValueError(f"云端模型 supportsThinking 非法: {key}")
            item["supportsThinking"] = supports_thinking
        for token_key, limit in (("maxTokens", 100_000_000), ("maxOutputTokens", 10_000_000)):
            val = entry.get(token_key)
            if val is not None and val != 0:
                if type(val) is not int or val < 0 or val > limit:
                    raise ValueError(f"云端模型 {token_key} 非法: {key}")
                item[token_key] = val
        cleaned[key] = item

    result = {
        "schema_version": 1,
        "status": status,
        "mode": str(payload.get("mode") or "auto"),
        "policy_version": payload.get("policy_version") if isinstance(payload.get("policy_version"), int) else 0,
        "synced_at": str(payload.get("synced_at") or ""),
        "customModels": cleaned,
    }
    if isinstance(payload.get("image"), dict):
        result["image"] = payload["image"]
    return result


def _is_windows():
    return os.name == "nt"


def _curl_fetch_json(target_url, timeout=8):
    if not target_url.startswith(("https://", "http://127.0.0.1:", "http://localhost:")):
        return None
    if _is_windows():
        curl_bin = shutil.which("curl.exe") or shutil.which("curl")
    else:
        curl_bin = shutil.which("curl") or ("/usr/bin/curl" if os.path.isfile("/usr/bin/curl") else "")
    if not curl_bin:
        return None
    cmd = [
        curl_bin, "--silent", "--show-error", "--max-time", str(timeout),
        "--max-redirs", "0", "--write-out", "\n%{http_code}",
        "-H", "Accept: application/json",
    ]
    if target_url.startswith("https://"):
        cmd.extend(["--proto", "=https"])
        if _is_windows():
            cmd.append("--ssl-no-revoke")
    cmd.append(target_url)
    run_kwargs = {
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "capture_output": True,
        "timeout": timeout + 2,
    }
    if _is_windows() and hasattr(subprocess, "CREATE_NO_WINDOW"):
        run_kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    res = subprocess.run(cmd, **run_kwargs)
    body, _, code = res.stdout.rstrip("\r\n").rpartition("\n")
    status_code = code.strip()
    if res.returncode != 0:
        raise OSError(res.stderr.strip() or f"curl {res.returncode}")
    if status_code != "200":
        raise OSError(f"HTTP {status_code or 'error'}")
    if len(body.encode("utf-8")) > MAX_RESPONSE_BYTES:
        raise ValueError("云端 AGY 模型清单响应过大")
    return json.loads(body)


def fetch_cloud_agy_models(url=DEFAULT_MODELS_URL, *, timeout=8, _allow_insecure_test_url=False):
    target_url = url.strip() if _allow_insecure_test_url else validate_catalog_url(url)
    request = urllib.request.Request(target_url, headers={"Accept": "application/json", "User-Agent": "oktt-agy"})
    handlers = [NoRedirect]
    if target_url.startswith("https://"):
        handlers.append(urllib.request.HTTPSHandler(context=_ssl_context()))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(request, timeout=timeout) as response:
            data = response.read(MAX_RESPONSE_BYTES + 1)
            if len(data) > MAX_RESPONSE_BYTES:
                raise ValueError("云端 AGY 模型清单响应过大")
            parsed = json.loads(data.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise OSError(f"HTTP {exc.code}") from exc
    except (urllib.error.URLError, OSError):
        fallback = _curl_fetch_json(target_url, timeout=timeout)
        if fallback is None:
            raise
        parsed = fallback
    return validate_custom_models_payload(parsed)


def _resolve_agy_dir_from_raw(raw_path, home, environ=None):
    if not isinstance(raw_path, str) or not raw_path.strip():
        return None
    env = os.environ if environ is None else environ
    expanded = raw_path.strip()
    home_str = str(home)
    appdata = (env.get("APPDATA") or str(Path(home) / "AppData" / "Roaming")).strip()
    localappdata = (env.get("LOCALAPPDATA") or str(Path(home) / "AppData" / "Local")).strip()
    win_style = bool(re.search(r"(?i)%(?:userprofile|appdata|localappdata)%|\$\{?env:(?:userprofile|appdata|localappdata)\}?", expanded))
    for token in ("$HOME", "${HOME}"):
        if token in expanded:
            expanded = expanded.replace(token, home_str)
    for var_name, val in (("USERPROFILE", home_str), ("APPDATA", appdata), ("LOCALAPPDATA", localappdata)):
        expanded = re.sub(rf"(?i)%{var_name}%", lambda _m, v=val: v, expanded)
        expanded = re.sub(rf"(?i)\$\{{?env:{var_name}\}}?", lambda _m, v=val: v, expanded)
    if win_style or (expanded.startswith("~\\")):
        expanded = expanded.replace("\\", os.sep)
    if expanded.startswith("~"):
        expanded = home_str + expanded[1:]
    candidate = Path(expanded)
    if not candidate.is_absolute() or not candidate.is_dir():
        return None
    nested_home = candidate / ".gemini" / "antigravity-cli"
    if nested_home.is_dir():
        return nested_home.resolve()
    nested_cli = candidate / "antigravity-cli"
    if nested_cli.is_dir():
        return nested_cli.resolve()
    if candidate.name == "antigravity-cli" or (candidate / "settings.json").is_file():
        return candidate.resolve()
    return None


def _unquote_value(value):
    text = value.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):
        return text[1:-1]
    return text


def _decode_script_bytes(raw):
    if raw.startswith(b"\xff\xfe"):
        return raw.decode("utf-16-le", errors="ignore").lstrip("\ufeff")
    if raw.startswith(b"\xfe\xff"):
        return raw.decode("utf-16-be", errors="ignore").lstrip("\ufeff")
    if b"\x00" in raw:
        return None
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw.decode("utf-8-sig", errors="ignore")
    return raw.decode("utf-8", errors="ignore")


def _strip_script_comments(content):
    lines = []
    for line in content.splitlines():
        stripped = line.lstrip()
        upper = stripped.upper()
        if (
            not stripped
            or stripped.startswith("#")
            or stripped.startswith("::")
            or upper.startswith("REM ")
            or upper.startswith("@REM ")
            or upper in ("REM", "@REM")
        ):
            continue
        lines.append(line)
    return "\n".join(lines)


def _extract_env_from_script(content, var_name):
    cleaned = _strip_script_comments(content)
    patterns = (
        rf'(?:^|[\s;&|])(?:export\s+)?{var_name}=(?:"([^"\r\n]+)"|\'([^\'\r\n]+)\'|([^\s\\;&|\r\n]+))',
        rf'(?i)(?:^|[&|]\s*)@?set\s+"{var_name}=([^"\r\n]+)"',
        rf'(?i)(?:^|[&|]\s*)@?set\s+{var_name}=([^\s&|><\r\n]+)',
        rf'(?i)(?:^|[&|]\s*)@?setx\s+{var_name}\s+(?:"([^"\r\n]+)"|([^\s&|><\r\n]+))',
        rf'(?i)\$\{{?env:{var_name}\}}?\s*=\s*(?:"([^"\r\n]+)"|\'([^\'\r\n]+)\'|([^\s;\r\n]+))',
        rf'(?i)\[(?:System\.)?Environment\]::SetEnvironmentVariable\(\s*["\']{var_name}["\']\s*,\s*["\']([^"\'\r\n]+)["\']',
    )
    for pattern in patterns:
        match = re.search(pattern, cleaned, flags=re.MULTILINE)
        if match:
            for group in match.groups():
                if group:
                    val = _unquote_value(group)
                    if val and not val.startswith(("$", "%")):
                        return val
    return ""


def _extract_gemini_dir_from_script(content):
    joined = re.sub(r"(?:\\|\^|`)\r?\n", " ", _strip_script_comments(content))
    match = re.search(
        r'(?:--gemini_dir|--gemini-dir)(?:=|\s+)(?:"([^"\r\n]+)"|\'([^\'\r\n]+)\'|([^\s;&|\r\n]+))',
        joined,
    )
    if match:
        for group in match.groups():
            if group:
                return _unquote_value(group)
    for var_name in ("GEMINI_CLI_HOME", "ANTIGRAVITY_CLI_HOME"):
        val = _extract_env_from_script(content, var_name)
        if val:
            return val
    return ""


def _launcher_search_dirs(home, environ):
    candidates = [
        home / ".local/bin",
        home / "bin",
        home / "Library/Application Support/One/bin",
        home / ".config/One/bin",
        home / "AppData/Roaming/One/bin",
        home / "AppData/Local/One/bin",
        home / "AppData/Local/Programs/One/bin",
    ]
    for env_key in ("APPDATA", "LOCALAPPDATA"):
        val = environ.get(env_key)
        if val:
            base = Path(val).expanduser()
            candidates.append(base / "One/bin")
            if env_key == "LOCALAPPDATA":
                candidates.append(base / "Programs/One/bin")
    unique = []
    seen = set()
    for directory in candidates:
        key = os.path.normcase(os.path.abspath(str(directory)))
        if key not in seen:
            seen.add(key)
            unique.append(directory)
    return unique


BINARY_LAUNCHER_SUFFIXES = {".exe", ".dll", ".lnk", ".pdb", ".com", ".msi", ".zip", ".dylib", ".so"}


def _one_account_info(target_norm, home, environ=None):
    """Inspect One agent_accounts for base URL (never keys) and aliases."""
    from sync_instances import _load_one_accounts
    aliases = set()
    base_url = ""
    with contextlib.suppress(OSError, ValueError):
        for account in _load_one_accounts(home):
            raw_dir = account.get("config_dir")
            if not isinstance(raw_dir, str):
                continue
            resolved = _resolve_agy_dir_from_raw(raw_dir, home, environ=environ)
            if not resolved or _norm_path(resolved) != target_norm:
                continue
            alias = account.get("command_alias")
            if isinstance(alias, str) and alias:
                aliases.add(alias.lower())
            if not base_url:
                for container_key in ("env", "environment"):
                    env_map = account.get(container_key)
                    if isinstance(env_map, dict):
                        val = env_map.get("GOOGLE_GEMINI_BASE_URL")
                        if isinstance(val, str) and val.strip():
                            base_url = val.strip()
                            break
            if not base_url:
                for field in ("base_url", "baseUrl", "api_base", "endpoint"):
                    val = account.get(field)
                    if isinstance(val, str) and val.strip():
                        base_url = val.strip()
                        break
    return base_url, aliases


def _is_candidate_launcher_name(name, aliases):
    low = name.lower()
    if Path(low).suffix in BINARY_LAUNCHER_SUFFIXES:
        return False
    stem = Path(low).stem
    if low in aliases or stem in aliases:
        return True
    return low.startswith(("agy", "antigravity", "gemini", "one-"))


def _iter_candidate_launcher_files(aliases, *, home, environ):
    seen = set()
    for directory in _launcher_search_dirs(home, environ):
        if not directory.is_dir():
            continue
        entries = []
        with contextlib.suppress(OSError):
            entries = sorted(directory.iterdir())
        for entry in entries:
            if not _is_candidate_launcher_name(entry.name, aliases):
                continue
            key = os.path.normcase(os.path.abspath(str(entry)))
            if key not in seen:
                seen.add(key)
                yield entry

    # Also check PATH for exact One command aliases (e.g. custom Windows bin dir).
    if aliases:
        raw_path = environ.get("PATH") or ""
        for part in raw_path.split(os.pathsep):
            if not part.strip():
                continue
            directory = Path(part.strip()).expanduser()
            if not directory.is_dir():
                continue
            for alias in sorted(aliases):
                for suffix in ("", ".cmd", ".bat", ".ps1", ".sh"):
                    candidate = directory / f"{alias}{suffix}"
                    if not candidate.is_file():
                        continue
                    key = os.path.normcase(os.path.abspath(str(candidate)))
                    if key not in seen:
                        seen.add(key)
                        yield candidate


def _resolve_base_url_from_launchers(target_norm, aliases, *, home, environ):
    """Read ONLY GOOGLE_GEMINI_BASE_URL from bound launcher scripts (never API keys)."""
    for entry in _iter_candidate_launcher_files(aliases, home=home, environ=environ):
        try:
            if not entry.is_file() or entry.stat().st_size > MAX_LAUNCHER_BYTES:
                continue
            raw = entry.read_bytes()
        except OSError:
            continue
        text = _decode_script_bytes(raw)
        if text is None:
            continue
        bound_raw = _extract_gemini_dir_from_script(text)
        if not bound_raw:
            continue
        bound_dir = _resolve_agy_dir_from_raw(bound_raw, home, environ=environ)
        if bound_dir is None or _norm_path(bound_dir) != target_norm:
            continue
        base = _extract_env_from_script(text, "GOOGLE_GEMINI_BASE_URL")
        if base:
            return base, f"launcher:{entry.name}"
    return "", ""


def is_gemini_provider_settings(config_dir):
    path = Path(config_dir) / "settings.json"
    if path.is_symlink() or not path.is_file():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("modelProvider") == "gemini"


def resolve_owl_agy_source(config_dir, *, home=None, environ=None, gemini_instance_count=1):
    """Determine whether an AGY instance targets Owl/OK (owl.bbdao.vip / ok.bbdao.vip).

    Returns (status, base_url, source_tag) where status is one of:
    - "owl": confirmed Owl/OK HTTPS base URL
    - "other": confirmed non-Owl base URL (must be skipped)
    - "unknown": no bound base URL found (must be skipped)
    """
    env = os.environ if environ is None else environ
    base_home = Path(home or Path.home()).expanduser()
    target_norm = _norm_path(config_dir)

    one_base, aliases = _one_account_info(target_norm, base_home, environ=env)
    if one_base:
        return ("owl" if is_owl_url(one_base) else "other"), one_base, "one"

    launcher_base, launcher_src = _resolve_base_url_from_launchers(target_norm, aliases, home=base_home, environ=env)
    if launcher_base:
        return ("owl" if is_owl_url(launcher_base) else "other"), launcher_base, launcher_src

    env_base = (env.get("GOOGLE_GEMINI_BASE_URL") or "").strip()
    if env_base:
        env_dirs = []
        for var in ("GEMINI_CLI_HOME", "ANTIGRAVITY_CLI_HOME"):
            raw = env.get(var)
            if raw:
                resolved = _resolve_agy_dir_from_raw(raw, base_home, environ=env)
                if resolved is not None:
                    env_dirs.append(_norm_path(resolved))
        if target_norm in env_dirs or (not env_dirs and gemini_instance_count == 1):
            return ("owl" if is_owl_url(env_base) else "other"), env_base, "env"

    return "unknown", "", ""


def _display_model_id(key, entry):
    if isinstance(entry, dict):
        model_name = entry.get("modelName")
        if isinstance(model_name, str) and model_name.startswith("gemini-api://"):
            return model_name[len("gemini-api://"):]
    return key


def _plan_instance_changes(data, record, desired_models):
    raw_cfg = data.get("customModelsConfig")
    if raw_cfg is not None and not isinstance(raw_cfg, dict):
        raise ValueError("customModelsConfig 格式无效")
    raw_models = raw_cfg.get("customModels") if isinstance(raw_cfg, dict) else None
    if raw_models is not None and not isinstance(raw_models, dict):
        raise ValueError("customModelsConfig.customModels 格式无效")

    existing = copy.deepcopy(raw_models) if isinstance(raw_models, dict) else {}
    prev_managed = set(record.get("managed", [])) if isinstance(record, dict) else set()

    existing_by_model_name = {}
    for old_key, old_entry in existing.items():
        if isinstance(old_entry, dict) and isinstance(old_entry.get("modelName"), str):
            existing_by_model_name.setdefault(old_entry["modelName"], []).append(old_key)
    desired_model_names = {item["modelName"] for item in desired_models.values()}

    new_models = {}
    new_managed = []
    added = []
    updated = []
    removed = []

    for mid, item in sorted(desired_models.items()):
        new_models[mid] = copy.deepcopy(item)
        new_managed.append(mid)
        if mid in existing:
            if existing[mid] != item:
                updated.append((_display_model_id(mid, item), item["label"]))
        elif item["modelName"] in existing_by_model_name:
            updated.append((_display_model_id(mid, item), item["label"]))
        else:
            added.append((_display_model_id(mid, item), item["label"]))

    for old_key in sorted(existing):
        if old_key in new_models:
            continue
        old_entry = existing[old_key]
        old_model_name = old_entry.get("modelName") if isinstance(old_entry, dict) else None
        if old_model_name in desired_model_names:
            continue
        old_label = old_entry.get("label", old_key) if isinstance(old_entry, dict) else old_key
        removed.append((_display_model_id(old_key, old_entry), old_label))

    had_config = record.get("had_config", "customModelsConfig" in data) if isinstance(record, dict) else ("customModelsConfig" in data)
    had_models = record.get("had_models", isinstance(raw_cfg, dict) and "customModels" in raw_cfg) if isinstance(record, dict) else (isinstance(raw_cfg, dict) and "customModels" in raw_cfg)

    new_data = copy.deepcopy(data)
    if new_models:
        cfg = new_data.setdefault("customModelsConfig", {})
        cfg["customModels"] = new_models
    else:
        if isinstance(new_data.get("customModelsConfig"), dict):
            if had_models:
                new_data["customModelsConfig"]["customModels"] = {}
            else:
                new_data["customModelsConfig"].pop("customModels", None)
                if not new_data["customModelsConfig"] and not had_config:
                    new_data.pop("customModelsConfig", None)

    changed = new_data != data or set(new_managed) != prev_managed
    return {
        "changed": changed,
        "added": added,
        "updated": updated,
        "removed": removed,
        "new_data": new_data,
        "new_record": {
            "path": str(Path(record["path"])) if isinstance(record, dict) and record.get("path") else "",
            "managed": new_managed,
            "had_config": had_config,
            "had_models": had_models,
        },
    }


OWL_IMAGE_SKILL_NAME = "oktt-agy-img"
OWL_IMAGE_SKILL_CONTENT = """---
name: oktt-agy-img
description: Generate or edit images in Owl/OK AGY sessions using `oktt agy-img` (defaults to Nano Banana 3, supports switching models, aspect ratio, resolution, and reference images). Use whenever the user asks to generate, draw, design, or edit an image under an Owl/OK AGY instance instead of the blocked built-in BYOK image generator.
---

# Owl/OK Image Generation (`oktt agy-img`)

This AGY instance runs on Owl/OK (`modelProvider: "gemini"`), where AGY's built-in `image-generator` / `generate_image` tool is blocked in BYOK mode. Always use `oktt agy-img` instead.

## Usage

Run `oktt agy-img` directly via `run_command` (if the terminal sandbox blocks outbound network, retry with `BypassSandbox: true`; keep the command prefix cleanly `oktt agy-img ...` without shell wrappers or variable expansions so prefix auto-approval works):

```sh
oktt agy-img --prompt "<detailed image prompt>"
```

Optional flags:
- `--model <name>`: switch model by alias or ID (e.g. `banana3`, `flash-image`, or any explicit model ID). Omit to use the cloud default (currently `gemini-nano-banana-3`).
- `--ar <ratio>`: aspect ratio (`1:1`, `16:9`, `9:16`, `4:3`, `3:4`, `3:2`, `2:3`, `4:5`, `5:4`, `21:9`). Omit unless the user requested one.
- `--size <size>`: resolution (`1K`, `2K`, `4K`). Omit unless the user requested one.
- `--ref <path>`: reference image path for editing or style transfer (repeatable).
- `--output <path>`: target file path or directory (defaults to current working directory).
- `--list`: show the current cloud default and available image models/aliases.

After `oktt agy-img` saves the image, inspect it with `read_file` to verify visual quality before reporting the final file path to the user.
"""


def _owl_image_skill_path(config_dir):
    return Path(config_dir) / "skills" / OWL_IMAGE_SKILL_NAME / "SKILL.md"


def _skill_status(config_dir):
    path = _owl_image_skill_path(config_dir)
    if path.is_symlink():
        return "symlink"
    if not path.exists():
        return "add"
    try:
        if path.read_text(encoding="utf-8") == OWL_IMAGE_SKILL_CONTENT:
            return "same"
    except OSError:
        return "update"
    return "update"


def _write_owl_image_skill(config_dir):
    path = _owl_image_skill_path(config_dir)
    if path.is_symlink():
        raise ValueError(f"拒绝写入符号链接：{path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    import tempfile
    fd, tmp = tempfile.mkstemp(prefix=".oktt-skill-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(OWL_IMAGE_SKILL_CONTENT)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            with contextlib.suppress(OSError):
                os.unlink(tmp)
    return path


def _remove_owl_image_skill(skill_path):
    if not skill_path:
        return
    p = Path(skill_path)
    if p.is_symlink() or not p.is_file():
        return
    with contextlib.suppress(OSError):
        p.unlink()
    with contextlib.suppress(OSError):
        p.parent.rmdir()
    with contextlib.suppress(OSError):
        p.parent.parent.rmdir()


def _find_agy_record_key(agy_map, config_dir):
    if config_dir in agy_map:
        return config_dir
    target_norm = _norm_path(config_dir)
    for key in agy_map:
        if _norm_path(key) == target_norm:
            return key
    return config_dir


def _apply_instance_plan(prefix, state, config_dir, settings_path, original_data, plan):
    from sync_instances import read_settings, write_json

    agy_map = state.setdefault("agy_models", {})
    record_key = _find_agy_record_key(agy_map, str(config_dir))
    rec = dict(plan["new_record"])
    rec["path"] = str(settings_path)
    skill_path = _owl_image_skill_path(config_dir)
    if plan.get("skill_action") in ("add", "update"):
        _write_owl_image_skill(config_dir)
    if skill_path.is_file() and not skill_path.is_symlink():
        rec["skill_path"] = str(skill_path)
    if rec["managed"] or rec.get("skill_path"):
        agy_map[record_key] = rec
    else:
        agy_map.pop(record_key, None)
    # Persist recovery metadata before touching settings.json.
    write_json(prefix / "instances.json", state)

    if plan.get("models_changed"):
        current = read_settings(settings_path)
        if current != original_data:
            raise ValueError("配置正在变化，请重跑 oktt agy")
        write_json(settings_path, plan["new_data"])


def unconfigure_agy_models(prefix, *, locked=False):
    from sync_instances import instance_lock, load_state, read_settings, write_json

    prefix = Path(prefix).resolve()
    with nullcontext() if locked else instance_lock(prefix):
        state = load_state(prefix)
        agy_map = state.get("agy_models")
        if not isinstance(agy_map, dict) or not agy_map:
            return
        for key, record in list(agy_map.items()):
            if not isinstance(record, dict):
                del agy_map[key]
                continue
            settings_path = Path(record.get("path") or (Path(key) / "settings.json"))
            managed = set(record.get("managed") or [])
            if settings_path.exists() and not settings_path.is_symlink() and managed:
                with contextlib.suppress(OSError, ValueError):
                    data = read_settings(settings_path)
                    cfg = data.get("customModelsConfig")
                    models = cfg.get("customModels") if isinstance(cfg, dict) else None
                    if isinstance(models, dict):
                        for mid in managed:
                            models.pop(mid, None)
                        if not models and not record.get("had_models", False):
                            cfg.pop("customModels", None)
                            if not cfg and not record.get("had_config", False):
                                data.pop("customModelsConfig", None)
                        write_json(settings_path, data)
            _remove_owl_image_skill(record.get("skill_path"))
            del agy_map[key]
        if not agy_map:
            state.pop("agy_models", None)
        write_json(prefix / "instances.json", state)


def run_agy_command(
    prefix,
    options,
    *,
    home=None,
    environ=None,
    input_fn=input,
    print_fn=print,
    url=DEFAULT_MODELS_URL,
    timeout=8,
    _allow_insecure_test_url=False,
):
    from sync_instances import discover_instances, instance_lock, load_state, read_settings

    check_only = False
    auto_yes = False
    for opt in options:
        if opt == "--check":
            check_only = True
        elif opt in ("-y", "--yes"):
            auto_yes = True
        else:
            raise ValueError(f"agy 不支持参数: {opt}")

    print_fn("正在获取云端 AGY 模型清单...")
    catalog = fetch_cloud_agy_models(url=url, timeout=timeout, _allow_insecure_test_url=_allow_insecure_test_url)
    prefix = Path(prefix).resolve()
    if isinstance(catalog.get("image"), dict) and catalog["image"].get("models"):
        with contextlib.suppress(Exception):
            from agy_image import save_image_catalog_cache
            save_image_catalog_cache(prefix, catalog["image"])
    desired = catalog["customModels"]
    if catalog["status"] == "empty" and not desired:
        print_fn("云端尚未发布 AGY 模型清单（无活跃 AGY 账号或尚未同步），未修改任何本地配置。")
        return 0

    env = os.environ if environ is None else environ
    base_home = Path(home or Path.home()).expanduser()

    with instance_lock(prefix):
        state = load_state(prefix)
        agy_records = state.get("agy_models") if isinstance(state.get("agy_models"), dict) else {}

        discovered_agy = [(d, lbl) for kind, d, lbl in discover_instances() if kind == "agy"]
        gemini_dirs = [(d, lbl) for d, lbl in discovered_agy if is_gemini_provider_settings(d)]
        gemini_count = len(gemini_dirs)

        targets = []
        skipped = []
        for directory, label in discovered_agy:
            settings_path = Path(directory) / "settings.json"
            if not is_gemini_provider_settings(directory):
                skipped.append((label, settings_path, "非 Gemini API Key 模式（如 Google OAuth 直登）"))
                continue
            status, base_url, source_tag = resolve_owl_agy_source(
                directory, home=base_home, environ=env, gemini_instance_count=gemini_count
            )
            if status == "other":
                host = urllib.parse.urlsplit(base_url).hostname or base_url
                skipped.append((label, settings_path, f"非猫头鹰地址（{host}）"))
                continue
            if status != "owl":
                skipped.append((label, settings_path, "未检测到猫头鹰地址（owl.bbdao.vip / ok.bbdao.vip）"))
                continue
            data = read_settings(settings_path)
            existing_rec = agy_records.get(_find_agy_record_key(agy_records, directory))
            plan = _plan_instance_changes(data, existing_rec, desired)
            skill_act = _skill_status(directory)
            plan["models_changed"] = plan["changed"]
            plan["skill_action"] = skill_act if skill_act in ("add", "update") else ""
            if plan["skill_action"]:
                plan["changed"] = True
            targets.append((directory, label, settings_path, base_url, source_tag, data, plan))

        if skipped:
            print_fn("已跳过非猫头鹰 AGY 实例：")
            for label, settings_path, reason in skipped:
                print_fn(f"  - {label} ({settings_path})：{reason}")

        if not targets:
            print_fn("未发现使用猫头鹰地址（owl.bbdao.vip / ok.bbdao.vip）的 AGY 实例。")
            return 0

        changed_targets = [t for t in targets if t[6]["changed"]]
        for directory, label, settings_path, base_url, _src, _data, plan in targets:
            host = urllib.parse.urlsplit(base_url).hostname or base_url
            print_fn(f"\n实例：{label} ({host})")
            print_fn(f"  配置：{settings_path}")
            if not plan["changed"]:
                print_fn(f"  状态：已是最新（共 {len(plan['new_record']['managed'])} 项）")
                continue
            if plan["added"]:
                print_fn(f"  新增（{len(plan['added'])}）：")
                for mid, mlabel in plan["added"]:
                    print_fn(f"    + {mlabel}  [{mid}]")
            if plan["updated"]:
                print_fn(f"  更新（{len(plan['updated'])}）：")
                for mid, mlabel in plan["updated"]:
                    print_fn(f"    ~ {mlabel}  [{mid}]")
            if plan["removed"]:
                print_fn(f"  移除（{len(plan['removed'])}）：")
                for mid, mlabel in plan["removed"]:
                    print_fn(f"    - {mlabel}  [{mid}]")
            if plan.get("skill_action") == "add":
                print_fn(f"  生图触发：+ 新增猫头鹰实例内 {OWL_IMAGE_SKILL_NAME}（调用 oktt agy-img，零常驻）")
            elif plan.get("skill_action") == "update":
                print_fn(f"  生图触发：~ 更新猫头鹰实例内 {OWL_IMAGE_SKILL_NAME}")

        if not changed_targets:
            print_fn("\n✓ 所有猫头鹰 AGY 实例均已是最新。")
            return 0

        if check_only:
            print_fn("\n预览模式（--check），未写入任何配置。")
            return 0

        if not auto_yes:
            ans = input_fn("\n是否更新以上猫头鹰 AGY 配置？[Y/n]：").strip().lower()
            if ans and ans not in ("y", "yes"):
                print_fn("已取消。")
                return 0

        for directory, label, settings_path, _base, _src, data, plan in changed_targets:
            _apply_instance_plan(prefix, state, directory, settings_path, data, plan)
            print_fn(f"✓ 已更新 {label}。")

        print_fn("重启对应 AGY 会话后，即可在 /model 中选用最新模型。")
        return 0

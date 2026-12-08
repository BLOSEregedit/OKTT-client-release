#!/usr/bin/env python3
"""OKTT status line and Codex Stop hook. Uses only the Python standard library."""

import argparse
import contextlib
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
import re
from pathlib import Path
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.parse
import urllib.request


OWL_HOSTS = {"owl.bbdao.vip", "ok.bbdao.vip"}


def numeric(value):
    return type(value) in (int, float) and math.isfinite(value)


def timestamp(value):
    if numeric(value):
        return value
    if isinstance(value, str):
        try:
            date = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return date.timestamp() if date.tzinfo else None
        except ValueError:
            pass
    return None


def bar(pct):
    blocks = min(8, max(0, int(pct * 8 / 100 + .5)))
    return "█" * blocks + "░" * (8 - blocks)


def windows_text(windows, now):
    parts = []
    for window in windows if isinstance(windows, list) else []:
        if not isinstance(window, dict):
            continue
        minutes, pct = window.get("minutes"), window.get("used_percent")
        if not numeric(minutes) or minutes <= 0 or not numeric(pct) or pct < 0:
            continue
        reset = timestamp(window.get("resets_at"))
        if reset is not None and reset <= now:
            continue
        label = f"{minutes / 1440:g}d" if minutes >= 1440 else f"{minutes / 60:g}h"
        eta = ""
        if reset is not None:
            seconds = int(reset - now)
            duration = f"{seconds // 86400}d{seconds % 86400 // 3600:02d}h" if seconds >= 86400 else f"{seconds // 3600}h{seconds % 3600 // 60:02d}m"
            eta = f" ({duration})"
        parts.append(f"{label} {bar(pct)} {pct:.1f}%{eta}")
    return " | ".join(parts)


def quota_text(quota, now):
    if not isinstance(quota, dict) or quota.get("status", "ready") != "ready":
        return []
    if quota.get("kind") == "balance":
        remaining = quota.get("remaining_usd")
        if quota.get("source") == "ok" and quota.get("unit") == "USD" and numeric(remaining):
            return [f"Balance: ${remaining:.2f}"]
        return []
    pools = quota.get("pools")
    if isinstance(pools, dict):
        return [f"{name} {text}" for name in ("Gemini", "Claude") if (text := windows_text(pools.get(name), now))]
    text = windows_text(quota.get("windows"), now)
    return ["Limit: " + text] if text else []


def native_quota(payload):
    if isinstance(payload.get("quota"), dict):
        pools = {}
        for label, prefix in (("Gemini", "gemini"), ("Claude", "3p")):
            pools[label] = []
            for suffix, minutes in (("5h", 300), ("weekly", 10080)):
                entry = payload["quota"].get(f"{prefix}-{suffix}") or {}
                remaining = entry.get("remaining_fraction")
                if numeric(remaining) and 0 <= remaining <= 1 and entry.get("disabled") is not True:
                    pools[label].append({"minutes": minutes, "used_percent": (1 - remaining) * 100, "resets_at": entry.get("reset_time", entry.get("resets_at"))})
        return {"pools": pools}
    rate = payload.get("rate_limits") or {}
    windows = []
    for key, minutes in (("five_hour", 300), ("seven_day", 10080), ("primary", 300), ("secondary", 10080)):
        entry = rate.get(key) or {}
        pct = entry.get("used_percentage", entry.get("used_percent"))
        if numeric(pct):
            windows.append({"minutes": entry.get("window_minutes", minutes), "used_percent": pct, "resets_at": entry.get("resets_at")})
    return {"windows": windows}


def codex_payload(payload):
    """Read only the exact transcript and requested turn; never search sibling sessions."""
    path, turn = payload.get("transcript_path"), payload.get("turn_id")
    if not path or not turn:
        return payload
    result = {"model": payload.get("model", "")}
    active = False
    session_provider = None
    with open(path, encoding="utf-8") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            event = row.get("payload") or {}
            if row.get('type') == 'session_meta':
                session_provider = event.get('model_provider')
            if row.get("type") == "event_msg" and event.get("type") in ("task_started", "turn_started"):
                active = event.get("turn_id") == turn
                if active:
                    result.pop("rate_limits", None)
            if row.get("type") == "turn_context":
                active = event.get("turn_id") == turn
                if active:
                    result["model"] = event.get("model", result["model"])
                    result['_turn_started_at'] = timestamp(row.get('timestamp'))
                    result['_session_provider'] = session_provider
                    result['_current_turn'] = True
            if active and row.get("type") == "event_msg" and event.get("type") == "token_count":
                result["rate_limits"] = event.get("rate_limits") or {}
                info = event.get("info") or {}
                result["context_window"] = {"context_window_size": info.get("model_context_window"), "current_usage": info.get("last_token_usage") or {}}
    return result


def codex_source(payload, environ=None):
    """Resolve only the selected local provider, without reading other identities."""
    env = os.environ if environ is None else environ
    home = Path(env.get('CODEX_HOME') or Path.home() / '.codex').expanduser()
    config_path = home / 'config.toml'
    unknown = {'kind': 'unknown'}
    try:
        config = tomllib.loads(config_path.read_text()) if config_path.exists() else {}
        profile = config.get('profile')
        active = config
        if profile:
            settings = config.get('profiles', {}).get(profile)
            if not isinstance(settings, dict):
                return unknown
            active = {**config, **settings}
        selected = active.get('model_provider', 'openai')
        session_provider = payload.get('_session_provider')
        if session_provider and session_provider != selected:
            return unknown
        info = config.get('model_providers', {}).get(selected, {})
        if not isinstance(info, dict):
            return unknown
        base = info.get('base_url')
        if selected == 'openai':
            base = active.get('openai_base_url') or base or env.get('OPENAI_BASE_URL')
        if not base:
            return {'kind': 'official'} if selected == 'openai' else unknown
        if not isinstance(base, str):
            return unknown
        parsed = urllib.parse.urlsplit(base)
        if parsed.hostname in ('api.openai.com', 'chatgpt.com') and parsed.scheme == 'https':
            return {'kind': 'official'} if selected == 'openai' else unknown
        # Reject other providers before touching auth.json or their env variables.
        usage_url(base)
        if any(info.get(field) for field in ('auth', 'gateway_oauth', 'aws', 'experimental_bearer_token', 'http_headers', 'env_http_headers')):
            return unknown
        credential_path = None
        env_key = info.get('env_key')
        if env_key:
            if not isinstance(env_key, str):
                return unknown
            key = env.get(env_key, '')
        elif selected == 'openai' or info.get('requires_openai_auth') is True:
            key = env.get('OPENAI_API_KEY', '')
            if not key:
                if active.get('cli_auth_credentials_store', 'file') != 'file':
                    return unknown
                credential_path = home / 'auth.json'
                auth = json.loads(credential_path.read_text())
                if auth.get('auth_mode') not in (None, 'apikey', 'api_key') or auth.get('tokens'):
                    return unknown
                key = auth.get('OPENAI_API_KEY', '')
        else:
            return unknown
        if not isinstance(key, str) or not key or len(key) > 8192:
            return unknown
        started = payload.get('_turn_started_at')
        paths = [config_path] + ([credential_path] if credential_path else [])
        native_bound = (
            payload.get('_current_turn') is True and session_provider == selected
            and numeric(started) and all(path.exists() and path.stat().st_mtime <= started for path in paths)
        )
        return {'kind': 'owl', 'base': base, 'key': key, 'native_bound': native_bound}
    except (OSError, ValueError, TypeError, AttributeError):
        return unknown


def provider(cli, environ=None):
    env = os.environ if environ is None else environ
    if cli == "claude":
        return env.get("ANTHROPIC_BASE_URL", ""), env.get("ANTHROPIC_AUTH_TOKEN", env.get("ANTHROPIC_API_KEY", ""))
    return env.get("GOOGLE_GEMINI_BASE_URL", env.get("ANTHROPIC_BASE_URL", "")), env.get("GEMINI_API_KEY", env.get("ANTHROPIC_API_KEY", ""))


def usage_url(base):
    parsed = urllib.parse.urlsplit(base)
    if parsed.scheme != "https" or parsed.hostname not in OWL_HOSTS or parsed.username or parsed.password or parsed.port not in (None, 443) or parsed.query or parsed.fragment:
        raise ValueError("unsupported provider")
    path = parsed.path.rstrip("/")
    if not path.endswith("/v1"):
        path += "/v1"
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path + "/usage", "", ""))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def cache_path(base, key):
    identity = hashlib.sha256((base + "\0" + key).encode()).hexdigest()
    directory = Path.home() / ".cache/oktt"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory / (identity + ".json")


def refresh(base, key):
    path = cache_path(base, key)
    with open(path.with_suffix(".lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if path.exists() and time.time() - path.stat().st_mtime < 30:
            return
        quota = {"status": "unavailable"}
        try:
            request = urllib.request.Request(usage_url(base), headers={"Authorization": "Bearer " + key})
            with urllib.request.build_opener(NoRedirect).open(request, timeout=3) as response:
                data = response.read(262145)
                if len(data) <= 262144:
                    payload = json.loads(data)
                    if isinstance(payload, dict) and isinstance(payload.get("oktt"), dict):
                        quota = payload["oktt"]
        except (OSError, ValueError):
            pass
        temp = path.with_suffix(".tmp")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump({"sampled_at": time.time(), "quota": quota}, stream)
        os.replace(temp, path)


def owl_quota(base, key):
    usage_url(base)
    if not isinstance(key, str) or not key or len(key) > 8192:
        return {}
    path = cache_path(base, key)
    result = {}
    age = float("inf")
    with contextlib.suppress(OSError, ValueError):
        cached = json.loads(path.read_text())
        age = time.time() - cached["sampled_at"]
        if 0 <= age < 120 and isinstance(cached.get("quota"), dict):
            result = cached["quota"]
    if 0 <= age < 30:
        return result
    # Credentials travel over stdin, never process arguments or output.
    process = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "--refresh"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    process.stdin.write(json.dumps({"base": base, "key": key}).encode())
    process.stdin.close()
    return result


def tt_base(payload, cli):
    """Reuse a replaced TT renderer for its existing model/context/cost details."""
    manifest = Path(__file__).with_name("manifest.json")
    if not manifest.exists():
        return []
    try:
        record = json.loads(manifest.read_text()).get("configuration") or {}
        previous = record.get("previous")
        if cli == "codex":
            groups = previous if record.get("key") == "Stop" else []
            candidates = [h.get("command", "") for group in groups or [] for h in group.get("hooks", [])]
            instances = manifest.with_name("instances.json")
            if instances.exists():
                home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
                instance = json.loads(instances.read_text())["records"].get(str(home))
                if instance is not None:
                    candidates = [instance.get("tt_command") or ""]
                elif record.get("path") != str(home / "hooks.json"):
                    candidates = []
        else:
            candidates = [previous.get("command", "")] if isinstance(previous, dict) else []
        command = next((s for s in candidates if "token-tracker" in s or f"{cli}-statusline.py" in s), "")
        if not command:
            return []
        clean = {**payload, "rate_limits": {}, "quota": {}}
        result = subprocess.run(command, shell=True, input=json.dumps(clean), text=True, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=8)
        text = json.loads(result.stdout).get("systemMessage", "") if cli == "codex" else result.stdout
        lines = []
        for line in text.splitlines():
            plain = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line)
            if cli == "agy" and plain.startswith(("Gemini", "Claude")):
                continue
            if "Limit:" in line:
                if "Ctx " in line:
                    lines.append(line[line.index("Ctx "):])
            else:
                lines.append(line)
        return lines
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        return []


def render(payload, cli):
    data = codex_payload(payload) if cli == "codex" else payload
    model = data.get("model") or ""
    if isinstance(model, dict):
        model = model.get("display_name", model.get("id", ""))
    model = "".join(c for c in str(model) if c.isprintable())[:160]
    lines = ["Model: " + model] if model else []
    ctx = data.get("context_window") or {}
    size = ctx.get("context_window_size")
    used = (ctx.get("current_usage") or {}).get("input_tokens")
    if numeric(size) and size > 0 and numeric(used):
        lines.append(f"Ctx {bar(used / size * 100)} {used / size * 100:.1f}%")
    original = tt_base(payload, cli)
    if original:
        context = [line for line in lines if line.startswith("Ctx ")]
        lines = original + (context if not any("Ctx" in line for line in original) else [])
    quota = native_quota(data)
    source = codex_source(data) if cli == 'codex' else None
    if source is not None:
        if source['kind'] == 'unknown':
            quota = {}
        base, key = source.get('base', ''), source.get('key', '')
    else:
        base, key = provider(cli)
    if base:
        with contextlib.suppress(ValueError):
            usage_url(base)
            cached = owl_quota(base, key) if key else {}
            native = native_quota(data)
            native_bound = source.get('native_bound', False) if source is not None else True
            use_native = (cached.get('source') == 'upstream' and cached.get('status') in ('ready', 'scheduled')
                          and native_bound and quota_text(native, time.time()))
            quota = native if use_native else cached
    lines.extend(quota_text(quota, time.time()))
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--cli", choices=("codex", "claude", "agy"), default="claude")
    parser.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict):
            raise ValueError("invalid callback")
        if args.refresh:
            refresh(payload["base"], payload["key"])
            return
        output = render(payload, args.cli)
        print(json.dumps({"systemMessage": output}, ensure_ascii=False) if args.cli == "codex" else output)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print("{}" if args.cli == "codex" else "")


if __name__ == "__main__":
    main()

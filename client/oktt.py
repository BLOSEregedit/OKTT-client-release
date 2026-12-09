#!/usr/bin/env python3
"""OKTT status line and Codex Stop hook. Uses the Python standard library and bundled daily_runtime.zip."""

import argparse
import contextlib
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import tomllib
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from zipimport import zipimporter

try:
    import fcntl
except ImportError:
    fcntl = None
try:
    import msvcrt
except ImportError:
    msvcrt = None


OWL_HOSTS = {"owl.bbdao.vip", "ok.bbdao.vip"}
CONFLICTING_AUTH_HEADERS = {"authorization", "x-api-key", "x-goog-api-key"}
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
EMPTY_COLORS = {
    k: ""
    for k in (
        "project", "branch", "added", "deleted", "untracked",
        "label", "bar_ok", "bar_warn", "bar_danger",
        "tokens", "total", "duration", "model", "reset",
    )
}
MAX_TERMINAL_MAPPINGS = 20
COLD_REFRESH_WAIT_SECONDS = 2.5
CODEX_ANSI_MIN_VERSION = (0, 162, 0)
CA_BUNDLE_CANDIDATES = (
    "/etc/ssl/cert.pem",
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
)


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


def fmt_tokens(n):
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.0f}k"
    return str(n)


def fmt_window_duration(seconds):
    seconds = int(seconds)
    if seconds >= 86400:
        return f"{seconds // 86400}d{seconds % 86400 // 3600}h"
    return f"{seconds // 3600}h{seconds % 3600 // 60}m"


def fmt_duration(seconds):
    if seconds >= 86400:
        d, rem = int(seconds // 86400), int(seconds % 86400)
        return f"{d}d{rem // 3600}h"
    if seconds >= 3600:
        h, m = int(seconds // 3600), int((seconds % 3600) // 60)
        return f"{h}h{m}m"
    if seconds >= 60:
        return f"{int(seconds // 60)}min"
    return f"{int(seconds)}s"


def fmt_pct(pct):
    val = round(float(pct), 1)
    if val == 0:
        val = 0.0
    text = f"{val:.1f}"
    return (text[:-2] if text.endswith(".0") else text) + "%"


def bar(pct, width=8):
    pct = max(0.0, min(100.0, float(pct)))
    blocks = min(width, max(0, int(pct * width / 100 + 0.5)))
    return "█" * blocks + "░" * (width - blocks)


def _iter_windows(windows, now):
    items = []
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
        items.append((label, pct, reset))
    return items


def windows_text(windows, now, colors=None):
    parts = []
    use_color = bool(colors and colors.get("reset"))
    dim = "\033[2m" if use_color and colors.get("label") else ""
    for label, pct, reset in _iter_windows(windows, now):
        if use_color:
            eta = f" {dim}{colors['label']}({fmt_window_duration(reset - now)}){colors['reset']}" if reset is not None else ""
            parts.append(f"{colors['label']}{label}{colors['reset']} {_colored_bar(pct, 8, colors)}{eta}")
        else:
            eta = f" ({fmt_window_duration(reset - now)})" if reset is not None else ""
            parts.append(f"{label} {bar(pct)} {fmt_pct(pct)}{eta}")
    return " | ".join(parts)


def quota_text(quota, now, colors=None):
    if not isinstance(quota, dict) or quota.get("status", "ready") != "ready":
        return []
    use_color = bool(colors and colors.get("reset"))
    if quota.get("kind") == "balance":
        remaining = quota.get("remaining_usd")
        if quota.get("source") == "ok" and quota.get("unit") == "USD" and numeric(remaining):
            text = f"Balance: ${remaining:.2f}"
            return [f"{colors['label']}{text}{colors['reset']}"] if use_color else [text]
        return []
    pools = quota.get("pools")
    if isinstance(pools, dict):
        out = []
        for name in ("Gemini", "Claude"):
            if (text := windows_text(pools.get(name), now, colors=colors)):
                prefix = f"{colors['label']}{name}{colors['reset']}" if use_color else name
                out.append(f"{prefix} {text}")
        return out
    text = windows_text(quota.get("windows"), now, colors=colors)
    if not text:
        return []
    prefix = f"{colors['label']}Limit:{colors['reset']}" if use_color else "Limit:"
    return [f"{prefix} {text}"]


def native_quota(payload):
    if isinstance(payload.get("quota"), dict):
        pools = {}
        for label, prefix in (("Gemini", "gemini"), ("Claude", "3p")):
            pools[label] = []
            for suffix, minutes in (("5h", 300), ("weekly", 10080)):
                entry = payload["quota"].get(f"{prefix}-{suffix}") or {}
                remaining = entry.get("remaining_fraction")
                if numeric(remaining) and 0 <= remaining <= 1 and entry.get("disabled") is not True:
                    pools[label].append({
                        "minutes": minutes,
                        "used_percent": (1 - remaining) * 100,
                        "resets_at": entry.get("reset_time", entry.get("resets_at")),
                    })
        return {"pools": pools}
    rate = payload.get("rate_limits") or {}
    windows = []
    for key, minutes in (("five_hour", 300), ("seven_day", 10080), ("primary", 300), ("secondary", 10080)):
        entry = rate.get(key) or {}
        pct = entry.get("used_percentage", entry.get("used_percent"))
        if numeric(pct):
            windows.append({
                "minutes": entry.get("window_minutes", minutes),
                "used_percent": pct,
                "resets_at": entry.get("resets_at"),
            })
    return {"windows": windows}


def codex_payload(payload):
    """Read only the exact transcript and requested turn for quota; collect session stats for display."""
    path, turn = payload.get("transcript_path"), payload.get("turn_id")
    if not path or not turn:
        return payload
    result = {
        "model": payload.get("model", ""),
        "transcript_path": path,
        "cwd": payload.get("cwd", ""),
        "session_id": payload.get("session_id") or payload.get("thread_id") or "",
    }
    active = False
    session_provider = None
    with open(path, encoding="utf-8") as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            event = row.get("payload") or {}
            row_type = row.get("type")
            if row_type == "session_meta":
                session_provider = event.get("model_provider")
                result["session_id"] = result["session_id"] or event.get("id", "")
                result["cwd"] = result["cwd"] or event.get("cwd", "")
            if row_type == "event_msg" and event.get("type") in ("task_started", "turn_started"):
                active = event.get("turn_id") == turn
                if active:
                    result.pop("rate_limits", None)
            if row_type == "turn_context":
                if not result["cwd"] and isinstance(event.get("cwd"), str):
                    result["cwd"] = event["cwd"]
                active = event.get("turn_id") == turn
                if active:
                    result["model"] = event.get("model", result["model"])
                    if isinstance(event.get("effort"), str) and event.get("effort"):
                        result["_effort"] = event["effort"]
                    result["_turn_started_at"] = timestamp(row.get("timestamp"))
                    result["_session_provider"] = session_provider
                    result["_current_turn"] = True
            if row_type == "event_msg" and event.get("type") == "token_count":
                info = event.get("info") or {}
                if isinstance(info.get("total_token_usage"), dict):
                    result["_total_token_usage"] = info["total_token_usage"]
                if active:
                    result["rate_limits"] = event.get("rate_limits") or {}
                    result["context_window"] = {
                        "context_window_size": info.get("model_context_window"),
                        "current_usage": info.get("last_token_usage") or {},
                    }
    return result


def codex_source(payload, environ=None):
    """Resolve only the selected local provider, without reading other identities."""
    env = os.environ if environ is None else environ
    home = Path(env.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    config_path = home / "config.toml"
    unknown = {"kind": "unknown"}
    try:
        config = tomllib.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
        profile = config.get("profile")
        active = config
        if profile:
            settings = config.get("profiles", {}).get(profile)
            if not isinstance(settings, dict):
                return unknown
            active = {**config, **settings}
        selected = active.get("model_provider", "openai")
        session_provider = payload.get("_session_provider")
        if session_provider and session_provider != selected:
            return unknown
        info = config.get("model_providers", {}).get(selected, {})
        if not isinstance(info, dict):
            return unknown
        base = info.get("base_url")
        if selected == "openai":
            base = active.get("openai_base_url") or base or env.get("OPENAI_BASE_URL")
        if not base:
            return {"kind": "official"} if selected == "openai" else unknown
        if not isinstance(base, str):
            return unknown
        parsed = urllib.parse.urlsplit(base)
        if parsed.hostname in ("api.openai.com", "chatgpt.com") and parsed.scheme == "https":
            return {"kind": "official"} if selected == "openai" else unknown
        # Reject other providers before touching auth.json or their env variables.
        usage_url(base)
        if any(info.get(field) for field in ("auth", "gateway_oauth", "aws")):
            return unknown
        for header_field in ("http_headers", "env_http_headers"):
            headers = info.get(header_field)
            if headers:
                if not isinstance(headers, dict):
                    return unknown
                if any(not isinstance(k, str) or k.strip().lower() in CONFLICTING_AUTH_HEADERS for k in headers):
                    return unknown
        credential_path = None
        env_key = info.get("env_key")
        bearer_token = info.get("experimental_bearer_token")
        if bearer_token is not None:
            if not isinstance(bearer_token, str) or not bearer_token or env_key or info.get("requires_openai_auth") is True:
                return unknown
            key = bearer_token
        elif env_key:
            if not isinstance(env_key, str):
                return unknown
            key = env.get(env_key, "")
        elif selected == "openai" or info.get("requires_openai_auth") is True:
            key = env.get("OPENAI_API_KEY", "")
            if not key:
                if active.get("cli_auth_credentials_store", "file") != "file":
                    return unknown
                credential_path = home / "auth.json"
                auth = json.loads(credential_path.read_text(encoding="utf-8"))
                if auth.get("auth_mode") not in (None, "apikey", "api_key") or auth.get("tokens"):
                    return unknown
                key = auth.get("OPENAI_API_KEY", "")
        else:
            return unknown
        if not isinstance(key, str) or not key or len(key) > 8192:
            return unknown
        started = payload.get("_turn_started_at")
        paths = [config_path] + ([credential_path] if credential_path else [])
        native_bound = (
            payload.get("_current_turn") is True and session_provider == selected
            and numeric(started) and all(path.exists() and path.stat().st_mtime <= started for path in paths)
        )
        return {"kind": "owl", "base": base, "key": key, "native_bound": native_bound}
    except (OSError, ValueError, TypeError, AttributeError):
        return unknown


def provider(cli, environ=None):
    env = os.environ if environ is None else environ
    if cli == "claude":
        return env.get("ANTHROPIC_BASE_URL") or "", env.get("ANTHROPIC_AUTH_TOKEN") or env.get("ANTHROPIC_API_KEY") or ""
    base = env.get("GOOGLE_GEMINI_BASE_URL") or env.get("ANTHROPIC_BASE_URL") or ""
    key = (
        env.get("GEMINI_API_KEY")
        or env.get("GOOGLE_API_KEY")
        or env.get("ANTHROPIC_AUTH_TOKEN")
        or env.get("ANTHROPIC_API_KEY")
        or ""
    )
    return base, key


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


def _has_ca_certs(ctx):
    return ctx.cert_store_stats().get("x509_ca", 0) > 0


def _ssl_context():
    default_ctx = ssl.create_default_context()
    if _has_ca_certs(default_ctx):
        return default_ctx
    candidates = []
    with contextlib.suppress(ImportError, OSError):
        import certifi
        candidates.append(certifi.where())
    candidates.extend(CA_BUNDLE_CANDIDATES)
    for cafile in candidates:
        if cafile and os.path.isfile(cafile):
            with contextlib.suppress(ssl.SSLError, OSError):
                ctx = ssl.create_default_context(cafile=cafile)
                if _has_ca_certs(ctx):
                    return ctx
    if sys.platform == "darwin":
        with contextlib.suppress(OSError, subprocess.SubprocessError, ssl.SSLError):
            res = subprocess.run(
                ["/usr/bin/security", "find-certificate", "-a", "-p", "/System/Library/Keychains/SystemRootCertificates.keychain"],
                capture_output=True, text=True, timeout=2,
            )
            if res.returncode == 0 and "BEGIN CERTIFICATE" in res.stdout:
                ctx = ssl.create_default_context(cadata=res.stdout)
                if _has_ca_certs(ctx):
                    return ctx
    return default_ctx


def _curl_fetch_quota(target_url, key):
    if not target_url.startswith("https://"):
        return None
    if not isinstance(key, str) or not key or len(key) > 8192 or any(ord(c) < 32 or ord(c) >= 127 for c in key):
        return None
    curl_bin = shutil.which("curl") or ("/usr/bin/curl" if os.path.isfile("/usr/bin/curl") else "")
    if not curl_bin:
        return None
    escaped = key.replace("\\", "\\\\").replace('"', '\\"')
    config_input = f'header = "Authorization: Bearer {escaped}"\n'
    res = subprocess.run(
        [
            curl_bin, "--silent", "--show-error", "--max-time", "3",
            "--proto", "=https", "--max-redirs", "0", "--write-out", "\n%{http_code}",
            "--config", "-", target_url,
        ],
        input=config_input, text=True, capture_output=True, timeout=4,
    )
    body, _, code = res.stdout.rstrip("\r\n").rpartition("\n")
    status_code = code.strip()
    if res.returncode != 0:
        return None
    if status_code != "200":
        return {"status": "unavailable", "error": f"HTTP {status_code}"} if status_code.isdigit() else None
    if len(body.encode("utf-8")) > 262144:
        return None
    payload = json.loads(body)
    if isinstance(payload, dict) and isinstance(payload.get("oktt"), dict):
        return payload["oktt"]
    return None


def _acquire_file_lock(stream, nonblocking=False):
    if fcntl is not None:
        flags = fcntl.LOCK_EX | (fcntl.LOCK_NB if nonblocking else 0)
        fcntl.flock(stream.fileno(), flags)
        return
    if msvcrt is not None:
        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write("0" if hasattr(stream, "encoding") else b"0")
            stream.flush()
        stream.seek(0)
        mode = msvcrt.LK_NBLCK if nonblocking else msvcrt.LK_LOCK
        try:
            msvcrt.locking(stream.fileno(), mode, 1)
        except OSError as exc:
            if nonblocking:
                raise BlockingIOError from exc
            raise


def _release_file_lock(stream):
    if msvcrt is not None and fcntl is None:
        with contextlib.suppress(OSError):
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def refresh(base, key):
    path = cache_path(base, key)
    with open(path.with_suffix(".lock"), "a+", encoding="utf-8") as lock:
        try:
            _acquire_file_lock(lock, nonblocking=True)
        except BlockingIOError:
            return
        try:
            if path.exists() and time.time() - path.stat().st_mtime < 30:
                return
            quota = {"status": "unavailable"}
            target_url = usage_url(base)
            transport_failed = False
            try:
                request = urllib.request.Request(target_url, headers={"Authorization": "Bearer " + key})
                opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPSHandler(context=_ssl_context()))
                with opener.open(request, timeout=3) as response:
                    data = response.read(262145)
                    if len(data) <= 262144:
                        payload = json.loads(data)
                        if isinstance(payload, dict) and isinstance(payload.get("oktt"), dict):
                            quota = payload["oktt"]
            except urllib.error.HTTPError as exc:
                quota = {"status": "unavailable", "error": f"HTTP {exc.code}"}
            except urllib.error.URLError as exc:
                reason = exc.reason if isinstance(exc.reason, BaseException) else exc
                quota = {"status": "unavailable", "error": type(reason).__name__}
                transport_failed = True
            except (OSError, ValueError) as exc:
                quota = {"status": "unavailable", "error": type(exc).__name__}
                transport_failed = True
            if transport_failed:
                with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
                    curl_quota = _curl_fetch_quota(target_url, key)
                    if curl_quota is not None:
                        quota = curl_quota
            temp = path.with_suffix(".tmp")
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump({"sampled_at": time.time(), "quota": quota}, stream)
            os.replace(temp, path)
        finally:
            _release_file_lock(lock)


def _read_quota_cache(path):
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        cached = json.loads(path.read_text(encoding="utf-8"))
        age = time.time() - cached["sampled_at"]
        if 0 <= age < 120 and isinstance(cached.get("quota"), dict):
            return cached["quota"], age
        return {}, age
    return {}, float("inf")


def owl_quota(base, key):
    usage_url(base)
    if not isinstance(key, str) or not key or len(key) > 8192:
        return {}
    path = cache_path(base, key)
    result, age = _read_quota_cache(path)
    if 0 <= age < 30:
        return result
    # Credentials travel over stdin, never process arguments or output.
    popen_kwargs = {
        "stdin": subprocess.PIPE,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NO_WINDOW", 0)
            | getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
    else:
        popen_kwargs["start_new_session"] = True
    process = subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "--refresh"],
        **popen_kwargs,
    )
    process.stdin.write(json.dumps({"base": base, "key": key}).encode())
    process.stdin.close()
    if not result and COLD_REFRESH_WAIT_SECONDS > 0:
        wait = getattr(process, "wait", None)
        if callable(wait):
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                wait(timeout=COLD_REFRESH_WAIT_SECONDS)
                result, _ = _read_quota_cache(path)
    return result


def _ensure_daily_runtime():
    runtime = Path(__file__).with_name("daily_runtime.zip")
    if not runtime.is_file():
        return False
    runtime_str = str(runtime)
    if runtime_str not in sys.path:
        try:
            if zipimporter(runtime_str).find_spec("token_tracker") is None:
                return False
        except OSError:
            return False
        sys.path.insert(0, runtime_str)
    return True


def _git_status(cwd):
    if not cwd or not os.path.isdir(cwd):
        return "", 0, 0, 0

    def run(args):
        return subprocess.check_output(
            ["git", *args], cwd=cwd, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace", timeout=2,
        ).strip()

    try:
        branch = run(["branch", "--show-current"])
    except (OSError, subprocess.SubprocessError):
        return "", 0, 0, 0
    if not branch:
        return "", 0, 0, 0
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        if run(["status", "--porcelain", "--untracked-files=no"]):
            branch += "*"
    added = deleted = untracked = 0
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        for ln in run(["diff", "HEAD", "--numstat"]).splitlines():
            parts = ln.split("\t")
            if len(parts) >= 2:
                if parts[0].isdigit():
                    added += int(parts[0])
                if parts[1].isdigit():
                    deleted += int(parts[1])
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        untracked = sum(1 for ln in run(["ls-files", "--others", "--exclude-standard"]).splitlines() if ln.strip())
    return branch, added, deleted, untracked


def _render_project(cwd, colors=None):
    if not cwd:
        return ""
    name = os.path.basename(cwd.rstrip("/")) or cwd
    branch, added, deleted, untracked = _git_status(cwd)
    if colors is None:
        if not branch:
            return f"[{name}]"
        parts = [branch]
        if added:
            parts.append(f"+{added}")
        if deleted:
            parts.append(f"-{deleted}")
        if untracked:
            parts.append(f"?{untracked}")
        return f"[{name}]({' '.join(parts)})"
    if not branch:
        return f"\033[1m{colors['project']}[{name}]{colors['reset']}"
    inner = f"{colors['branch']}{branch}{colors['reset']}"
    if added:
        inner += f" {colors['added']}+{added}{colors['reset']}"
    if deleted:
        inner += f" {colors['deleted']}-{deleted}{colors['reset']}"
    if untracked:
        inner += f" {colors['untracked']}?{untracked}{colors['reset']}"
    return f"\033[1m{colors['project']}[{name}]{colors['reset']}({inner})"


def _codex_total_tokens(usage):
    if not isinstance(usage, dict):
        return 0
    return usage.get("total_tokens", 0) or (usage.get("input_tokens", 0) + usage.get("output_tokens", 0))


def _codex_session_cost(transcript_path, model, total_usage):
    if not _ensure_daily_runtime():
        return None
    try:
        from token_tracker.analyzer.cost import calculate_cost
        if transcript_path and os.path.isfile(transcript_path):
            from token_tracker.adapters.codex import load_session_snapshot
            snapshot = load_session_snapshot(transcript_path)
            entry = snapshot.usage_entry
            if entry is not None:
                if model:
                    entry.model = model
                cost = calculate_cost(entry)
                return cost if cost > 0 else None
        if not model or not isinstance(total_usage, dict):
            return None
        from token_tracker.adapters.codex import _usage_tokens
        from token_tracker.adapters.types import UsageEntry
        counts = _usage_tokens(total_usage)
        if counts is None or not any(counts):
            return None
        ordinary_in, total_out, written, cached = counts
        entry = UsageEntry(
            timestamp=datetime.now(timezone.utc),
            session_id="", message_id="", request_id="", model=model,
            input_tokens=ordinary_in, output_tokens=total_out,
            cache_creation_tokens=written, cache_read_tokens=cached,
            cost_usd=None, project="", agent_id="codex",
        )
        cost = calculate_cost(entry)
        return cost if cost > 0 else None
    except Exception:
        return None


def _terminal_info():
    term = {}
    if os.environ.get("ITERM_SESSION_ID"):
        term["iterm"] = os.environ["ITERM_SESSION_ID"]
    if os.environ.get("TMUX_PANE"):
        term["tmux"] = os.environ["TMUX_PANE"]
    return term


def _update_json_file(path, mutator):
    tmp = None
    lock = None
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = open(str(path) + ".lock", "a+", encoding="utf-8")
        with contextlib.suppress(ImportError, OSError):
            _acquire_file_lock(lock, nonblocking=False)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        updated = mutator(data)
        fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(updated, stream)
        os.replace(tmp, path)
        tmp = None
    except OSError:
        pass
    finally:
        if tmp:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
        if lock:
            _release_file_lock(lock)
            lock.close()


def _record_terminal_map(session_id):
    term = _terminal_info()
    if not session_id or not term:
        return
    path = Path.home() / ".config/token-tracker/tt-terminal-map.json"

    def mutate(data):
        term_map = data.get("_terminal_map") if isinstance(data.get("_terminal_map"), dict) else {}
        term_map.pop(session_id, None)
        term_map[session_id] = term
        for key in list(term_map)[:-MAX_TERMINAL_MAPPINGS]:
            del term_map[key]
        return {"_terminal_map": term_map}

    _update_json_file(path, mutate)


def _resolve_quota(data, source, cli):
    quota = native_quota(data)
    if source is not None:
        if source["kind"] == "unknown":
            quota = {}
        base, key = source.get("base", ""), source.get("key", "")
    else:
        base, key = provider(cli)
    if base:
        with contextlib.suppress(ValueError):
            usage_url(base)
            cached = owl_quota(base, key) if key else {}
            native = native_quota(data)
            native_bound = source.get("native_bound", False) if source is not None else True
            use_native = (
                cached.get("source") == "upstream"
                and cached.get("status") in ("ready", "scheduled")
                and native_bound
                and quota_text(native, time.time())
            )
            quota = native if use_native else cached
    return quota


def _clean_model_name(raw_model):
    if isinstance(raw_model, dict):
        raw_model = raw_model.get("display_name", raw_model.get("id", ""))
    return "".join(c for c in str(raw_model or "") if c.isprintable())[:160]


def _parse_semver(text):
    match = re.search(r"\b(\d+)\.(\d+)\.(\d+)\b", text or "")
    if not match:
        return None
    return tuple(int(part) for part in match.groups())


def _find_codex_binary():
    found = shutil.which("codex")
    if found:
        return found
    if os.name == "nt":
        candidates = [
            Path.home() / ".local/bin/codex.exe",
            Path.home() / ".local/bin/codex.cmd",
        ]
        appdata = os.environ.get("APPDATA")
        if appdata:
            candidates.append(Path(appdata) / "npm/codex.cmd")
    else:
        candidates = [
            Path.home() / ".local/bin/codex",
            Path("/opt/homebrew/bin/codex"),
            Path("/usr/local/bin/codex"),
        ]
    for candidate in candidates:
        with contextlib.suppress(OSError):
            if candidate.is_file() and (os.name == "nt" or os.access(candidate, os.X_OK)):
                return str(candidate)
    return ""


def _codex_supports_ansi():
    binary = _find_codex_binary()
    if not binary:
        return False
    try:
        st = os.stat(binary)
    except OSError:
        return False
    caps_path = Path.home() / ".cache/oktt/codex-caps.json"
    with contextlib.suppress(OSError, ValueError):
        cached = json.loads(caps_path.read_text(encoding="utf-8"))
        entry = cached.get(binary) if isinstance(cached, dict) else None
        if isinstance(entry, dict) and entry.get("mtime_ns") == st.st_mtime_ns and entry.get("size") == st.st_size:
            return bool(entry.get("ansi"))
    try:
        res = subprocess.run([binary, "--version"], capture_output=True, text=True, timeout=2)
    except (OSError, subprocess.SubprocessError):
        return False
    if res.returncode != 0:
        return False
    version = _parse_semver(res.stdout + "\n" + res.stderr)
    if version is None:
        return False
    supported = version >= CODEX_ANSI_MIN_VERSION

    def mutate(data):
        entries = {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}
        entries.pop(binary, None)
        entries[binary] = {"mtime_ns": st.st_mtime_ns, "size": st.st_size, "ansi": supported}
        for key in list(entries)[:-10]:
            del entries[key]
        return entries

    _update_json_file(caps_path, mutate)
    return supported


def _render_codex(payload, data, quota, source, colors=None):
    c = colors if (colors and colors.get("reset")) else None
    session_id = data.get("session_id") or payload.get("session_id") or payload.get("thread_id") or ""
    if session_id:
        _record_terminal_map(session_id)

    def wrap(role, text):
        return f"{c[role]}{text}{c['reset']}" if c else text

    line1 = []
    cwd = payload.get("cwd") or data.get("cwd") or ""
    proj = _render_project(cwd, c)
    if proj:
        line1.append(proj)

    total_usage = data.get("_total_token_usage")
    total = _codex_total_tokens(total_usage)
    if total:
        line1.append(wrap("total", f"Total: {fmt_tokens(total)}"))

    model = _clean_model_name(data.get("model"))
    session_provider = data.get("_session_provider")
    show_cost = (source is not None and source["kind"] == "owl") or (session_provider and session_provider != "openai")
    if show_cost:
        cost = _codex_session_cost(data.get("transcript_path") or payload.get("transcript_path"), model, total_usage)
        if cost is not None:
            line1.append(wrap("total", f"Cost: ${cost:.2f}" if cost >= 0.01 else f"Cost: ${cost:.4f}"))

    if model:
        effort = data.get("_effort") or ""
        if effort:
            model_text = f"Model: {model} {effort}"
        elif data.get("transcript_path") or data.get("_current_turn"):
            model_text = f"Model: {model} default"
        else:
            model_text = f"Model: {model}"
        line1.append(wrap("model", model_text))

    line2 = quota_text(quota, time.time(), colors=c)
    ctx = data.get("context_window") or {}
    size = ctx.get("context_window_size")
    used = (ctx.get("current_usage") or {}).get("input_tokens")
    if numeric(size) and size > 0 and numeric(used):
        pct = used / size * 100
        if c:
            line2.append(f"{c['label']}{fmt_tokens(size)} Ctx{c['reset']} {_colored_bar(pct, 8, c)}")
        else:
            line2.append(f"{fmt_tokens(size)} Ctx {bar(pct)} {fmt_pct(pct)}")

    lines = [" | ".join(part) for part in (line1, line2) if part]
    return "\n" + "\n".join(lines) if lines else ""


def _statusline_colors():
    if not _ensure_daily_runtime():
        return EMPTY_COLORS
    try:
        from token_tracker import config
        from token_tracker.ui import themes
        depth = "truecolor" if os.environ.get("COLORTERM", "") in ("truecolor", "24bit") else "256"
        return themes.theme_to_statusline_ansi(config.resolve_theme(), depth)
    except Exception:
        return EMPTY_COLORS


def _vlen(s):
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in ANSI_RE.sub("", s))


def _get_width():
    c = os.environ.get("COLUMNS")
    if c and c.isdigit() and int(c) > 0:
        return max(1, int(c) - 4)
    with contextlib.suppress(OSError):
        return max(1, os.get_terminal_size(2).columns - 4)
    if os.name != "nt" and fcntl is not None:
        with contextlib.suppress(OSError, ImportError):
            import struct
            import termios
            with open("/dev/tty", "r") as tty:
                res = fcntl.ioctl(tty, termios.TIOCGWINSZ, b"\x00" * 8)
                return max(1, struct.unpack("hh", res[:4])[1] - 4)
    return 116


def _colored_bar(pct, width, colors):
    pct = max(0.0, min(100.0, float(pct)))
    filled = round(pct / 100 * width)
    empty = width - filled
    tone = colors["bar_ok"] if pct < 50 else colors["bar_warn"] if pct < 80 else colors["bar_danger"]
    empty_str = f"{tone}{'░' * empty}{colors['reset']}" if pct > 0 and empty else "░" * empty
    return f"{tone}{'█' * filled}{colors['reset']}{empty_str} {colors['label']}{fmt_pct(pct)}{colors['reset']}"


def _claude_transcript_totals(path):
    inp = out = cache = 0
    seen = set()
    try:
        with open(path, encoding="utf-8") as stream:
            for line in stream:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if row.get("type") != "assistant":
                    continue
                msg = row.get("message") or {}
                key = f"{msg.get('id')}:{row.get('requestId')}"
                if key in seen:
                    continue
                seen.add(key)
                usage = msg.get("usage") or {}
                inp += usage.get("input_tokens", 0)
                out += usage.get("output_tokens", 0)
                cache += usage.get("cache_creation_input_tokens", 0) + usage.get("cache_read_input_tokens", 0)
    except OSError:
        return 0, 0, 0
    return inp, out, cache


def _sync_claude_status(payload, now):
    session_id = payload.get("session_id") or ""
    if not session_id and not payload.get("cost") and not payload.get("context_window"):
        return None
    path = Path.home() / ".config/token-tracker/tt-status.json"
    result = {"tps": None}

    def mutate(old):
        state = old.get("_tps_state") if isinstance(old.get("_tps_state"), dict) else {}
        term_map = old.get("_terminal_map") if isinstance(old.get("_terminal_map"), dict) else {}
        prev_api_ms = prev_tps = None
        if session_id and session_id in state:
            prev = state.get(session_id) or {}
            prev_api_ms, prev_tps = prev.get("api"), prev.get("tps")
        elif session_id and old.get("session_id") == session_id:
            prev_api_ms = (old.get("cost") or {}).get("total_api_duration_ms")
            prev_tps = old.get("_last_tps")
        cur_api_ms = (payload.get("cost") or {}).get("total_api_duration_ms")
        out_tokens = ((payload.get("context_window") or {}).get("current_usage") or {}).get("output_tokens", 0)
        tps = prev_tps
        if prev_api_ms is not None and cur_api_ms is not None:
            delta_ms = cur_api_ms - prev_api_ms
            if delta_ms >= 500 and out_tokens >= 20:
                candidate = out_tokens / (delta_ms / 1000)
                if round(candidate) > 0:
                    tps = candidate
        result["tps"] = tps
        if session_id:
            state.pop(session_id, None)
            state[session_id] = {"api": cur_api_ms, "tps": tps}
            for k in list(state)[:-MAX_TERMINAL_MAPPINGS]:
                del state[k]
            term_map.pop(session_id, None)
            term_map[session_id] = _terminal_info()
            for k in list(term_map)[:-MAX_TERMINAL_MAPPINGS]:
                del term_map[k]
        saved = dict(payload)
        saved["_tps_state"] = state
        saved["_terminal_map"] = term_map
        saved["_received_at"] = now.isoformat()
        return saved

    _update_json_file(path, mutate)
    return result["tps"]


def _format_window_variants(label, pct, reset, now, bar_w, colors):
    eta = ""
    if reset is not None and reset > now:
        dim = "\033[2m" if colors["label"] else ""
        eta = f" {dim}{colors['label']}({fmt_window_duration(reset - now)}){colors['reset']}"
    return (
        f"{colors['label']}{label}:{colors['reset']}{_colored_bar(pct, bar_w, colors)}{eta}",
        f"{colors['label']}{label}:{colors['reset']}{_colored_bar(pct, bar_w, colors)}",
        f"{colors['label']}{label}:{fmt_pct(pct)}{colors['reset']}",
    )


def _windows_variants(windows, now, bar_w, colors):
    return [
        _format_window_variants(label, pct, reset, now, bar_w, colors)
        for label, pct, reset in _iter_windows(windows, now)
    ]


def _render_pools_aligned(pools, ctx_parts, now, width, bar_w, colors):
    active_pools = []
    for name in ("Gemini", "Claude"):
        items = _iter_windows(pools.get(name), now)
        if items:
            active_pools.append((name, {label: (pct, reset) for label, pct, reset in items}, items))
    if not active_pools:
        return [ctx_parts[0]] if ctx_parts else []

    labels = list(dict.fromkeys(label for _, _, items in active_pools for label, _, _ in items))
    name_w = max(len(name) for name, _, _ in active_pools)
    dim = "\033[2m" if colors["label"] else ""

    def build_lines(idx, align):
        lines = []
        pct_widths = {}
        eta_widths = {}
        for label in labels:
            entries = [pool_map[label] for _, pool_map, _ in active_pools if label in pool_map]
            pct_widths[label] = max(len(fmt_pct(pct)) for pct, _ in entries)
            eta_widths[label] = max((len(f" ({fmt_window_duration(reset - now)})") if reset is not None and reset > now else 0) for _, reset in entries)

        for row_idx, (name, pool_map, _) in enumerate(active_pools):
            is_last_row = row_idx == len(active_pools) - 1
            last_col = max(col for col, label in enumerate(labels) if label in pool_map)
            cells = []
            for col, label in enumerate(labels):
                has_following = col < last_col or (is_last_row and bool(ctx_parts))
                if label not in pool_map:
                    if col < last_col:
                        slot_w = len(label) + 1 + (bar_w + 1 if idx < 2 else 0) + pct_widths[label] + (eta_widths[label] if idx == 0 else 0)
                        cells.append(" " * slot_w)
                    continue
                pct, reset = pool_map[label]
                pct_str = fmt_pct(pct)
                pct_pad = " " * (pct_widths[label] - len(pct_str)) if align else ""
                eta_plain = f" ({fmt_window_duration(reset - now)})" if idx == 0 and reset is not None and reset > now else ""
                eta_styled = f" {dim}{colors['label']}({fmt_window_duration(reset - now)}){colors['reset']}" if eta_plain else ""
                eta_pad = " " * (eta_widths[label] - len(eta_plain)) if (align and idx == 0 and has_following) else ""
                if idx < 2:
                    cells.append(f"{colors['label']}{label}:{colors['reset']}{_colored_bar(pct, bar_w, colors)}{pct_pad}{eta_styled}{eta_pad}")
                else:
                    cells.append(f"{colors['label']}{label}:{pct_str}{colors['reset']}{pct_pad}")
            prefix_pad = " " * (name_w - len(name)) if align else ""
            lines.append(f"{colors['label']}{name}{prefix_pad} {colors['reset']}" + " | ".join(cells))
        if ctx_parts:
            ctx_seg = ctx_parts[0] if idx < 2 else ctx_parts[1]
            if _vlen(lines[-1] + " | " + ctx_seg) <= width:
                lines[-1] = lines[-1] + " | " + ctx_seg
            else:
                lines.append(ctx_seg)
        return lines

    for idx in (0, 1, 2):
        lines = build_lines(idx, align=True)
        if all(_vlen(line) <= width for line in lines):
            return lines
    return build_lines(2, align=False)


def _render_statusline_quota_and_ctx(quota, ctx, now, width, bar_w, colors):
    ctx_pct = ctx.get("used_percentage")
    if not numeric(ctx_pct):
        size = ctx.get("context_window_size")
        used = (ctx.get("current_usage") or {}).get("input_tokens")
        if numeric(size) and size > 0 and numeric(used):
            ctx_pct = used / size * 100
        else:
            ctx_pct = None
    ctx_parts = []
    if numeric(ctx_pct):
        size = ctx.get("context_window_size") or 0
        prefix = f"{fmt_tokens(size)} " if numeric(size) and size > 0 else ""
        ctx_parts = [
            f"{colors['label']}{prefix}Ctx:{colors['reset']}{_colored_bar(ctx_pct, bar_w, colors)}",
            f"{colors['label']}{prefix}Ctx:{fmt_pct(ctx_pct)}{colors['reset']}",
        ]

    if not isinstance(quota, dict) or quota.get("status", "ready") != "ready":
        return [ctx_parts[0]] if ctx_parts else []

    if quota.get("kind") == "balance":
        remaining = quota.get("remaining_usd")
        if quota.get("source") == "ok" and quota.get("unit") == "USD" and numeric(remaining):
            segs = [f"{colors['label']}Balance: ${remaining:.2f}{colors['reset']}"]
            if ctx_parts:
                segs.append(ctx_parts[0])
            return [" | ".join(segs)]
        return [ctx_parts[0]] if ctx_parts else []

    pools = quota.get("pools")
    if isinstance(pools, dict):
        return _render_pools_aligned(pools, ctx_parts, now, width, bar_w, colors)

    rl_parts = _windows_variants(quota.get("windows"), now, bar_w, colors)
    if not rl_parts and not ctx_parts:
        return []
    for idx in (0, 1, 2):
        rl_seg = [p[idx] for p in rl_parts]
        ctx_seg = (ctx_parts[:1] if idx < 2 else ctx_parts[1:2]) if ctx_parts else []
        segs = rl_seg + ctx_seg
        if rl_seg:
            segs[0] = f"{colors['label']}Limit:{colors['reset']} {segs[0]}"
        joined = " | ".join(segs)
        if idx == 2 or _vlen(joined) <= width:
            return [joined]
    return []


def _render_statusline(payload, quota):
    now = datetime.now(timezone.utc)
    now_ts = now.timestamp()
    colors = _statusline_colors()
    width = _get_width()
    bar_w = 8 if width >= 100 else 6 if width >= 60 else 4
    tps = _sync_claude_status(payload, now)

    ctx = payload.get("context_window") or {}
    cost = payload.get("cost") or {}

    line1 = []
    project = (payload.get("workspace") or {}).get("project_dir", "") or payload.get("cwd", "")
    if project:
        line1.append(_render_project(project, colors))
    tpath = payload.get("transcript_path")
    if tpath:
        tin, tout, tcache = _claude_transcript_totals(tpath)
        if tin or tout or tcache:
            line1.append(f"{colors['total']}Total: {fmt_tokens(tin + tout + tcache)}{colors['reset']}")
    usd = cost.get("total_cost_usd")
    if numeric(usd):
        line1.append(f"{colors['total']}Cost: ${usd:.2f}{colors['reset']}")
    lines_added = cost.get("total_lines_added", 0)
    lines_removed = cost.get("total_lines_removed", 0)
    if lines_added or lines_removed:
        line1.append(
            f"{colors['total']}Code:{colors['reset']} "
            f"{colors['added']}+{lines_added}{colors['reset']} {colors['deleted']}-{lines_removed}{colors['reset']}"
        )
    while len(line1) > 1 and _vlen(" | ".join(line1)) > width:
        line1.pop()

    quota_lines = _render_statusline_quota_and_ctx(quota, ctx, now_ts, width, bar_w, colors)

    line3 = []
    total_in = ctx.get("total_input_tokens", 0)
    total_out = ctx.get("total_output_tokens", 0)
    cache_read = (ctx.get("current_usage") or {}).get("cache_read_input_tokens", 0)
    if total_in or total_out:
        tok = f"{colors['tokens']}Tokens: in {fmt_tokens(total_in)}, out {fmt_tokens(total_out)}"
        if cache_read:
            tok += f", cache {fmt_tokens(cache_read)}"
        line3.append(tok + colors["reset"])
    if numeric(tps) and tps > 0:
        line3.append(f"{colors['tokens']}Out TPS: {tps:.0f} tokens/s{colors['reset']}")
    while len(line3) > 1 and _vlen(" | ".join(line3)) > width:
        line3.pop()

    line4 = []
    model_name = _clean_model_name(payload.get("model"))
    if model_name:
        cleaned = re.sub(r"\s*\(.*?\)", "", model_name).strip()
        if cleaned:
            model_name = cleaned
        effort = (payload.get("effort") or {}).get("level", "")
        if effort:
            model_name += f"/{effort}"
        if "fast_mode" in payload:
            model_name += f"/{'fast' if payload.get('fast_mode') else 'nofast'}"
        line4.append(f"{colors['model']}Model: {model_name}{colors['reset']}")
    duration_ms = cost.get("total_duration_ms")
    if numeric(duration_ms) and duration_ms > 0:
        line4.append(f"{colors['duration']}Duration: {fmt_duration(duration_ms / 1000)}{colors['reset']}")
    repo_host = ((payload.get("workspace") or {}).get("repo") or {}).get("host", "")
    if repo_host:
        line4.append(f"{colors['model']}Remote: {repo_host.rsplit('.', 1)[0]}{colors['reset']}")
    while len(line4) > 1 and _vlen(" | ".join(line4)) > width:
        line4.pop()

    output = [" | ".join(line) for line in (line1,) if line] + quota_lines + [" | ".join(line) for line in (line3, line4) if line]
    return "\n".join(output)


def render(payload, cli):
    data = codex_payload(payload) if cli == "codex" else payload
    source = codex_source(data) if cli == "codex" else None
    quota = _resolve_quota(data, source, cli)
    if cli == "codex":
        colors = _statusline_colors() if _codex_supports_ansi() else None
        return _render_codex(payload, data, quota, source, colors=colors)
    return _render_statusline(data, quota)


def main():
    if os.name == "nt":
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            with contextlib.suppress(AttributeError, OSError):
                stream.reconfigure(encoding="utf-8", errors="replace")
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

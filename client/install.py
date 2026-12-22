#!/usr/bin/env python3
"""Install an isolated OKTT executable without changing existing CLI settings."""
import argparse
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import shlex
import subprocess
import sys
import copy
import tempfile

try:
    import fcntl
except ImportError:
    fcntl = None
try:
    import msvcrt
except ImportError:
    msvcrt = None


def _is_windows():
    return os.name == "nt"


def join_command(argv):
    return subprocess.list2cmdline(argv) if _is_windows() else shlex.join(argv)


def launcher_filename():
    return "oktt.cmd" if _is_windows() else "oktt"


@contextmanager
def install_lock(parent_dir):
    parent_dir.mkdir(parents=True, exist_ok=True)
    if not _is_windows() and fcntl is not None:
        descriptor = os.open(parent_dir, os.O_RDONLY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
        finally:
            os.close(descriptor)
        return
    lock_path = parent_dir / ".oktt.lock"
    with open(lock_path, "a+b") as stream:
        if msvcrt is not None:
            stream.seek(0, os.SEEK_END)
            if stream.tell() == 0:
                stream.write(b"0")
                stream.flush()
            stream.seek(0)
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise BlockingIOError("another OKTT installation is in progress") from exc
        try:
            yield
        finally:
            if msvcrt is not None:
                try:
                    stream.seek(0)
                    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass


def write_json(path, data):
    if path.is_symlink():
        raise ValueError("configuration symlink refused")
    fd, temporary = tempfile.mkstemp(prefix=".oktt-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(data, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def configure(prefix, cli, directory, replace=False, dry_run=False):
    path = directory / ("hooks.json" if cli == "codex" else "settings.json")
    if path.is_symlink():
        raise ValueError("configuration symlink refused")
    original = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(original, dict):
        raise ValueError("invalid CLI configuration")
    command = join_command([sys.executable, str(prefix / "oktt.py"), "--cli", cli])
    if cli == "codex":
        hooks = original.setdefault("hooks", {})
        previous_exists = "Stop" in hooks
        stops = hooks.setdefault("Stop", [])
        if not isinstance(stops, list):
            raise ValueError("invalid existing Stop hooks")
        for group in stops:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise ValueError("invalid existing Stop group")
        handler = {"type": "command", "command": command, "timeout": 10}
        if any(h == handler for group in stops for h in group["hooks"]):
            return None
        if stops and not replace:
            raise ValueError("Stop hook already configured")
        previous = copy.deepcopy(stops) if "Stop" in original.get("hooks", {}) else None
        installed = copy.deepcopy(stops) + [{"hooks": [handler]}]
        hooks["Stop"] = installed
        key = "Stop"
    else:
        previous_exists = "statusLine" in original
        installed = {"type": "command", "command": command}
        if original.get("statusLine") == installed:
            return None
        if "statusLine" in original and not replace:
            raise ValueError("statusLine already configured")
        previous = copy.deepcopy(original.get("statusLine"))
        original["statusLine"] = installed
        key = "statusLine"
    if not dry_run:
        directory.mkdir(parents=True, exist_ok=True)
        write_json(path, original)
    return {"path": str(path), "key": key, "installed": installed, "previous": previous, "previous_exists": previous_exists}


def manifest_configurations(manifest):
    records = []
    if isinstance(manifest.get("configuration"), dict):
        records.append(manifest["configuration"])
    if isinstance(manifest.get("configurations"), list):
        records.extend(item for item in manifest["configurations"] if isinstance(item, dict))
    return records


def upsert_configuration(manifest, record):
    if record is None:
        return False
    records = [
        copy.deepcopy(item)
        for item in manifest_configurations(manifest)
        if not (item.get("path") == record.get("path") and item.get("key") == record.get("key"))
    ]
    records.append(record)
    manifest.pop("configuration", None)
    manifest["configurations"] = records
    return True


def unconfigure(record):
    path = Path(record["path"])
    data = json.loads(path.read_text(encoding="utf-8"))
    container = data.get("hooks", {}) if record["key"] == "Stop" else data
    if container.get(record["key"]) != record["installed"]:
        raise ValueError("CLI configuration has local modifications")
    if record.get("previous_exists"):
        container[record["key"]] = record["previous"]
    else:
        del container[record["key"]]
    if record["key"] == "Stop" and not container:
        data.pop("hooks", None)
    write_json(path, data)


OKTT_LICENSE = """MIT License

Copyright (c) 2026 stormzhang
Copyright (c) 2026 OKTT contributors (OKTT customizations)

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""


FILES = ("oktt.py", "cc-switch.js", "sync_instances.py", "install.py", "daily_runtime.zip", "tt_setup.py", "cli_tools.py", "agy_models.py", "agy_image.py")


def installed_manifest(target):
    if target.is_symlink():
        raise ValueError("installation symlink refused")
    manifest_path = target / "manifest.json"
    if manifest_path.is_symlink():
        raise ValueError("manifest symlink refused")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = {k: v for k, v in manifest.items() if k not in ("configuration", "configurations", "launcher")}
    v1_files = set(FILES) - {"tt_setup.py", "cli_tools.py", "agy_models.py", "agy_image.py"}
    v2_files = set(FILES) - {"cli_tools.py", "agy_models.py", "agy_image.py"}
    v3_files = set(FILES) - {"agy_models.py", "agy_image.py"}
    v4_files = set(FILES) - {"agy_image.py"}
    supported = (
        {"oktt.py", "cc-switch.js"},
        (v1_files - {"daily_runtime.zip"}) | {"oktt"},
        v1_files | {"oktt"},
        v1_files | {"oktt", "LICENSE"},
        v2_files | {"oktt", "LICENSE"},
        v3_files | {"oktt", "LICENSE"},
        v3_files | {"oktt.cmd", "LICENSE"},
        v4_files | {"oktt", "LICENSE"},
        v4_files | {"oktt.cmd", "LICENSE"},
        set(FILES) | {"oktt", "LICENSE"},
        set(FILES) | {"oktt.cmd", "LICENSE"},
    )
    if set(files) not in supported:
        raise ValueError("invalid installation manifest")
    allowed = set(files) | {"manifest.json"}
    if "sync_instances.py" in files:
        allowed |= {"instances.json", "agy-image-cache.json"}
    if any(p.name not in allowed or p.is_symlink() or not p.is_file() for p in target.iterdir()):
        raise ValueError("installation contains other files")
    for name, digest in files.items():
        if hashlib.sha256((target / name).read_bytes()).hexdigest() != digest:
            raise ValueError("installation has local modifications")
    return manifest


def launch_command(target):
    if _is_windows():
        cmd = subprocess.list2cmdline([sys.executable, "-B", str(target / "sync_instances.py")])
        return f"@echo off\r\n{cmd} %*\r\n".encode("utf-8")
    return ("#!/bin/sh\nexec " + shlex.join([sys.executable, "-B", str(target / "sync_instances.py")]) + ' "$@"\n').encode()


def check_launcher(path, target):
    if _is_windows():
        if not path.exists() and not path.is_symlink():
            return
        if path.is_file() and not path.is_symlink():
            own_file = target / launcher_filename()
            data = path.read_bytes()
            if (own_file.is_file() and data == own_file.read_bytes()) or str(target / "sync_instances.py").encode("utf-8") in data:
                return
        raise ValueError("oktt command already exists")
    if path.is_symlink() and path.readlink() == target / "oktt":
        return
    if path.exists() or path.is_symlink():
        raise ValueError("oktt command already exists")


def install_managed_launcher(launcher, target):
    launcher.parent.mkdir(parents=True, exist_ok=True)
    if _is_windows():
        fd, temporary = tempfile.mkstemp(prefix=".oktt-cmd-", dir=launcher.parent)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(launch_command(target))
            os.replace(temporary, launcher)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
    elif not launcher.is_symlink():
        launcher.symlink_to(target / "oktt")


def remove_instances(target):
    if not (target / "instances.json").exists():
        return
    spec = importlib.util.spec_from_file_location("oktt_sync", target / "sync_instances.py")
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    target_str = str(target)
    added_path = target_str not in sys.path
    try:
        sys.dont_write_bytecode = True
        if added_path:
            sys.path.insert(0, target_str)
        spec.loader.exec_module(module)
        module.unconfigure_instances(target, locked=True)
    finally:
        sys.dont_write_bytecode = previous
        if added_path and target_str in sys.path:
            sys.path.remove(target_str)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, default=Path.home() / ".local/share/oktt")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--configure", choices=("codex", "claude", "agy"))
    parser.add_argument("--config-home", type=Path)
    parser.add_argument("--replace-existing", action="store_true")
    args = parser.parse_args()
    args.prefix.parent.mkdir(parents=True, exist_ok=True)
    with install_lock(args.prefix.parent):
        perform_install(args)


def perform_install(args):
    if sys.version_info < (3, 11):
        raise ValueError("Python 3.11 or newer required")
    if args.prefix.is_symlink():
        raise ValueError("installation symlink refused")
    target = args.prefix.resolve()
    default_target = Path.home() / ".local/share/oktt"
    managed_launcher = target == default_target.resolve()
    bin_name = launcher_filename()
    launcher = Path.home() / ".local/bin" / bin_name
    if args.uninstall:
        manifest = installed_manifest(target)
        if manifest.get("launcher"):
            check_launcher(launcher, target)
        remove_instances(target)
        for record in reversed(manifest_configurations(manifest)):
            if record.get("active", True):
                unconfigure(record)
        if manifest.get("launcher"):
            if _is_windows() and (launcher.is_file() or launcher.is_symlink()):
                launcher.unlink()
            elif not _is_windows() and launcher.is_symlink():
                launcher.unlink()
        shutil.rmtree(target)
        print("OKTT removed")
        return
    if managed_launcher:
        check_launcher(launcher, target)
    if target.exists():
        if not managed_launcher and not args.configure:
            raise ValueError("installation already exists")
        manifest = installed_manifest(target)
        config_home = None
        if args.configure:
            if args.config_home is None:
                raise ValueError("explicit --config-home required")
            config_home = args.config_home.resolve()
            configure(target, args.configure, config_home, args.replace_existing, dry_run=True)
        upgraded = False
        if managed_launcher:
            contents = {name: Path(__file__).with_name(name).read_bytes() for name in FILES}
            contents["LICENSE"] = OKTT_LICENSE.encode()
            contents[bin_name] = launch_command(target)
            replacement = {name: hashlib.sha256(data).hexdigest() for name, data in contents.items()}
            needs_upgrade = any(manifest.get(name) != digest for name, digest in replacement.items()) or manifest.get("launcher") != str(launcher)
            if needs_upgrade:
                for key in ("configuration", "configurations"):
                    if key in manifest:
                        replacement[key] = manifest[key]
                replacement["launcher"] = str(launcher)
                # Stage the entire replacement before moving the previous owned installation.
                staged = Path(tempfile.mkdtemp(prefix=".oktt-upgrade-", dir=target.parent))
                backup = staged.with_name(staged.name + "-previous")
                try:
                    for name, data in contents.items():
                        (staged / name).write_bytes(data)
                    if not _is_windows():
                        (staged / bin_name).chmod(0o700)
                    for name in ("instances.json", "agy-image-cache.json"):
                        if (target / name).exists():
                            shutil.copy2(target / name, staged / name)
                    write_json(staged / "manifest.json", replacement)
                    target.rename(backup)
                    try:
                        staged.rename(target)
                    except OSError:
                        backup.rename(target)
                        raise
                    shutil.rmtree(backup)
                finally:
                    if staged.exists():
                        shutil.rmtree(staged)
                manifest = replacement
                upgraded = True
            install_managed_launcher(launcher, target)
        if args.configure:
            record = configure(target, args.configure, config_home, args.replace_existing)
            try:
                if upsert_configuration(manifest, record):
                    write_json(target / "manifest.json", manifest)
            except BaseException:
                if record is not None:
                    unconfigure(record)
                raise
            print(f"OKTT configured {args.configure} at {config_home}.")
        elif upgraded or managed_launcher:
            print("OKTT updated. Run oktt to enable new instances.")
        return
    if args.configure and args.config_home is None:
        raise ValueError("explicit --config-home required")
    if args.configure:
        configure(target, args.configure, args.config_home.resolve(), args.replace_existing, dry_run=True)
    contents = {name: Path(__file__).with_name(name).read_bytes() for name in FILES}
    contents["LICENSE"] = OKTT_LICENSE.encode()
    target.mkdir(mode=0o700, parents=True, exist_ok=False)
    manifest = {}
    try:
        for name, content in contents.items():
            (target / name).write_bytes(content)
            manifest[name] = hashlib.sha256(content).hexdigest()
        command = launch_command(target)
        (target / bin_name).write_bytes(command)
        if not _is_windows():
            (target / bin_name).chmod(0o700)
        manifest[bin_name] = hashlib.sha256(command).hexdigest()
        if managed_launcher:
            manifest["launcher"] = str(launcher)
        if args.configure:
            upsert_configuration(manifest, configure(target, args.configure, args.config_home.resolve(), args.replace_existing))
        with open(target / "manifest.json", "x", encoding="utf-8", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
            json.dump(manifest, stream)
    except (OSError, ValueError, TypeError, KeyError):
        for record in reversed(manifest_configurations(manifest)):
            unconfigure(record)
        shutil.rmtree(target)
        raise

    if managed_launcher:
        install_managed_launcher(launcher, target)
        print("OKTT installed. Run oktt to enable instances.")
        if str(launcher.parent) not in os.get_exec_path():
            if _is_windows():
                print(f"Add {launcher.parent} to PATH, or run {launcher}.")
            else:
                print("Add ~/.local/bin to PATH, or run ~/.local/bin/oktt.")
    else:
        print(str(target / bin_name))


if __name__ == "__main__":
    if _is_windows():
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except (AttributeError, OSError):
                pass
    try:
        main()
    except (OSError, ValueError) as error:
        print("OKTT installation refused: " + str(error), file=sys.stderr)
        sys.exit(1)

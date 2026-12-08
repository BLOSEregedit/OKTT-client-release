#!/usr/bin/env python3
"""Install an isolated OKTT executable without changing existing CLI settings."""
import argparse
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import shlex
import sys
import copy
import tempfile


def write_json(path, data):
    if path.is_symlink():
        raise ValueError("configuration symlink refused")
    fd, temporary = tempfile.mkstemp(prefix=".oktt-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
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
    original = json.loads(path.read_text()) if path.exists() else {}
    if not isinstance(original, dict):
        raise ValueError("invalid CLI configuration")
    command = shlex.join([sys.executable, str(prefix / "oktt.py"), "--cli", cli])
    if cli == "codex":
        hooks = original.setdefault("hooks", {})
        previous_exists = "Stop" in hooks
        stops = hooks.setdefault("Stop", [])
        if stops and not replace:
            raise ValueError("Stop hook already configured")
        previous = copy.deepcopy(stops) if "Stop" in original.get("hooks", {}) else None
        kept = []
        for group in stops:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise ValueError("invalid existing Stop group")
            handlers = [h for h in group.get("hooks", []) if not any(token in h.get("command", "") for token in ("token-tracker", "codex-statusline.py"))]
            if handlers:
                kept.append({**group, "hooks": handlers})
        installed = kept + [{"hooks": [{"type": "command", "command": command, "timeout": 10}]}]
        hooks["Stop"] = installed
        key = "Stop"
    else:
        previous_exists = "statusLine" in original
        if "statusLine" in original and not replace:
            raise ValueError("statusLine already configured")
        previous = copy.deepcopy(original.get("statusLine"))
        installed = {"type": "command", "command": command}
        original["statusLine"] = installed
        key = "statusLine"
    if not dry_run:
        directory.mkdir(parents=True, exist_ok=True)
        write_json(path, original)
    return {"path": str(path), "key": key, "installed": installed, "previous": previous, "previous_exists": previous_exists}


def unconfigure(record):
    path = Path(record["path"])
    data = json.loads(path.read_text())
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


FILES = ("oktt.py", "cc-switch.js", "sync_instances.py", "install.py", "daily_runtime.zip", "tt_setup.py")


def installed_manifest(target):
    if target.is_symlink():
        raise ValueError("installation symlink refused")
    manifest_path = target / "manifest.json"
    if manifest_path.is_symlink():
        raise ValueError("manifest symlink refused")
    manifest = json.loads(manifest_path.read_text())
    files = {k: v for k, v in manifest.items() if k not in ("configuration", "launcher")}
    previous = (set(FILES) - {"tt_setup.py"}) | {"oktt"}
    supported = ({"oktt.py", "cc-switch.js"}, previous - {"daily_runtime.zip"},
                 previous, previous | {"LICENSE"}, set(FILES) | {"oktt", "LICENSE"})
    if set(files) not in supported:
        raise ValueError("invalid installation manifest")
    allowed = set(files) | {"manifest.json"}
    if "sync_instances.py" in files:
        allowed |= {"instances.json"}
    if any(p.name not in allowed or p.is_symlink() or not p.is_file() for p in target.iterdir()):
        raise ValueError("installation contains other files")
    for name, digest in files.items():
        if hashlib.sha256((target / name).read_bytes()).hexdigest() != digest:
            raise ValueError("installation has local modifications")
    return manifest


def launch_command(target):
    return ("#!/bin/sh\nexec " + shlex.join([sys.executable, "-B", str(target / "sync_instances.py")]) + ' "$@"\n').encode()


def check_launcher(path, target):
    if path.is_symlink() and path.readlink() == target / "oktt":
        return
    if path.exists() or path.is_symlink():
        raise ValueError("oktt command already exists")


def remove_instances(target):
    if not (target / "instances.json").exists():
        return
    spec = importlib.util.spec_from_file_location("oktt_sync", target / "sync_instances.py")
    module = importlib.util.module_from_spec(spec)
    previous = sys.dont_write_bytecode
    try:
        sys.dont_write_bytecode = True
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    module.unconfigure_instances(target, locked=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--prefix", type=Path, default=Path.home() / ".local/share/oktt")
    parser.add_argument("--uninstall", action="store_true")
    parser.add_argument("--configure", choices=("codex", "claude", "agy"))
    parser.add_argument("--config-home", type=Path)
    parser.add_argument("--replace-existing", action="store_true")
    args = parser.parse_args()
    args.prefix.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(args.prefix.parent, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        perform_install(args)
    finally:
        os.close(descriptor)


def perform_install(args):
    if sys.version_info < (3, 11):
        raise ValueError("Python 3.11 or newer required")
    if args.prefix.is_symlink():
        raise ValueError("installation symlink refused")
    target = args.prefix.resolve()
    default_target = Path.home() / ".local/share/oktt"
    managed_launcher = target == default_target.resolve()
    launcher = Path.home() / ".local/bin/oktt"
    if args.uninstall:
        manifest = installed_manifest(target)
        if manifest.get("launcher"):
            check_launcher(launcher, target)
        remove_instances(target)
        record = manifest.get("configuration")
        if record and record.get("active", True):
            unconfigure(record)
        if manifest.get("launcher") and launcher.is_symlink():
            launcher.unlink()
        shutil.rmtree(target)
        print("OKTT removed")
        return
    if managed_launcher:
        check_launcher(launcher, target)
    if target.exists():
        if not managed_launcher or args.configure:
            raise ValueError("installation already exists")
        manifest = installed_manifest(target)
        contents = {name: Path(__file__).with_name(name).read_bytes() for name in FILES}
        contents["LICENSE"] = OKTT_LICENSE.encode()
        contents["oktt"] = launch_command(target)
        replacement = {name: hashlib.sha256(data).hexdigest() for name, data in contents.items()}
        for key in ("configuration",):
            if key in manifest:
                replacement[key] = manifest[key]
        replacement["launcher"] = str(launcher)
        # Stage the entire replacement before moving the previous owned installation.
        staged = Path(tempfile.mkdtemp(prefix=".oktt-upgrade-", dir=target.parent))
        backup = staged.with_name(staged.name + "-previous")
        try:
            for name, data in contents.items():
                (staged / name).write_bytes(data)
            (staged / "oktt").chmod(0o700)
            for name in ("instances.json",):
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
        launcher.parent.mkdir(parents=True, exist_ok=True)
        if not launcher.is_symlink():
            launcher.symlink_to(target / "oktt")
        print("OKTT updated. Run oktt to enable new instances.")
        return
    if args.configure and args.config_home is None:
        raise ValueError("explicit --config-home required")
    if args.configure:
        config = args.config_home / ("hooks.json" if args.configure == "codex" else "settings.json")
        current = json.loads(config.read_text()) if config.exists() else {}
        if config.is_symlink() or not isinstance(current, dict):
            raise ValueError("invalid CLI configuration")
        if not args.replace_existing and ((args.configure == "codex" and current.get("hooks", {}).get("Stop")) or (args.configure != "codex" and "statusLine" in current)):
            raise ValueError("existing CLI handler")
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
        (target / "oktt").write_bytes(command)
        (target / "oktt").chmod(0o700)
        manifest["oktt"] = hashlib.sha256(command).hexdigest()
        if managed_launcher:
            manifest["launcher"] = str(launcher)
        if args.configure:
            manifest["configuration"] = configure(target, args.configure, args.config_home.resolve(), args.replace_existing)
        with open(target / "manifest.json", "x", opener=lambda path, flags: os.open(path, flags, 0o600)) as stream:
            json.dump(manifest, stream)
    except (OSError, ValueError, TypeError, KeyError):
        if manifest.get("configuration"):
            unconfigure(manifest["configuration"])
        shutil.rmtree(target)
        raise

    if managed_launcher:
        launcher.parent.mkdir(parents=True, exist_ok=True)
        launcher.symlink_to(target / "oktt")
        print("OKTT installed. Run oktt to enable instances.")
        if str(launcher.parent) not in os.get_exec_path():
            print("Add ~/.local/bin to PATH, or run ~/.local/bin/oktt.")
    else:
        print(str(target / "oktt"))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        print("OKTT installation refused: " + str(error), file=sys.stderr)
        sys.exit(1)

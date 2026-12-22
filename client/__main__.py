"""Install the downloaded client archive with python3 oktt-client.zip."""

from pathlib import Path
import subprocess
import sys
import tempfile
from zipfile import ZipFile


def main():
    with tempfile.TemporaryDirectory(prefix="oktt-install-") as directory:
        target = Path(directory)
        with ZipFile(sys.argv[0]) as archive:
            for name in ("install.py", "oktt.py", "sync_instances.py", "tt_setup.py", "cli_tools.py", "agy_models.py", "agy_image.py", "cc-switch.js", "daily_runtime.zip"):
                (target / name).write_bytes(archive.read("client/" + name))
        return subprocess.call([sys.executable, str(target / "install.py"), *sys.argv[1:]])


if __name__ == "__main__":
    raise SystemExit(main())

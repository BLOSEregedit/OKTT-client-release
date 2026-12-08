import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('package_client', ROOT / 'ops/package_client.py')
package = importlib.util.module_from_spec(spec)
spec.loader.exec_module(package)


class PackageClientTests(unittest.TestCase):
    def test_deterministic_archive_contains_licenses_and_executable_entry(self):
        (ROOT / '.tmp').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=ROOT / '.tmp') as temporary:
            directory = Path(temporary)
            for name in package.FILES:
                path = directory / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('fixture\n')
            with patch.object(package, 'ROOT', directory):
                first = package.build(directory / 'one.zip')
                second = package.build(directory / 'two.zip')
            self.assertEqual(first, second)
            with zipfile.ZipFile(directory / 'one.zip') as archive:
                self.assertEqual(set(archive.namelist()),
                                 (set(package.FILES) - {'client/__main__.py'}) | {'__main__.py'})

    def test_missing_license_refuses_build_before_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with patch.object(package, 'ROOT', directory):
                with self.assertRaises(ValueError):
                    package.build(directory / 'client.zip')
            self.assertFalse((directory / 'client.zip').exists())

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from package_ocp_lite import OPTIONS, REQUIRED, add_options, package


class TestOcpZip(unittest.TestCase):
    def test_archive(self):
        with TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "input.zip", Path(tmp) / "output.zip"
            with ZipFile(src, "w") as z:
                z.writestr("tool/.env.custom", "IMAGE=test\n")
                z.writestr("tool/deploy.sh", "#!/bin/bash")
            package(src, out)
            with ZipFile(out) as z:
                env = z.read("tool/.env.custom")
                self.assertEqual(env, add_options(env))
                for key in OPTIONS:
                    self.assertIn(f"# {key}=".encode(), env)
                for item in REQUIRED:
                    self.assertTrue(z.read("tool/ocp-lite-security/" + item))

    def test_keep_explicit_value(self):
        data = add_options(b"SANDBOX_TYPE=off\n")
        self.assertEqual(data.count(b"SANDBOX_TYPE="), 1)
        self.assertIn(b"SANDBOX_TYPE=off", data)

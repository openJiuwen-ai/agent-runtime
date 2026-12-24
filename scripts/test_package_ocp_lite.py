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

    def test_invalid_layout(self):
        with TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "input.zip", Path(tmp) / "output.zip"
            for count in (0, 2):
                with ZipFile(src, "w") as z:
                    for index in range(count):
                        z.writestr(f"{index}/.env.custom", "")
                with self.assertRaisesRegex(ValueError, f".env.custom, found {count}"):
                    package(src, out)
                self.assertFalse(out.exists())

    def test_retry_after_write_failure_and_no_overwrite(self):
        with TemporaryDirectory() as tmp:
            src, out = Path(tmp) / "input.zip", Path(tmp) / "output.zip"
            for data in (bytes([255]), b""):
                with ZipFile(src, "w") as z:
                    z.writestr("tool/deploy.sh", "")
                    z.writestr("tool/.env.custom", data)
                if data:
                    with self.assertRaises(UnicodeDecodeError):
                        package(src, out)
                    self.assertEqual(list(Path(tmp).iterdir()), [src])
                else:
                    package(src, out)
            original = out.read_bytes()
            with self.assertRaises(FileExistsError):
                package(src, out)
            self.assertEqual(out.read_bytes(), original)

    def test_keep_explicit_value(self):
        data = add_options(b"SANDBOX_TYPE=off\n")
        self.assertEqual(data.count(b"SANDBOX_TYPE="), 1)
        self.assertIn(b"SANDBOX_TYPE=off", data)

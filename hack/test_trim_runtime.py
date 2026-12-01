#!/usr/bin/env python3
import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("trim_runtime", Path(__file__).with_name("trim-runtime.py"))
trim = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trim)


class RuntimeTests(unittest.TestCase):
    def test_loaders_for_supported_architectures(self):
        for loader in ("/lib64/ld-linux-x86-64.so.2", "/lib/ld-linux-aarch64.so.1",
                       "/lib64/ld64.so.2", "/lib64/ld64.so.1"):
            with self.subTest(loader=loader):
                self.assertEqual(trim.dependencies("libc.so.6 => /lib64/libc.so.6 (0x01)\n"
                                                   + loader + " (0x02)"),
                                 ["/lib64/libc.so.6", loader])

    def test_missing_library_fails(self):
        with self.assertRaisesRegex(RuntimeError, "not found"):
            trim.dependencies("libgpgme.so.11 => not found")

    def test_missing_required_file_fails(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as out:
            with self.assertRaises(FileNotFoundError):
                trim.copy_path(Path(root), Path(out), "/missing")

    def test_inventory_describes_retained_files_not_full_rpm(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as out:
            root, out = Path(root), Path(out)
            (root / "library").write_bytes(b"retained library")
            trim.copy_path(root, out, "/library")
            sbom = trim.inventory(root, out, {"/library": ("example", "0", "1-1", "x86_64"),
                                               "/removed": ("unused", "0", "1-1", "x86_64")})
            self.assertEqual([p["name"] for p in sbom["packages"]], ["example"])
            self.assertFalse(sbom["packages"][0]["filesAnalyzed"])
            self.assertEqual([f["fileName"] for f in sbom["files"]], ["./library"])
            self.assertEqual(sbom["files"][0]["checksums"][0]["algorithm"], "SHA256")
            with self.assertRaisesRegex(RuntimeError, "No RPM provenance"):
                trim.inventory(root, out, {})

    def test_absolute_symlink_target_stays_in_runtime(self):
        with tempfile.TemporaryDirectory() as root, tempfile.TemporaryDirectory() as out:
            root, out = Path(root), Path(out)
            (root / "target").write_text("runtime content")
            (root / "link").symlink_to("/target")
            trim.copy_path(root, out, "/link")
            self.assertEqual((out / "link").readlink(), Path("/target"))
            self.assertEqual((out / "target").read_text(), "runtime content")


if __name__ == "__main__":
    unittest.main()

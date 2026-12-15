import hashlib
import io
from pathlib import Path
import runpy
import tarfile
import tempfile
import unittest

unpack = runpy.run_path(str(Path(__file__).with_name("hive-isolated-test")))["unpack"]


class TestPackage(unittest.TestCase):
    def unpack(self, name, kind=tarfile.REGTYPE, digest=None):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as t:
            member = tarfile.TarInfo(name)
            member.type = kind
            t.addfile(member)
        raw = stream.getvalue()
        with tempfile.TemporaryDirectory() as dest:
            unpack(raw, digest or hashlib.sha256(raw).hexdigest(), Path(dest))
            self.assertTrue((Path(dest) / name).is_file())

    def test_package(self):
        self.unpack("backend/check.py")
        with self.assertRaises(ValueError):
            self.unpack("backend/check.py", digest="wrong")

    def test_unsafe(self):
        for name in ["../other", "/etc/file", "backend/.env", ".git/config"]:
            with self.assertRaises(ValueError):
                self.unpack(name)
        for kind in [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.FIFOTYPE]:
            with self.assertRaises(ValueError):
                self.unpack("path", kind)

if __name__ == "__main__":
    unittest.main()

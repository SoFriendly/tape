from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from zipfile import ZipFile

from tools.studio_release import verify_modules


class ReleaseModules(TestCase):
    def test_stale_build_cache(self):
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / "tape"
            source.mkdir()
            (source / "ci.py").write_bytes(b"current")
            wheel = Path(tmp) / "project.whl"
            expected = {"tape/ci.py": b"current"}
            for contents in (
                {},
                {"tape/ci.py": b"old"},
                expected | {"tape/removed.py": b""},
                expected,
            ):
                with ZipFile(wheel, "w") as archive:
                    for path, data in contents.items():
                        archive.writestr(path, data)
                if contents == expected:
                    verify_modules(wheel, source)
                else:
                    with self.assertRaises(SystemExit):
                        verify_modules(wheel, source)

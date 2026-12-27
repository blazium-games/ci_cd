import hashlib
from pathlib import Path
import subprocess
import tempfile
import unittest

from release_checksums import manifest


def asset(name, data):
    return dict(name=name, state="uploaded", digest="sha256:" + hashlib.sha256(data).hexdigest())


class Checksums(unittest.TestCase):
    def test_full_and_partial_releases(self):
        editor = asset("editor.zip", b"editor")
        template = asset("mono.tpz", b"template")
        for pages in ([[editor]], [[template]], [[template], [editor]]):
            with self.subTest(pages=pages), tempfile.TemporaryDirectory() as tmp:
                data = manifest(pages + [[asset("checksum.txt", b"old")]])
                self.assertEqual(len(data.splitlines()), len(pages))
                self.assertEqual(data, manifest(pages + [[asset("checksum.txt", data)]], data))
                Path(tmp, "editor.zip").write_bytes(b"editor")
                Path(tmp, "mono.tpz").write_bytes(b"template")
                subprocess.run(["sha256sum", "-c", "-"], cwd=tmp, input=data, check=True)

    def test_reject_incomplete_or_ambiguous_lists(self):
        item = asset("editor.zip", b"data")
        for page in ([], [item, item], [dict(item, state="starter")], [dict(item, digest=None)],
                     [dict(item, digest="sha256:bad")], [dict(item, name="../editor.zip")]):
            with self.subTest(page=page), self.assertRaises(ValueError):
                manifest([page])

    def test_verify_checks_both_coverage_and_upload(self):
        item = asset("editor.zip", b"data")
        data = manifest([[item]])
        for page in ([item], [item, asset("checksum.txt", b"old")],
                     [item, asset("checksum.txt", data), asset("other.tpz", b"new")]):
            with self.subTest(page=page), self.assertRaises(ValueError):
                manifest([page], data)


if __name__ == "__main__":
    unittest.main()

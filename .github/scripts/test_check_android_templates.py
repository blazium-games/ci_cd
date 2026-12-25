#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import io
from pathlib import Path
import struct
import tempfile
import unittest
import zipfile

import check_android_templates as check


def library(alignment):
    header = bytearray(64)
    header[:5] = b"\x7fELF\x02"
    struct.pack_into("<Q", header, 32, 64)
    struct.pack_into("<HH", header, 54, 56, 2)
    parts = bytearray(112)
    struct.pack_into("<I", parts, 0, 4)
    struct.pack_into("<Q", parts, 48, 4)
    struct.pack_into("<I", parts, 56, 1)
    struct.pack_into("<Q", parts, 56 + 48, alignment)
    return bytes(header + parts)


def manifest(target):
    ids = struct.pack("<HHIII", 0x0180, 8, 16, 0x0101020C, check.TARGET_SDK_ATTRIBUTE)
    names = b"".join(struct.pack("<IIIHBBI", 0xFFFFFFFF, i, 0xFFFFFFFF, 8, 0, 16, v) for i, v in enumerate((24, target)))
    element = struct.pack("<HHIII", 0x0102, 16, 36 + len(names), 1, 0xFFFFFFFF) + struct.pack("<IIHHHHHH", 0xFFFFFFFF, 0, 20, 20, 2, 0, 0, 0) + names
    return struct.pack("<HHI", 3, 8, 8 + len(ids) + len(element)) + ids + element


def zipped(files):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return data.getvalue()


class AndroidTemplates(unittest.TestCase):
    def run_check(self, target=36, wide=16384, small=4096, inner=16384, gradle=36, stored=None, skip=None):
        apk = {"AndroidManifest.xml": manifest(target), "lib/arm64-v8a/libgodot_android.so": library(wide),
               "lib/armeabi-v7a/libgodot_android.so": library(small)}
        files = {"android_release.apk": zipped(apk), "android_debug.apk": zipped(apk), "android_source.zip": zipped({
            "config.gradle": f"ext.versions = [\n    targetSdk          : {gradle}, // newest\n]\n",
            "libs/release/godot-lib.template_release.aar": zipped({"jni/x86_64/libgodot_android.so": library(inner)})})}
        if stored is not None:
            data = io.BytesIO()
            with zipfile.ZipFile(data, "w") as archive:
                archive.writestr("AndroidManifest.xml", manifest(36))
                name = "lib/arm64-v8a/a.so"
                info = zipfile.ZipInfo(name)
                start = data.tell() + 30 + len(name)
                info.extra = b"\0" * ((-start) % 16384 + stored)
                archive.writestr(info, library(16384))
            files["android_release.apk"] = data.getvalue()
        with tempfile.TemporaryDirectory() as folder:
            for name, data in files.items():
                if name != skip:
                    Path(folder, name).write_bytes(data)
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                code = check.main([folder])
        return code, said.getvalue()

    def test_good_templates_pass_and_32_bit_libraries_do_not_matter(self):
        code, said = self.run_check()
        self.assertEqual(code, 0, said)
        self.assertEqual(said.count("ready for Google Play (1 libraries)"), 3)
        self.assertEqual(self.run_check(stored=0)[0], 0)

    def test_each_problem_stops_the_release(self):
        for wrong, text in (({"target": 35}, "target SDK is 35"), ({"gradle": 34}, "config.gradle: target SDK is 34"),
                            ({"wide": 4096}, "libgodot_android.so is built for 4096 byte pages"),
                            ({"inner": 4096}, "godot-lib.template_release.aar/jni/x86_64/libgodot_android.so is built for 4096"),
                            ({"stored": 4}, "does not start on a 16384 byte border"),
                            ({"skip": "android_debug.apk"}, "android_debug.apk: the file is missing")):
            with self.subTest(wrong=wrong):
                code, said = self.run_check(**wrong)
                self.assertEqual(code, 1)
                self.assertIn(text, said)

    def test_no_folder_is_an_error(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(check.main([]), 1)


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""Check that Google Play accepts games made with the Android templates of a release.

Google Play wants a recent target SDK, and 64-bit native libraries that work with 16 KB memory pages.
A template that misses one of them stops the release.
Usage: check_android_templates.py <folder with the templates>...
"""
import io
from pathlib import Path
import re
import struct
import sys
import zipfile

# https://support.google.com/googleplay/android-developer/answer/11926878
TARGET_SDK = 36
# https://developer.android.com/guide/practices/page-sizes
PAGE = 16384
TARGET_SDK_ATTRIBUTE = 0x01010270
FILES = ("android_release.apk", "android_debug.apk", "android_source.zip")
WIDE = re.compile(r"(^|/)(arm64-v8a|x86_64)/[^/]+\.so$")


def load_alignment(library):
    """Return the smallest alignment of the parts of a 64-bit library that are loaded into memory."""
    if library[:5] != b"\x7fELF\x02":
        raise ValueError("not a 64-bit ELF file")
    offset = struct.unpack_from("<Q", library, 32)[0]
    size, count = struct.unpack_from("<HH", library, 54)
    loads = [struct.unpack_from("<Q", library, offset + i * size + 48)[0] for i in range(count)
             if struct.unpack_from("<I", library, offset + i * size)[0] == 1]
    return min(loads)


def data_offset(archive, entry):
    archive.fp.seek(entry.header_offset + 26)
    name, extra = struct.unpack("<HH", archive.fp.read(4))
    return entry.header_offset + 30 + name + extra


def manifest_target_sdk(manifest):
    """Read targetSdkVersion from the binary AndroidManifest.xml of an APK."""
    resources = ()
    position = struct.unpack_from("<H", manifest, 2)[0]
    while position + 8 <= len(manifest):
        kind, header, size = struct.unpack_from("<HHI", manifest, position)
        if size < 8:
            break
        if kind == 0x0180:  # Resource ids of the attribute names.
            resources = struct.unpack_from(f"<{(size - header) // 4}I", manifest, position + header)
        elif kind == 0x0102:  # Start of an element.
            start, width, count = struct.unpack_from("<HHH", manifest, position + header + 8)
            for i in range(count):
                name, value = struct.unpack_from("<4xI8xI", manifest, position + header + start + i * width)
                if name < len(resources) and resources[name] == TARGET_SDK_ATTRIBUTE:
                    return value
        position += size
    return None


def problems(path, archive=None, inside=""):
    """Return (what is wrong, number of 64-bit libraries that were looked at)."""
    found, seen = [], 0
    with archive or zipfile.ZipFile(path) as opened:
        for entry in opened.infolist():
            name = inside + entry.filename
            if WIDE.search(entry.filename):
                seen += 1
                try:
                    alignment = load_alignment(opened.read(entry))
                except (ValueError, struct.error) as error:
                    found.append(f"{name}: {error}")
                    continue
                if alignment < PAGE:
                    found.append(f"{name} is built for {alignment} byte pages, not {PAGE}")
                if path.suffix == ".apk" and entry.compress_type == zipfile.ZIP_STORED and data_offset(opened, entry) % PAGE:
                    found.append(f"{name} does not start on a {PAGE} byte border in the APK")
            elif entry.filename.endswith(".aar"):
                more, count = problems(path, zipfile.ZipFile(io.BytesIO(opened.read(entry))), name + "/")
                found += more
                seen += count
            elif path.suffix == ".apk" and entry.filename == "AndroidManifest.xml":
                target = manifest_target_sdk(opened.read(entry))
                if target is None or target < TARGET_SDK:
                    found.append(f"target SDK is {target}, Google Play wants {TARGET_SDK} or newer")
            elif path.suffix == ".zip" and not inside and entry.filename.endswith("config.gradle"):
                target = re.search(r"\btargetSdk\s*:\s*(\d+)", opened.read(entry).decode("utf-8"))
                if not target or int(target[1]) < TARGET_SDK:
                    found.append(f"{name}: target SDK is {target and target[1]}, Google Play wants {TARGET_SDK} or newer")
    return found, seen


def main(folders):
    bad = 0
    for folder in folders:
        for name in FILES:
            path = Path(folder, name)
            if not path.is_file():
                found = ["the file is missing"]
            else:
                found, seen = problems(path)
                if not seen:
                    found.append("no 64-bit library found")
            for problem in found:
                print(f"::error::{path.as_posix()}: {problem}", flush=True)
            bad += len(found)
            if not found:
                print(f"{path.as_posix()} is ready for Google Play ({seen} libraries)", flush=True)
    if not folders:
        print("::error::No folder with Android templates was given")
    return 1 if bad or not folders else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

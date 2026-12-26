#!/usr/bin/env python3
"""Refuse a visionOS export template with a missing library.

The engine skips a library that was not compiled without an error, and an export
then fails only on the PC of a developer.
"""
from __future__ import annotations

import sys
import zipfile
from collections import Counter

MIN_LIBRARY = 10_000_000
DEVICE = "xros-arm64"


def problems(names: dict[str, int], min_library: int = MIN_LIBRARY) -> list[str]:
    found = []
    folders = {name.split("/", 1)[0] for name in names if "/" in name}
    for config in ("release", "debug"):
        path = f"libgodot.visionos.{config}.xcframework/{DEVICE}/libgodot.a"
        if names.get(path, 0) < min_library:
            found.append(f"{path}: {names.get(path, 0)} bytes")
        camera = f"libgodot_camera.visionos.{config}.xcframework"
        if camera in folders and not names.get(f"{camera}/{DEVICE}/libgodot_camera.a"):
            found.append(f"{camera}/{DEVICE}/libgodot_camera.a: missing")
    if not any(name.endswith(".xcodeproj/project.pbxproj") for name in names):
        found.append("no Xcode project")
    found += [f"{name}: belongs to iOS" for name in sorted(folders) if ".ios." in name]
    return found


def main(path: str) -> int:
    with zipfile.ZipFile(path) as archive:
        infos = archive.infolist()
    twice = [name for name, count in Counter(info.filename for info in infos).items() if count > 1]
    found = problems({info.filename.removeprefix("./"): info.file_size for info in infos}) + [f"{name}: twice" for name in twice]
    for line in found:
        print(f"::error::{path}: {line}")
    if not found:
        print(f"{path}: all visionOS libraries are inside.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))

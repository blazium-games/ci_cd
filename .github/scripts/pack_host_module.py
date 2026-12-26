#!/usr/bin/env python3
"""Add blazium.wasm.br to the mini-game host templates, next to blazium.wasm.

The exports for WeChat, Douyin and TikTok need the packed module, and the editor cannot pack Brotli.
Usage: pack_host_module.py <blazium_host_*.zip>...
Needs the Python package brotli.
"""
import sys
import zipfile

MODULE = "blazium.wasm"
PACKED = MODULE + ".br"


def pack(template):
    import brotli

    with zipfile.ZipFile(template, "a") as archive:
        module = archive.read(MODULE)
        if PACKED not in archive.namelist():
            archive.writestr(PACKED, brotli.compress(module, quality=11, lgwin=24), zipfile.ZIP_STORED)
    # Read it again from the file that people download.
    with zipfile.ZipFile(template) as archive:
        packed = archive.read(PACKED)
    if brotli.decompress(packed) != module:
        raise ValueError(f"{PACKED} does not unpack to {MODULE}")
    return len(module), len(packed)


def main(templates):
    if not templates:
        print("::error::No mini-game host template was given")
        return 1
    bad = 0
    for template in templates:
        try:
            print(f"{template}: {MODULE} %d bytes, {PACKED} %d bytes" % pack(template), flush=True)
        except Exception as error:  # A template that cannot be packed must stop the release.
            bad += 1
            print(f"::error::{template}: {error}", flush=True)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

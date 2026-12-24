#!/usr/bin/env python3
"""Fetch and verify crash_reporter (>= 0.1.13) binaries for official export templates."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

CRASH_REPORTER_JSON = "https://cdn.blazium.app/crash_reporter/crash_reporter.json"
MIN_VERSION = (0, 1, 13)
MAX_ATTEMPTS = 6
RETRY_SLEEP_SEC = 5

TARGETS = (
    ("windows", "x86_64", "crash_reporter_windows_x86_64.exe"),
    ("windows", "x86_32", "crash_reporter_windows_x86_32.exe"),
    ("linux", "x86_64", "crash_reporter_linux_x86_64"),
    ("linux", "x86_32", "crash_reporter_linux_x86_32"),
)

PE_MACHINES = {"x86_64": 0x8664, "x86_32": 0x014C, "arm64": 0xAA64}
ELF_MACHINES = {"x86_64": 62, "x86_32": 3, "arm64": 183}


def parse_version(raw: str) -> tuple[int, int, int]:
    cleaned = raw.strip()
    if cleaned.startswith(("v", "V")):
        cleaned = cleaned[1:]
    m = re.match(r"^(\d+)\.(\d+)(?:\.(\d+))?", cleaned)
    if not m:
        raise ValueError(f"invalid version string: {raw!r}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3) or 0)


def version_at_least(raw: str, minimum: tuple[int, int, int] = MIN_VERSION) -> bool:
    try:
        return parse_version(raw) >= minimum
    except ValueError:
        return False


def verify_binary_header(data: bytes, platform: str, arch: str) -> None:
    if len(data) < 64:
        raise ValueError(f"{platform}/{arch} crash_reporter is truncated ({len(data)} bytes)")
    if platform == "windows":
        if data[:2] != b"MZ":
            raise ValueError("missing MZ magic on Windows crash_reporter")
        pe_offset = struct.unpack_from("<I", data, 60)[0]
        if pe_offset + 6 > len(data) or data[pe_offset : pe_offset + 4] != b"PE\x00\x00":
            raise ValueError("missing PE signature on Windows crash_reporter")
        machine = struct.unpack_from("<H", data, pe_offset + 4)[0]
        want = PE_MACHINES.get(arch)
        if not want or machine != want:
            raise ValueError(f"unexpected PE machine 0x{machine:04x} for windows/{arch}")
    elif platform == "linux":
        if data[:4] != b"\x7fELF":
            raise ValueError("missing ELF magic on Linux crash_reporter")
        if data[5] != 1:
            raise ValueError("unsupported ELF endianness on Linux crash_reporter")
        machine = struct.unpack_from("<H", data, 18)[0]
        want = ELF_MACHINES.get(arch)
        if not want or machine != want:
            raise ValueError(f"unexpected ELF machine {machine} for linux/{arch}")
    else:
        raise ValueError(f"unsupported crash_reporter platform: {platform}")


def resolve_latest_download(
    manifest: dict[str, Any], platform: str, arch: str
) -> tuple[str, dict[str, Any]]:
    latest = (manifest.get("latest") or "").strip()
    if not latest:
        raise RuntimeError("crash_reporter manifest has no 'latest' version")
    if not version_at_least(latest, MIN_VERSION):
        raise RuntimeError(
            f"crash_reporter latest {latest} is older than required minimum "
            f"{MIN_VERSION[0]}.{MIN_VERSION[1]}.{MIN_VERSION[2]}"
        )
    entry = (manifest.get("versions") or {}).get(latest) or {}
    for download in entry.get("downloads") or []:
        if (
            download.get("platform") == platform
            and download.get("arch") == arch
            and (download.get("download_url") or "").strip()
        ):
            return latest, download
    raise RuntimeError(f"no crash_reporter download for {platform}/{arch} in {latest}")


def _load_manifest(url: str) -> dict[str, Any]:
    sep = "&" if "?" in url else "?"
    req = urllib.request.Request(
        f"{url}{sep}nocache={int(time.time())}",
        headers={"Cache-Control": "no-cache", "Pragma": "no-cache"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)


def fetch_and_install(
    manifest_url: str,
    platforms: set[str],
    out_dirs: list[Path],
    min_size: int = 1_000_000,
) -> list[Path]:
    manifest: dict[str, Any] | None = None
    last_err: Exception | None = None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            manifest = _load_manifest(manifest_url)
            break
        except Exception as exc:  # noqa: BLE001
            last_err = exc
            print(f"attempt {attempt}/{MAX_ATTEMPTS}: failed loading manifest: {exc}", file=sys.stderr)
            if attempt < MAX_ATTEMPTS:
                time.sleep(RETRY_SLEEP_SEC)
    if manifest is None:
        raise RuntimeError(f"could not load crash_reporter manifest: {last_err}")

    written: list[Path] = []
    for platform, arch, filename in TARGETS:
        if platform not in platforms:
            continue
        version, dl = resolve_latest_download(manifest, platform, arch)
        expected_sha = (dl.get("sha256") or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
            raise RuntimeError(f"catalog entry for {platform}/{arch} ({version}) lacks a valid sha256")
        url = dl["download_url"].strip()
        print(f"Fetching crash_reporter {version} ({platform}/{arch}): {url}")
        with urllib.request.urlopen(url, timeout=180) as resp:
            data = resp.read()
        if len(data) < min_size:
            raise RuntimeError(f"downloaded {filename} too small ({len(data)} bytes)")
        verify_binary_header(data, platform, arch)
        got_sha = hashlib.sha256(data).hexdigest().lower()
        if got_sha != expected_sha:
            raise RuntimeError(f"sha256 mismatch for {filename}: expected {expected_sha}, got {got_sha}")

        for out_dir in out_dirs:
            out_dir.mkdir(parents=True, exist_ok=True)
            dest = out_dir / filename
            dest.write_bytes(data)
            if platform == "linux":
                dest.chmod(0o755)
            (out_dir / f"{filename}.sha256").write_text(f"{got_sha}  {filename}\n", encoding="utf-8")
            (out_dir / f"{filename}.version").write_text(f"{version}\n", encoding="utf-8")
            written.append(dest)
            print(f"Bundled verified {dest} (v{version}, sha256={got_sha[:12]}...)")
    return written


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest-url", default=CRASH_REPORTER_JSON)
    parser.add_argument("--windows", action="store_true")
    parser.add_argument("--linux", action="store_true")
    parser.add_argument("--out-dir", action="append", required=True, type=Path)
    args = parser.parse_args()

    platforms: set[str] = set()
    if args.windows:
        platforms.add("windows")
    if args.linux:
        platforms.add("linux")
    if not platforms:
        print("No desktop platforms requested; skipping crash_reporter bundling.")
        return 0

    existing_dirs = [d for d in args.out_dir if d.is_dir()]
    if not existing_dirs:
        print("No target template directories exist; skipping crash_reporter bundling.")
        return 0

    fetch_and_install(args.manifest_url, platforms, existing_dirs)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

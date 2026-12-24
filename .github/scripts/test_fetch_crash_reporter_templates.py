#!/usr/bin/env python3
from __future__ import annotations

import hashlib
import http.server
import json
import struct
import tempfile
import threading
import unittest
from pathlib import Path

import fetch_crash_reporter_templates as fetcher


def _synthetic_pe(machine: int) -> bytes:
    buf = bytearray(256)
    buf[0:2] = b"MZ"
    struct.pack_into("<I", buf, 60, 64)
    buf[64:68] = b"PE\x00\x00"
    struct.pack_into("<H", buf, 68, machine)
    return bytes(buf)


def _synthetic_elf(machine: int) -> bytes:
    buf = bytearray(256)
    buf[0:4] = b"\x7fELF"
    buf[4] = 2
    buf[5] = 1
    struct.pack_into("<H", buf, 18, machine)
    return bytes(buf)


class CrashReporterTemplateBundleTests(unittest.TestCase):
    def test_version_guard_requires_0_1_13(self) -> None:
        self.assertFalse(fetcher.version_at_least("0.1.12"))
        self.assertFalse(fetcher.version_at_least("0.1.7"))
        self.assertTrue(fetcher.version_at_least("0.1.13"))
        self.assertTrue(fetcher.version_at_least("v0.1.13"))
        self.assertTrue(fetcher.version_at_least("0.1.14"))
        self.assertTrue(fetcher.version_at_least("0.2.0"))

    def test_rejects_catalog_below_0_1_13(self) -> None:
        manifest = {
            "latest": "0.1.12",
            "versions": {
                "0.1.12": {
                    "downloads": [
                        {"platform": "windows", "arch": "x86_64", "download_url": "https://cdn.example/cr.exe"}
                    ]
                }
            },
        }
        with self.assertRaisesRegex(RuntimeError, "0.1.13"):
            fetcher.resolve_latest_download(manifest, "windows", "x86_64")

    def test_binary_header_checks(self) -> None:
        pe64 = _synthetic_pe(0x8664)
        pe32 = _synthetic_pe(0x014C)
        elf64 = _synthetic_elf(62)
        elf32 = _synthetic_elf(3)

        fetcher.verify_binary_header(pe64, "windows", "x86_64")
        fetcher.verify_binary_header(pe32, "windows", "x86_32")
        fetcher.verify_binary_header(elf64, "linux", "x86_64")
        fetcher.verify_binary_header(elf32, "linux", "x86_32")

        with self.assertRaises(ValueError):
            fetcher.verify_binary_header(pe32, "windows", "x86_64")
        with self.assertRaises(ValueError):
            fetcher.verify_binary_header(elf64, "windows", "x86_64")
        with self.assertRaises(ValueError):
            fetcher.verify_binary_header(pe64, "linux", "x86_64")

    def test_fetch_and_install_verifies_and_writes_sidecars(self) -> None:
        payloads = {
            "/win64.exe": _synthetic_pe(0x8664),
            "/win32.exe": _synthetic_pe(0x014C),
            "/lin64": _synthetic_elf(62),
            "/lin32": _synthetic_elf(3),
        }

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                path = self.path.split("?", 1)[0]
                if path == "/manifest.json":
                    base = f"http://127.0.0.1:{self.server.server_port}"
                    body = json.dumps({
                        "latest": "0.1.13",
                        "versions": {
                            "0.1.13": {
                                "downloads": [
                                    {
                                        "platform": "windows",
                                        "arch": "x86_64",
                                        "download_url": f"{base}/win64.exe",
                                        "sha256": hashlib.sha256(payloads["/win64.exe"]).hexdigest(),
                                    },
                                    {
                                        "platform": "windows",
                                        "arch": "x86_32",
                                        "download_url": f"{base}/win32.exe",
                                        "sha256": hashlib.sha256(payloads["/win32.exe"]).hexdigest(),
                                    },
                                    {
                                        "platform": "linux",
                                        "arch": "x86_64",
                                        "download_url": f"{base}/lin64",
                                        "sha256": hashlib.sha256(payloads["/lin64"]).hexdigest(),
                                    },
                                    {
                                        "platform": "linux",
                                        "arch": "x86_32",
                                        "download_url": f"{base}/lin32",
                                        "sha256": hashlib.sha256(payloads["/lin32"]).hexdigest(),
                                    },
                                ]
                            }
                        },
                    }).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if path in payloads:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(payloads[path])
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tpl = Path(tmp) / "templates"
                mono = tpl / "mono"
                tpl.mkdir()
                mono.mkdir()
                manifest_url = f"http://127.0.0.1:{server.server_port}/manifest.json"
                written = fetcher.fetch_and_install(
                    manifest_url, {"windows", "linux"}, [tpl, mono], min_size=128
                )
                self.assertEqual(len(written), 8)
                for directory in (tpl, mono):
                    for _, _, fname in fetcher.TARGETS:
                        self.assertTrue((directory / fname).is_file())
                        self.assertEqual(
                            (directory / f"{fname}.version").read_text(encoding="utf-8").strip(),
                            "0.1.13",
                        )
                        sha_line = (directory / f"{fname}.sha256").read_text(encoding="utf-8").strip()
                        self.assertTrue(sha_line.endswith(f"  {fname}"))
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()

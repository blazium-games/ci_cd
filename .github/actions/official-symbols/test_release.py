"""No customer symbols, production credentials or development machines required."""

import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import uuid
import zipfile

import official_symbols as symbols


def compile_fixture(root):
    source = root / "symbol_fixture.c"
    source.write_text("int named_frame(int x) { return x + 1; }\nint main(void) { return named_frame(1); }\n")
    if platform.system() == "Windows":
        image = root / "check.exe"
        symbols.execute("cl", "/nologo", "/Z7", "/Od", source, "/Fe:" + str(image),
                        "/Fo:" + str(root / "check.obj"), "/link", "/DEBUG", "/PDB:" + str(root / "check.pdb"))
    else:
        image = root / "check"
        if platform.system() == "Linux":
            symbols.execute("cc", "-g", "-O0", "-Wl,--build-id=sha1", source, "-o", image)
            symbols.execute("objcopy", "--only-keep-debug", image, str(image) + ".debugsymbols")
            symbols.execute("strip", "--strip-debug", "--strip-unneeded", image)
        else:
            # Keep the object until dsymutil has read the linker debug map.
            obj = root / "symbol_fixture.o"
            symbols.execute("clang", "-c", "-g", "-O0", source, "-o", obj)
            symbols.execute("clang", "-g", obj, "-o", image)
            symbols.execute("dsymutil", image, "-o", str(image) + ".dSYM")
            symbols.execute("strip", "-ur", image)
    return image


class ReleaseCheck(unittest.TestCase):
    def test_native_release(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cert, key = root / "recipient.pem", root / "key.pem"
            symbols.execute(symbols.openssl(), "req", "-newkey", "rsa:3072", "-nodes", "-x509", "-sha256", "-days", "1",
                            "-subj", "/CN=Fixture", "-keyout", key, "-out", cert)
            binary = compile_fixture(root)
            digest, = symbols.identities(binary).values()
            converter = symbols.converter(root)
            bundles = root / "bundles"
            symbols.stage(binary, bundles, cert, converter)
            self.assertEqual([path.suffix for path in bundles.iterdir()], [".cms"])
            symbols.process_package(binary, bundles, key, root / "verified")
            symbol, = (root / "verified").glob("*.sym")
            data = symbol.read_bytes()
            self.assertTrue(b"named_frame" in data and b"symbol_fixture.c" in data)
            self.assertFalse(str(root).encode() in data)
            with self.assertRaises(symbols.ReleaseError):
                symbols.check_file(symbol, digest + "1")
            with self.assertRaises(symbols.ReleaseError):
                symbols.stage(binary, bundles, cert, converter, root / "removed.pdb")
            with self.assertRaisesRegex(symbols.ReleaseError, "symbol_run_id"):
                symbols.process_package(binary, root / "missing", key, root / "empty")
            # Envelopes of a reused build are downloaded one folder deeper.
            reused = root / "release" / "reused" / "native-symbols-linux"
            shutil.copytree(bundles, reused)
            symbols.process_package(binary, root / "release", key, root / "reused-verified")

            real = symbols.execute
            uid = str(uuid.uuid4())

            def mocked(*command, credentialed=False):
                if command[0] != "chauffeur":
                    return real(*command)
                self.assertTrue(credentialed)
                self.assertEqual(command[1:4], ("symbols", "--build-id", uid))
                self.assertEqual(len(list(command[4].glob("*.sym"))), 1)
                return json.dumps({"ok": True, "build_id": uid, "count": 1,"symbols":[{"debug_id":digest,"checksum":hashlib.sha256(data).hexdigest()}]}).encode()

            with patch.object(symbols, "execute", mocked):
                symbols.publish(binary, bundles, key, uid)
            tpz = root / "template.tpz"
            with zipfile.ZipFile(tpz, "w") as pack:
                pack.write(binary, r"templates\linux_release.x86_64")
                pack.writestr("templates/windows_debug_x86_64_console.exe",b"wrapper")
            symbols.process_package(tpz, bundles, key, root / "archive")
            envelope, = bundles.glob("*.cms")
            change = bytearray(envelope.read_bytes())
            change[-1] ^= 1
            envelope.write_bytes(change)
            with self.assertRaises(symbols.ReleaseError):
                symbols.process_package(binary, bundles, key, root / "damaged")

    def test_tool_errors(self):
        keys = {"BLAZIUM_ACCESS_TOKEN": "short-token", "BLAZIUM_SECRET_KEY": "s3cr3t"}

        def run(output, command="chauffeur", **options):
            done = subprocess.CompletedProcess([], 2, output.encode(), b"private stderr")
            with patch.dict(symbols.os.environ, keys), patch.object(symbols.subprocess, "run", return_value=done):
                with self.assertRaises(symbols.ReleaseError) as caught:
                    symbols.execute(command, **options)
            return str(caught.exception)

        refused = "API error [5020]: Could not store the symbol file; try again"
        self.assertEqual(run(json.dumps({"ok": False, "error": refused}, indent=2), credentialed=True),
                         "chauffeur failed with exit code 2: " + refused)
        leaky = "bad key s3cr3t for short-token\n::warning::x in /tmp/a/private.sym or C:\\work\\b.sym id " + "A1" * 20
        text = run(json.dumps({"error": leaky}), credentialed=True)
        self.assertNotIn("\n", text)
        for private in (*keys.values(), "private", "work", "A1A1"):
            self.assertNotIn(private, text)
        for unreadable in ("", "private text", "[]", '{"error": null}', '{"ok": false}'):
            self.assertEqual(run(unreadable, credentialed=True), "chauffeur failed with exit code 2: no readable error")
        self.assertEqual(run("private symbols", "/usr/bin/openssl"), "openssl failed with exit code 2")
        with patch.object(symbols.subprocess, "run", side_effect=subprocess.TimeoutExpired("private", 1)):
            with self.assertRaisesRegex(symbols.ReleaseError, "^openssl did not finish"):
                symbols.execute("openssl")


if __name__ == "__main__":
    unittest.main()

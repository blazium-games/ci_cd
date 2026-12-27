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
            symbols.execute("objcopy", "--add-gnu-debuglink=" + str(image) + ".debugsymbols", image)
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
            if platform.system() == "Linux":
                # Reproduce the former one-input conversion on the same fixture.
                before = root / "companion-only.sym"
                symbols.execute(converter, "--output", before, str(binary) + ".debugsymbols")
                symbols.check_file(before, digest)
                with self.assertRaisesRegex(symbols.ReleaseError, "call frame information"):
                    symbols.check_file(before, digest, require_cfi=True)
                # Check the actual function, not just an unrelated startup rule.
                records = [line.split() for line in data.splitlines()]
                address, = [int(row[1], 16) for row in records if row[:1] == [b"FUNC"] and row[-1] == b"named_frame"]
                ranges = [(int(row[3], 16), int(row[4], 16)) for row in records if row[:3] == [b"STACK", b"CFI", b"INIT"]]
                self.assertTrue(any(start <= address < start + size for start, size in ranges))
                print(f"Linux fixture: 0 CFI ranges from the companion alone, {len(ranges)} after combining, named_frame covered")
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

    @unittest.skipUnless(platform.system() == "Linux", "needs an ELF compiler")
    def test_android_templates(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cert, key = root / "recipient.pem", root / "key.pem"
            symbols.execute(symbols.openssl(), "req", "-newkey", "rsa:3072", "-nodes", "-x509", "-sha256", "-days", "1",
                            "-subj", "/CN=Fixture", "-keyout", key, "-out", cert)
            packed = {}
            for number, abi in enumerate(("arm64-v8a", "x86_64")):
                library = root / "libs" / "release" / abi / symbols.ANDROID_LIBRARY
                library.parent.mkdir(parents=True)
                source = root / (abi + ".c")
                source.write_text("int named_frame(int x) { return x + " + str(number) + "; }\n")
                symbols.execute("cc", "-g", "-shared", "-fPIC", "-Wl,--build-id=sha1", source, "-o", library)
                packed[abi] = root / (abi + ".so")
                symbols.execute("strip", "--strip-unneeded", library, "-o", packed[abi])
            bundles, tool = root / "bundles", symbols.converter(root)
            libraries = symbols.select_native(root / "libs")
            self.assertEqual(len(libraries), 2)
            for library in libraries:
                symbols.stage(library, bundles, cert, tool)

            def pack(name, entries):
                with zipfile.ZipFile(root / name, "w") as archive:
                    for entry, file in entries.items():
                        archive.write(file, entry)
                return root / name

            both = {"lib/" + abi + "/" + symbols.ANDROID_LIBRARY: file for abi, file in packed.items()}
            templates = root / "templates"
            templates.mkdir()
            shutil.move(pack("android_release.apk", both), templates)
            aar = pack("godot-lib.template_release.aar", {"jni/x86_64/" + symbols.ANDROID_LIBRARY: packed["x86_64"]})
            shutil.move(pack("android_source.zip", {"libs/release/" + aar.name: aar}), templates)
            self.assertEqual(len(list(symbols.packaged_binaries(templates, root))), 3)
            symbols.process_package(templates, bundles, key, root / "verified")
            self.assertEqual(len(list((root / "verified").glob("*.sym"))), 2)
            tpz = pack("templates.tpz", {"templates/" + file.name: file for file in templates.iterdir()})
            symbols.process_package(tpz, bundles, key, root / "archive")
            self.assertEqual(len(list((root / "archive").glob("*.sym"))), 2)

            # Every program that the editor job of a release publishes, by folder and file name.
            editors, program = root / "editors", packed["x86_64"]
            android = ("", ".meta", ".pico")
            windows = ("64bit", "32bit", "arm64", "mono.64bit", "mono.32bit", "mono.arm64")
            linux = ("x86_64", "x86_32", "mono.x86_64", "mono.x86_32")

            def editor(folder, name):
                (editors / folder).mkdir(parents=True, exist_ok=True)
                return editors / folder / ("BlaziumEditor_v0.9.155_" + name)

            for kind in android:
                for suffix in (".apk", ".aab"):
                    shutil.move(pack("editor" + suffix, both), editor("android" + kind, "android" + kind + suffix))
            for kind in windows:
                for suffix in (".exe", ".console.exe"):
                    shutil.copy(program, editor("windows-" + kind, "windows." + kind + suffix))
                shutil.copy(program, editors / ("windows-" + kind) / "D3D12Core.dll")
            for kind in linux:
                shutil.copy(program, editor("linux-" + kind, "linux." + kind))
            checked = {file.name for file in symbols.packaged_binaries(editors, root)}
            self.assertEqual(checked, {"BlaziumEditor_v0.9.155_windows." + kind + ".exe" for kind in windows}
                             | {"BlaziumEditor_v0.9.155_linux." + kind for kind in linux})
            symbols.process_package(editors, bundles, key, root / "editor")
            with self.assertRaisesRegex(symbols.ReleaseError, "no sealed symbols"):
                symbols.process_package(editors, root / "nothing", key, root / "unsealed")
            # Only these exact names are left out. Any other Android package needs its symbols.
            for name in ("BlaziumEditor_v0.9.155_android.other.apk", "BlaziumEditor_android.apk", "Blazium_v0.9.155_android.apk",
                         "android_editor-android-debug.apk", "blaziumeditor_v0.9.155_android.apk"):
                with self.assertRaisesRegex(symbols.ReleaseError, "no sealed symbols"):
                    symbols.process_package(pack(name, both), root / "nothing", key, root / "strict")

            unstripped = pack("android_debug.apk", {"lib/x86_64/" + symbols.ANDROID_LIBRARY: libraries[1]})
            with self.assertRaisesRegex(symbols.ReleaseError, "debug information"):
                symbols.process_package(unstripped, bundles, key, root / "unstripped")
            with self.assertRaisesRegex(symbols.ReleaseError, "no engine library"):
                symbols.process_package(pack("android_debug.apk", {"assets/a": source}), bundles, key, root / "none")
            removed = symbols.hashlib.sha256(symbols.identities(packed["arm64-v8a"])["linux"].encode()).hexdigest()
            (bundles / (removed + ".cms")).unlink()
            with self.assertRaisesRegex(symbols.ReleaseError, "no sealed symbols"):
                symbols.process_package(templates, bundles, key, root / "missing")
            shutil.copy(libraries[0], libraries[1])
            with self.assertRaisesRegex(symbols.ReleaseError, "same build ID"):
                symbols.select_native(root / "libs")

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

#!/usr/bin/env python3
"""Windows editor signature checks must read a real signature and ignore nested tools."""
from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "verify_windows_editor_signatures.sh"
WORKFLOW = ROOT / "workflows" / "editor_deploy.yml"
BASES = [
    "windows-editor-mono-64bit",
    "windows-editor-64bit",
    "windows-editor-mono-32bit",
    "windows-editor-32bit",
    "windows-editor-arm64",
    "windows-editor-mono-arm64",
]


def write_exe(path: Path, payload: bytes = b"MZ") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


class VerifyWindowsEditorSignaturesTest(unittest.TestCase):
    def test_workflow_uses_the_verify_script(self):
        text = WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("verify_windows_editor_signatures.sh", text)
        self.assertNotIn("SIG=$(mktemp)", text)

    def test_script_clears_mktemp_output_and_skips_nested_exes(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('rm -f "$SIG"', text)
        self.assertIn("-maxdepth 1", text)

    def test_signed_top_level_editors_pass_even_when_nested_tools_are_unsigned(self):
        with tempfile.TemporaryDirectory() as tmp:
            extracted = Path(tmp) / "extracted"
            bindir = Path(tmp) / "bin"
            bindir.mkdir()
            self._write_stubs(bindir)
            for base in BASES:
                write_exe(extracted / f"{base}-release" / f"{base}.exe", b"SIGNED")
            write_exe(
                extracted / "windows-editor-mono-64bit-release" / "GodotSharp" / "Tools" / "GodotTools.OpenVisualStudio.exe",
                b"UNSIGNED",
            )
            result = self._run(extracted, bindir)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("Checked 6 Windows executables, 0 unsigned.", result.stdout)

    def test_unsigned_editor_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            extracted = Path(tmp) / "extracted"
            bindir = Path(tmp) / "bin"
            bindir.mkdir()
            self._write_stubs(bindir)
            for base in BASES:
                payload = b"UNSIGNED" if base == "windows-editor-64bit" else b"SIGNED"
                write_exe(extracted / f"{base}-release" / f"{base}.exe", payload)
            result = self._run(extracted, bindir)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Not signed by Divine Games", result.stdout + result.stderr)

    def _write_stubs(self, bindir: Path) -> None:
        ossl = bindir / "osslsigncode"
        ossl.write_text(
            textwrap.dedent(
                """\
                #!/usr/bin/env bash
                set -euo pipefail
                infile=""
                outfile=""
                while [ $# -gt 0 ]; do
                  case "$1" in
                    -in) infile="$2"; shift 2 ;;
                    -out) outfile="$2"; shift 2 ;;
                    *) shift ;;
                  esac
                done
                if [ -e "$outfile" ]; then
                  echo "Overwriting an existing file is not supported." >&2
                  exit 1
                fi
                if grep -qx SIGNED "$infile"; then
                  printf 'signed-der' > "$outfile"
                  exit 0
                fi
                exit 1
                """
            ),
            encoding="utf-8",
        )
        openssl = bindir / "openssl"
        openssl.write_text(
            textwrap.dedent(
                """\
                #!/usr/bin/env bash
                set -euo pipefail
                infile=""
                while [ $# -gt 0 ]; do
                  case "$1" in
                    -in) infile="$2"; shift 2 ;;
                    *) shift ;;
                  esac
                done
                if grep -q signed-der "$infile"; then
                  echo 'subject=C=US, ST=Arizona, L=Mohave Valley, O=Divine Games, inc., CN=Divine Games, inc.'
                  exit 0
                fi
                exit 1
                """
            ),
            encoding="utf-8",
        )
        for path in (ossl, openssl):
            path.chmod(path.stat().st_mode | stat.S_IEXEC)

    def _run(self, extracted: Path, bindir: Path) -> subprocess.CompletedProcess[str]:
        bash = "bash"
        env = os.environ.copy()
        env["PATH"] = str(bindir) + os.pathsep + env.get("PATH", "")
        return subprocess.run(
            [bash, str(SCRIPT), str(extracted), "release"],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )


if __name__ == "__main__":
    unittest.main()

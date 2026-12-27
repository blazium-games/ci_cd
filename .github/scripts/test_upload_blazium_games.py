"""Runs upload_blazium_games.sh with a stand-in chauffeur and curl. No network."""

import io
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
import zipfile

HERE = pathlib.Path(__file__).resolve().parent
APP_ID = b"5372c6e5-68ec-4251-938b-16b21258f34c"
COMMIT = "0123456789abcdef0123456789abcdef01234567"

CHAUFFEUR = """#!/usr/bin/env bash
echo "$*" >> "$LOG"
case "$1" in
  builds) if [ -n "${LISTED+x}" ]; then echo "$LISTED"; else echo '{"builds":[]}'; fi ;;
  setfiles) touch addfiles.yml ;;
  build) echo '{"builds":[{"build_id":"build-1"}]}' ;;
  addfiles) echo '{"builds":[{"file_uid":"f","checksum":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}]}' ;;
esac
"""
CURL = """#!/usr/bin/env bash
printf '%s\\n%s' "$ANSWER" "$STATUS"
"""


def packed(name, content):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, content)
    return out.getvalue()


class Upload(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = pathlib.Path(folder.name)
        (self.dir / "assets").mkdir()
        (self.dir / "bin").mkdir()
        python3 = self.dir / "bin" / "python3"
        python3.write_text(
            "#!/usr/bin/env bash\n"
            "if [[ \"$*\" == *official_symbols.py* ]]; then\n"
            "  echo 'Verified native release symbols'\n"
            "  exit 0\n"
            "fi\n"
            "here=$(cd \"$(dirname \"$0\")\" && pwd)\n"
            "IFS=:\n"
            "for dir in $PATH; do\n"
            "  [ \"$dir\" = \"$here\" ] && continue\n"
            "  if [ -x \"$dir/python3\" ]; then exec \"$dir/python3\" \"$@\"; fi\n"
            "  if [ -x \"$dir/python\" ]; then exec \"$dir/python\" \"$@\"; fi\n"
            "done\n"
            "echo 'python3 not found' >&2\n"
            "exit 127\n",
            newline="\n",
        )
        python3.chmod(0o755)
        for name, text in {"chauffeur": CHAUFFEUR, "curl": CURL}.items():
            path = self.dir / "bin" / name
            path.write_text(text, newline="\n")
            path.chmod(0o755)

    def asset(self, name, content, inner="editor"):
        (self.dir / "assets" / name).write_bytes(packed(inner, content))

    def upload(self, status="202", answer='{"ok":true,"count":0,"unregistered":false,"build_id":"build-1"}', **env):
        log = self.dir / "log"
        log.write_text("")
        done = subprocess.run(
            ["bash", str(HERE / "upload_blazium_games.sh")],
            env=os.environ | {
                "PATH": str(self.dir / "bin") + os.pathsep + os.environ["PATH"],
                "LOG": log.as_posix(), "STATUS": status, "ANSWER": answer,
                "ENGINE_DIR": (self.dir / "assets").as_posix(), "ENGINE_VERSION": "1.0", "EDITOR_BUILD_ID": COMMIT,
                "INCLUDE_TEMPLATES": "false", "INCLUDE_HUB": "false",
                "BLAZIUM_ACCESS_TOKEN": "test", "BLAZIUM_SECRET_KEY": "test",
                "NATIVE_SYMBOL_BUNDLES": str(self.dir / "symbols"),
                "SYMBOL_UNWRAP_KEY": "test",
            } | env,
            capture_output=True, text=True, check=False,
        )
        return done.returncode, done.stdout + done.stderr, log.read_text()

    def test_registers_each_editor(self):
        self.asset("BlaziumEditor_v1.0_linux.x86_64.zip", APP_ID)
        self.asset("BlaziumEditor_v1.0_linux.mono.x86_64.zip", APP_ID)
        self.asset("BlaziumEditor_v1.0_android.meta.zip", packed("lib/libeditor.so", APP_ID), "editor.apk")
        code, out, log = self.upload()
        self.assertEqual(code, 0, out)
        self.assertIn(f"--external-id {COMMIT}\n", log)
        self.assertIn(f"--external-id {COMMIT}.mono\n", log)
        self.assertEqual(log.count("--external-id"), 2, "the headset package reuses the main editor")

    def test_the_same_build_is_never_uploaded_twice(self):
        self.asset("BlaziumEditor_v1.0_linux.x86_64.zip", APP_ID)
        self.asset("BlaziumEditor_v1.0_linux.mono.x86_64.zip", APP_ID)
        main = {"build_id": "old", "app": "", "files": [{"filename": "a.zip"}]}
        code, out, log = self.upload(LISTED=json.dumps({"builds": [main]}))
        self.assertEqual(code, 0, out)
        self.assertIn("Already on blazium.games, not uploaded again: main linux/x86_64 (stable) v1.0", out)
        self.assertIn("builds list --version 1.0 --os linux --arch x86_64 --channel stable --page-size 100 --json", log)
        self.assertEqual(log.count("addfiles --asset"), 1, "only the .NET editor is new")
        self.assertIn(f"--external-id {COMMIT}.mono\n", log)
        self.assertNotIn(f"--external-id {COMMIT}\n", log)
        # An earlier upload that stopped before its files is finished.
        code, out, log = self.upload(LISTED=json.dumps({"builds": [main | {"files": []}]}))
        self.assertEqual(code, 0, out)
        self.assertEqual(log.count("addfiles --asset"), 2)

    def test_an_unreadable_list_stops_the_upload(self):
        self.asset("BlaziumEditor_v1.0_linux.x86_64.zip", APP_ID)
        for listed in ("", "{}", '{"error":"x"}', "<html>"):
            code, out, log = self.upload(LISTED=listed)
            self.assertNotEqual(code, 0, listed)
            self.assertNotIn("build --asset", log)

    def test_refuses_an_unlisted_package_with_the_editor_inside(self):
        templates = self.dir / "assets" / "Blazium_v1.0_export_templates.tpz"
        only_templates = {"INCLUDE_EDITORS": "false", "INCLUDE_TEMPLATES": "true"}
        templates.write_bytes(packed("templates/linux", b"no identity"))
        code, out, _ = self.upload(**only_templates)
        self.assertEqual(code, 0, out)
        # The id sits across two reads and inside a second archive.
        hidden = b"x" * ((1 << 20) - 9) + APP_ID
        templates.write_bytes(packed("templates/web.zip", packed("web.wasm", hidden)))
        for dry_run in ("true", "false"):
            code, out, log = self.upload(**only_templates, DRY_RUN=dry_run)
            self.assertNotEqual(code, 0)
            self.assertIn("export-templates holds the editor's app id but has no build id", out)
            self.assertEqual(log, "", "nothing is uploaded")

    def test_warns_when_an_editor_has_no_identity(self):
        self.asset("BlaziumEditor_v1.0_linux.x86_64.zip", b"no identity")
        code, out, _ = self.upload()
        self.assertEqual(code, 0, out)
        self.assertIn("::warning::main editor is registered as an editor", out)

    def test_stops_on_a_wrong_build_id(self):
        self.asset("BlaziumEditor_v1.0_linux.x86_64.zip", APP_ID)
        for status, answer in {
            "403": '{"error":{"code":4030}}',
            "202": '{"ok":true,"count":0,"unregistered":true,"build_id":"unregistered:x"}',
            "202 ": '{"ok":true,"count":0,"unregistered":false,"build_id":"another"}',
        }.items():
            code, out, log = self.upload(status=status.strip(), answer=answer)
            self.assertNotEqual(code, 0, answer)
            self.assertIn("Build identity check failed", out)
            self.assertNotIn("addfiles --asset", log, "no file is uploaded")


class ShowTarget(unittest.TestCase):
    """The logs are public: only the state and the ids of the project may be printed."""

    def show(self, answer):
        done = subprocess.run(["bash", str(HERE / "show_upload_target.sh")], input=answer, capture_output=True, text=True, check=False)
        return done.returncode, done.stdout, done.stdout + done.stderr

    def test_prints_only_state_and_ids(self):
        link = "https://cdn.example/cover.png?AWSAccessKeyId=EXAMPLE&Signature=SIGNED&Expires=1"
        info = {"game_uid": "uid-1", "status": "release", "visibility": "draft", "builds": 91, "name": "Engine",
                "url": link, "media": {"cover": link, "gallery": [{"url": link}]}, "limits": {"max": 1}}
        for answer in ({"ok": True, "game": {"ok": True, "info": info}}, {"ok": True, "game": info}, {"ok": True} | info):
            code, out, _ = self.show(json.dumps(answer))
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out), {"ok": True, "game_uid": "uid-1", "status": "release", "visibility": "draft", "builds": 91})

    def test_an_unreadable_answer_is_not_printed(self):
        code, _, text = self.show("<html>SIGNED</html>")
        self.assertEqual(code, 1)
        self.assertNotIn("SIGNED", text)

    def test_the_workflow_uses_it(self):
        workflow = (HERE.parent / "workflows" / "blazium_games_deploy.yml").read_text(encoding="utf-8")
        shown = [line.strip() for line in workflow.splitlines() if "INFO_JSON" in line]
        self.assertEqual(shown, ["INFO_JSON=$(chauffeur info --json)", """printf '%s\\n' "$INFO_JSON" | bash .github/scripts/show_upload_target.sh"""])


if __name__ == "__main__":
    unittest.main()

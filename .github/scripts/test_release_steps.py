#!/usr/bin/env python3
"""Run the checks between the build and the public upload, taken from the workflow files."""
from __future__ import annotations

import glob
import http.server
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path

try:
    import brotli
except ImportError:
    brotli = None

import pack_host_module
from check_reused_run import problem
from test_macos_templates_only import OTHERS, ROOT, action, condition, load, run_script

SHA = "a" * 40
SIGNABLE = sorted(glob.glob("/opt/hostedtoolcache/Python/*/x64/lib/python3*/site-packages/pip/_vendor/distlib/t64.exe"))


def step(path, job, name):
    return next(s for s in load(path)["jobs"][job]["steps"] if s.get("name") == name)


def run(script, folder, **env):
    return subprocess.run([shutil.which("bash"), "-c", script], cwd=folder, capture_output=True, text=True,
                          env={**os.environ, "GITHUB_STEP_SUMMARY": os.devnull if os.name != "nt" else "/dev/null", **env})


class ReleaseSteps(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        shutil.copytree(ROOT / "scripts", self.dir / ".github/scripts", ignore=shutil.ignore_patterns("__pycache__"))

    def put(self, *names):
        for name in names:
            file = self.dir / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("x")

    def templates(self):
        values = {k: "true" for k in ("LINUX", "WINDOWS", "WEB", "MACOS", "IOS", "ANDROID")}
        return action("resolve-template-artifacts", SUFFIX="release", **values)

    def test_arm64_names_follow_the_llvm_build(self):
        builds = (ROOT / "workflows/windows_builds.yml").read_text(encoding="utf-8")
        for line in re.findall(r"arch=arm64.*", builds):
            self.assertIn("use_llvm=yes", line)
        editors = action("resolve-editor-artifacts", SUFFIX="release", BASE_NAME="E", EDITORS_DIR="e", WINDOWS="true")
        templates = self.templates()
        old = editors["rename_old"] + templates["windows_old"] + templates["windows_mono_old"]
        arm = [n for n in old.split() if "arm64" in n]
        self.assertEqual(len(arm), 12)
        for name in arm:
            self.assertRegex(name, r"\.arm64\.llvm(\.mono)?(\.console)?\.exe$")

    def test_a_missing_template_stops_the_release(self):
        lists = self.templates()
        found = step("workflows/template_deploy.yml", "deploy-templates", "Refuse to publish an incomplete set of templates")
        env = {k: re.sub(r"\$\{\{ steps\.artifacts\.outputs\.(\w+) \}\}", lambda m: lists[m[1]], v) for k, v in found["env"].items()}
        for name, folder in (("TEMPLATES", "templates"), ("MONO_TEMPLATES", "templates/mono")):
            names = [n for n in env[name].split() if "screensaver" not in n and "livewallpaper" not in n]
            self.assertIn("windows_release_arm64.exe", names)
            self.assertIn("macos.zip", names)
            self.put(*(f"{folder}/{n}" for n in names))
        result = run(found["run"], self.dir, **env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for lost in ("templates/web_release.zip", "templates/mono/windows_debug_arm64.exe"):
            with self.subTest(lost=lost):
                (self.dir / lost).unlink()
                result = run(found["run"], self.dir, **env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Missing from the release: " + Path(lost).name, result.stdout)
                self.put(lost)

    def test_web_templates_start_a_game_before_anything_is_published(self):
        steps = load("workflows/template_deploy.yml")["jobs"]["deploy-templates"]["steps"]
        names = [s.get("name", "") for s in steps]
        check = names.index("Start a game with every Web template")
        self.assertNotIn("continue-on-error", steps[check])
        published = [i for i, s in enumerate(steps) if re.search(r"do-spaces-action|upload-", s.get("uses", ""))]
        self.assertTrue(published)
        self.assertLess(check, min(published))
        web = self.templates()["web_new"].split()
        self.assertEqual(len(web), 10)
        self.assertLessEqual({"blazium_host_release.zip", "blazium_host_debug.zip"}, set(web))

    def test_host_templates_are_packed_before_they_are_checked_and_published(self):
        steps = load("workflows/template_deploy.yml")["jobs"]["deploy-templates"]["steps"]
        names = [s.get("name", "") for s in steps]
        pack = names.index("Pack the module of the mini-game host templates")
        self.assertNotIn("continue-on-error", steps[pack])
        self.assertLess(names.index("Refuse to publish an incomplete set of templates"), pack)
        self.assertLess(pack, names.index("Start a game with every Web template"))
        self.assertLessEqual({f"templates/{n}" for n in self.templates()["web_new"].split() if "host" in n},
                             set(steps[pack]["run"].split()))

    @unittest.skipUnless(brotli, "needs the Python package brotli")
    def test_a_packed_host_module_must_match_its_module(self):
        module = b"\0asm" + bytes(range(256)) * 50
        good = self.dir / "good.zip"
        with zipfile.ZipFile(good, "w") as archive:
            archive.writestr("blazium.wasm", module)
        self.assertEqual(pack_host_module.main([good]), 0)
        with zipfile.ZipFile(good) as archive:
            self.assertEqual(brotli.decompress(archive.read("blazium.wasm.br")), module)
            self.assertEqual(archive.read("blazium.wasm"), module)
        wrong = self.dir / "wrong.zip"
        with zipfile.ZipFile(wrong, "w") as archive:
            archive.writestr("blazium.wasm", module)
            archive.writestr("blazium.wasm.br", brotli.compress(b"another build"))
        empty = self.dir / "empty.zip"
        zipfile.ZipFile(empty, "w").close()
        for template in (wrong, empty):
            self.assertEqual(pack_host_module.main([template]), 1)

    def test_every_web_template_is_built_in_both_channels(self):
        jobs = load("workflows/web_builds.yml")["jobs"]
        wanted = {n.removesuffix("-release") for n in self.templates()["web_names"].split()}
        for job in ("build-templates", "build-templates-prod"):
            self.assertEqual({m["cache-name"] for m in jobs[job]["strategy"]["matrix"]["include"]}, wanted)

    def test_android_templates_are_checked_before_anything_is_published(self):
        steps = load("workflows/template_deploy.yml")["jobs"]["deploy-templates"]["steps"]
        check = [s.get("name", "") for s in steps].index("Check that Google Play accepts the Android templates")
        self.assertNotIn("continue-on-error", steps[check])
        self.assertLess(check, min(i for i, s in enumerate(steps) if re.search(r"do-spaces-action|upload-", s.get("uses", ""))))

    def download(self, *names):
        """Run the download step against a stand-in for Cerebro that also serves the archives."""
        files = self.dir / "served"

        class Server(http.server.SimpleHTTPRequestHandler):
            def __init__(self, *args):
                super().__init__(*args, directory=files)

            def do_GET(self):
                if not self.path.startswith("/api/"):
                    return super().do_GET()
                url = f"http://127.0.0.1:{self.server.server_port}/{self.path.rsplit('/', 1)[1]}.tar.gz"
                body = json.dumps({"success": True, "data": {"file_url": url, "completed_at": "now"}}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Server)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        exclude = step("workflows/editor_deploy.yml", "deploy-editors", "Download and unpack the editors")["with"]["unpack_exclude"]
        script = load("actions/cerebro-download-multi-build/action.yml")["runs"]["steps"][0]["run"]
        for key, value in {"names": "\n".join(names), "folder": "downloads", "unpack_dir": "extracted", "run_id": "1",
                           "cerebro_url": f"http://127.0.0.1:{server.server_port}", "cerebro_auth": "x"}.items():
            script = script.replace("${{ inputs.%s }}" % key, value)
        script = re.sub(r"\$\{\{ inputs\.\w+ \}\}", "", script)
        return run(script, self.dir, UNPACK_EXCLUDE=exclude, GITHUB_OUTPUT="/dev/null")

    @unittest.skipUnless(shutil.which("jq"), "needs jq")
    def test_archives_are_unpacked_one_by_one_without_compiler_output(self):
        self.put("bin/blazium.exe", "bin/blazium.pdb", "bin/blazium.debugsymbols", "bin/obj/core/a.o", "bin/build_deps/b.lib", "bin/GodotSharp/Api/c.dll")
        (self.dir / "served").mkdir()
        for name in ("one", "two"):
            with tarfile.open(self.dir / f"served/{name}.tar.gz", "w:gz") as tar:
                tar.add(self.dir / "bin", ".")
        result = self.download("one", "two")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for name in ("one", "two"):
            root = self.dir / "extracted" / name
            self.assertEqual(sorted(f.relative_to(root).as_posix() for f in root.rglob("*") if f.is_file()), ["GodotSharp/Api/c.dll", "blazium.exe"])
        self.assertEqual(list((self.dir / "downloads").iterdir()), [])
        (self.dir / "served/two.tar.gz").write_bytes(b"not an archive")
        self.assertNotEqual(self.download("one", "two").returncode, 0)

    def test_the_paid_runner_is_only_used_on_request(self):
        for path in (ROOT / "workflows").glob("*.yml"):
            for line in path.read_text(encoding="utf-8").splitlines():
                if "release-builder" in line:
                    self.assertIn("vars.RELEASE_RUNNER == 'paid'", line, path.name)

    def test_a_missing_editor_stops_the_release(self):
        found = step("workflows/editor_deploy.yml", "deploy-editors", "Refuse to publish an incomplete set of editors")
        self.put("e/a.zip", "e/b.zip")
        self.assertEqual(run(found["run"], self.dir, FILES="e/a.zip\ne/b.zip\n").returncode, 0)
        self.assertNotEqual(run(found["run"], self.dir, FILES="e/a.zip\ne/c.zip\n").returncode, 0)

    def test_a_failed_public_upload_is_never_ignored(self):
        for path in ("editor_deploy.yml", "template_deploy.yml", "deploy_all.yml"):
            self.assertNotIn("continue-on-error: ${{", (ROOT / "workflows" / path).read_text(encoding="utf-8"))
        # curl only reports a refused upload with -f.
        for path in ("workflows/template_deploy.yml", "actions/multi-do-upload/action.yml"):
            for line in (ROOT / path).read_text(encoding="utf-8").splitlines():
                if "-X PUT -T" in line:
                    self.assertIn("curl -fsS --retry", line, path)

    def test_a_refused_editor_upload_stops_the_version_announcement(self):
        steps = load("actions/multi-do-upload/action.yml")["runs"]["steps"]
        script = next(s for s in steps if s["name"] == "Upload Files to DigitalOcean Spaces")["run"]
        script = script.replace("${{ inputs.files }}", "a.zip\nb.zip")
        self.put("a.zip", "b.zip")
        start = 'set -eo pipefail\ncurl() { echo "$*" >> sent; [ "$FAKE" = ok ]; }\n'
        env = dict(SPACE="s", REGION="r", STORAGETYPE="STANDARD", KEY="k", SECRET="x", SPACE_PATH="release/1.0.0", ACL="private")
        self.assertEqual(run(start + script, self.dir, FAKE="ok", **env).returncode, 0)
        self.assertEqual(len((self.dir / "sent").read_text().splitlines()), 2)
        self.assertNotEqual(run(start + script, self.dir, FAKE="refused", **env).returncode, 0)
        announce = load("workflows/deploy_all.yml")["jobs"]["update-version"]["if"]
        for job in ("editor-deploy", "template-deploy"):
            self.assertIn(f"needs.{job}.result == 'skipped' ||", announce)
            self.assertIn(f"(needs.{job}.result == 'success' && needs.{job}.outputs.deployed == 'true')", announce)

    def test_storefront_of_a_reused_run_keeps_the_templates(self):
        job = load("workflows/deploy_all.yml")["jobs"]["blazium-games-deploy"]["with"]
        for deploy, run_id, editors, templates, expected in (
            (["editors", "blazium_games"], "1", "success", "skipped", (True, True)),
            (["editors", "blazium_games"], "", "success", "skipped", (True, False)),
            (["templates", "editors", "blazium_games"], "", "success", "success", (True, True)),
            (["blazium_games"], "1", "skipped", "skipped", (True, True)),
        ):
            with self.subTest(deploy=deploy, run_id=run_id):
                got = []
                for key in ("include_editors", "include_templates"):
                    expr = job[key].replace("${{", "").replace("}}", "")
                    expr = re.sub(r"github\.event\.client_payload\.(\w+)", r"payload['\1']", expr)
                    expr = expr.replace("needs.editor-deploy.result", "editors").replace("needs.template-deploy.result", "templates")
                    expr = re.sub(r"!(?!=)", " not ", expr).replace("&&", " and ").replace("||", " or ")
                    scope = {"payload": {"deploy": deploy, "run_id": run_id, "build_type": ["templates", "editors"]},
                             "contains": lambda items, item: item in items, "editors": editors, "templates": templates}
                    got.append(bool(eval(expr, {"__builtins__": {}}, scope)))
                self.assertEqual(tuple(got), expected)

    def test_a_reused_run_must_match_commit_and_version(self):
        build = {"completed_at": "now", "build_sha": SHA, "version": "0.9.125"}
        file = {"completed_at": "now", "build_sha": "", "version": "0.9.125.release"}
        self.assertIsNone(problem([build, file], "1", SHA, "0.9.125"))
        self.assertIsNone(problem([file], "1", SHA, "0.9.125"))
        self.assertIn("branch is now at", problem([build], "1", "b" * 40, "0.9.126"))
        self.assertIn("publish it as 0.9.126", problem([build], "1", SHA, "0.9.126"))
        self.assertIn("no completed builds", problem([{**build, "completed_at": None}], "1", SHA, "0.9.125"))

    @unittest.skipUnless(SIGNABLE and shutil.which("osslsigncode"), "needs osslsigncode and a Windows program")
    def test_signatures(self):
        def sign(name, target):
            key, cert = self.dir / "k.pem", self.dir / "c.pem"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                            "-days", "1", "-subj", f"/O={name}/CN={name}"], check=True, capture_output=True)
            target.unlink(missing_ok=True)
            subprocess.run(["osslsigncode", "sign", "-certs", cert, "-key", key, "-in", SIGNABLE[0], "-out", target],
                           check=True, capture_output=True)

        files = []
        for base in ("mono-64bit", "64bit", "mono-32bit", "32bit", "arm64", "mono-arm64"):
            files.append(self.dir / f"extracted/windows-editor-{base}-release/editor.exe")
            files[-1].parent.mkdir(parents=True)
            sign("Divine Games LLC", files[-1])
        script = step("workflows/editor_deploy.yml", "deploy-editors", "Verify Windows editor signatures")["run"]
        script = script.replace("${{ inputs.external_status }}", "release")
        env = {"GITHUB_WORKSPACE": str(self.dir)}
        result = run(script, self.dir, **env)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        sign("Somebody Else", files[0])
        self.assertNotEqual(run(script, self.dir, **env).returncode, 0)
        shutil.copy(SIGNABLE[0], files[0])
        self.assertNotEqual(run(script, self.dir, **env).returncode, 0)


class WebEditorOnly(unittest.TestCase):
    def jobs_that_run(self, deploy, channel="nightly"):
        """Follow the job conditions of deploy_all.yml. Every job that runs succeeds."""
        results = {}
        for name, job in load("workflows/deploy_all.yml")["jobs"].items():
            needs = job.get("needs", [])
            expr = " ".join(str(job.get("if", "true")).split())
            waits = all(results[need] == "success" for need in ([needs] if isinstance(needs, str) else needs))
            expr = expr.replace("github.event.client_payload.deploy_web_editor == true", "False")
            expr = expr.replace("github.event.client_payload.deploy", "deploy").replace("inputs.external_status", repr(channel))
            expr = re.sub(r"needs\.([\w-]+)\.result", lambda m: repr(results[m[1]]), expr)
            expr = re.sub(r"needs\.[\w-]+\.outputs\.deployed", "'true'", expr)
            expr = re.sub(r"needs\.[\w-]+\.outputs\.catch_up", "''", expr)
            expr = re.sub(r"github\.event\.client_payload\.(\w+)", "''", expr)
            expr = re.sub(r"!(?!=)", " not ", expr).replace("&&", " and ").replace("||", " or ").replace("true", "True").replace("'True'", "'true'")
            scope = {"deploy": deploy, "contains": lambda items, item: item in items, "join": lambda items, by: by.join(items),
                     "always": lambda: True, "cancelled": lambda: False}
            runs = eval(expr, {"__builtins__": {}}, scope) and (waits or "always()" in expr)
            results[name] = "success" if runs else "skipped"
        return {name for name, result in results.items() if result == "success"}

    def test_publishes_nothing_else(self):
        self.assertEqual(self.jobs_that_run(["web_editor"]), {"web-editor-deploy"})

    def test_only_a_release_with_templates_asks_for_the_browser_player(self):
        name = "player-engine-request"
        self.assertIn(name, self.jobs_that_run(["templates", "editors"], "release"))
        for channel, deploy in (("nightly", ["templates"]), ("prerelease", ["templates"]), ("release", ["editors"])):
            self.assertNotIn(name, self.jobs_that_run(deploy, channel))
        jobs = load("workflows/deploy_all.yml")["jobs"]
        self.assertTrue(jobs[name]["continue-on-error"])
        self.assertFalse([other for other, job in jobs.items() if name in job.get("needs", [])])

    def test_is_only_built_and_shipped_on_request(self):
        everything = OTHERS + ["macos"]
        for build, wanted in ((everything, False), (everything + ["web-editor"], True)):
            for run_id in ("", "123"):
                with self.subTest(build=build, run_id=run_id):
                    self.assertEqual(condition("workflows/web_builds.yml", "editor-check", build), wanted)
                    self.assertTrue(condition("workflows/runner.yml", "web-build", build))
                    platforms = action("resolve-deploy-platforms", BUILD=",".join(build), RUN_ID=run_id)
                    source = step("workflows/editor_deploy.yml", "deploy-editors", "Resolve editor artifact names")["with"]["web"]
                    ships = platforms[re.search(r"outputs\.(\w+)", source)[1]]
                    names = action("resolve-editor-artifacts", SUFFIX="release", BASE_NAME="E", EDITORS_DIR="e", LINUX="true", WEB=ships)
                    self.assertEqual("web-editor-release" in names["names"].split(), wanted)
                    self.assertEqual("e/E_web.zip" in names["upload_files"].split(), wanted)
                    self.assertEqual(platforms["web"], "true")
        # These jobs start only after editor-check ran.
        jobs = load("workflows/web_builds.yml")["jobs"]
        for name, needs in (("build-editors", "editor-check"), ("build-editors-prod", "editor-check"),
                            ("editor-success", "build-editors"), ("editor-success-prod", "build-editors-prod")):
            self.assertEqual(jobs[name]["needs"], needs)
            self.assertNotIn("always()", str(jobs[name].get("if", "")))

    def test_editors_without_web_editor_do_not_wait_for_the_web_build(self):
        script = step("workflows/editor_deploy.yml", "do-we-deploy-lol", "Are we Deploying?")["run"]
        for build, proceed in ((OTHERS, "true"), (OTHERS + ["web-editor"], "false")):
            text = script.replace("${{ join(github.event.client_payload.build, ',') }}", ",".join(build))
            text = text.replace("${{ inputs.web-build }}", "skipped")
            text = re.sub(r"\$\{\{ inputs\.[\w-]+ \}\}", "success", text)
            text = re.sub(r"\$\{\{.*?\}\}", "", text)
            self.assertIn(f"proceed={proceed}\n", run_script(text, {}))

    def test_a_release_still_has_its_changelog(self):
        release = self.jobs_that_run(["templates", "editors", "web_editor"])
        self.assertLessEqual({"changelog-deploy", "update-version", "web-editor-deploy"}, release)
        self.assertNotIn("web-editor-deploy", self.jobs_that_run(["templates", "editors"]))

    def test_the_changelog_ends_with_the_commit_that_was_built(self):
        checkout = step("workflows/deploy_all.yml", "changelog-deploy", "Checkout")["with"]
        self.assertEqual(checkout["ref"], "${{ inputs.build_sha }}")


if __name__ == "__main__":
    unittest.main()

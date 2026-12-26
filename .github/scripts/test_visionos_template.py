#!/usr/bin/env python3
"""The visionOS export template is compiled and shipped only on request."""
from __future__ import annotations

import re
import unittest

from check_visionos_template import MIN_LIBRARY, problems
from test_macos_templates_only import OTHERS, action, condition, load, run_script

DEFAULT = OTHERS + ["macos"]
CASES = ((DEFAULT, False), (DEFAULT + ["visionos"], True))


def step(name, job="deploy-templates"):
    return next(s for s in load("workflows/template_deploy.yml")["jobs"][job]["steps"] if s.get("name") == name)


class OnRequest(unittest.TestCase):
    def test_default_list_leaves_it_out(self):
        trigger = load("workflows/trigger_runner.yml")
        # YAML reads the key "on" as true.
        inputs = trigger.get("on", trigger.get(True))["workflow_dispatch"]["inputs"]
        self.assertNotIn("visionos", inputs["build"]["default"].split(","))
        self.assertIn("visionos", inputs["build"]["description"])

    def test_job(self):
        for build, wanted in CASES:
            self.assertEqual(condition("workflows/runner.yml", "visionos-build", build), wanted)
            self.assertFalse(condition("workflows/runner.yml", "visionos-build", build, run_id="123"))
            self.assertTrue(condition("workflows/runner.yml", "ios-build", build))
        self.assertFalse(condition("workflows/runner.yml", "ios-build", ["visionos"]))

    def test_shipping(self):
        for build, wanted in CASES:
            for run_id in ("", "123"):
                with self.subTest(build=build, run_id=run_id):
                    platforms = action("resolve-deploy-platforms", BUILD=",".join(build), RUN_ID=run_id)
                    source = step("Resolve template artifact names")["with"]["visionos"]
                    ships = platforms[re.search(r"outputs\.(\w+)", source)[1]]
                    names = action("resolve-template-artifacts", SUFFIX="release", IOS="true", VISIONOS=ships)
                    self.assertEqual("visionos-template-release" in names["names"].split(), wanted)
                    self.assertEqual(names["visionos_new"].split(), ["visionos.zip"] if wanted else [])
                    self.assertEqual(names["ios_new"].split(), ["ios.zip"])

    def test_gate(self):
        script = step("Are we Deploying?", "do-we-deploy-lol")["run"]
        for build, result, proceed in ((DEFAULT, "skipped", "true"), (DEFAULT + ["visionos"], "success", "true"),
                                       (DEFAULT + ["visionos"], "failure", "false"), (DEFAULT + ["visionos"], "skipped", "false")):
            with self.subTest(build=build, result=result):
                text = script.replace("${{ join(github.event.client_payload.build, ',') }}", ",".join(build))
                text = text.replace("${{ inputs.visionos-build }}", result)
                text = re.sub(r"\$\{\{ inputs\.[\w-]+ \}\}", "success", text)
                text = re.sub(r"\$\{\{.*?\}\}", "", text)
                self.assertIn(f"proceed={proceed}\n", run_script(text, {}))

    def test_the_result_reaches_the_gate(self):
        jobs = load("workflows/runner.yml")["jobs"]
        self.assertIn("visionos-build", jobs["deploy"]["needs"])
        self.assertEqual(jobs["deploy"]["with"]["visionos-build"], "${{ needs.visionos-build.result }}")
        self.assertEqual(load("workflows/deploy_all.yml")["jobs"]["template-deploy"]["with"]["visionos-build"], "${{ inputs.visionos-build }}")
        self.assertIn("${{ steps.artifacts.outputs.visionos_new }}", step("Refuse to publish an incomplete set of templates")["env"]["TEMPLATES"])

    def test_runner_is_free(self):
        self.assertEqual(load("workflows/visionos_builds.yml")["jobs"]["build-template"]["runs-on"], "macos-26")


class TemplateCheck(unittest.TestCase):
    def files(self):
        names = {"godot_apple_embedded.xcodeproj/project.pbxproj": 1}
        for config in ("release", "debug"):
            names[f"libgodot.visionos.{config}.xcframework/xros-arm64/libgodot.a"] = MIN_LIBRARY
            names[f"libgodot_camera.visionos.{config}.xcframework/xros-arm64/libgodot_camera.a"] = 5
            names[f"libgodot_camera.visionos.{config}.xcframework/Info.plist"] = 5
        return names

    def test_complete(self):
        self.assertEqual(problems(self.files()), [])

    def test_each_missing_file(self):
        for name in [name for name in self.files() if not name.endswith(".plist")]:
            names = self.files()
            del names[name]
            self.assertEqual(len(problems(names)), 1, name)

    def test_empty_library_and_ios(self):
        names = self.files()
        names["libgodot.visionos.debug.xcframework/xros-arm64/libgodot.a"] = 0
        names["libgodot.ios.debug.xcframework/Info.plist"] = 5
        self.assertEqual(len(problems(names)), 2)


if __name__ == "__main__":
    unittest.main()

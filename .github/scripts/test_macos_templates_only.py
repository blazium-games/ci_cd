#!/usr/bin/env python3
"""A release with macos-templates ships macOS templates and no macOS editor."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
OTHERS = ["linux", "ios", "android", "web", "windows", "monoglue"]


def load(path):
    return yaml.safe_load((ROOT / path).read_text(encoding="utf-8"))


def run_script(script, env):
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "output"
        out.touch()
        subprocess.run(
            [shutil.which("bash"), "-s"], input=script.encode(), check=True, capture_output=True,
            env={**os.environ, **env, "GITHUB_OUTPUT": out.as_posix(), "GITHUB_STEP_SUMMARY": (Path(tmp) / "summary").as_posix()},
        )
        return out.read_text(encoding="utf-8")


def action(name, **env):
    step = load(f"actions/{name}/action.yml")["runs"]["steps"][0]
    values = {key: "" for key in step["env"]}
    text = run_script(step["run"], {**values, **env})
    result = dict(re.findall(r"^(\w+)<<EOF\n(.*?)^EOF$", text, re.M | re.S))
    result.update(re.findall(r"^(\w+)=(.*)$", text, re.M))
    return result


def condition(path, job, build, run_id=""):
    """Evaluate a job condition. contains() matches whole entries of a list."""
    expr = load(path)["jobs"][job]["if"].replace("${{", "").replace("}}", "")
    payload = {"build": build, "run_id": run_id, "build_type": ["templates", "editors"], "deploy": ["walledgardens"]}
    expr = re.sub(r"github\.event\.client_payload\.(\w+)", r"payload['\1']", expr)
    expr = re.sub(r"needs\.[\w-]+\.result", "'success'", expr)
    expr = re.sub(r"!(?!=)", " not ", expr).replace("&&", " and ").replace("||", " or ")
    scope = {"payload": payload, "contains": lambda items, item: item in items, "always": lambda: True, "cancelled": lambda: False}
    return bool(eval(" ".join(expr.split()), {"__builtins__": {}}, scope))


class MacosTemplatesOnly(unittest.TestCase):
    CASES = {
        # build entry, run_id: (editors, templates)
        ("macos", ""): ("true", "true"),
        ("macos-templates", ""): ("false", "true"),
        ("macos,macos-templates", ""): ("true", "true"),
        ("", ""): ("false", "false"),
        ("", "123"): ("true", "true"),
        ("macos", "123"): ("true", "true"),
        ("macos-templates", "123"): ("false", "true"),
    }

    def test_deploy_platforms(self):
        for (entry, run_id), expected in self.CASES.items():
            with self.subTest(entry=entry, run_id=run_id):
                got = action("resolve-deploy-platforms", BUILD=",".join(OTHERS + [entry]), RUN_ID=run_id)
                self.assertEqual((got["macos"], got["macos_templates"]), expected)
                self.assertEqual({got[k] for k in ("linux", "windows", "android", "web", "ios")}, {"true"})

    def test_artifacts_follow_the_deploy_steps(self):
        got = action("resolve-deploy-platforms", BUILD=",".join(OTHERS + ["macos-templates"]), RUN_ID="")

        def inputs(path, job, uses):
            steps = load(path)["jobs"][job]["steps"]
            step = next(s for s in steps if s.get("uses", "").endswith(uses))
            names = {k: re.search(r"platforms\.outputs\.(\w+)", str(v)) for k, v in step["with"].items()}
            return {k.upper(): got[m[1]] for k, m in names.items() if m}

        editors = action(
            "resolve-editor-artifacts", SUFFIX="release", BASE_NAME="BlaziumEditor_v1.2.3", EDITORS_DIR="editors",
            **inputs("workflows/editor_deploy.yml", "deploy-editors", "resolve-editor-artifacts"))
        self.assertIn("windows-editor-64bit-release", editors["names"])
        for key, value in editors.items():
            self.assertNotIn("macos", value, key)

        templates = action(
            "resolve-template-artifacts", SUFFIX="release",
            **inputs("workflows/template_deploy.yml", "deploy-templates", "resolve-template-artifacts"))
        self.assertIn("macos-template-release\n", templates["names"])
        self.assertIn("macos-template-mono-release\n", templates["names"])
        self.assertIn("ios-template-release\n", templates["names"])
        self.assertEqual(templates["macos_new"].strip(), "macos.zip")
        self.assertEqual(templates["macos_mono_new"].strip(), "macos.zip")

    def test_template_steps_use_the_template_switch(self):
        text = (ROOT / "workflows/template_deploy.yml").read_text(encoding="utf-8")
        self.assertNotRegex(text, r"platforms\.outputs\.macos\b(?!_)")

    def test_jobs(self):
        mac = "workflows/macos_builds.yml"
        for entry, build, editors in (("macos", True, True), ("macos-templates", True, False), ("windows", False, False)):
            with self.subTest(entry=entry):
                self.assertEqual(condition("workflows/runner.yml", "macos-build", [entry]), build)
                self.assertEqual(condition(mac, "editor-check", [entry]), editors)
                self.assertEqual(condition(mac, "build-editors", [entry]), editors)
                self.assertTrue(condition(mac, "build-templates", [entry]))
                self.assertEqual(condition("workflows/deploy_all.yml", "walledgardens-deploy", [entry]), editors)

    def test_template_gate_needs_the_requested_mac_build(self):
        steps = load("workflows/template_deploy.yml")["jobs"]["do-we-deploy-lol"]["steps"]
        script = next(s["run"] for s in steps if s.get("id") == "evaluate")
        for result, proceed in (("success", "true"), ("failure", "false"), ("skipped", "false")):
            with self.subTest(result=result):
                text = script.replace("${{ join(github.event.client_payload.build, ',') }}", ",".join(OTHERS + ["macos-templates"]))
                text = text.replace("${{ inputs.macos-build }}", result)
                text = re.sub(r"\$\{\{ inputs\.[\w-]+ \}\}", "success", text)
                text = re.sub(r"\$\{\{.*?\}\}", "", text)
                self.assertIn(f"proceed={proceed}\n", run_script(text, {}))


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""A release must reach blazium.games, or say how to start the upload. No network."""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import store_upload
from test_macos_templates_only import ROOT, load

JOBS = load("workflows/deploy_all.yml")["jobs"]
MANUAL = load("workflows/blazium_games_deploy.yml")
TRIGGER = load("workflows/trigger_runner.yml")
SHA = "a" * 40


class Expression:
    """Evaluates the expressions of deploy_all.yml for one run."""

    def __init__(self, payload, channel="release", attempt=1):
        self.payload = {"deploy": [], "run_id": None, "build_type": ["templates", "editors"], **payload}
        self.channel, self.attempt, self.results, self.outputs = channel, attempt, {}, {}

    def value(self, text):
        text = " ".join(str(text).replace("${{", "").replace("}}", "").split())
        text = re.sub(r"github\.event\.client_payload\.(\w+)", r"payload.get('\1')", text)
        text = re.sub(r"needs\.([\w-]+)\.result", r"results['\1']", text)
        text = re.sub(r"needs\.([\w-]+)\.outputs\.(\w+)", r"outputs.get(('\1', '\2'), '')", text)
        text = text.replace("inputs.external_status", "channel").replace("github.run_attempt", "attempt")
        text = re.sub(r"!(?!=)", " not ", text).replace("&&", " and ").replace("||", " or ")
        text = re.sub(r"== true\b", "is True", text)
        return eval(text, {"__builtins__": {}}, {
            "payload": self.payload, "results": self.results, "outputs": self.outputs, "channel": self.channel,
            "attempt": self.attempt, "contains": lambda items, item: item in (items or []),
            "join": lambda items, by: by.join(items), "always": lambda: True, "cancelled": lambda: False})

    def run(self, broken=(), catch_up="false"):
        for name, job in JOBS.items():
            needs = job.get("needs", [])
            needs = [needs] if isinstance(needs, str) else needs
            condition = str(job.get("if", "1"))
            waits = "always()" in condition or all(self.results[n] == "success" for n in needs)
            runs = waits and bool(self.value(condition))
            self.results[name] = ("failure" if name in broken else "success") if runs else "skipped"
            if self.results[name] == "success":
                self.outputs[name, "deployed"] = "true"
                if name == "store-plan":
                    self.outputs[name, "catch_up"] = catch_up
        return self

    def hub(self):
        return self.value(JOBS["blazium-games-deploy"]["with"]["include_hub"])


def job(name, conclusion):
    return {"name": name, "conclusion": conclusion}


EDITORS = "Deploy / 📊 Deploy Editors to CDN / Editor Deploy"
TEMPLATES = "Deploy / 📊 Deploy Templates to CDN / Template Deploy"
SKIPPED = "Deploy / 📊 Deploy to blazium.games"
UPLOADED = SKIPPED + " / Deploy to blazium.games (engine/blazium-engine)"


class Plan(unittest.TestCase):
    def test_a_broken_deploy_leaves_the_store_behind(self):
        for jobs, expected in (
            # Run 52043869035 of v0.9.155.
            ([job(EDITORS, "failure"), job(TEMPLATES, "success"), job(SKIPPED, "skipped")], True),
            ([job(EDITORS, "success"), job(TEMPLATES, "cancelled"), job(SKIPPED, "skipped")], True),
            ([job(EDITORS, "success"), job(TEMPLATES, "success"), job(UPLOADED, "failure")], True),
            ([job(EDITORS, "success"), job(TEMPLATES, "success"), job(UPLOADED, "success")], False),
            # Nobody asked for the store.
            ([job(EDITORS, "success"), job(TEMPLATES, "success"), job(SKIPPED, "skipped")], False),
            ([job("🏁 Windows / Editor (64bit)", "failure"), job(SKIPPED, "skipped")], False),
        ):
            with self.subTest(jobs=jobs):
                self.assertEqual(store_upload.missed(jobs), expected)

    def test_the_job_names_are_those_of_the_workflow(self):
        for name, found in (("editor-deploy", store_upload.CDN[0]), ("template-deploy", store_upload.CDN[1]),
                            ("blazium-games-deploy", store_upload.STORE)):
            self.assertIn(found, JOBS[name]["name"])
        for name, other in JOBS.items():
            if name != "blazium-games-deploy":
                self.assertNotIn(store_upload.STORE, other["name"])

    def test_reads_every_page(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "jobs.json"
            for text, code, out in (
                ('[{"jobs":[{"name":"x","conclusion":"success"}]},{"jobs":[{"name":"%s","conclusion":"failure"}]}]' % store_upload.CDN[0],
                 0, "catch_up=true\n"),
                ('[{"jobs":[]}]', 1, ""),
            ):
                file.write_text(text, encoding="utf-8")
                done = subprocess.run([sys.executable, ROOT / "scripts/store_upload.py", "plan", file], capture_output=True, text=True)
                self.assertEqual((done.returncode, done.stdout), (code, out), done.stderr)


class Release(unittest.TestCase):
    STORE, CHECK = "blazium-games-deploy", "store-check"

    def test_a_recovery_catches_up_without_the_hub(self):
        run = Expression({"deploy": ["editors"], "run_id": "1"}).run(catch_up="true")
        self.assertEqual((run.results[self.STORE], run.results[self.CHECK]), ("success", "skipped"))
        self.assertIs(run.hub(), False)
        parts = JOBS[self.STORE]["with"]
        self.assertTrue(run.value(parts["include_editors"]) and run.value(parts["include_templates"]))

    def test_the_hub_is_only_part_of_a_first_run(self):
        deploy = {"deploy": ["templates", "editors", "blazium_games"]}
        self.assertIs(Expression(deploy).hub(), True)
        self.assertIs(Expression(deploy, attempt=2).hub(), False)
        self.assertIs(Expression({**deploy, "run_id": "1"}).hub(), False)

    def test_nothing_is_uploaded_when_the_first_run_missed_nothing(self):
        run = Expression({"deploy": ["editors"], "run_id": "1"}).run(catch_up="false")
        self.assertEqual((run.results[self.STORE], run.results[self.CHECK]), ("skipped", "success"))

    def test_a_recovery_that_breaks_again_uploads_nothing(self):
        run = Expression({"deploy": ["editors"], "run_id": "1"}).run(broken=["editor-deploy"], catch_up="true")
        self.assertEqual((run.results[self.STORE], run.results[self.CHECK]), ("skipped", "success"))

    def test_only_a_reused_run_looks_at_the_first_run(self):
        for payload, expected in (
            ({"deploy": ["editors"]}, "skipped"),
            ({"deploy": ["editors", "blazium_games"], "run_id": "1"}, "skipped"),
            ({"deploy": ["walledgardens"], "run_id": "1"}, "skipped"),
            ({"deploy": ["templates"], "run_id": "1"}, "success"),
        ):
            with self.subTest(payload=payload):
                self.assertEqual(Expression(payload).run().results["store-plan"], expected)

    def test_every_release_without_the_store_is_reported(self):
        full = ["templates", "editors", "blazium_games"]
        for deploy, broken, channel, expected in (
            (full, [], "release", "skipped"),
            (full, ["editor-deploy"], "release", "success"),
            (full, ["blazium-games-deploy"], "release", "success"),
            (["templates", "editors"], [], "release", "success"),
            (["templates", "editors"], [], "nightly", "skipped"),
            (["web_editor"], [], "release", "skipped"),
        ):
            with self.subTest(deploy=deploy, broken=broken, channel=channel):
                self.assertEqual(Expression({"deploy": deploy}, channel).run(broken).results[self.CHECK], expected)


class Report(unittest.TestCase):
    ENV = {"VERSION": "0.9.155", "BUILD_SHA": SHA, "RUN_ID": "11", "SYMBOL_RUN_ID": "11", "REUSED": "false",
           "DEPLOY": "templates,editors,blazium_games", "BUILD": "linux,macos-templates", "BUILD_TYPE": "templates,editors",
           "PRODUCTION": "true", "EDITORS": "success", "TEMPLATES": "success", "PLAN": "skipped", "CATCH_UP": "",
           "GITHUB_REPOSITORY": "blazium-games/ci_cd"}

    def fields(self, line, workflow):
        """The command must only use inputs that the workflow has."""
        parts = shlex.split(line)
        self.assertEqual(parts[:4], ["gh", "workflow", "run", parts[3]])
        inputs = workflow[True]["workflow_dispatch"]["inputs"]
        values = dict(part.split("=", 1) for before, part in zip(parts, parts[1:]) if before == "-f")
        self.assertLessEqual(set(values), set(inputs))
        return parts[3], values

    def test_the_workflow_gives_every_value(self):
        env = next(s for s in JOBS["store-check"]["steps"] if "run" in s)["env"]
        self.assertEqual(set(env) | {"GITHUB_REPOSITORY"}, set(self.ENV))

    def test_a_broken_deploy_names_the_recovery(self):
        error, text, line = store_upload.report({**self.ENV, "EDITORS": "failure"})
        self.assertTrue(error)
        self.assertIn("the deploy of editors did not finish", text)
        name, values = self.fields(line, TRIGGER)
        self.assertEqual(name, "trigger_runner.yml")
        self.assertEqual(values, {"production": "true", "type": "release", "branch": SHA, "build_type": "templates,editors",
                                  "build": "linux,macos-templates", "run_id": "11", "deploy": "editors,blazium_games"})
        values = self.fields(store_upload.report({**self.ENV, "TEMPLATES": "failure", "SYMBOL_RUN_ID": "9"})[2], TRIGGER)[1]
        self.assertEqual((values["symbol_run_id"], values["deploy"]), ("9", "templates,blazium_games"))

    def test_a_missing_upload_names_the_upload(self):
        for change, error, parts in (
            ({}, True, ("true", "true")),
            ({"DEPLOY": "editors", "TEMPLATES": "skipped", "REUSED": "true", "CATCH_UP": "true"}, True, ("true", "true")),
            ({"DEPLOY": "editors", "TEMPLATES": "skipped", "REUSED": "true", "PLAN": "failure"}, True, ("true", "true")),
            ({"DEPLOY": "blazium_games", "EDITORS": "skipped", "TEMPLATES": "skipped"}, True, ("true", "true")),
            ({"DEPLOY": "templates,editors"}, False, ("true", "true")),
            ({"DEPLOY": "templates", "EDITORS": "skipped"}, False, ("false", "true")),
        ):
            with self.subTest(change=change):
                got, _, line = store_upload.report({**self.ENV, **change})
                self.assertEqual(got, error)
                name, values = self.fields(line, MANUAL)
                self.assertEqual(name, "blazium_games_deploy.yml")
                self.assertEqual(values, {"deploy_channel": "release", "engine_version": "0.9.155", "symbol_run_id": "11",
                                          "include_editors": parts[0], "include_templates": parts[1], "include_hub": "false"})

    def test_the_run_turns_red_and_shows_the_command(self):
        with tempfile.TemporaryDirectory() as folder:
            for change, code, kind in (({}, 1, "error"), ({"DEPLOY": "templates,editors"}, 0, "warning")):
                summary = Path(folder) / kind
                env = {**os.environ, **self.ENV, **change, "GITHUB_STEP_SUMMARY": str(summary)}
                done = subprocess.run([sys.executable, ROOT / "scripts/store_upload.py", "report"], capture_output=True, text=True, env=env)
                self.assertEqual(done.returncode, code, done.stderr)
                self.assertTrue(done.stdout.startswith(f"::{kind} title=Not on blazium.games::"))
                self.assertIn("gh workflow run blazium_games_deploy.yml", done.stdout)
                self.assertIn("```bash\ngh workflow run", summary.read_text(encoding="utf-8"))

    def test_the_readme_has_the_same_command(self):
        readme = (ROOT.parent / "README.md").read_text(encoding="utf-8")
        line = store_upload.report({**self.ENV, "VERSION": "VERSION", "SYMBOL_RUN_ID": "RUN"})[2]
        self.assertIn(line, readme)


if __name__ == "__main__":
    unittest.main()

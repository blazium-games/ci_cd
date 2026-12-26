#!/usr/bin/env python3
"""The stack check passes a normal program and stops one with an executable stack."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

import check_executable_stack

ROOT = Path(__file__).resolve().parents[1]


def workflow_steps():
    jobs = yaml.safe_load((ROOT / "workflows/linux_builds.yml").read_text(encoding="utf-8"))["jobs"]
    return {name: [step.get("name", step.get("uses", "")) for step in jobs[name]["steps"]] for name in ("build-editors", "build-templates")}


class StackCheck(unittest.TestCase):
    @unittest.skipUnless(shutil.which("gcc"), "needs gcc")
    def test_built_programs(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "main.c"
            source.write_text("int main(void) { return 0; }\n")
            for flag, expected in (("noexecstack", 0), ("execstack", 1)):
                folder = Path(tmp) / flag
                folder.mkdir()
                (folder / "notes.txt").write_text("no program")
                subprocess.run(["gcc", str(source), "-o", str(folder / "program"), f"-Wl,-z,{flag}"], check=True)
                self.assertEqual(check_executable_stack.main(str(folder)), expected, flag)

    def test_a_folder_without_programs_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(check_executable_stack.main(tmp), 1)

    def test_editors_and_templates_are_checked_before_the_upload(self):
        for job, steps in workflow_steps().items():
            check = steps.index("Check that the stack is not executable")
            self.assertLess(steps.index("Compilation"), check, job)
            self.assertLess(check, steps.index("Create tar.gz Archive"), job)


if __name__ == "__main__":
    unittest.main()

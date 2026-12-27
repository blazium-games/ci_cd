#!/usr/bin/env python3
"""Keep a release from ending without its upload to blazium.games.

plan JOBS.json  prints catch_up=true when the first run had to skip the upload.
report          says what is missing and prints the command that starts it.
"""
import json
import os
import shlex
import sys
from pathlib import Path

CDN = ("Deploy Editors to CDN", "Deploy Templates to CDN")
STORE = "Deploy to blazium.games"
BROKEN = {"failure", "cancelled", "timed_out"}


def missed(jobs):
    """True when a deploy of the run broke and nothing reached the store."""
    store = {job["conclusion"] for job in jobs if STORE in job["name"]}
    cdn = {job["conclusion"] for job in jobs if any(name in job["name"] for name in CDN)}
    return "success" not in store and bool((store | cdn) & BROKEN)


def command(workflow, repository, **fields):
    parts = ["gh", "workflow", "run", workflow, "-R", repository, "--ref", "blazium-dev"]
    for key, value in fields.items():
        if value:
            parts += ["-f", f"{key}={value}"]
    return shlex.join(parts)


def report(env):
    """Returns (is an error, what is wrong, command)."""
    deploy = env["DEPLOY"].split(",")
    repository = env["GITHUB_REPOSITORY"]
    broken = [name for name, key in (("templates", "TEMPLATES"), ("editors", "EDITORS")) if env[key] in BROKEN]
    if broken:
        return True, (
            f"v{env['VERSION']} is not on blazium.games, because the deploy of {' and '.join(broken)} did not finish. "
            "Solve that first. This command then publishes the rest and uploads the release to the store:"
        ), command(
            "trigger_runner.yml", repository, production=env["PRODUCTION"] or "false", type="release", branch=env["BUILD_SHA"],
            build_type=env["BUILD_TYPE"], build=env["BUILD"], run_id=env["RUN_ID"],
            symbol_run_id=env["SYMBOL_RUN_ID"] if env["SYMBOL_RUN_ID"] != env["RUN_ID"] else "",
            deploy=",".join(broken + ["blazium_games"]))
    wanted = "blazium_games" in deploy or env["CATCH_UP"] == "true" or env["PLAN"] in BROKEN
    text = (f"The upload of v{env['VERSION']} to blazium.games did not finish. Start it with:" if wanted else
            f"This run did not upload v{env['VERSION']} to blazium.games, because nobody asked for it. "
            "If the store does not have it yet, start it with:")
    # A reused run and a run for the store alone upload both parts.
    both = env["REUSED"] == "true" or "success" not in (env["EDITORS"], env["TEMPLATES"])
    return wanted, text, command(
        "blazium_games_deploy.yml", repository, deploy_channel="release", engine_version=env["VERSION"],
        symbol_run_id=env["SYMBOL_RUN_ID"],
        include_editors=str(both or env["EDITORS"] == "success").lower(),
        include_templates=str(both or env["TEMPLATES"] == "success").lower(),
        include_hub="false")


def main(args):
    if args[0] == "plan":
        pages = json.loads(Path(args[1]).read_text(encoding="utf-8"))
        jobs = [job for page in pages for job in page["jobs"]]
        if not jobs:
            sys.exit("::error::The first run has no jobs.")
        print(f"catch_up={str(missed(jobs)).lower()}")
        return 0
    error, text, start = report(os.environ)
    print(f"::{'error' if error else 'warning'} title=Not on blazium.games::{text}%0A{start}")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        summary.write(f"### Not on blazium.games\n\n{text}\n\n```bash\n{start}\n```\n")
    return int(error)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

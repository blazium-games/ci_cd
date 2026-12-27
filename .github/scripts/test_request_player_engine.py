#!/usr/bin/env python3
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import request_player_engine as ask

IDENTITY = ("-c", "user.name=test", "-c", "user.email=test@example.com")


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def rows(*versions):
    return json.dumps([{"engine": "blazium", "version": v, "variant": "web_threads"} for v in versions], indent=2) + "\n"


def add(player, version):
    """Stands in for the script of games_player, which reads the release from GitHub."""
    path = player / ask.ENGINES
    path.write_text(rows(version, *[r["version"] for r in json.loads(path.read_text())]), newline="\n")


class FakeHub(ask.GitHub):
    """Real git on local repositories, and a list in place of the GitHub API."""

    def __init__(self, server):
        super().__init__("secret-token", server.as_uri())
        self.requests, self.calls = {}, []

    def api(self, method, path, body=None):
        repo, rest = path.split("/", 1)
        self.calls.append((method, path))
        if method == "GET":
            return [self.requests[repo]] if repo in self.requests else []
        if method == "POST":
            self.requests[repo] = {"number": 7, "html_url": f"https://github.test/{repo}/pull/7", **body}
        elif method == "PATCH" and rest == "pulls/7":
            self.requests[repo].update(body)
        else:
            raise AssertionError((method, path))
        return self.requests[repo]


class RequestPlayerEngine(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.server = self.root / "server"
        for repo in ("games_player", "games_cli"):
            self.commit(repo, rows("0.9.36"))
        self.hub = FakeHub(self.server)
        self.turn = 0

    def bare(self, repo):
        return self.server / ask.OWNER / f"{repo}.git"

    def commit(self, repo, engines):
        """Put engines.json on master, the way a merged request does."""
        bare = self.bare(repo)
        work = self.root / "work" / repo
        if not bare.exists():
            bare.mkdir(parents=True)
            git("init", "--quiet", "--bare", "--initial-branch=master", cwd=bare)
            work.mkdir(parents=True)
            git("init", "--quiet", "--initial-branch=master", cwd=work)
            (work / "engines").mkdir()
        (work / ask.ENGINES).write_text(engines, newline="\n")
        git("add", ".", cwd=work)
        git(*IDENTITY, "commit", "--quiet", "-m", "engines", cwd=work)
        git("push", "--quiet", str(bare), "master", cwd=work)

    def run_for(self, version):
        self.turn += 1
        folder = self.root / f"run{self.turn}"
        folder.mkdir()
        with contextlib.redirect_stdout(io.StringIO()) as out:
            urls = ask.run(version, self.hub, folder, add)
        self.assertNotIn("secret-token", out.getvalue())
        return urls

    def versions(self, repo, branch):
        text = git("show", f"{branch}:{ask.ENGINES.as_posix()}", cwd=self.bare(repo))
        return ask.in_order(ask.blazium_versions(text))

    def test_opens_one_request_in_each_repository_and_leaves_master_alone(self):
        before = {r: git("rev-parse", "master", cwd=self.bare(r)) for r in ("games_player", "games_cli")}
        urls = self.run_for("0.9.142")
        self.assertEqual(urls, ["https://github.test/games_cli/pull/7", "https://github.test/games_player/pull/7"])
        for repo, commit in before.items():
            self.assertEqual(git("rev-parse", "master", cwd=self.bare(repo)), commit)
            self.assertEqual(self.versions(repo, ask.BRANCH), ["0.9.36", "0.9.142"])
            self.assertEqual(self.hub.requests[repo]["base"], "master")
            self.assertEqual(self.hub.requests[repo]["head"], ask.BRANCH)
        self.assertIn(urls[0], self.hub.requests["games_player"]["body"])
        self.assertFalse([c for c in self.hub.calls if "merge" in c[1]])

    def test_a_waiting_release_stays_in_the_request(self):
        self.run_for("0.9.142")
        self.run_for("0.9.143")
        for repo in ("games_player", "games_cli"):
            self.assertEqual(self.versions(repo, ask.BRANCH), ["0.9.36", "0.9.142", "0.9.143"])
            self.assertEqual(self.hub.requests[repo]["title"], "Add Blazium 0.9.142, 0.9.143 to the browser player")
        self.assertEqual([m for m, _ in self.hub.calls].count("POST"), 2)

    def test_a_closed_request_does_not_come_back(self):
        self.run_for("0.9.142")
        self.hub.requests.clear()
        self.run_for("0.9.143")
        self.assertEqual(self.versions("games_player", ask.BRANCH), ["0.9.36", "0.9.143"])

    def test_nothing_happens_for_a_listed_release(self):
        self.assertEqual(self.run_for("0.9.36"), [])
        self.assertEqual({m for m, _ in self.hub.calls}, {"GET"})
        self.assertEqual(git("branch", "--list", ask.BRANCH, cwd=self.bare("games_player")), "")

    def test_only_the_repository_that_is_behind_gets_a_request(self):
        self.commit("games_player", rows("0.9.142", "0.9.36"))
        self.assertEqual(self.run_for("0.9.142"), ["https://github.test/games_cli/pull/7"])
        self.assertEqual(self.hub.requests["games_cli"]["title"], "Add Blazium 0.9.142 to the browser player")

    def test_versions_are_ordered_by_number(self):
        self.assertEqual(ask.in_order({"0.10.0", "0.9.142", "0.9.36"}), ["0.9.36", "0.9.142", "0.10.0"])


class Main(unittest.TestCase):
    def call(self, *args, **env):
        out = io.StringIO()
        with mock.patch.dict(os.environ, env), mock.patch("sys.argv", ["x", *args]), contextlib.redirect_stdout(out):
            if "PLAYER_ENGINE_TOKEN" not in env:
                os.environ.pop("PLAYER_ENGINE_TOKEN", None)
            return ask.main(), out.getvalue()

    def test_without_the_token_it_only_says_so(self):
        with mock.patch.object(ask, "run") as run:
            code, text = self.call("0.9.142")
        self.assertEqual(code, 0)
        self.assertIn("PLAYER_ENGINE_TOKEN is not set", text)
        run.assert_not_called()

    def test_refuses_other_version_names(self):
        for bad in ("v0.9.142", "0.9.142-nightly", "0.9", "0.9.142; id"):
            with self.assertRaises(SystemExit):
                self.call(bad, PLAYER_ENGINE_TOKEN="x")

    def test_the_script_of_the_player_does_not_get_the_token(self):
        with mock.patch.dict(os.environ, PLAYER_ENGINE_TOKEN="x", GITHUB_TOKEN="read-only"), mock.patch.object(ask.subprocess, "run") as run:
            ask.add_release(Path("."), "0.9.142")
        env = run.call_args.kwargs["env"]
        self.assertNotIn("PLAYER_ENGINE_TOKEN", env)
        self.assertEqual(env["GITHUB_TOKEN"], "read-only")


if __name__ == "__main__":
    unittest.main()

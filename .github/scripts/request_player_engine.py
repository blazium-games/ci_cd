#!/usr/bin/env python3
"""Ask for a new engine release in the browser player.

    python3 request_player_engine.py 0.9.142

Opens one pull request in games_cli and one in games_player that add the release
to engines/engines.json. It never merges. PLAYER_ENGINE_TOKEN needs the rights
"Contents" and "Pull requests" (read and write) for these two repositories.
A release that waits in an open request stays in it.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

OWNER = "blazium-games"
BRANCH = "automation/player-engines"
ENGINES = Path("engines") / "engines.json"
SECRETS = ("PLAYER_ENGINE_TOKEN", "GIT_CONFIG_VALUE_0")


class GitHub:
    def __init__(self, token: str, server: str = "https://github.com"):
        self.token, self.server = token, server

    def git(self, *args: str, cwd: Path | None = None) -> str:
        # The token goes through the environment, so that it is in no command line and no file.
        login = base64.b64encode(f"x-access-token:{self.token}".encode()).decode()
        env = dict(
            os.environ,
            GIT_TERMINAL_PROMPT="0",
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
            GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {login}",
        )
        done = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True)
        if done.returncode:
            raise SystemExit(f"git {args[0]} failed: {done.stderr.strip()}")
        return done.stdout.strip()

    def api(self, method: str, path: str, body: dict | None = None):
        request = urllib.request.Request(
            f"https://api.github.com/repos/{OWNER}/{path}",
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Accept": "application/vnd.github+json", "Content-Type": "application/json"},
        )
        request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        with urllib.request.urlopen(request, timeout=60) as answer:
            return json.load(answer)


def blazium_versions(engines: str) -> set[str]:
    return {row["version"] for row in json.loads(engines) if row["engine"] == "blazium"}


def in_order(versions) -> list[str]:
    return sorted(versions, key=lambda v: [int(n) for n in v.split(".")])


def add_release(player: Path, version: str) -> None:
    """Run the script of games_player, which has no use for our token."""
    env = {k: v for k, v in os.environ.items() if k not in SECRETS}
    subprocess.run([sys.executable, "scripts/add_blazium_engine.py", version], cwd=player, env=env, check=True)


def clone(hub: GitHub, repo: str, folder: Path) -> tuple[str, str]:
    """Return the default branch, and engines.json of a request that is still open ("" if there is none)."""
    hub.git("clone", "--quiet", "--depth=1", f"{hub.server}/{OWNER}/{repo}.git", str(folder))
    base = hub.git("branch", "--show-current", cwd=folder)
    waiting = ""
    if open_request(hub, repo) and hub.git("ls-remote", "--heads", "origin", BRANCH, cwd=folder):
        hub.git("fetch", "--quiet", "--depth=1", "origin", f"+refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}", cwd=folder)
        waiting = hub.git("show", f"origin/{BRANCH}:{ENGINES.as_posix()}", cwd=folder)
    hub.git("switch", "--quiet", "--create", BRANCH, cwd=folder)
    return base, waiting


def open_request(hub: GitHub, repo: str) -> dict | None:
    found = hub.api("GET", f"{repo}/pulls?state=open&head={OWNER}:{BRANCH}")
    return found[0] if found else None


def request(hub: GitHub, repo: str, folder: Path, base: str, title: str, body: str) -> str:
    """Push the change and open or update its request. Returns the address, or "" without a change."""
    hub.git("add", "engines", cwd=folder)
    if not hub.git("status", "--porcelain", "--untracked-files=no", cwd=folder):
        print(f"{repo}: nothing to add")
        return ""
    hub.git(
        "-c", "user.name=github-actions[bot]",
        "-c", "user.email=41898282+github-actions[bot]@users.noreply.github.com",
        "commit", "--quiet", "-m", title, cwd=folder,
    )  # fmt: skip
    if BRANCH == base:
        raise SystemExit(f"{repo}: refusing to push to {base}")
    hub.git("push", "--quiet", "--force", "origin", f"HEAD:refs/heads/{BRANCH}", cwd=folder)
    existing = open_request(hub, repo)
    if existing:
        answer = hub.api("PATCH", f"{repo}/pulls/{existing['number']}", {"title": title, "body": body})
    else:
        answer = hub.api("POST", f"{repo}/pulls", {"title": title, "body": body, "head": BRANCH, "base": base})
    print(f"{repo}: {answer['html_url']}")
    return answer["html_url"]


def run(version: str, hub: GitHub, work: Path, add=add_release) -> list[str]:
    player, cli = work / "games_player", work / "games_cli"
    player_base, waiting = clone(hub, "games_player", player)
    cli_base, _ = clone(hub, "games_cli", cli)
    listed = blazium_versions((player / ENGINES).read_text(encoding="utf-8"))
    wanted = {version} | (blazium_versions(waiting) if waiting else set())
    new = in_order(wanted - listed)
    for one in new:
        add(player, one)
    shutil.copyfile(player / ENGINES, cli / ENGINES)

    names = ", ".join(new or [version])
    title = f"Add Blazium {names} to the browser player"
    cli_url = request(
        hub, "games_cli", cli, cli_base, title,
        f"chauffeur accepts web builds made with Blazium {names}. The list is a copy of the one in games_player.\n\n"
        "**Merge this first.** The CI of games_player compares the two lists. Merging publishes a new chauffeur.\n\n"
        "Opened by ci_cd after the engine release. Do not edit this branch: the next release writes it again.",
    )  # fmt: skip
    player_url = request(
        hub, "games_player", player, player_base, title,
        f"The browser player can start games made with Blazium {names}.\n\n"
        + (f"**Merge {cli_url} first**, then run the failed check here again: it compares the two lists.\n\n" if cli_url else "")
        + "Merging puts the new version live. Each version makes the player image about 237 MB larger. "
        "An old version may only be removed when no published game uses it.\n\n"
        "Opened by ci_cd after the engine release. Do not edit this branch: the next release writes it again.",
    )  # fmt: skip
    return [url for url in (cli_url, player_url) if url]


def main() -> int:
    if len(sys.argv) != 2 or not re.fullmatch(r"\d+\.\d+\.\d+", sys.argv[1]):
        raise SystemExit("usage: request_player_engine.py <version, like 0.9.142>")
    token = os.environ.get("PLAYER_ENGINE_TOKEN", "")
    if not token:
        print("::notice::PLAYER_ENGINE_TOKEN is not set, so nobody was asked to add this release to the browser player.")
        return 0
    with tempfile.TemporaryDirectory() as work:
        urls = run(sys.argv[1], GitHub(token), Path(work))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write("\n".join(urls) + "\n" if urls else "The browser player already has this release.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Stop a deploy of an earlier run when the branch or the version no longer matches its builds.

The files are fetched by run id, but the tag, the version and the notes come from
the branch as it is now. If the branch moved, old files would get a new version.
"""
import json
import os
import re
import sys
from pathlib import Path


def problem(builds, run_id, sha, version):
    done = [b for b in builds if b.get("completed_at")]
    if not done:
        return f"Run {run_id} has no completed builds."
    commits = {(b.get("build_sha") or "").lower() for b in done}
    commits = {c for c in commits if re.fullmatch(r"[0-9a-f]{40}", c)}
    if commits and sha.lower() not in commits:
        return (f"Run {run_id} compiled {', '.join(sorted(commits))}, but the branch is now at {sha}. "
                "Start it again with the branch field set to that commit.")
    same = [b for b in done if (b.get("build_sha") or "").lower() == sha.lower()] or done
    versions = {b["version"] for b in same if re.fullmatch(r"\d+\.\d+\.\d+", b.get("version") or "")}
    if versions and version not in versions:
        return f"Run {run_id} compiled version {', '.join(sorted(versions))}, but this deploy would publish it as {version}."
    return None


if __name__ == "__main__":
    reply = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    if reply.get("success") is not True:
        sys.exit("::error::Could not read the builds of the reused run.")
    found = problem(reply.get("data") or [], os.environ["RUN_ID"], os.environ["BUILD_SHA"], os.environ["VERSION"])
    if found:
        sys.exit("::error::" + found)
    print("The reused builds match this commit and version.")

#!/usr/bin/env python3
"""Stop an upload that carries the editor's identity without a build id.

godot-build compiles the editor's app id into every official editor. Such a
package sends reports, so upload_blazium_games.sh must register its build id.
Without one its crashes and events belong to no build. It does not look inside
compressed installers such as .deb and .exe setup files.

Usage: check_editor_identity.py <folder> <app> <external id or empty>
"""

import os
import sys
import zipfile

APP_ID = b"5372c6e5-68ec-4251-938b-16b21258f34c"
# These hold the same Android editor as the main package, which is registered
# for the same system. One build id cannot name two builds of one system.
REUSES_MAIN_EDITOR = {"editor-meta", "editor-pico"}
ARCHIVES = (".zip", ".tpz", ".apk", ".aab")
CHUNK = 1 << 20


def holds_app_id(stream):
    tail = b""
    while block := stream.read(CHUNK):
        if APP_ID in tail + block:
            return True
        tail = block[-len(APP_ID) :]
    return False


def find(open_file, name):
    """Names of the files that hold the app id, also inside archives."""
    if name.lower().endswith(ARCHIVES):
        with open_file() as stream, zipfile.ZipFile(stream) as archive:
            for entry in archive.infolist():
                if not entry.is_dir():
                    yield from find(lambda entry=entry: archive.open(entry), f"{name}/{entry.filename}")
        return
    with open_file() as stream:
        if holds_app_id(stream):
            yield name


def main(folder, app, external_id):
    found = []
    for root, _, files in os.walk(folder):
        for file in files:
            path = os.path.join(root, file)
            found += find(lambda path=path: open(path, "rb"), os.path.relpath(path, folder))
    label = app or "main editor"
    if found and not external_id and app not in REUSES_MAIN_EDITOR:
        print(f"::error::{label} holds the editor's app id but has no build id: {', '.join(sorted(found)[:5])}. Add it to the external_id list in upload_blazium_games.sh")
        return 1
    if external_id and not found:
        print(f"::warning::{label} is registered as an editor, but the editor's app id was not found in it")
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:4]))

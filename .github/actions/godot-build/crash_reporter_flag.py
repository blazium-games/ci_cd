"""Print crash_reporter=yes if the engine in the current folder has the module for this platform.

macOS, Android and iOS got the module later than Windows and Linux. An older engine
must still build, so ask the engine itself: modules/crash_reporter/config.py.
"""
from pathlib import Path
import runpy
import sys


class TemplateBuild(dict):
    editor_build = False


def flag(platform, engine="."):
    config = Path(engine) / "modules/crash_reporter/config.py"
    if not config.is_file():
        return ""
    can_build = runpy.run_path(str(config))["can_build"]
    return "crash_reporter=yes" if can_build(TemplateBuild(crash_reporter=True), platform) else ""


if __name__ == "__main__":
    print(flag(sys.argv[1]))

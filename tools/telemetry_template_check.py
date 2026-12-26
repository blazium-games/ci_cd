"""Compare release builds from one checkout without publishing any files."""
import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

CI_ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_FLAGS = {
    "windows": "crash_reporter=yes analytics=yes",
    "linuxbsd": "crash_reporter=yes analytics=yes",
    "web": "analytics=yes",
    "macos": "analytics=yes",
    "android": "analytics=yes",
    "ios": "analytics=yes",
    "visionos": "analytics=yes",
}


def binary(root, platform):
    suffix = {"windows": ".exe", "linuxbsd": ".x86_64", "web": ".wasm"}[platform]
    candidates = [p for p in (root / "bin").glob(f"blazium.{platform}.template_release*")
                  if p.is_file() and p.name.endswith(suffix) and ".console." not in p.name]
    if len(candidates) != 1:
        raise RuntimeError(f"Expected exactly one {platform} release binary, found {candidates}")
    return candidates[0]


def smoke_native(path):
    # Release builds refuse --path and --script. Put an ordinary game beside
    # the template, exactly where a packaged player looks for its project.
    fixture = Path(__file__).resolve().parent / "template_smoke"
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        game = Path(directory)
        executable = game / path.name
        os.link(path, executable)
        for filename in ("project.godot", "main.tscn", "check.gd"):
            shutil.copyfile(fixture / filename, game / filename)
        for directory_name in (".blazium", ".godot"):
            cache = game / directory_name
            cache.mkdir()
            (cache / "global_script_class_cache.cfg").write_text("list=[]")
        proof = game / "startup.txt"
        env = {k: v for k, v in os.environ.items() if not k.startswith("BLAZIUM_")}
        for name in ("APPDATA", "LOCALAPPDATA", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
            env[name] = str(game)
        env["BLAZIUM_TEMPLATE_PROOF"] = str(proof)
        subprocess.run([str(executable), "--headless"], check=True, cwd=game, env=env, timeout=40)
        if not proof.is_file() or proof.read_text() != "passed":
            raise RuntimeError("The game did not finish the reporting checks")


def assert_template_flags():
    action = (CI_ROOT / ".github/actions/godot-build/action.yml").read_text(encoding="utf-8")
    arms = dict(re.findall(r"^\s+([a-z0-9_|]+)\) TEMPLATE_MODULES=\"([^\"]+)\" ;;", action, re.M))
    if not arms:
        raise RuntimeError("godot-build does not set TEMPLATE_MODULES for export templates")
    enabled = {}
    for platforms, flags in arms.items():
        for platform in platforms.split("|"):
            enabled[platform] = flags
    missing = [platform for platform, flags in TEMPLATE_FLAGS.items() if enabled.get(platform) != flags]
    if missing:
        raise RuntimeError("Template module flags are missing or wrong for: " + ", ".join(missing))
    extra = sorted(set(enabled) - set(TEMPLATE_FLAGS))
    if extra:
        raise RuntimeError("Unexpected template platforms in godot-build: " + ", ".join(extra))
    if "crash_reporter=yes" in enabled.get("macos", "") or "crash_reporter=yes" in enabled.get("android", "") or "crash_reporter=yes" in enabled.get("ios", "") or "crash_reporter=yes" in enabled.get("visionos", "") or "crash_reporter=yes" in enabled.get("web", ""):
        raise RuntimeError("crash_reporter is desktop-only and must stay off macos, android, ios, visionos, and web templates")
    windows = (CI_ROOT / ".github/workflows/windows_builds.yml").read_text(encoding="utf-8")
    if "extra_suffix=screensaver" in windows or "extra_suffix=livewallpaper" in windows:
        raise RuntimeError("Windows flavored templates already append their suffix; extra_suffix doubles the file name")
    for flavor in ("screensaver_template=yes", "livewallpaper_template=yes"):
        if windows.count(flavor) < 2:
            raise RuntimeError(f"windows_builds.yml is missing release and debug jobs for {flavor}")
    print("Template module flags cover every export platform, and Windows flavor names stay single-suffixed")


def compare(platform, root):
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    args = [sys.executable, "-m", "SCons", f"platform={platform}", "target=template_release",
            "debug_symbols=no", "warnings=no", "progress=no", "lto=none",
            f"-j{min(os.cpu_count() or 2, 4)}"]
    if platform == "web":
        args += ["threads=yes", "arch=wasm32"]
    else:
        args += ["arch=x86_64"]
    if platform == "windows":
        args += ["use_mingw=no", "d3d12=no", "angle=no", "accesskit=no"]
    sizes = []
    for option in ["no", "yes"]:
        subprocess.run(args + [f"crash_reporter={option}", f"analytics={option}"], check=True, cwd=root)
        path = binary(root, platform)
        sizes.append(path.stat().st_size)
    note = "WebAssembly, analytics only (Breakpad is unsupported)" if platform == "web" else "Native x86_64"
    result = (f"### {platform} at {sha}\n\n{note}. Release, uncompressed, no LTO.\n\n"
              f"| Disabled bytes | Enabled bytes | Added bytes |\n|---:|---:|---:|\n"
              f"| {sizes[0]} | {sizes[1]} | {sizes[1] - sizes[0]:+} |\n")
    print(result, flush=True)
    if os.getenv("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
            summary.write(result)
    if platform != "web":
        smoke_native(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("platform", nargs="?", choices=("windows", "linuxbsd", "web", "flags"))
    parser.add_argument("checkout", nargs="?", type=Path)
    parser.add_argument("--assert-flags", action="store_true")
    opts = parser.parse_args()
    if opts.assert_flags or opts.platform == "flags":
        assert_template_flags()
    elif opts.platform and opts.checkout:
        compare(opts.platform, opts.checkout.resolve())
    else:
        parser.error("platform and checkout are required unless --assert-flags is set")

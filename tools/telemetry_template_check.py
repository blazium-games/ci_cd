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


def assert_crash_reporter_flag():
    script = CI_ROOT / ".github/actions/godot-build/crash_reporter_flag.py"
    config = """def can_build(env, platform):
    return platform in {platforms} and not env.editor_build and bool(env.get("crash_reporter", False))
"""
    engines = {
        "without the module": (None, {"macos": "", "android": "", "ios": ""}),
        "with Windows and Linux only": (("windows", "linuxbsd"), {"macos": "", "android": ""}),
        "with Android": (("windows", "linuxbsd", "android"), {"macos": "", "android": "crash_reporter=yes"}),
        "with macOS and Android": (("windows", "linuxbsd", "macos", "android"),
                                   {"macos": "crash_reporter=yes", "android": "crash_reporter=yes", "ios": ""}),
        "with iOS": (("windows", "linuxbsd", "macos", "android", "ios"), {"ios": "crash_reporter=yes"}),
    }
    for name, (platforms, expected) in engines.items():
        with tempfile.TemporaryDirectory() as engine:
            if platforms:
                module = Path(engine) / "modules/crash_reporter"
                module.mkdir(parents=True)
                (module / "config.py").write_text(config.replace("{platforms}", repr(platforms)), encoding="utf-8")
            for platform, flag in expected.items():
                found = subprocess.check_output([sys.executable, str(script), platform], cwd=engine, text=True).strip()
                if found != flag:
                    raise RuntimeError(f"An engine {name} gives {found!r} for {platform}, expected {flag!r}")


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
    for platform in ("macos", "android", "ios", "visionos", "web"):
        if "crash_reporter=yes" in enabled[platform]:
            raise RuntimeError(f"crash_reporter must not be fixed for {platform}; on macos, android and ios the engine decides")
    if not re.search(r"^\s+macos\|android\|ios\)\n\s+crash_reporter=.*crash_reporter_flag\.py", action, re.M):
        raise RuntimeError("godot-build does not ask the engine for the crash reporter on macos, android and ios")
    assert_crash_reporter_flag()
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

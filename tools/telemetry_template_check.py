"""Compare release builds from one checkout without publishing any files."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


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
    parser.add_argument("platform", choices=("windows", "linuxbsd", "web"))
    parser.add_argument("checkout", type=Path)
    opts = parser.parse_args()
    compare(opts.platform, opts.checkout.resolve())

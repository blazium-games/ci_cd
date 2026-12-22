"""Compare release builds from one checkout without publishing any files."""
import argparse
import os
from pathlib import Path
import subprocess
import sys


def binary(root, platform):
    suffix = {"windows": ".exe", "linuxbsd": ".x86_64", "web": ".wasm"}[platform]
    candidates = [p for p in (root / "bin").glob(f"blazium.{platform}.template_release*")
                  if p.is_file() and p.name.endswith(suffix) and ".console." not in p.name]
    if len(candidates) != 1:
        raise RuntimeError(f"Expected exactly one {platform} release binary, found {candidates}")
    return candidates[0]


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
        fixture = Path(__file__).resolve().parent / "template_smoke"
        subprocess.run([str(path), "--headless", "--path", str(fixture), "--script", "res://check.gd"],
                       check=True, timeout=40)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("platform", choices=("windows", "linuxbsd", "web"))
    parser.add_argument("checkout", type=Path)
    opts = parser.parse_args()
    compare(opts.platform, opts.checkout.resolve())

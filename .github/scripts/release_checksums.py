"""Read pages from gh api --paginate --slurp for a GitHub release's assets."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys


def manifest(pages, verify=None):
    digests = {}
    for page in pages:
        for asset in page:
            name = asset["name"]
            if name == "checksum.txt" and verify is None:
                continue  # A previous run can have attached a stale list.
            if name in digests or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._+-]*", name):
                raise ValueError(f"Duplicate or unsafe release filename: {name!r}")
            digest = asset.get("digest") or ""
            if asset.get("state") != "uploaded" or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
                raise ValueError(f"Missing completed upload or SHA-256 for {name}")
            digests[name] = digest[7:]

    uploaded = digests.pop("checksum.txt", None)
    if not digests:
        raise ValueError("No release assets to checksum")
    data = "".join(f"{digest}  {name}\n" for name, digest in sorted(digests.items())).encode()
    if verify is not None:
        if data != verify:
            raise ValueError("Release assets changed since checksum generation")
        if uploaded != hashlib.sha256(data).hexdigest():
            raise ValueError("Missing or incorrect checksum.txt on GitHub")
    return data


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify", type=Path, help="Compare an existing list and its uploaded copy")
    args = parser.parse_args()
    try:
        data = manifest(json.load(sys.stdin), args.verify.read_bytes() if args.verify else None)
    except ValueError as error:
        sys.exit(str(error))
    if args.verify:
        print(f"Verified {len(data.splitlines())} assets against the uploaded checksum.txt")
    else:
        sys.stdout.buffer.write(data)

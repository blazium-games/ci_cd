#!/usr/bin/env python3
"""Fail when a Linux program asks for an executable stack.

One assembler file without the note ".note.GNU-stack" is enough: the linker then
marks the whole program, and every stack in it becomes writable and executable.
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

PT_GNU_STACK = 0x6474E551
PF_X = 1


def stack_problem(path: Path) -> str | None:
    """Return what is wrong with the program, or None. Raises ValueError when it is no ELF file."""
    data = path.read_bytes()
    if data[:4] != b"\x7fELF":
        raise ValueError("no ELF file")
    order = "<" if data[5] == 1 else ">"
    if data[4] == 2:
        offset = struct.unpack_from(order + "Q", data, 32)[0]
        size, count = struct.unpack_from(order + "HH", data, 54)
        flags_at = 4
    else:
        offset = struct.unpack_from(order + "I", data, 28)[0]
        size, count = struct.unpack_from(order + "HH", data, 42)
        flags_at = 24
    for start in range(offset, offset + size * count, size):
        if struct.unpack_from(order + "I", data, start)[0] == PT_GNU_STACK:
            flags = struct.unpack_from(order + "I", data, start + flags_at)[0]
            return "has an executable stack" if flags & PF_X else None
    return "does not say that its stack is not executable"


def programs(folder: Path) -> list[Path]:
    found = []
    for path in sorted(folder.iterdir()):
        if path.is_file():
            with path.open("rb") as file:
                if file.read(4) == b"\x7fELF":
                    found.append(path)
    return found


def main(folder: str) -> int:
    found = programs(Path(folder))
    if not found:
        print(f"::error::No Linux program in {folder}")
        return 1
    failed = False
    for path in found:
        problem = stack_problem(path)
        failed = failed or problem is not None
        print(f"::error::{path.name} {problem}" if problem else f"{path.name}: the stack is not executable")
    if failed:
        print("Look for an assembler file without a .note.GNU-stack section.")
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "bin"))

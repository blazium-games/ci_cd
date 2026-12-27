"""Validate native release symbols and keep them out of public packages and logs."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import uuid
import zipfile

MAX_SYMBOL_BYTES = 512 << 20
ANDROID_LIBRARY = "libgodot_android.so"
VERSION = "2.3.9"
TOOLS = {
    ("Windows", "x86_64"): ("x86_64-pc-windows-msvc.zip", "bdf48486220708808a3e00aec78856ee1cce096189d47a1e2cb1c635f93bacc7"),
    ("Linux", "x86_64"): ("x86_64-unknown-linux-gnu.tar.xz", "0fc852a86b00337407d9d423cc388a24c3b489ccaaedcf92623cad57af5ca8ad"),
    ("Linux", "aarch64"): ("aarch64-unknown-linux-gnu.tar.xz", "1b8d6ab436fbfeb9820d4a21413cc77c50c6a4221cff25a830f5d53ba0aaa732"),
    ("Darwin", "x86_64"): ("x86_64-apple-darwin.tar.xz", "e255caf99e403b31613c756babcead8463f6e600c1a9e1e5531fbe27a7e29cf2"),
    ("Darwin", "aarch64"): ("aarch64-apple-darwin.tar.xz", "4945b7e5de0d7ad403822635f0fb912b69990fc412741ff2b7b512e168c40a32"),
}


class ReleaseError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise ReleaseError(message)


def execute(*command, credentialed=False):
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "HOME", "LIB", "INCLUDE", "LIBPATH") if k in os.environ}
    if credentialed:
        for name in ("BLAZIUM_ACCESS_TOKEN", "BLAZIUM_SECRET_KEY"):
            require(bool(os.environ.get(name)), "Missing scoped symbol publishing credentials")
            env[name] = os.environ[name]
    name = Path(command[0]).stem
    try:
        result = subprocess.run(command, env=env, capture_output=True, timeout=1200)
    except subprocess.TimeoutExpired:
        raise ReleaseError(name + " did not finish within 20 minutes") from None
    except OSError:
        raise ReleaseError(name + " could not be started") from None
    # Only chauffeur's own error is shown. The other tools can quote symbols, keys or build paths.
    reason = ": " + chauffeur_error(result.stdout) if credentialed and result.returncode else ""
    require(result.returncode == 0, name + " failed with exit code " + str(result.returncode) + reason)
    return result.stdout


def chauffeur_error(output):
    """The error field of chauffeur's JSON answer, on one line, without keys, IDs or paths."""
    try:
        payload = json.loads(output)
        text = payload["error"]
        text = text if isinstance(text, str) else str(text["message"])
    except (ValueError, TypeError, KeyError):
        return "no readable error"
    for name in ("BLAZIUM_ACCESS_TOKEN", "BLAZIUM_SECRET_KEY"):
        if os.environ.get(name):
            text = text.replace(os.environ[name], "[hidden]")
    text = re.sub(r"\S*[\\/]\S*", "[path]", text)
    text = re.sub(r"[\w+=.~-]{24,}", "[hidden]", text)
    return " ".join(re.sub(r"[^ -~]", " ", text).split())[:300] or "no readable error"


def converter(directory):
    machine = platform.machine().lower()
    machine = {"amd64": "x86_64", "arm64": "aarch64"}.get(machine, machine)
    suffix, expected = TOOLS[(platform.system(), machine)]
    name = "dump_syms-" + suffix
    url = "https://github.com/mozilla/dump_syms/releases/download/v" + VERSION + "/" + name
    with urllib.request.urlopen(url, timeout=90) as response:
        data = response.read(32 << 20)
    require(hashlib.sha256(data).hexdigest() == expected, "Converter archive integrity check failed")
    target = directory / ("dump_syms.exe" if name.endswith(".zip") else "dump_syms")
    if name.endswith(".zip"):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            member, = [path for path in archive.namelist() if Path(path).name == target.name]
            target.write_bytes(archive.read(member))
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as archive:
            member, = [m for m in archive if m.isfile() and Path(m.name).name == target.name]
            with archive.extractfile(member) as extracted:
                target.write_bytes(extracted.read())
    target.chmod(0o700)
    return target


def pe_identity(binary):
    """Read PE CodeView RSDS from the image's debug directory, including PDB age."""
    with binary.open("rb") as f:
        def read(offset, count):
            f.seek(offset)
            value = f.read(count)
            require(len(value) == count, "Truncated PE metadata")
            return value

        def u32(offset):
            return struct.unpack("<I", read(offset, 4))[0]

        pe = u32(0x3C)
        require(read(pe, 4) == b"PE\0\0", "Invalid PE")
        sections = struct.unpack("<H", read(pe + 6, 2))[0]
        optional = pe + 24
        size = struct.unpack("<H", read(pe + 20, 2))[0]
        magic = struct.unpack("<H", read(optional, 2))[0]
        directory = optional + {0x10B: 96, 0x20B: 112}[magic] + 6 * 8
        rva, length = struct.unpack("<II", read(directory, 8))
        require(0 < length <= 28 * 256 and length % 28 == 0, "Missing PE debug directory")
        for i in range(sections):
            section = optional + size + 40 * i
            start, span, raw = struct.unpack("<III", read(section + 12, 12))
            if start <= rva and rva + length <= start + span:
                for offset in range(raw + rva - start, raw + rva - start + length, 28):
                    if u32(offset + 12) != 2:
                        continue
                    ptr = u32(offset + 24)
                    if read(ptr, 4) == b"RSDS":
                        return uuid.UUID(bytes_le=read(ptr + 4, 16)).hex.upper() + format(u32(ptr + 20), "X")
    raise ReleaseError("Shipped PE does not contain a PDB identity")


def elf_notes(data, offset, size):
    pos = offset
    end = offset + size
    while pos + 12 <= end:
        namesz, descsz, ntype = struct.unpack_from("<III", data, pos)
        pos += 12
        name = data[pos:pos + namesz]
        pos = (pos + namesz + 3) & ~3
        desc = data[pos:pos + descsz]
        pos = (pos + descsz + 3) & ~3
        yield name, ntype, desc
        if pos > end:
            break


def elf_build_id(binary):
    """Read the GNU build ID from ELF notes. Do not use readelf: it exits 1 on unknown notes."""
    data = binary.read_bytes()
    require(len(data) >= 52 and data[:4] == b"\x7fELF", "Shipped ELF lacks a GNU build ID")
    require(data[5] == 1, "Only little-endian ELF is supported")
    ei_class = data[4]
    ranges = []
    if ei_class == 2:
        require(len(data) >= 64, "Shipped ELF lacks a GNU build ID")
        e_phoff = struct.unpack_from("<Q", data, 32)[0]
        e_shoff = struct.unpack_from("<Q", data, 40)[0]
        e_phentsize, e_phnum = struct.unpack_from("<HH", data, 54)
        e_shentsize, e_shnum = struct.unpack_from("<HH", data, 58)
        for index in range(e_phnum):
            off = e_phoff + index * e_phentsize
            require(off + 56 <= len(data), "Shipped ELF lacks a GNU build ID")
            p_type, _, p_offset, _, _, p_filesz, _, _ = struct.unpack_from("<IIQQQQQQ", data, off)
            if p_type == 4:
                ranges.append((p_offset, p_filesz))
        if not ranges:
            for index in range(e_shnum):
                off = e_shoff + index * e_shentsize
                require(off + 64 <= len(data), "Shipped ELF lacks a GNU build ID")
                sh_type = struct.unpack_from("<I", data, off + 4)[0]
                sh_offset, sh_size = struct.unpack_from("<QQ", data, off + 24)
                if sh_type == 7:
                    ranges.append((sh_offset, sh_size))
    elif ei_class == 1:
        e_phoff = struct.unpack_from("<I", data, 28)[0]
        e_shoff = struct.unpack_from("<I", data, 32)[0]
        e_phentsize, e_phnum = struct.unpack_from("<HH", data, 42)
        e_shentsize, e_shnum = struct.unpack_from("<HH", data, 46)
        for index in range(e_phnum):
            off = e_phoff + index * e_phentsize
            require(off + 32 <= len(data), "Shipped ELF lacks a GNU build ID")
            p_type, p_offset, _, _, p_filesz, _, _, _ = struct.unpack_from("<IIIIIIII", data, off)
            if p_type == 4:
                ranges.append((p_offset, p_filesz))
        if not ranges:
            for index in range(e_shnum):
                off = e_shoff + index * e_shentsize
                require(off + 40 <= len(data), "Shipped ELF lacks a GNU build ID")
                sh_type = struct.unpack_from("<I", data, off + 4)[0]
                sh_offset, sh_size = struct.unpack_from("<II", data, off + 16)
                if sh_type == 7:
                    ranges.append((sh_offset, sh_size))
    else:
        raise ReleaseError("Shipped ELF lacks a GNU build ID")
    for offset, size in ranges:
        require(offset + size <= len(data), "Shipped ELF lacks a GNU build ID")
        for name, ntype, desc in elf_notes(data, offset, size):
            if ntype == 3 and name.startswith(b"GNU") and len(desc) >= 16:
                return desc
    raise ReleaseError("Shipped ELF lacks a GNU build ID")


def identities(binary):
    require(binary.is_file() and not binary.is_symlink(), "Missing release binary")
    with binary.open("rb") as f:
        magic = f.read(4)
    if magic[:2] == b"MZ":
        return {"windows": pe_identity(binary)}
    if magic == b"\x7fELF":
        key = uuid.UUID(bytes_le=elf_build_id(binary)[:16])
        return {"linux": key.hex.upper() + "0"}
    return mach_identities(binary)


def mach_identities(binary):
    """Read LC_UUID from thin and universal Mach-O images on any packaging host."""
    with binary.open("rb") as f:
        def fields(offset, pattern):
            f.seek(offset)
            return struct.unpack(pattern, f.read(struct.calcsize(pattern)))

        magic, = fields(0, ">I")
        offsets = [0]
        if magic in (0xCAFEBABE, 0xCAFEBABF):
            count, = fields(4, ">I")
            require(0 < count <= 16, "Invalid universal image")
            width, pattern = (20, ">I") if magic == 0xCAFEBABE else (32, ">Q")
            offsets = [fields(16 + i * width, pattern)[0] for i in range(count)]
        result = {}
        for offset in offsets:
            kind, cpu, _, _, count, size = fields(offset, "<6I")
            require(kind == 0xFEEDFACF and 0 < count < 65536, "Unsupported Mach-O header")
            arch = {0x1000007: "x86_64", 0x100000C: "arm64"}[cpu]
            pos = offset + 32
            end = pos + size
            for _ in range(count):
                cmd, length = fields(pos, "<II")
                require(length >= 8 and pos + length <= end, "Malformed Mach-O load command")
                if cmd == 0x1B:
                    require(length == 24 and arch not in result, "Invalid Mach-O identity")
                    value, = fields(pos + 8, "<16s")
                    result[arch] = uuid.UUID(bytes=value).hex.upper() + "0"
                pos += length
        require(len(result) == len(offsets), "Every Mach-O slice must carry its own UUID")
        return result


def check_file(source, expected, output=None, *, require_cfi=False):
    require(0 < source.stat().st_size <= MAX_SYMBOL_BYTES, "Empty or oversized symbol file")
    with source.open("rb") as f:
        header = f.readline(1024)
        parts = header.decode().split()
        require(len(parts) == 5 and parts[0] == "MODULE", "Missing Breakpad MODULE record")
        require(parts[3].upper() == expected and expected.strip("0"), "Debug ID does not match the shipped binary")
        require(re.fullmatch(r"[\w.+-]{1,255}", parts[4], re.ASCII) and ".." not in parts[4], "Unsafe symbol module")
        if output:
            output.write(header)
        has_function = has_file = has_line = has_cfi = False
        for line in f:
            if line.startswith(b"MODULE "):
                raise ReleaseError("Concatenated symbols are not supported")
            if line.startswith(b"FILE "):
                has_file = True
                if output:
                    fields = line.rstrip().split(b" ", 2)
                    basename = fields[2].replace(b"\\", b"/").split(b"/")[-1]
                    output.write(fields[0] + b" " + fields[1] + b" " + basename + b"\n")
                continue
            if line.startswith(b"INFO "):
                continue
            if not has_cfi and line.startswith(b"STACK CFI INIT "):
                has_cfi = True
            if line.startswith(b"FUNC "):
                has_function = True
            if not has_line and re.fullmatch(rb"[a-fA-F0-9]+ [a-fA-F0-9]+ [1-9][0-9]* [0-9]+\r?\n", line):
                has_line = True
            if output:
                output.write(line)
        require(not require_cfi or has_cfi, "Linux symbols lack call frame information")
        require(has_function and has_file and has_line, "Symbol file has no usable functions and source lines")


def source_for(binary, arch, override=None):
    if override:
        return override
    if arch == "windows":
        local = binary.with_suffix(".pdb")
        return local if local.exists() else Path(str(binary) + ".pdb")
    if arch == "linux":
        # The Android build strips a copy later. The library itself still has everything.
        return binary if binary.name == ANDROID_LIBRARY else Path(str(binary) + ".debugsymbols")
    return Path(str(binary) + ".dSYM") / "Contents" / "Resources" / "DWARF" / binary.name


def openssl():
    for name in ("/opt/homebrew/opt/openssl@3/bin/openssl", "/usr/local/opt/openssl@3/bin/openssl"):
        if Path(name).is_file():
            return name
    return "openssl"


def stage(binary, destination, certificate, tool, companion=None):
    expected = identities(binary)
    destination.mkdir(parents=True, exist_ok=True)
    for arch, identity in expected.items():
        source = source_for(binary, arch, companion)
        require(source.is_file() and not source.is_symlink(), "Required debug companion missing")
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "input.sym"
            clean = Path(tmp) / "private.sym"
            extra = ["--arch", arch] if arch not in ("linux", "windows") else []
            # objcopy --only-keep-debug leaves .eh_frame in the stripped ELF.
            # dump_syms combines inputs with the same ID. Android already uses
            # its unstripped library as the only input.
            split_elf = arch == "linux" and source != binary
            inputs = [source]
            if split_elf:
                require(identities(source) == expected, "Linux debug companion does not match the shipped binary")
                inputs.append(binary)
                extra.append("--check-cfi")
            execute(tool, *extra, "--output", raw, *inputs)
            require(raw.is_file(), "Converter did not write a symbol file")
            with clean.open("wb") as out:
                check_file(raw, identity, out, require_cfi=split_elf)
            check_file(clean, identity, require_cfi=split_elf)
            target = destination / (hashlib.sha256(identity.encode()).hexdigest() + ".cms")
            execute(openssl(), "cms", "-encrypt", "-binary", "-aes-256-gcm", "-outform", "DER",
                    "-in", clean, "-out", target, "-recip", certificate,
                    "-keyopt", "rsa_padding_mode:oaep", "-keyopt", "rsa_oaep_md:sha256")
            require(target.stat().st_size > 0, "Could not seal the symbol file")


def unseal(binary, bundles, key, output):
    output.mkdir(parents=True, exist_ok=True)
    for identity in identities(binary).values():
        tag = hashlib.sha256(identity.encode()).hexdigest()
        files = list(bundles.rglob(tag + ".cms"))
        require(files, "A shipped binary has no sealed symbols. If this run reused an earlier build, start it again with "
                "symbol_run_id set to the run that compiled it. If that run is older than 14 days, or the builds come from several runs, use force.")
        require(all(not f.is_symlink() for f in files), "Unsafe symbol envelope")
        target = output / (tag + ".sym")
        execute(openssl(), "cms", "-decrypt", "-binary", "-inform", "DER",
                "-in", files[0], "-inkey", key, "-out", target)
        check_file(target, identity)


def select_native(folder):
    # One library for each processor, in release/<abi> and debug/<abi>.
    libraries = sorted(folder.rglob(ANDROID_LIBRARY))
    if libraries:
        builds = {identity for library in libraries for identity in identities(library).values()}
        require(len(builds) == len(libraries), "Two Android libraries have the same build ID")
        return libraries
    candidates = []
    for binary in sorted(folder.glob("blazium.*")):
        name = binary.name.lower()
        if not binary.is_file() or ".console" in name or "_console." in name:
            continue
        if not re.match(r"blazium\.(windows|linuxbsd|macos)\.(editor|template_release|template_debug)\.", name):
            continue
        if name.endswith((".pdb", ".debugsymbols", ".lib", ".exp", ".ilk", ".dsym", ".dll", ".a", ".so")):
            continue
        if ".windows." in name and not name.endswith(".exe"):
            continue
        candidates.append(binary)
    require(candidates, "No native release binaries to process")
    return candidates


def move_raw_outside_package(folder, quarantine):
    for file in sorted(folder.rglob("*"), reverse=True):
        if file.suffix.lower() in (".pdb", ".debugsymbols", ".dsym", ".sym", ".ilk"):
            # Quarantine generated debug companions on the ephemeral runner.
            # Never copy them into the package or a public build artifact.
            destination = quarantine / file.relative_to(folder)
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(file), str(destination))


def has_debug_info(binary):
    """Whether an ELF file still has DWARF sections. They must not reach a public package."""
    with binary.open("rb") as f:
        head = f.read(64)
        wide = head[4] == 2
        table, = struct.unpack_from("<Q" if wide else "<I", head, 40 if wide else 32)
        size, count, names = struct.unpack_from("<HHH", head, 58 if wide else 46)
        if not count:
            return False

        def section(index):
            f.seek(table + index * size)
            row = f.read(size)
            return struct.unpack_from("<QQ" if wide else "<II", row, 24 if wide else 16)

        offset, length = section(names)
        f.seek(offset)
        return b".debug_info\0" in f.read(length)


def is_android_package(name):
    return name.endswith((".apk", ".aab", ".aar")) or name == "android_source.zip"


def is_android_editor(name):
    """The published files of the Android editor. Its build keeps no debug information, so there is nothing to seal."""
    return re.fullmatch(r"BlaziumEditor_v\d+\.\d+\.\d+_android(\.meta|\.pico)?\.(apk|aab)", name, re.ASCII) is not None


def android_libraries(package, work, depth=0):
    """Extract the engine library of every processor from an Android template."""
    require(depth <= 1, "Unexpected nested Android package")
    found = False
    with zipfile.ZipFile(package) as archive:
        for entry in archive.infolist():
            leaf = Path(entry.filename.replace("\\", "/")).name
            if leaf != ANDROID_LIBRARY and not leaf.lower().endswith(".aar"):
                continue
            require(0 < entry.file_size <= 2 << 30, "Oversized or empty Android library")
            with tempfile.TemporaryDirectory(dir=work) as tmp:
                target = Path(tmp) / leaf
                with archive.open(entry) as source, target.open("wb") as out:
                    shutil.copyfileobj(source, out)
                if leaf != ANDROID_LIBRARY:
                    yield from android_libraries(target, tmp, depth + 1)
                else:
                    require(not has_debug_info(target), "An Android package still has debug information")
                    yield target
                found = True
    require(found, "An Android package has no engine library")


def packaged_binaries(path, work, depth=0):
    if path.is_dir():
        files = sorted(p for p in path.rglob("*") if p.is_file())
    else:
        files = [path]
    for item in files:
        if item.is_symlink():
            continue
        lower = item.name.lower()
        if is_android_editor(item.name):
            continue
        if is_android_package(lower):
            yield from android_libraries(item, work)
        elif lower.endswith(".tpz") or (lower.endswith(".zip") and "macos" in lower):
            require(depth <= 1, "Unexpected nested template archive")
            with zipfile.ZipFile(item) as package:
                for entry in package.infolist():
                    normalized = entry.filename.replace("\\", "/").lower()
                    leaf = Path(normalized).name
                    if "_console." in leaf or ".console." in leaf:
                        continue
                    if is_android_package(leaf):
                        with tempfile.TemporaryDirectory(dir=work) as tmp:
                            target = Path(tmp) / leaf
                            with package.open(entry) as source, target.open("wb") as out:
                                shutil.copyfileobj(source, out)
                            yield from android_libraries(target, tmp)
                        continue
                    mac = "/contents/macos/" in normalized
                    if entry.is_dir() or not (leaf.startswith(("windows_", "linux_", "linuxbsd_")) or leaf == "macos.zip" or mac):
                        continue
                    if not mac and leaf != "macos.zip" and not re.search(r"_(debug|release)[_.]", leaf):
                        continue
                    if leaf.startswith("windows_") and not leaf.endswith(".exe"):
                        continue
                    require(0 < entry.file_size <= 2 << 30, "Oversized or empty template image")
                    with tempfile.TemporaryDirectory(dir=work) as tmp:
                        target = Path(tmp) / ("macos.zip" if leaf == "macos.zip" else "binary")
                        with package.open(entry) as source, target.open("wb") as out:
                            shutil.copyfileobj(source, out)
                        if target.name == "macos.zip":
                            yield from packaged_binaries(target, tmp, depth + 1)
                        else:
                            yield target
        elif path.is_file() or (lower.startswith(("blazium", "windows_", "linux_", "linuxbsd_")) and ".console" not in lower and "_console." not in lower):
            with item.open("rb") as stream:
                if stream.read(4)[:2] in (b"MZ", b"\x7fE", b"\xcf\xfa", b"\xca\xfe"):
                    if not lower.endswith((".so", ".dll", ".dylib", ".apk", ".aab")):
                        yield item


def process_package(path, bundles, key, destination):
    count = 0
    for binary in packaged_binaries(path, destination.parent):
        unseal(binary, bundles, key, destination)
        count += 1
    require(count > 0, "No shipped binaries were matched to symbols")


def publish(binary, bundles, key, build):
    # No file or key from this directory is retained as a workflow artifact.
    require(str(uuid.UUID(build)) == build.lower(), "A registered build UID is required")
    with tempfile.TemporaryDirectory() as tmp:
        destination = Path(tmp) / "symbols"
        process_package(binary, bundles, key, destination)
        # Large template packs can exceed the platform's per-archive budget.
        # Validate every input before sending the first batch.
        parts = sorted(destination.glob("*.sym"))
        batch = Path(tmp) / "batch"
        batch.mkdir()
        count = size = 0
        for index, part in enumerate(parts):
            size += part.stat().st_size
            count += 1
            part.rename(batch / part.name)
            if index + 1 < len(parts) and count < 200 and size + parts[index + 1].stat().st_size < 960 << 20:
                continue
            result = execute("chauffeur", "symbols", "--build-id", build, batch, "--json", credentialed=True)
            payload = json.loads(result)
            require(isinstance(payload,dict), "Expected a symbol upload receipt")
            report = payload.get("data", payload)
            receipts = report.get("symbols", [])
            received = {(s.get("debug_id"),s.get("checksum")) for s in receipts}
            expected = set()
            for file in batch.glob("*.sym"):
                with file.open("rb") as stream:
                    debug_id = stream.readline(1024).decode().split()[3]
                with file.open("rb") as stream:
                    checksum = hashlib.sha256()
                    for block in iter(lambda: stream.read(1 << 20), b""):
                        checksum.update(block)
                expected.add((debug_id, checksum.hexdigest()))
            require(received == expected, "Uploaded symbols do not match verified inputs")
            require(payload.get("ok") is True and report.get("build_id") == build and report.get("count") == count,
                    "Wrong registered build or incomplete symbol upload")
            for member in batch.iterdir():
                member.unlink()
            count = size = 0


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=["stage", "publish", "check"])
    parser.add_argument("--binary", required=True, type=Path)
    parser.add_argument("--bundles", required=True, type=Path)
    parser.add_argument("--companion", type=Path)
    opts = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        path = Path(work)
        if opts.operation == "stage":
            cert = path / "recipient.pem"
            cert.write_text(os.environ["SYMBOL_RECIPIENT_CERT"], encoding="ascii")
            tool = converter(path)
            binaries = select_native(opts.binary) if opts.binary.is_dir() else [opts.binary]
            for binary in binaries:
                stage(binary, opts.bundles, cert, tool, opts.companion)
            if opts.binary.is_dir():
                move_raw_outside_package(opts.binary, path / "debug")
        else:
            private = path / "key.pem"
            with os.fdopen(os.open(private, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as stream:
                stream.write(os.environ["SYMBOL_UNWRAP_KEY"])
            if opts.operation == "publish":
                publish(opts.binary, opts.bundles, private, os.environ["BLAZIUM_GAMES_BUILD_ID"])
            else:
                process_package(opts.binary, opts.bundles, private, path / "symbols")
    print("Verified native release symbols")


if __name__ == "__main__":
    try:
        main()
    except ReleaseError as exc:
        sys.exit(str(exc))
    except Exception:
        sys.exit("Symbol verification failed. Check the target, converter, certificate and release configuration.")

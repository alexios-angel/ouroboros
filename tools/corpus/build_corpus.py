#!/usr/bin/env -S uv run
"""Compile the corpus programs in tests/corpus/src into the committed test binaries.

The binaries are committed, so this only runs when a source file changes.
Record the compiler versions it prints in the commit message.

The x86-64 ELF files come from the system gcc, the PE files from mingw-w64,
and the Mach-O and AArch64 files from zig, which carries its own headers and
libraries for those systems.
"""

from __future__ import annotations

import argparse
import hashlib
import py_compile
import random
import struct
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "tests" / "corpus" / "src"
ZIG = ["uv", "run", "-q", "--no-project", "--with", "ziglang==0.17.1", "python", "-m", "ziglang"]

# Per target: the compiler command and the flags of each build variant.
TARGETS: dict[str, tuple[list[str], dict[str, list[str]]]] = {
    "elf-x86_64": (["gcc"], {"O0": ["-O0"], "O2": ["-O2"]}),
    "pe-x86_64": (["x86_64-w64-mingw32-gcc"], {"O1.exe": ["-O1", "-Wl,--strip-debug"]}),
    "macho-x86_64": ([*ZIG, "cc", "-target", "x86_64-macos"], {"O1": ["-O1"]}),
    "macho-arm64": ([*ZIG, "cc", "-target", "aarch64-macos"], {"O1": ["-O1"]}),
    # Left unstripped: zig's linker drops the symbol table along with debug data.
    "elf-aarch64": ([*ZIG, "cc", "-target", "aarch64-linux-gnu"], {"O1": ["-O1"]}),
}


def run(*command: str) -> None:
    subprocess.run(command, check=True)


def without_paths(data: bytes, folders: list[str]) -> bytes:
    """A built program with the folders it was built in, which debug information names,
    written as `/src`. Slashes make up the length, so that nothing in the file moves."""
    kept = data
    for folder in folders:
        data = data.replace(folder.encode(), b"/src".ljust(len(folder), b"/"))
    return data if data == kept else signed_again(data)


def signed_again(data: bytes) -> bytes:
    """A changed Mach-O program with the hashes of its pages as they are now: macOS runs
    none whose signature does not fit. Any other file is left as it is."""
    if (listed := page_hashes(data)) is None:
        return data
    made = bytearray(data)
    first, _, _, pages, end = struct.unpack_from(">5I", data, listed + 16)
    width, page = data[listed + 36], 1 << data[listed + 39]
    for index in range(pages):
        held = hashlib.sha256(data[index * page : min((index + 1) * page, end)]).digest()
        struct.pack_into(f"{width}s", made, listed + first + index * width, held)
    return bytes(made)


def page_hashes(data: bytes) -> int | None:
    """Where the list of page hashes starts in a signed Mach-O program."""
    if data[:4] != b"\xcf\xfa\xed\xfe":
        return None
    at = 32
    for _ in range(struct.unpack_from("<I", data, 16)[0]):
        command, size, signature = struct.unpack_from("<III", data, at)
        if command == 0x1D:  # LC_CODE_SIGNATURE, whose first part is the list
            return signature + struct.unpack_from(">I", data, signature + 16)[0]
        at += size
    return None


def build_raw() -> None:
    """The code of one freestanding function, with no file format around it."""
    out = ROOT / "tests" / "corpus" / "raw-x86_64"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as scratch:
        obj = Path(scratch) / "blob.o"
        run(
            "gcc",
            "-O1",
            "-ffreestanding",
            "-fno-asynchronous-unwind-tables",
            "-fcf-protection=none",
            "-c",
            "-o",
            str(obj),
            str(SRC / "raw" / "blob.c"),
        )
        run("objcopy", "-O", "binary", "-j", ".text", str(obj), str(out / "blob.bin"))
    # The same bytes as text records at 0x4000, for the two text-format loaders.
    # Run from the corpus folder so the S-record header holds a short name.
    for form, made in (("ihex", "blob.hex"), ("srec", "blob.srec")):
        subprocess.run(
            [
                "objcopy",
                "-I",
                "binary",
                "-O",
                form,
                "--change-addresses",
                "0x4000",
                "blob.bin",
                made,
            ],
            cwd=out,
            check=True,
        )
    print(f"raw-x86_64: {(out / 'blob.bin').stat().st_size} bytes of code")


def build_obfuscated() -> None:
    """The obfuscation fixtures: small harmless programs, each hiding something plain."""
    out = ROOT / "tests" / "corpus" / "obf-x86_64"
    out.mkdir(parents=True, exist_ok=True)
    for source in sorted((SRC / "obf").glob("*.c")):
        # Unoptimised too, since an optimiser undoes some obfuscation itself.
        for name, flags in {"O0": ["-O0"], "O1": ["-O1"]}.items():
            binary = out / f"{source.stem}.{name}"
            run("gcc", *flags, "-o", str(binary), str(source))
            print(f"  {binary.relative_to(ROOT)}")


def build_os() -> None:
    """The operating-system fixtures: each reaches the system without its library."""
    linux = SRC / "os" / "rawsys.c"
    for target, name in (("elf-x86_64", "O1"), ("elf-aarch64", "O1")):
        compiler, variants = TARGETS[target]
        out = ROOT / "tests" / "corpus" / f"os-{target}"
        out.mkdir(parents=True, exist_ok=True)
        run(*compiler, *variants.get(name, ["-O1"]), "-o", str(out / f"rawsys.{name}"), str(linux))
        print(f"  {(out / f'rawsys.{name}').relative_to(ROOT)}")
    compiler, variants = TARGETS["pe-x86_64"]
    out = ROOT / "tests" / "corpus" / "os-pe-x86_64"
    out.mkdir(parents=True, exist_ok=True)
    for name, libraries in (("winblock", ()), ("pebwrite", ("-lntdll",))):
        binary = out / f"{name}.O1.exe"
        source = str(SRC / "os" / f"{name}.c")
        run(*compiler, *variants["O1.exe"], "-o", str(binary), source, *libraries)
        print(f"  {binary.relative_to(ROOT)}")


def build_environment() -> None:
    """The fixtures that ask about their surroundings and print the answers."""
    for target, variant, source in (
        ("elf-x86_64", "O1", "envlinux"),
        ("pe-x86_64", "O1.exe", "envwin"),
    ):
        compiler, variants = TARGETS[target]
        out = ROOT / "tests" / "corpus" / f"env-{target}"
        out.mkdir(parents=True, exist_ok=True)
        binary = out / f"{source}.{variant}"
        flags = variants.get(variant, ["-O1"])
        run(*compiler, *flags, "-o", str(binary), str(SRC / "env" / f"{source}.c"))
        print(f"  {binary.relative_to(ROOT)}")


def build_packing() -> None:
    """A plain program carrying one section of fixed-seed noise, for x86-64."""
    out = ROOT / "tests" / "corpus" / "packing-elf-x86_64"
    out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as scratch:
        (Path(scratch) / "noise.bin").write_bytes(random.Random(1).randbytes(8192))
        source = str(SRC / "packing" / "noisy.c")
        run("gcc", "-O1", f"-Wa,-I{scratch}", "-o", str(out / "noisy.O1"), source)
    print(f"  {(out / 'noisy.O1').relative_to(ROOT)}")


def build_debug() -> None:
    """A small program built with DWARF debug information, for the DWARF reader.

    DWARF 4 is asked for because its string and address forms are direct, where
    the version 5 that gcc now defaults to indexes them through side tables.
    """
    out = ROOT / "tests" / "corpus" / "dbg-x86_64"
    out.mkdir(parents=True, exist_ok=True)
    binary = out / "info.O0g"
    source = (SRC / "dbg" / "info.c").relative_to(ROOT)
    # Run from the repo root with a relative path, and remap it, so the committed
    # binary carries no absolute path from the machine it was built on.
    subprocess.run(
        ["gcc", "-O0", "-gdwarf-4", f"-ffile-prefix-map={ROOT}=.", "-o", str(binary), str(source)],
        cwd=ROOT,
        check=True,
    )
    print(f"  {binary.relative_to(ROOT)}")


def build_libraries() -> None:
    """Programs that use zlib, for x86-64: one with the library linked in and
    no symbols, one that imports it."""
    out = ROOT / "tests" / "corpus" / "libs-elf-x86_64"
    out.mkdir(parents=True, exist_ok=True)
    source = str(SRC / "libs" / "packs.c")
    static = ("-Wl,-Bstatic", "-lz", "-Wl,-Bdynamic")
    run("gcc", "-O1", "-s", "-o", str(out / "packs.O1"), source, *static)
    run("gcc", "-O1", "-o", str(out / "levels.O1"), str(SRC / "libs" / "levels.c"), "-lz")
    for name in ("packs.O1", "levels.O1"):
        print(f"  {(out / name).relative_to(ROOT)}")


def build_languages() -> None:
    """The same small program in C++ and in Rust, for x86-64, with their symbols.

    The Rust one uses the shared standard library, so the file holds the
    program's own functions and imports the rest.
    """
    out = ROOT / "tests" / "corpus" / "lang-elf-x86_64"
    out.mkdir(parents=True, exist_ok=True)
    run("g++", "-O1", "-o", str(out / "shapes.cpp.O1"), str(SRC / "lang" / "shapes.cpp"))
    rust = ("-C", "opt-level=1", "-C", "prefer-dynamic", "-C", "debuginfo=0")
    run("rustc", *rust, "-o", str(out / "shapes.rs.O1"), str(SRC / "lang" / "shapes.rs"))
    for name in ("shapes.cpp.O1", "shapes.rs.O1"):
        print(f"  {(out / name).relative_to(ROOT)}")


def build_bytecode() -> None:
    """The same small program as Java and as Python bytecode.

    A compiled Python file is tied to the interpreter that wrote it, so this
    one is written by the Python that runs this script, with no time or path
    of this machine in it.
    """
    out = ROOT / "tests" / "corpus" / "bytecode"
    out.mkdir(parents=True, exist_ok=True)
    source = SRC / "bytecode"
    run("javac", "-g:none", "-d", str(out), str(source / "Shapes.java"))
    run("jar", "--create", "--file", str(out / "shapes.jar"), "--date", "2026-01-01T00:00:00Z",
        "-C", str(out), "Shapes.class")  # fmt: skip
    py_compile.compile(
        str(source / "shapes.py"),
        cfile=str(out / "shapes.pyc"),
        dfile="shapes.py",
        doraise=True,
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
    )
    for name in ("Shapes.class", "shapes.jar", "shapes.pyc"):
        print(f"  {(out / name).relative_to(ROOT)}")


def build_group(group: str, *flags: str) -> None:
    """A folder of fixtures of one kind, built at -O1 for both processors.

    `mt` holds the concurrency fixtures (threads, a lock, atomics, thread-local
    storage, fork); `sym` holds the ones whose paths need particular inputs; `lib`
    holds calls of library functions the symbolic engine has to know.
    """
    for target in ("elf-x86_64", "elf-aarch64"):
        compiler, _ = TARGETS[target]
        out = ROOT / "tests" / "corpus" / f"{group}-{target}"
        out.mkdir(parents=True, exist_ok=True)
        for source in sorted((SRC / group).glob("*.c")):
            binary = out / f"{source.stem}.O1"
            run(*compiler, "-O1", *flags, "-o", str(binary), str(source))
            print(f"  {binary.relative_to(ROOT)}")


def build_trampolines() -> None:
    """Stubs that only pass control on, for x86-64.

    They are not position independent, so that an address can be an immediate
    operand. A table of jump stubs has no names of its own, so two are taken out.
    """
    compiler, _ = TARGETS["elf-x86_64"]
    out = ROOT / "tests" / "corpus" / "tramp-elf-x86_64"
    out.mkdir(parents=True, exist_ok=True)
    source = SRC / "tramp"
    stubs = out / "stubs.O1"
    run(*compiler, "-O1", "-no-pie", "-o", str(stubs), str(source / "stubs.c"))
    run("objcopy", "--strip-symbol=slot_square", "--strip-symbol=slot_chain", str(stubs))
    # A retpoline build cannot also carry control-flow protection.
    flags = ["-mindirect-branch=thunk", "-fcf-protection=none"]
    retpoline = out / "retpoline.O1"
    run(*compiler, "-O1", "-no-pie", *flags, "-o", str(retpoline), str(source / "retpoline.c"))
    for binary in (stubs, retpoline):
        print(f"  {binary.relative_to(ROOT)}")


def build_i386() -> None:
    """A freestanding 32-bit x86 program that imports from a library of its own.

    It links with nothing else, so building it needs no 32-bit C library.
    """
    compiler, _ = TARGETS["elf-x86_64"]
    out = ROOT / "tests" / "corpus" / "elf-i386"
    out.mkdir(parents=True, exist_ok=True)
    source = SRC / "i386"
    flags = ["-m32", "-O1", "-nostdlib"]
    with tempfile.TemporaryDirectory() as scratch:
        library = Path(scratch) / "libhelp.so"
        run(*compiler, *flags, "-shared", "-fPIC", "-o", str(library), str(source / "help.c"))
        stubs = out / "stubs.O1"
        linked = ["-no-pie", "-fno-pic", "-o", str(stubs), str(source / "stubs.c")]
        run(*compiler, *flags, *linked, f"-L{scratch}", "-lhelp")
    print(f"  {stubs.relative_to(ROOT)}")
    rawsys = out / "rawsys.O1"
    run(*compiler, *flags, "-static", "-o", str(rawsys), str(source / "rawsys.c"))
    print(f"  {rawsys.relative_to(ROOT)}")


def build_emu() -> None:
    """Programs for the emulator's tests: no C library, so they run from their first byte."""
    compiler, _ = TARGETS["elf-x86_64"]
    source = SRC / "emu" / "decode.c"
    for folder, mode in (("emu-elf-x86_64", []), ("emu-elf-i386", ["-m32"])):
        out = ROOT / "tests" / "corpus" / folder
        out.mkdir(parents=True, exist_ok=True)
        binary = out / "decode.O1"
        flags = ["-O1", "-nostdlib", "-static", "-fno-stack-protector"]
        run(*compiler, *mode, *flags, "-o", str(binary), str(source))
        print(f"  {binary.relative_to(ROOT)}")
        binary = out / "netraw.O1"
        run(*compiler, *mode, *flags, "-o", str(binary), str(SRC / "emu" / "netraw.c"))
        print(f"  {binary.relative_to(ROOT)}")
    watched = ROOT / "tests" / "corpus" / "emu-elf-x86_64" / "watched.O1"
    run(*compiler, *flags, "-o", str(watched), str(SRC / "emu" / "watched.c"))
    print(f"  {watched.relative_to(ROOT)}")
    # Threads: one made by the kernel's own call, and POSIX threads through the C library.
    raw = watched.with_name("cloneraw.O1")
    run(*compiler, *flags, "-o", str(raw), str(SRC / "emu" / "cloneraw.c"))
    posix = watched.with_name("pthreads.O1")
    run(*compiler, "-O1", "-o", str(posix), str(SRC / "emu" / "pthreads.c"), "-lpthread")
    print(f"  {raw.relative_to(ROOT)}\n  {posix.relative_to(ROOT)}")
    # Files, pipes, sockets, counters, timers and polls, all through descriptors.
    fds = watched.with_name("fds.O1")
    run(*compiler, "-O1", "-o", str(fds), str(SRC / "emu" / "fds.c"), "-lpthread")
    print(f"  {fds.relative_to(ROOT)}")
    # A macOS program that asks the kernel directly, for both processors.
    for target in ("macho-x86_64", "macho-arm64"):
        mac, _ = TARGETS[target]
        out = ROOT / "tests" / "corpus" / f"emu-{target}"
        out.mkdir(parents=True, exist_ok=True)
        binary = out / "machtrap.O1"
        run(*mac, "-O1", "-o", str(binary), str(SRC / "emu" / "machtrap.c"))
        print(f"  {binary.relative_to(ROOT)}")
        binary = out / "pthreads.O1"
        run(*mac, "-O1", "-o", str(binary), str(SRC / "emu" / "pthreads.c"))
        print(f"  {binary.relative_to(ROOT)}")
        binary = out / "fds.O1"
        run(*mac, "-O1", "-o", str(binary), str(SRC / "emu" / "fds.c"))
        print(f"  {binary.relative_to(ROOT)}")
    # A Windows library, whose entry the loader calls and whose export is called by name.
    for folder, windows in (
        ("emu-pe-x86_64", "x86_64-w64-mingw32-gcc"),
        ("emu-pe-i386", "i686-w64-mingw32-gcc"),
    ):
        out = ROOT / "tests" / "corpus" / folder
        out.mkdir(parents=True, exist_ok=True)
        binary = out / "dllwin.O1.dll"
        # The base is given so the 32-bit library does not land on the model's heap.
        run(
            windows,
            "-O1",
            "-shared",
            "-Wl,--image-base,0x10000000",
            "-o",
            str(binary),
            str(SRC / "emu" / "dllwin.c"),
        )
        print(f"  {binary.relative_to(ROOT)}")
    # A library whose export has a number and no name.
    binary = ROOT / "tests" / "corpus" / "emu-pe-x86_64" / "ordwin.O1.dll"
    source = SRC / "emu" / "ordwin.c"
    run("x86_64-w64-mingw32-gcc", "-O1", "-shared", "-o",
        str(binary), str(source), str(source.with_suffix(".def")))  # fmt: skip
    print(f"  {binary.relative_to(ROOT)}")
    # Windows programs: one that raises exceptions and catches them (64-bit), and a
    # 32-bit one, whose thread block and calling convention differ.
    for folder, windows, name in (
        ("emu-pe-x86_64", "x86_64-w64-mingw32-gcc", "sehwin"),
        ("emu-pe-x86_64", "x86_64-w64-mingw32-gcc", "vehwin"),
        ("emu-pe-x86_64", "x86_64-w64-mingw32-gcc", "cpuwin"),
        ("emu-pe-x86_64", "x86_64-w64-mingw32-gcc", "textwin"),
        ("emu-pe-x86_64", "x86_64-w64-mingw32-gcc", "walkwin"),
        ("emu-pe-i386", "i686-w64-mingw32-gcc", "walkwin"),
        ("emu-pe-i386", "i686-w64-mingw32-gcc", "textwin"),
        ("emu-pe-x86_64", "x86_64-w64-mingw32-gcc", "reswin"),
        ("emu-pe-i386", "i686-w64-mingw32-gcc", "reswin"),
        ("emu-pe-x86_64", "x86_64-w64-mingw32-gcc", "netwin"),
        ("emu-pe-i386", "i686-w64-mingw32-gcc", "netwin"),
        ("emu-pe-x86_64", "x86_64-w64-mingw32-gcc", "threadwin"),
        ("emu-pe-i386", "i686-w64-mingw32-gcc", "threadwin"),
        ("emu-pe-x86_64", "x86_64-w64-mingw32-gcc", "poolwin"),
        ("emu-pe-i386", "i686-w64-mingw32-gcc", "poolwin"),
        ("emu-pe-x86_64", "x86_64-w64-mingw32-gcc", "comwin"),
        ("emu-pe-i386", "i686-w64-mingw32-gcc", "comwin"),
        ("emu-pe-x86_64", "x86_64-w64-mingw32-gcc", "comset"),
        ("emu-pe-i386", "i686-w64-mingw32-gcc", "comset"),
        ("emu-pe-i386", "i686-w64-mingw32-gcc", "win32"),
        ("emu-pe-x86_64", "x86_64-w64-mingw32-gcc", "winapi"),
        ("emu-pe-i386", "i686-w64-mingw32-gcc", "winapi"),
        ("emu-pe-x86_64", "x86_64-w64-mingw32-gcc", "winfs"),
        ("emu-pe-i386", "i686-w64-mingw32-gcc", "winfs"),
    ):
        out = ROOT / "tests" / "corpus" / folder
        out.mkdir(parents=True, exist_ok=True)
        binary = out / f"{name}.O1.exe"
        sources = [str(SRC / "emu" / f"{name}.c")]
        # A program with resources has them beside it, compiled by the resource compiler.
        resources = SRC / "emu" / f"{name}.rc"
        with tempfile.TemporaryDirectory() as scratch:
            if resources.exists():
                sources.append(str(Path(scratch) / "resources.o"))
                run(windows.removesuffix("gcc") + "windres", str(resources), "-o", sources[-1])
            if name == "netwin":
                sources.append("-lwinhttp")
            if name == "poolwin":
                sources.append("-lsynchronization")
            if name == "comwin":
                sources += ["-lole32", "-loleaut32", "-lwbemuuid"]
            if name == "comset":
                sources += ["-lole32", "-loleaut32", "-lwbemuuid", "-ltaskschd", "-luuid"]
            run(windows, "-O1", "-Wl,--strip-debug", "-o", str(binary), *sources)
        print(f"  {binary.relative_to(ROOT)}")


def build_nosh() -> None:
    """A program with its section headers removed, the shape a packer leaves.

    A normal program is built, then its ELF header's section-table fields are
    zeroed. The program headers still map it; nothing describes sections. It is
    not run; it stands in for a packed file without carrying a real packer.
    """
    compiler, _ = TARGETS["elf-x86_64"]
    out = ROOT / "tests" / "corpus" / "nosh-elf-x86_64"
    out.mkdir(parents=True, exist_ok=True)
    binary = out / "basic.O1"
    run(*compiler, "-O1", "-no-pie", "-o", str(binary), str(SRC / "basic.c"))
    data = bytearray(binary.read_bytes())
    end = ">" if data[5] == 2 else "<"
    struct.pack_into(f"{end}Q", data, 0x28, 0)  # e_shoff
    struct.pack_into(f"{end}H", data, 0x3C, 0)  # e_shnum
    struct.pack_into(f"{end}H", data, 0x3E, 0)  # e_shstrndx
    binary.write_bytes(bytes(data))
    print(f"  {binary.relative_to(ROOT)} (section headers removed)")


def forget_folders() -> None:
    """Take this machine's folders out of every program there is."""
    folders = [str(ROOT), str(Path.home())]
    if (scratch := tempfile.gettempdir()) != "/tmp":  # a program may itself speak of /tmp
        folders.insert(1, scratch)
    for path in (ROOT / "tests" / "corpus").glob("*-*/*"):
        if path.is_file() and (kept := path.read_bytes()) != (data := without_paths(kept, folders)):
            path.write_bytes(data)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    names = [
        *TARGETS,
        "raw-x86_64",
        "obf-x86_64",
        "os",
        "mt",
        "sym",
        "lib",
        "env",
        "unpack",
        "crypto",
        "libs",
        "lang",
        "packing",
        "bytecode",
        "tramp",
        "dbg",
        "i386",
        "nosh",
        "emu",
    ]
    parser.add_argument("targets", nargs="*", default=names, choices=names)
    args = parser.parse_args()
    for target in args.targets:
        if target == "raw-x86_64":
            build_raw()
            continue
        if target == "bytecode":
            build_bytecode()
            continue
        if target == "tramp":
            build_trampolines()
            continue
        if target == "i386":
            build_i386()
            continue
        if target == "emu":
            build_emu()
            continue
        if target == "nosh":
            build_nosh()
            continue
        if target == "obf-x86_64":
            build_obfuscated()
            continue
        if target == "os":
            build_os()
            continue
        if target == "mt":
            build_group("mt", "-pthread")
            continue
        if target == "sym":
            build_group("sym")
            continue
        if target == "env":
            build_environment()
            continue
        if target == "unpack":
            # -fno-stack-protector keeps the decode loop simple to emulate.
            build_group("unpack", "-fno-stack-protector")
            continue
        if target == "packing":
            build_packing()
            continue
        if target == "dbg":
            build_debug()
            continue
        if target == "libs":
            build_libraries()
        if target == "lang":
            build_languages()
            continue
        if target == "crypto":
            # Stripped (-s) so the functions have no names of their own, which
            # is where recognising the algorithm earns its keep.
            build_group("crypto", "-s")
            continue
        if target == "lib":
            # Without -fno-builtin the compiler does these calls itself.
            build_group("lib", "-fno-builtin")
            continue
        compiler, variants = TARGETS[target]
        out = ROOT / "tests" / "corpus" / target
        out.mkdir(parents=True, exist_ok=True)
        version = subprocess.run([*compiler, "--version"], capture_output=True, text=True)
        print(f"{target}: {version.stdout.splitlines()[0]}")
        for source in sorted(SRC.glob("*.c")):
            for name, flags in variants.items():
                binary = out / f"{source.stem}.{name}"
                run(*compiler, *flags, "-o", str(binary), str(source))
                print(f"  {binary.relative_to(ROOT)}")
        if target == "elf-x86_64":
            # One statically linked program, for the range of instructions libc holds.
            static = out / "basic.static"
            run(*compiler, "-O2", "-static", "-o", str(static), str(SRC / "basic.c"))
            print(f"  {static.relative_to(ROOT)}")
            # One without names, for the analysis that has to find functions itself.
            stripped = out / "basic.stripped"
            run(*compiler, "-O2", "-s", "-o", str(stripped), str(SRC / "basic.c"))
            print(f"  {stripped.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    status = main()
    forget_folders()
    raise SystemExit(status)

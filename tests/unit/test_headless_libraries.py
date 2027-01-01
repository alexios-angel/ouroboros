"""The libraries a program names, found, loaded, linked and tied as Ghidra's headless
analyzer does it (`api/libraries.py`): what the loaders read of them,
and what `ouro headless` does with them, in Ghidra's words."""

from __future__ import annotations

import os
import shutil
import sqlite3
import struct
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path

import pytest
from tests.support import CORPUS

from ouroboros.__main__ import main
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.api.headless_options import decoded
from ouroboros.api.libraries import KEYS, RULE, Libraries, Loaded, Settings, default_paths
from ouroboros.core.io import BinaryBuffer
from ouroboros.db.program import ProgramDB
from ouroboros.loaders.common import load_binary
from ouroboros.loaders.elf import DT_NEEDED, PT_DYNAMIC, Elf

BASIC = CORPUS / "elf-x86_64" / "basic.O2"  # names libc.so.6 and imports seven names
DATA = CORPUS / "elf-x86_64" / "data.O2"  # names libc.so.6 and imports eight names
STATIC = CORPUS / "elf-x86_64" / "basic.static"  # names no library and exports many names
LEVELS = CORPUS / "libs-elf-x86_64" / "levels.O1"  # names libz.so.1 and libc.so.6
STUBS = CORPUS / "elf-i386" / "stubs.O1"  # a 32-bit file that names libhelp.so
ARM = CORPUS / "elf-aarch64" / "basic.O1"
WINFS = CORPUS / "emu-pe-x86_64" / "winfs.O1.exe"
DLL = CORPUS / "emu-pe-x86_64" / "dllwin.O1.dll"
DLL32 = CORPUS / "emu-pe-i386" / "dllwin.O1.dll"
MACHO = CORPUS / "macho-x86_64" / "basic.O1"
MACHO_DATA = CORPUS / "macho-x86_64" / "data.O1"
SKIPPING = "Resolving External Symbols of [/{}] - {} unresolved symbols, no external libraries"
LOAD = ("-loader-loadLibraries", "true")


def headless(tmp_path: Path, *words: object, project: str = "p") -> int:
    return main(["headless", str(tmp_path), project, "-noanalysis", *map(str, words)])


def said(capsys: pytest.CaptureFixture[str]) -> list[str]:
    """What the run said of libraries."""
    lines = capsys.readouterr().err.splitlines()
    return [line.removeprefix("library: ") for line in lines if line.startswith("library: ")]


def shelf(tmp_path: Path, files: dict[str, Path]) -> Path:
    """A folder on disk with a copy of each program under the name given."""
    folder = tmp_path / "disk"
    folder.mkdir(parents=True, exist_ok=True)
    for name, source in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, folder / name)
    return folder


def programs(project: Path) -> list[str]:
    return sorted(path.relative_to(project).as_posix() for path in project.rglob("*.ouro"))


def load(tmp_path: Path, source: Path) -> ProgramDB:
    return load_binary(source, tmp_path / f"{source.name}.ouro", None, {})


def direct(
    tmp_path: Path, source: Path, names: list[str], settings: Settings
) -> tuple[list[str], list[Loaded]]:
    """What one program's libraries come to, for the program in `source` naming `names`
    as well, in a project that has nothing: the lines said and the libraries loaded."""
    work = tmp_path / "work"
    work.mkdir()
    (tmp_path / "project").mkdir()
    program = load_binary(source, work / "main.ouro", None, {})
    for name in names:
        program.add_library(name)
    loader = str(program.meta("loader"))
    lines: list[str] = []
    loaded = Libraries(
        settings,
        tmp_path / "project",
        Loaded(program, (), "main", work),
        root_path=(),
        mirror=False,
        origin=None,
        load=lambda path: load_binary(path, path.with_name(path.name + ".ouro"), loader, {}),
        say=lines.append,
    ).run()
    program.close()
    return lines, loaded


def basic_with(
    tmp_path: Path, name: str, change: Callable[[list[list[int]]], None]
) -> list[tuple[str, str | None]]:
    """The libraries the ELF loader reads of a copy of BASIC whose dynamic table `change`
    was given to change, entry by entry."""
    data = bytearray(BASIC.read_bytes())
    with BinaryBuffer(BASIC) as buffer:
        table = next(part for part in Elf(buffer).loads if part.type == PT_DYNAMIC)
    span = slice(table.offset, table.offset + table.filesz)
    rows = [list(row) for row in struct.iter_unpack("<qQ", data[span])]
    change(rows)
    data[span] = b"".join(struct.pack("<qQ", *row) for row in rows)
    (tmp_path / name).write_bytes(data)
    with load(tmp_path, tmp_path / name) as program:
        return program.libraries()


def test_the_loaders_read_the_libraries_named_and_the_names_given(tmp_path: Path) -> None:
    # An ELF file names its libraries in its dynamic table, in its order.
    with load(tmp_path, LEVELS) as program:
        assert program.libraries() == [("libz.so.1", None), ("libc.so.6", None)]
    with load(tmp_path, STUBS) as program:
        assert program.libraries() == [("libhelp.so", None)]
    with load(tmp_path, STATIC) as program:
        assert program.libraries() == []
    # It gives its global and weak symbols to others, where they are, but not its local ones.
    with load(tmp_path, BASIC) as program:
        exports = {name: address for address, name in program.exports()}
        symbols = {symbol.name: symbol.address for symbol in program.symbols()}
        assert exports["main"] == symbols["main"]
        assert "data_start" in exports, "a weak symbol"
        assert "frame_dummy" in symbols and "frame_dummy" not in exports
    # A PE file names each DLL in capitals, as Ghidra does: the file has ADVAPI32.dll.
    with load(tmp_path, WINFS) as program:
        assert program.libraries()[:2] == [("ADVAPI32.DLL", None), ("KERNEL32.DLL", None)]
        assert list(program.exports()) == []
    with load(tmp_path, DLL) as program:
        symbols = {symbol.name: symbol.address for symbol in program.symbols()}
        assert list(program.exports()) == [(symbols["answer"], "answer")]
    # A Mach-O file names each library by its whole path, and gives its external symbols.
    with load(tmp_path, MACHO_DATA) as program:
        assert program.libraries() == [("/usr/lib/libSystem.B.dylib", None)]
        exports = {name: address for address, name in program.exports()}
        symbols = {symbol.name: symbol.address for symbol in program.symbols()}
        assert exports["main"] == symbols["main"]
        assert "add" in symbols and "add" not in exports


def test_the_dynamic_table_is_read_to_its_end_each_library_once(tmp_path: Path) -> None:
    def end(rows: list[list[int]]) -> int:
        return next(index for index, (tag, _) in enumerate(rows) if tag == 0)

    def libc(rows: list[list[int]]) -> list[int]:
        return next(row for row in rows if row[0] == DT_NEEDED)

    def twice(rows: list[list[int]]) -> None:
        rows[end(rows)] = list(libc(rows))

    def after_the_end(rows: list[list[int]]) -> None:
        # The end of the name libc.so.6, which is c.so.6.
        rows[end(rows) + 1] = [DT_NEEDED, libc(rows)[1] + 3]

    def past_the_strings(rows: list[list[int]]) -> None:
        libc(rows)[1] = 2**40

    assert basic_with(tmp_path, "twice", twice) == [("libc.so.6", None)]
    assert basic_with(tmp_path, "after", after_the_end) == [("libc.so.6", None)]
    assert basic_with(tmp_path, "past", past_the_strings) == []


def test_names_are_compared_as_each_loader_compares_them() -> None:
    # By the last part of the path, after either slash; a PE file's without case.
    assert KEYS["elf"]("/usr/lib/libc.so.6") == KEYS["elf"]("libc.so.6")
    assert KEYS["pe"](r"C:\Windows\KERNEL32.DLL") == KEYS["pe"]("kernel32.dll")
    # A Mach-O file's by the whole path, but for a framework's version.
    framework = "/System/Library/Frameworks/Foo.framework/"
    assert KEYS["macho"](framework + "Versions/A/Foo") == KEYS["macho"](framework + "Foo")
    assert KEYS["macho"]("/usr/lib/libz.dylib") != KEYS["macho"]("/opt/lib/libz.dylib")


def test_a_library_the_project_does_not_have(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert headless(tmp_path, "-import", BASIC) == 0
    assert said(capsys) == [
        "Linking the External Programs of 'basic.O2' to imported libraries...",
        "  [libc.so.6] -> not found in project",
        RULE,
        SKIPPING.format("basic.O2", 7) + " configured - skipping",
    ]
    with ProgramDB(tmp_path / "p" / "basic.O2.ouro") as program:
        assert program.libraries() == [("libc.so.6", None)]
        assert {library for _, _, library in program.imports()} == {""}
    # A name imported from two places is one name.
    shapes = CORPUS / "lang-elf-x86_64" / "shapes.rs.O1"
    assert headless(tmp_path, "-import", shapes) == 0
    assert said(capsys)[-1] == SKIPPING.format("shapes.rs.O1", 24) + " configured - skipping"
    # A project file with no program beside it is not one.
    (tmp_path / "p" / "libc.so.6.ouro").write_text("not a program\n")
    assert headless(tmp_path, "-import", DATA) == 0
    assert "  [libc.so.6] -> not found in project" in said(capsys)


def test_a_library_on_disk_is_loaded_saved_linked_and_tied(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = shelf(tmp_path, {"libc.so.6": STATIC})
    assert headless(tmp_path, "-import", BASIC, *LOAD, "-librarySearchPaths", folder) == 0
    assert said(capsys) == [
        "Searching 1 path for library libc.so.6...",
        f"Loading {folder / 'libc.so.6'}...",
        "Saving library to: /libc.so.6",
        RULE,
        "Linking the External Programs of 'basic.O2' to imported libraries...",
        "  [libc.so.6] -> [/libc.so.6] (previously imported)",
        RULE,
        "Resolving External Symbols of [/basic.O2] - Summary",
        "\t3 external symbols resolved, 4 remain unresolved",
        "\t[libc.so.6] -> /libc.so.6, 3 new symbols resolved",
    ]
    project = tmp_path / "p"
    # The library is a program of the project like any other: its bytes kept beside it,
    # never to be run.
    assert programs(project) == ["basic.O2.ouro", "libc.so.6.ouro"]
    assert (project / "libc.so.6").read_bytes() == STATIC.read_bytes()
    assert not (project / "libc.so.6").stat().st_mode & 0o111
    with ProgramDB(project / "basic.O2.ouro") as program:
        assert program.libraries() == [("libc.so.6", "/libc.so.6")]
        tied = {name for _, name, library in program.imports() if library == "libc.so.6"}
        assert tied == {"strtol", "__printf_chk", "__libc_start_main"}
        assert {library for _, _, library in program.imports()} == {"", "libc.so.6"}
    with ProgramDB(project / "libc.so.6.ouro") as library:
        assert library.meta("executable") == str(folder / "libc.so.6")
        assert library.meta("binary") == "libc.so.6"

    # A later import finds it in the project, and reading it there leaves nothing beside it.
    assert headless(tmp_path, "-import", DATA, *LOAD, "-librarySearchPaths", folder) == 0
    assert said(capsys) == [
        "Found libc.so.6 in /...",
        RULE,
        "Linking the External Programs of 'data.O2' to imported libraries...",
        "  [libc.so.6] -> [/libc.so.6] (previously imported)",
        RULE,
        "Resolving External Symbols of [/data.O2] - Summary",
        "\t4 external symbols resolved, 4 remain unresolved",
        "\t[libc.so.6] -> /libc.so.6, 4 new symbols resolved",
    ]
    assert sorted(path.name for path in project.iterdir()) == [
        ".ouro-project",
        "basic.O2",
        "basic.O2.ouro",
        "data.O2",
        "data.O2.ouro",
        "libc.so.6",
        "libc.so.6.ouro",
    ]
    # Told not to link, it neither looks nor ties.
    words = ("-overwrite", "-loader-linkExistingProjectLibraries", "false")
    assert headless(tmp_path, "-import", DATA, *words) == 0
    assert said(capsys) == [SKIPPING.format("data.O2", 8) + " configured - skipping"]
    with ProgramDB(project / "data.O2.ouro") as program:
        assert program.libraries() == [("libc.so.6", None)]


def test_libraries_loaded_are_linked_even_when_the_project_is_not_looked_in(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = shelf(tmp_path, {"libc.so.6": STATIC})
    words = (*LOAD, "-librarySearchPaths", folder, "-loader-linkExistingProjectLibraries", "false")
    assert headless(tmp_path, "-import", BASIC, *words) == 0
    assert "  [libc.so.6] -> [/libc.so.6] (previously imported)" in said(capsys)
    # And so is one already where they go.
    assert headless(tmp_path, "-import", DATA, *words) == 0
    assert said(capsys)[:4] == [
        "Found libc.so.6 in /...",
        RULE,
        "Linking the External Programs of 'data.O2' to imported libraries...",
        "  [libc.so.6] -> [/libc.so.6] (previously imported)",
    ]


def test_a_library_named_twice_is_loaded_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # libz.so.1 here is a program that names libc.so.6, which levels.O1 names as well.
    folder = shelf(tmp_path, {"libc.so.6": STATIC, "libz.so.1": BASIC})
    words = (*LOAD, "-loader-libraryLoadDepth", "2", "-librarySearchPaths", folder)
    assert headless(tmp_path, "-import", LEVELS, *words) == 0
    assert said(capsys) == [
        "Searching 1 path for library libc.so.6...",
        f"Loading {folder / 'libc.so.6'}...",
        "Saving library to: /libc.so.6",
        RULE,
        "Searching 1 path for library libz.so.1...",
        f"Loading {folder / 'libz.so.1'}...",
        "Saving library to: /libz.so.1",
        RULE,
        "Linking the External Programs of 'levels.O1' to imported libraries...",
        "  [libz.so.1] -> [/libz.so.1] (previously imported)",
        "  [libc.so.6] -> [/libc.so.6] (previously imported)",
        RULE,
        "Linking the External Programs of 'libz.so.1' to imported libraries...",
        "  [libc.so.6] -> [/libc.so.6] (previously imported)",
        RULE,
        "Resolving External Symbols of [/levels.O1] - Summary",
        "\t4 external symbols resolved, 8 remain unresolved",
        "\t[libz.so.1] -> /libz.so.1, 0 new symbols resolved",
        "\t[libc.so.6] -> /libc.so.6, 4 new symbols resolved",
        # A library's own imports are tied to its own libraries.
        "Resolving External Symbols of [/libz.so.1] - Summary",
        "\t3 external symbols resolved, 4 remain unresolved",
        "\t[libc.so.6] -> /libc.so.6, 3 new symbols resolved",
    ]


def test_what_is_passed_over_on_disk(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = shelf(tmp_path, {"libc.so.6": ARM})
    (folder / "notes.txt").write_text("not a folder\n")
    (tmp_path / "dirs" / "libc.so.6").mkdir(parents=True)
    texts = tmp_path / "texts"
    texts.mkdir()
    (texts / "libc.so.6").write_text("not a program\n")
    paths = [
        "relative/libs",
        str(folder / "notes.txt"),
        "ftp://example.org/libs",
        f"{(folder / 'notes.txt').as_uri()}|zip:///lib",
        str(tmp_path / "missing"),
        str(tmp_path / "dirs"),
        str(texts),
        f" {texts} ",
        folder.as_uri(),
    ]
    assert headless(tmp_path, "-import", BASIC, *LOAD, "-librarySearchPaths", ";".join(paths)) == 0
    assert said(capsys) == [
        "Skipping search path relative/libs: it is not absolute",
        f"Skipping search path {folder / 'notes.txt'}: ouro looks in folders, not in files",
        "Skipping search path ftp://example.org/libs: ouro looks in folders only",
        f"Skipping search path {paths[3]}: ouro looks in folders only",
        "Searching 3 paths for library libc.so.6...",
        f"Skipping library which is the wrong architecture: {texts / 'libc.so.6'}",
        f"Skipping library which is the wrong architecture: {folder / 'libc.so.6'}",
        RULE,
        "Linking the External Programs of 'basic.O2' to imported libraries...",
        "  [libc.so.6] -> not found in project",
        RULE,
        SKIPPING.format("basic.O2", 7) + " configured - skipping",
    ]
    assert programs(tmp_path / "p") == ["basic.O2.ouro"]
    empty = tmp_path / "empty"
    empty.mkdir()
    words = ("-overwrite", *LOAD, "-librarySearchPaths", empty)
    assert headless(tmp_path, "-import", BASIC, *words) == 0
    assert said(capsys)[:3] == [
        "Searching 1 path for library libc.so.6...",
        "Library not found.",
        RULE,
    ]


def test_dot_is_the_folder_the_program_came_from(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bin_folder = tmp_path / "bin"
    bin_folder.mkdir()
    shutil.copyfile(BASIC, bin_folder / "basic.O2")
    shutil.copyfile(STATIC, bin_folder / "libc.so.6")
    words = (*LOAD, "-librarySearchPaths", ".")
    assert headless(tmp_path, "-import", bin_folder / "basic.O2", *words) == 0
    assert f"Loading {bin_folder / 'libc.so.6'}..." in said(capsys)
    assert headless(tmp_path, "-import", bin_folder, *words, project="q") == 0
    assert f"Loading {bin_folder / 'libc.so.6'}..." in said(capsys)
    # A program out of an archive has no folder on disk.
    with zipfile.ZipFile(tmp_path / "bin.zip", "w") as archive:
        archive.write(bin_folder / "basic.O2", "basic.O2")
    assert headless(tmp_path, "-import", tmp_path / "bin.zip", "-recursive", 1, *words) == 0
    assert said(capsys)[:2] == [
        "Skipping '.' search path: the program came out of an archive",
        RULE,
    ]


@pytest.mark.parametrize(
    ("depth", "loaded"),
    [
        (None, ["libc.so.6"]),
        ("0", []),
        ("1", ["libc.so.6"]),
        ("2", ["libc.so.6", "libz.so.1"]),
        ("#2", ["libc.so.6", "libz.so.1"]),
        ("-1", ["libc.so.6", "libz.so.1"]),
    ],
)
def test_libraries_of_libraries_are_loaded_to_a_depth(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], depth: str | None, loaded: list[str]
) -> None:
    # libc.so.6 here is a program that names libz.so.1, and itself.
    folder = shelf(tmp_path, {"libc.so.6": LEVELS, "libz.so.1": STATIC})
    deep = () if depth is None else ("-loader-libraryLoadDepth", depth)
    words = (*LOAD, *deep, "-librarySearchPaths", folder)
    assert headless(tmp_path, "-import", BASIC, *words) == 0
    assert programs(tmp_path / "p") == ["basic.O2.ouro", *(f"{name}.ouro" for name in loaded)]
    if loaded == ["libc.so.6"]:
        # The library's own libz.so.1 is missing, beside the library it names that is linked.
        assert said(capsys)[-4:] == [
            "Resolving External Symbols of [/libc.so.6] - Summary",
            "\t0 external symbols resolved, 12 remain unresolved",
            "\t[libz.so.1] -> missing",
            "\t[libc.so.6] -> /libc.so.6, 0 new symbols resolved",
        ]


def test_a_number_is_read_as_ghidra_reads_it() -> None:
    # As Java's Integer.decode: octal after a 0, hexadecimal after 0x or #, in 32 bits.
    read = {"010": 8, "0x10": 16, "0X1f": 31, "#10": 16, "-#10": -16, "+5": 5, "0": 0}
    assert {text: decoded(text) for text in read} == read
    assert decoded("-2147483648") == -(2**31)
    refused = ["08", "0b1", "0o7", "1_0", " 5", "0x-1", "2147483648", "0x", ""]
    assert [text for text in refused if decoded(text) is not None] == []


def test_the_folders_libraries_go_to_and_are_looked_for_in(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = shelf(tmp_path, {"libc.so.6": STATIC})
    words = (*LOAD, "-librarySearchPaths", folder, "-loader-libraryDestinationFolder", "/libs")
    assert headless(tmp_path, "-import", BASIC, *words) == 0
    lines = said(capsys)
    assert "Saving library to: /libs/libc.so.6" in lines
    assert "  [libc.so.6] -> [/libs/libc.so.6] (previously imported)" in lines
    assert programs(tmp_path / "p") == ["basic.O2.ouro", "libs/libc.so.6.ouro"]
    # A later import that loads libraries looks where they go first.
    words = (*LOAD, "-librarySearchPaths", folder, "-loader-libraryDestinationFolder", "/libs")
    assert headless(tmp_path, "-import", DATA, *words, project="p") == 0
    lines = said(capsys)
    assert lines[:2] == ["Found libc.so.6 in /libs...", RULE]
    assert "  [libc.so.6] -> [/libs/libc.so.6] (previously imported)" in lines
    # A later import looks in its own folder, unless it is told where.
    assert headless(tmp_path, "-import", DATA, "-overwrite") == 0
    assert "  [libc.so.6] -> not found in project" in said(capsys)
    words = ("-overwrite", "-loader-projectLibrarySearchFolder", "/libs")
    assert headless(tmp_path, "-import", DATA, *words) == 0
    assert said(capsys)[:4] == [
        "Found libc.so.6 in /libs...",
        RULE,
        "Linking the External Programs of 'data.O2' to imported libraries...",
        "  [libc.so.6] -> [/libs/libc.so.6] (previously imported)",
    ]


def test_libraries_go_where_the_program_goes_unless_told(tmp_path: Path) -> None:
    folder = shelf(tmp_path, {"libc.so.6": STATIC})
    words = ("-import", BASIC, *LOAD, "-librarySearchPaths", folder)
    assert headless(tmp_path, *words, project="p/bins") == 0
    assert programs(tmp_path / "p") == ["bins/basic.O2.ouro", "bins/libc.so.6.ouro"]
    # The project's top is a folder too.
    destination = ("-loader-libraryDestinationFolder", "/")
    assert headless(tmp_path, *words, *destination, project="q/bins") == 0
    assert programs(tmp_path / "q") == ["bins/basic.O2.ouro", "libc.so.6.ouro"]


def test_a_library_is_read_as_the_program_is(tmp_path: Path) -> None:
    folder = shelf(tmp_path, {"libc.so.6": STATIC})
    words = (*LOAD, "-librarySearchPaths", folder)
    language = ("-processor", "x86:LE:64:default", "-cspec", "windows")
    assert headless(tmp_path, "-import", BASIC, *language, *words) == 0
    with ProgramDB(tmp_path / "p" / "libc.so.6.ouro") as library:
        assert library.meta("compiler") == "windows"


def test_a_mirrored_layout(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    folder = shelf(tmp_path, {"libc.so.6": STATIC})
    mirrored = "/".join((*folder.parts[1:], "libc.so.6"))
    words = ("-loader-libraryMirrorLayout", "true", "-librarySearchPaths", folder)
    assert headless(tmp_path, "-import", BASIC, *LOAD, *words) == 0
    assert f"  [libc.so.6] -> [/{mirrored}] (previously imported)" in said(capsys)
    assert programs(tmp_path / "p") == sorted(["basic.O2.ouro", f"{mirrored}.ouro"])
    # A later import finds it below the folder of the search path that holds it.
    assert headless(tmp_path, "-import", DATA, *words) == 0
    lines = said(capsys)
    assert lines[:2] == ["Found libc.so.6 in /...", RULE]
    assert f"  [libc.so.6] -> [/{mirrored}] (previously imported)" in lines
    # With -mirror the program is placed by its own path too, and its libraries by theirs,
    # whatever folder is named for them.
    mirror = ("-mirror", *LOAD, "-librarySearchPaths", folder)
    destination = ("-loader-libraryDestinationFolder", "/libs")
    assert headless(tmp_path, "-import", BASIC, *mirror, *destination, project="q") == 0
    program = "/".join(BASIC.absolute().parts[1:])
    assert programs(tmp_path / "q") == sorted([f"{program}.ouro", f"{mirrored}.ouro"])
    capsys.readouterr()
    # A later one finds them from wherever it is placed.
    words = ("-mirror", "-librarySearchPaths", folder)
    assert headless(tmp_path, "-import", DATA, *words, project="q") == 0
    assert said(capsys)[:2] == ["Found libc.so.6 in /...", RULE]
    # The libraries' layout may be said to differ from the program's.
    flat = (*mirror, "-loader-libraryMirrorLayout", "false")
    assert headless(tmp_path, "-import", BASIC, *flat, project="r") == 0
    assert programs(tmp_path / "r") == sorted([f"{program}.ouro", "libc.so.6.ouro"])


def test_a_program_not_saved_saves_no_library(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = shelf(tmp_path, {"libc.so.6": STATIC})
    words = ("-readOnly", *LOAD, "-librarySearchPaths", folder)
    assert headless(tmp_path, "-import", BASIC, *words) == 0
    report = capsys.readouterr().err
    assert "import: basic.O2 is not saved" in report
    assert "import: libc.so.6 is not saved" in report
    assert programs(tmp_path / "p") == []


def test_pe_names_are_compared_without_case(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = shelf(tmp_path, {"kernel32.dll": DLL})
    assert headless(tmp_path, "-import", WINFS, *LOAD, "-librarySearchPaths", folder) == 0
    lines = said(capsys)
    # In the order of their names, without case.
    assert lines[:4] == [
        "Searching 1 path for library ADVAPI32.DLL...",
        "Library not found.",
        RULE,
        "Searching 1 path for library API-MS-WIN-CRT-ENVIRONMENT-L1-1-0.DLL...",
    ]
    assert f"Loading {folder / 'kernel32.dll'}..." in lines
    assert "Saving library to: /KERNEL32.DLL" in lines
    assert "  [KERNEL32.DLL] -> [/KERNEL32.DLL] (previously imported)" in lines
    # Only an ELF program's imports are tied to its libraries, as in Ghidra.
    assert not [line for line in lines if line.startswith("Resolving External Symbols")]
    # A DLL of another processor is passed over.
    other = shelf(tmp_path / "other", {"kernel32.dll": DLL32})
    words = (*LOAD, "-librarySearchPaths", other)
    assert headless(tmp_path, "-import", WINFS, *words, project="q") == 0
    lines = said(capsys)
    assert f"Skipping library which is the wrong architecture: {other / 'kernel32.dll'}" in lines
    assert programs(tmp_path / "q") == ["winfs.O1.exe.ouro"]
    # And one in the project is found by its name in any case.
    shutil.copyfile(DLL, tmp_path / "kernel32.dll")
    assert headless(tmp_path, "-import", tmp_path / "kernel32.dll", project="r") == 0
    capsys.readouterr()
    assert headless(tmp_path, "-import", WINFS, project="r") == 0
    lines = said(capsys)
    assert lines[:2] == ["Found KERNEL32.DLL in /...", RULE]
    assert "  [KERNEL32.DLL] -> [/kernel32.dll] (previously imported)" in lines


def test_a_library_of_another_processor_in_the_project(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.copyfile(ARM, tmp_path / "libc.so.6")
    # A program that names itself does not need itself.
    words = ("-import", tmp_path / "libc.so.6", *LOAD, "-librarySearchPaths", tmp_path)
    assert headless(tmp_path, *words) == 0
    assert said(capsys) == [
        "Linking the External Programs of 'libc.so.6' to imported libraries...",
        "  [libc.so.6] -> [/libc.so.6] (previously imported)",
        RULE,
        "Resolving External Symbols of [/libc.so.6] - Summary",
        "\t0 external symbols resolved, 4 remain unresolved",
        "\t[libc.so.6] -> /libc.so.6, 0 new symbols resolved",
    ]
    assert headless(tmp_path, "-import", BASIC) == 0
    assert said(capsys)[:3] == [
        "Linking the External Programs of 'basic.O2' to imported libraries...",
        "  [libc.so.6] -> found wrong architecture",
        RULE,
    ]


def test_a_library_of_another_variant_of_the_processor_will_do(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.copyfile(STATIC, tmp_path / "libc.so.6")
    assert headless(tmp_path, "-import", tmp_path / "libc.so.6") == 0
    with ProgramDB(tmp_path / "p" / "libc.so.6.ouro") as library:
        library.set_meta("language", "x86:LE:64:compat32")
        library.commit()
    capsys.readouterr()
    assert headless(tmp_path, "-import", BASIC) == 0
    assert said(capsys)[:4] == [
        "Found libc.so.6 in /...",
        RULE,
        "Linking the External Programs of 'basic.O2' to imported libraries...",
        "  [libc.so.6] -> [/libc.so.6] (previously imported)",
    ]


def test_a_mach_o_library_is_named_by_its_whole_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = shelf(tmp_path, {"usr/lib/libSystem.B.dylib": MACHO_DATA})
    assert headless(tmp_path, "-import", MACHO, *LOAD, "-librarySearchPaths", folder) == 0
    assert said(capsys) == [
        "Searching 1 path for library /usr/lib/libSystem.B.dylib...",
        f"Loading {folder / 'usr/lib/libSystem.B.dylib'}...",
        "Saving library to: /usr/lib/libSystem.B.dylib",
        RULE,
        "Linking the External Programs of 'basic.O1' to imported libraries...",
        "  [/usr/lib/libSystem.B.dylib] -> [/usr/lib/libSystem.B.dylib] (previously imported)",
        RULE,
    ]
    assert programs(tmp_path / "p") == ["basic.O1.ouro", "usr/lib/libSystem.B.dylib.ouro"]
    # A later import finds it in the project by that path.
    assert headless(tmp_path, "-import", MACHO_DATA) == 0
    assert said(capsys) == [
        "Found /usr/lib/libSystem.B.dylib in /...",
        RULE,
        "Linking the External Programs of 'data.O1' to imported libraries...",
        "  [/usr/lib/libSystem.B.dylib] -> [/usr/lib/libSystem.B.dylib] (previously imported)",
        RULE,
    ]
    # Mirrored, it is saved by its path on disk. Ghidra matches a library just loaded by
    # that path, which is not the path the program names, so the program is linked to it
    # by a later import, which finds it below the search path's own folder.
    mirror = ("-loader-libraryMirrorLayout", "true", *LOAD, "-librarySearchPaths", folder)
    mirrored = "/" + "/".join((*folder.parts[1:], "usr/lib/libSystem.B.dylib"))
    assert headless(tmp_path, "-import", MACHO, *mirror, project="q") == 0
    assert said(capsys)[2:6] == [
        f"Saving library to: {mirrored}",
        RULE,
        "Linking the External Programs of 'basic.O1' to imported libraries...",
        "  [/usr/lib/libSystem.B.dylib] -> not found in project",
    ]
    assert headless(tmp_path, "-import", MACHO_DATA, *mirror, project="q") == 0
    assert said(capsys) == [
        "Found /usr/lib/libSystem.B.dylib in /...",
        RULE,
        "Linking the External Programs of 'data.O1' to imported libraries...",
        f"  [/usr/lib/libSystem.B.dylib] -> [{mirrored}] (previously imported)",
        RULE,
    ]


def test_a_library_loaded_mirrored_goes_by_its_path_on_disk(tmp_path: Path) -> None:
    # So a Mach-O program, which compares whole paths, that names one by its file name alone
    # does not find it among those just loaded either.
    folder = shelf(tmp_path, {"libSystem.B.dylib": MACHO_DATA})
    settings = Settings(load=True, mirror=True, paths=[str(folder)])
    lines, loaded = direct(tmp_path, MACHO, ["libSystem.B.dylib"], settings)
    assert [one.name for one in loaded] == ["libSystem.B.dylib"]
    assert "  [libSystem.B.dylib] -> not found in project" in lines


@pytest.mark.parametrize(
    ("words", "saved"),
    [
        ((), "c.6"),
        (("-loader-libraryDestinationFolder", "/libs"), "libs/c.6"),
        (("-loader-libraryMirrorLayout", "true"), "{mirrored}/c.6"),
    ],
)
def test_a_library_whose_name_leads_out_is_kept_in_the_project(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], words: tuple[str, ...], saved: str
) -> None:
    folder = shelf(tmp_path, {"c.6": STATIC, "a/b/prog": BASIC})
    program = folder / "a" / "b" / "prog"
    program.write_bytes(program.read_bytes().replace(b"libc.so.6\0", b"../../c.6\0"))
    place, mine = tmp_path / "my" / "own", tmp_path / "my" / "c.6"
    place.mkdir(parents=True)
    mine.write_text("my own work")
    words = (*LOAD, "-librarySearchPaths", ".", *words)
    library = saved.format(mirrored="/".join(folder.parts[1:])) + ".ouro"
    assert headless(place, "-import", program, *words) == 0
    assert programs(tmp_path) == sorted(f"my/own/p/{one}" for one in ("prog.ouro", library))
    assert mine.read_text() == "my own work"
    # A later import finds it there.
    capsys.readouterr()
    assert headless(place, "-import", program, *words, "-overwrite") == 0
    assert said(capsys)[0].startswith("Found ../../c.6 in /")


def test_a_mirrored_library_is_kept_where_the_disk_has_it(tmp_path: Path) -> None:
    folder = shelf(tmp_path, {"lib/c.6": STATIC})
    # Above the top of the disk is the top again.
    name = "../" * 40 + str(folder / "lib" / "c.6").lstrip("/")
    settings = Settings(load=True, mirror=True, paths=[str(folder)])
    _, loaded = direct(tmp_path, STATIC, [name], settings)
    assert [(one.folder, one.name) for one in loaded] == [((*folder.parts[1:], "lib"), "c.6")]


def test_a_library_is_not_saved_over_a_file_that_is_there(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = shelf(tmp_path, {"libc.so.6": STATIC})
    assert headless(tmp_path, "-import", STATIC) == 0
    mine = tmp_path / "p" / "libc.so.6"
    mine.write_text("my own work")
    capsys.readouterr()
    words = (*LOAD, "-librarySearchPaths", folder)
    assert headless(tmp_path, "-import", BASIC, *words) == 0
    assert "libc.so.6 is not saved: the project has it" in capsys.readouterr().err
    assert mine.read_text() == "my own work"
    assert headless(tmp_path, "-import", BASIC, *words, "-overwrite") == 0
    assert mine.read_bytes() == STATIC.read_bytes()


def test_a_library_is_spoken_of_on_one_line_that_steers_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    program = tmp_path / "prog"
    program.write_bytes(BASIC.read_bytes().replace(b"libc.so.6\0", b"l\x1b[2J\nxyz\0"))
    assert headless(tmp_path, "-import", program) == 0
    assert r"  [l\x1b[2J\nxyz] -> not found in project" in said(capsys)


def test_an_absolute_name_is_looked_for_where_it_says(tmp_path: Path) -> None:
    folder = shelf(tmp_path, {"lib/libc.so.6": STATIC})
    empty = tmp_path / "empty"
    empty.mkdir()
    absolute = str(folder / "lib" / "libc.so.6")
    names = [absolute, r"\\server\share\libx.so", "/lib/bad\x01.so"]
    lines, loaded = direct(tmp_path, STATIC, names, Settings(load=True, paths=[str(empty)]))
    assert lines[:12] == [
        "Searching 1 path for library /lib/bad\x01.so...",
        "Skipping library '/lib/bad\x01.so' that contains control characters",
        "Library not found.",
        RULE,
        f"Searching 1 path for library {absolute}...",
        f"Loading {absolute}...",
        f"Saving library to: {absolute}",
        RULE,
        r"Searching 1 path for library \\server\share\libx.so...",
        r"Skipping library '\\server\share\libx.so' with UNC path",
        "Library not found.",
        RULE,
    ]
    assert f"  [{absolute}] -> [{absolute}] (previously imported)" in lines
    assert [(one.folder, one.name) for one in loaded] == [((*folder.parts[1:], "lib"), "libc.so.6")]


def test_an_absolute_name_found_on_a_search_path_is_not_looked_for_where_it_says(
    tmp_path: Path,
) -> None:
    # Only where no search path has it, even one of the wrong architecture.
    folder = shelf(tmp_path, {"lib/libc.so.6": STATIC})
    absolute = str(folder / "lib" / "libc.so.6")
    other = shelf(tmp_path / "other", {absolute.lstrip("/"): ARM})
    lines, loaded = direct(tmp_path, STATIC, [absolute], Settings(load=True, paths=[str(other)]))
    assert lines[:3] == [
        f"Searching 1 path for library {absolute}...",
        f"Skipping library which is the wrong architecture: {other / absolute.lstrip('/')}",
        RULE,
    ]
    assert loaded == []


def test_a_name_is_looked_for_without_the_blanks_around_it(tmp_path: Path) -> None:
    folder = shelf(tmp_path, {"libc.so.6": STATIC})
    settings = Settings(load=True, paths=[str(folder)])
    lines, _ = direct(tmp_path, STATIC, [" libc.so.6\t"], settings)
    assert lines[:4] == [
        "Searching 1 path for library libc.so.6...",
        f"Loading {folder / 'libc.so.6'}...",
        "Saving library to: /libc.so.6",
        RULE,
    ]


def test_of_names_that_differ_in_case_the_first_in_order_is_taken(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Whatever order the folder lists them in, as Ghidra sorts them.
    folder = shelf(tmp_path, {"kernel32.dll": DLL, "Kernel32.dll": DLL})
    listed = Path.iterdir
    monkeypatch.setattr(Path, "iterdir", lambda self: iter(sorted(listed(self), reverse=True)))
    assert headless(tmp_path, "-import", WINFS, *LOAD, "-librarySearchPaths", folder) == 0
    assert f"Loading {folder / 'Kernel32.dll'}..." in said(capsys)


def test_what_was_linked_is_kept_when_the_analysis_after_it_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(self: Scheduler, limit: int | None = None, stop: object = None) -> int:
        # As the scheduler does when an analyzer fails: what is not committed is undone.
        self.analysis.program.rollback()
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(Scheduler, "run", fails)
    folder = shelf(tmp_path, {"libc.so.6": STATIC})
    words = ["-import", str(BASIC), *LOAD, "-librarySearchPaths", str(folder)]
    assert main(["headless", str(tmp_path), "p", *words]) == 1
    assert f"analysis: {BASIC.absolute()}: disk I/O error" in capsys.readouterr().err
    with ProgramDB(tmp_path / "p" / "basic.O2.ouro") as program:
        assert program.libraries() == [("libc.so.6", "/libc.so.6")]


@pytest.mark.parametrize(
    ("words", "named"),
    [
        (("-loader-loadLibraries", "yes"), "-loader-loadLibraries takes true or false, not yes"),
        (("-loader-loadLibraries", "TRUE"), "-loader-loadLibraries takes true or false, not TRUE"),
        (("-loader-libraryLoadDepth", "deep"), "-loader-libraryLoadDepth takes a number, not deep"),
        (("-loader-libraryLoadDepth", "08"), "-loader-libraryLoadDepth takes a number, not 08"),
        (
            ("-loader-libraryDestinationFolder", "libs"),
            "-loader-libraryDestinationFolder takes a folder of the project from its top,"
            " such as /libraries, not libs",
        ),
        (("-loader-projectLibrarySearchFolder", "/../out"), "not /../out"),
        (("-loader-loadOnlyLibraries", "true"), "ouro loads a program's libraries as it imports"),
        (
            ("-loader", "BinaryLoader", "-processor", "x86:LE:64:default", *LOAD),
            "no loadLibraries: the raw loader reads no libraries",
        ),
    ],
)
def test_library_options_are_checked(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], words: tuple[str, ...], named: str
) -> None:
    assert headless(tmp_path, "-import", BASIC, *words) == 1
    assert named in capsys.readouterr().err
    assert not list(tmp_path.rglob("*.ouro"))


def test_the_usual_search_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("LD_LIBRARY_PATH", os.pathsep.join(["/opt/a", "", "/lib"]))
    assert default_paths() == [
        ".",
        "/bin",
        "/lib",
        "/lib64",
        "/lib/x86_64-linux-gnu",
        "/lib/aarch64-linux-gnu",
        "/usr/bin",
        "/usr/lib",
        "/usr/X11R6/bin",
        "/usr/X11R6/lib",
        "/opt/a",
        "/usr/lib64",
    ]
    monkeypatch.setattr(sys, "platform", "openbsd7")
    assert default_paths() == [
        ".",
        "/usr/lib",
        "/usr/X11R6/lib",
        "/usr/local/lib",
        "/opt/a",
        "/lib",
    ]
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("DYLD_LIBRARY_PATH", "/opt/d")
    caches = [
        f"{root}/System/Library/dyld/dyld_shared_cache_{arch}"
        for root in ("", "/System/Cryptexes/OS")
        for arch in ("arm64e", "x86_64", "x86_64h")
    ]
    assert default_paths() == [".", *caches, "/opt/d"]
    monkeypatch.setattr(sys, "platform", "win32")
    windows = tmp_path / "Windows"
    monkeypatch.setenv("SYSTEMROOT", str(windows))
    monkeypatch.setenv("PATH", "/opt/w")
    assert default_paths() == [".", str(windows / "system32"), str(windows), "/opt/w"]
    (windows / "SysWOW64").mkdir(parents=True)
    assert default_paths()[:2] == [".", str(windows / "SysWOW64")]

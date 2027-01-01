import shutil
import sqlite3
import struct
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest

from ouroboros.analysis import superset
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.core.events import FUNCTION_CREATED
from ouroboros.core.io import BinaryBuffer
from ouroboros.db.program import LIBRARY, ProgramDB
from ouroboros.db.schema import VERSION, SchemaError
from ouroboros.loaders.common import LoaderError, load_binary, open_project
from ouroboros.loaders.elf import (
    SHF_ALLOC,
    SHF_TLS,
    SHF_WRITE,
    SHT_NOBITS,
    Elf,
    Section,
    _note_thread_data,
    is_cold,
)
from ouroboros.loaders.pe import PeLoader

CORPUS = Path(__file__).resolve().parents[1] / "corpus"


def test_program_file_is_versioned_and_reopens(tmp_path: Path) -> None:
    path = tmp_path / "p.ouro"
    with ProgramDB(path) as program:
        program.add_symbol(0x10, "a", "label")
        assert program.execute("PRAGMA page_size").fetchone() == (1024,)
        assert program.execute("PRAGMA journal_mode").fetchone() == ("wal",)
        # A commit goes to the log, and the log waits for the disk when it is folded in.
        assert program.execute("PRAGMA synchronous").fetchone() == (1,)
    with ProgramDB(path) as program:
        assert program.execute("PRAGMA user_version").fetchone() == (VERSION,)
        assert [symbol.name for symbol in program.symbols_at(0x10)] == ["a"]
    db = sqlite3.connect(path)
    db.execute(f"PRAGMA user_version = {VERSION + 1}")
    db.close()
    with pytest.raises(SchemaError):
        ProgramDB(path)


class Said(sqlite3.Connection):
    """A connection that keeps what it was told, in order."""

    def __init__(self, *args: object, **kwargs: object) -> None:
        super().__init__(*args, **kwargs)  # type: ignore[arg-type]
        self.said: list[str] = []

    def execute(self, sql: str, parameters: object = (), /) -> sqlite3.Cursor:
        self.said.append(sql)
        return super().execute(sql, parameters)  # type: ignore[arg-type]

    def executescript(self, script: str, /) -> sqlite3.Cursor:
        self.said.append(script)
        return super().executescript(script)


def test_only_the_log_of_an_empty_file_is_begun_without_waiting_for_the_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sqlite3, "connect", partial(sqlite3.connect, factory=Said))
    with ProgramDB(tmp_path / "p.ouro", tmp_path / "blob") as program:
        said = program._db.said
        waiting = [index for index, sql in enumerate(said) if "synchronous" in sql]
        assert [said[index] for index in waiting] == [
            "PRAGMA synchronous = NORMAL",
            "PRAGMA synchronous = OFF",
            "PRAGMA synchronous = NORMAL",
        ]
        tables = [index for index, sql in enumerate(said) if sql.startswith("BEGIN;")]
        # The file itself is made waiting for the disk, and only then is its log begun.
        assert waiting[0] < said.index("PRAGMA journal_mode = WAL") < waiting[1] < tables[0]
        # Nothing but the tables is written before the waiting is back.
        assert waiting[2] == tables[-1] + 1 < len(said) - 1
        assert program.execute("PRAGMA synchronous").fetchone() == (1,)
    # A file that was left with its first page and no tables is not empty, and its log
    # may hold what an earlier try wrote.
    begun = tmp_path / "begun.ouro"
    earlier = sqlite3.connect(begun)
    earlier.execute("PRAGMA journal_mode = WAL")
    earlier.close()
    with ProgramDB(begun) as program:
        said = program._db.said
        assert any(sql.startswith("BEGIN;") for sql in said)
        assert not any("OFF" in sql for sql in said)


def test_memory_reads_file_bytes_zero_fill_and_patches(tmp_path: Path) -> None:
    binary = tmp_path / "blob"
    binary.write_bytes(bytes(range(64)))
    with ProgramDB(tmp_path / "p.ouro", binary) as program:
        program.add_segment("data", 0x1000, 32, 16, 8)
        assert program.read(0x1000, 12) == bytes(range(16, 24)) + bytes(4)
        assert program.read(0x101C, 99) == bytes(4), "a read stops at the end of the segment"
        assert program.read(0x2000, 4) == b""
        program.add_patch(0x1002, b"\xaa\xbb\xcc\xdd")
        assert program.read(0x1000, 8) == bytes([16, 17, 0xAA, 0xBB, 0xCC, 0xDD, 22, 23])
        assert program.read(0x1004, 4) == bytes([0xCC, 0xDD, 22, 23]), "a patch that starts earlier"
        assert program.read_int(0x1002, 4) == 0xDDCCBBAA
        program.add_patch(0x1010, bytes(range(0xF0, 0x100)))
        assert program.read(0x101F, 4) == b"\xff", "the furthest back a patch can start"
        program.add_segment("more", 0x2000, 32, 0, 32)
        program.add_patch(0x2007, b"\x77")
        assert program.read(0x2000, 8)[-1] == 0x77, "a patch that starts at the last byte read"


def test_how_far_memory_may_hold_something(tmp_path: Path) -> None:
    binary = tmp_path / "blob"
    binary.write_bytes(bytes(range(64)))
    with ProgramDB(tmp_path / "p.ouro", binary) as program:
        program.add_segment("data", 0x1000, 1 << 40, 16, 8)
        assert program.filled(0x1000, 1 << 40) == 8, "what the file has"
        assert program.filled(0x1002, 4) == 4, "no more than is asked for"
        assert program.filled(0x1100, 16) == program.filled(0x5, 16) == 0
        program.add_patch(0x1102, b"\xaa\xbb")
        assert program.filled(0x1000, 0x102) == 8, "a patch after it"
        assert program.filled(0x1000, 1 << 40) == 0x104
        program.add_import(0x1200, "puts")
        assert program.filled(0x1100, 0x101) == 0x101
        assert program.filled(0x1201, 16) == 0


def test_a_run_of_bytes_stands_for_every_read_inside_it(tmp_path: Path) -> None:
    binary = tmp_path / "blob"
    binary.write_bytes(bytes(range(64)))

    def stands(program: ProgramDB, start: int, stop: int, more: int) -> bytes:
        run = program.read_run(start, stop, more)
        assert run is not None
        for address in range(start, stop):
            assert program.read(address, more) == run[address - start :][:more], hex(address)
        return run

    with ProgramDB(tmp_path / "p.ouro", binary) as program:
        program.add_segment("code", 0x1000, 32, 16, 24)
        program.add_segment("data", 0x1020, 16, 40, 16)
        whole = bytes(range(20, 40)) + bytes(8)
        assert stands(program, 0x1004, 0x1010, 16) == program.read(0x1004, 28) == whole
        assert stands(program, 0x1018, 0x1020, 16) == bytes(8), "short where the segment ends"
        # Patches and bytes the program unpacked show in it, wherever they start.
        program.add_patch(0x1002, b"\xaa\xbb\xcc\xdd")
        program.add_patch(0x100E, bytes(range(0xE0, 0xF0)))
        program.add_recovered(0x1008, b"\x11" * 20, 0, 0)
        run = stands(program, 0x1004, 0x1010, 16)
        assert (run[:2], run[4:10], run[10:12]) == (b"\xcc\xdd", b"\x11" * 6, b"\xe0\xe1")
        # No run where the addresses are not all in one segment, or there are none.
        assert program.read_run(0x1010, 0x1021, 16) is None
        assert program.read_run(0x0FFF, 0x1004, 16) is None
        assert program.read_run(0x3000, 0x3004, 16) is None
        assert program.read_run(0x1008, 0x1008, 16) is None
        assert program.read_run(0x1008, 0x1004, 16) is None
    with ProgramDB(tmp_path / "q.ouro", binary) as program:
        program.add_segment("code", 0x1000, 32, 16, 24)
        # A patch longer than a read looks back for: a read that starts near its head
        # sees it, and one that starts well inside it does not.
        program.add_patch(0x1000, b"\xcc" * 30)
        assert program.read(0x1004, 4) == b"\xcc" * 4
        assert program.read(0x1014, 4) == bytes(range(36, 40))
        assert program.read_run(0x1004, 0x1018, 4) is None
        assert program.read_run(0x1000, 0x1018, 4) is None, "a patch that starts with the run"
        # The reads from sixteen bytes in on agree with each other, so they have a run.
        assert stands(program, 0x1010, 0x1018, 4) == bytes(range(32, 40)) + bytes(4)


def test_a_segment_is_found_at_every_edge_asked_in_any_order(tmp_path: Path) -> None:
    """`segment_at` keeps the segment or the gap it found last. Asked at every edge, up and
    then down, it answers as the last segment to start at or before the address does."""
    with ProgramDB(tmp_path / "p.ouro") as program:
        for name, start, size in (("a", 0x1000, 32), ("b", 0x1020, 32), ("c", 0x2000, 64)):
            program.add_segment(name, start, size, 0, 0)
        program.add_segment("inside c", 0x2010, 16, 0, 0)
        segments = program.segments()
        edges = sorted({e + step for s in segments for e in (s.start, s.stop) for step in (-1, 0)})
        for address in [*edges, *reversed(edges)]:
            before = [segment for segment in segments if segment.start <= address]
            wanted = before[-1].name if before and address < before[-1].stop else None
            assert getattr(program.segment_at(address), "name", None) == wanted, hex(address)
        assert program.segment_at(0x1040) is None
        program.add_segment("late", 0x1040, 16, 0, 0)
        assert getattr(program.segment_at(0x1040), "name", None) == "late", "the gap is gone"


def test_functions_publish_events_and_take_symbol_names(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "p.ouro") as program:
        seen: list[tuple[int, str]] = []
        program.events.subscribe(FUNCTION_CREATED, lambda entry, name: seen.append((entry, name)))
        program.add_symbol(0x40, "main", "function")
        assert program.add_function(0x40) and not program.add_function(0x40)
        assert program.add_function(0x80)
        assert seen == [(0x40, "main"), (0x80, "FUN_00000080")]
        program.set_function(0x80, noreturn=True)
        function = program.function_at(0x80)
        assert function is not None and function.noreturn
        program.add_xref(0x44, 0x80, "call")
        assert [x.source for x in program.xrefs_to(0x80)] == [0x44]
        program.store_output(0x40, "c", "int main(void) {}\n")
        assert program.output(0x40, "c") == "int main(void) {}\n"


def load(tmp_path: Path, name: str, **options: str | int) -> ProgramDB:
    return load_binary(CORPUS / name, tmp_path / "p.ouro", options=options or None)


def test_a_marker_the_assembler_left_names_nothing(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "p.ouro") as program:
        program.add_symbol(0x10, "$d", "label")
        program.add_symbol(0x20, "$d", "label")
        program.add_symbol(0x20, "table", "object")
        assert [program.name_at(address) for address in (0x10, 0x20)] == [None, "table"]


def test_elf_loader(tmp_path: Path) -> None:
    with load(tmp_path, "elf-x86_64/data.O0") as program:
        assert program.meta("loader") == "elf"
        assert program.meta("language") == "x86:LE:64:default"
        assert program.meta("base") == 0x100000, "a position independent file gets a base"
        text = next(s for s in program.segments() if s.name == ".text")
        assert text.executable and not text.writable
        bss = next(s for s in program.segments() if s.name == ".bss")
        assert bss.file_size == 0 and program.read(bss.start, 4) == bytes(4)
        assert {name for _, name, _ in program.imports()} >= {"printf", "strlen"}
        main = program.symbol_named("main")
        assert main is not None and main.kind == "function"
        assert (main.address, "main") in set(program.entries())
        # The first point's name is a pointer that only exists after relocation.
        points = program.symbol_named("points")
        assert points is not None
        pointer = program.read_int(points.address + 8, 8)
        assert pointer is not None and program.read(pointer, 2) == b"a\0"


def test_a_librarys_variable_is_told_from_the_programs_own(tmp_path: Path) -> None:
    with load(tmp_path, "lang-elf-x86_64/shapes.cpp.O1") as program:
        copied = {symbol.name for symbol in program.symbols() if symbol.source == LIBRARY}
    assert copied == {"_ZTISt12out_of_range"}


def test_a_part_the_compiler_moved_away_is_no_function(tmp_path: Path) -> None:
    with load_binary(CORPUS / "elf-x86_64" / "basic.static", tmp_path / "static.ouro") as program:
        begun = dict(program.entries())
        names = {name: at for at, name in program.execute("SELECT address, name FROM symbols")}
        assert names["_IO_fputs"] in begun and names["_IO_fputs.cold"] not in begun
    assert all(map(is_cold, ["main.cold", "f.part.0.cold", "f.cold.12"]))
    assert not any(map(is_cold, ["cold", "main.colder", "main.cold.x", "main"]))


def test_where_an_elf_file_keeps_what_each_thread_starts_with(tmp_path: Path) -> None:
    own = SHF_ALLOC | SHF_WRITE | SHF_TLS
    data = Section(".tdata", 1, own, 0x3D94, 0x2D94, 12, 0, 0, 4)
    # What starts as zero takes no room, so what follows has the same address.
    zeros = Section(".tbss", SHT_NOBITS, own, 0x3DA0, 0x2DA0, 8, 0, 0, 8)
    after = Section(".init_array", 14, SHF_ALLOC | SHF_WRITE, 0x3DA0, 0x2DA0, 8, 0, 8, 16)
    names = [f"tls_{name}" for name in ("start", "held", "size", "align")]
    with ProgramDB(tmp_path / "p.ouro") as program:
        for sections, noted in (
            ([after], [None] * 4),
            ([after, zeros, data], [0x103D94, 12, 20, 8]),
            ([data, zeros, after], [0x103D94, 12, 20, 8]),
            ([zeros, after], [0x103DA0, 0, 8, 8]),
        ):
            _note_thread_data(program, sections, 0x100000)
            assert [program.meta(name) for name in names] == noted


def test_pe_loader(tmp_path: Path) -> None:
    with load(tmp_path, "pe-x86_64/data.O1.exe") as program:
        assert (program.meta("loader"), program.meta("os")) == ("pe", "windows")
        assert program.meta("compiler") == "windows"
        assert program.meta("base") == 0x140000000
        imports = {name: library for _, name, library in program.imports()}
        assert imports["Sleep"].lower() == "kernel32.dll"
        assert "strlen" in imports
        main = program.symbol_named("main")
        assert main is not None and program.segment_at(main.address).name == ".text"  # type: ignore[union-attr]
        unnamed = [address for address, name in program.entries() if not name]
        assert len(unnamed) > 10, "the exception table lists function starts"


@pytest.mark.parametrize(
    ("name", "language"),
    [("macho-x86_64/data.O1", "x86:LE:64:default"), ("macho-arm64/data.O1", "AARCH64:LE:64:v8A")],
)
def test_macho_loader(tmp_path: Path, name: str, language: str) -> None:
    with load(tmp_path, name) as program:
        assert (program.meta("loader"), program.meta("language")) == ("macho", language)
        assert {name for _, name, _ in program.imports()} >= {"printf", "strlen"}
        entry = program.meta("entry")
        assert program.segment_at(entry).name == "__TEXT.__text"  # type: ignore[union-attr]
        stub = program.symbol_named("printf")
        assert stub is not None and program.segment_at(stub.address).name == "__TEXT.__stubs"  # type: ignore[union-attr]
        assert program.symbol_named("add") is not None, "the leading underscore is dropped"


def test_a_damaged_count_of_commands_ends_where_they_do(tmp_path: Path) -> None:
    damaged = bytearray((CORPUS / "macho-x86_64/data.O1").read_bytes())
    damaged[16:20] = b"\xff" * 4
    (tmp_path / "damaged").write_bytes(damaged)
    with (
        load(tmp_path, "macho-x86_64/data.O1") as whole,
        load_binary(tmp_path / "damaged", tmp_path / "damaged.ouro") as program,
    ):
        assert program.segments() == whole.segments()
        assert program.meta("entry") == whole.meta("entry")


@pytest.mark.parametrize(
    "name",
    ["elf-x86_64/data.O0", "elf-aarch64/data.O1", "pe-x86_64/data.O1.exe", "macho-arm64/data.O1"],
)
def test_a_program_that_was_cut_off_is_read_or_refused(name: str, tmp_path: Path) -> None:
    whole = (CORPUS / name).read_bytes()
    refused = set()
    for size in (4, 20, 70, 200, 600, 1200, len(whole) // 2, len(whole) - 40):
        (tmp_path / "cut").write_bytes(whole[:size])
        try:
            load_binary(tmp_path / "cut", tmp_path / f"{size}.ouro").close()
        except LoaderError:
            refused.add(size)
            assert not (tmp_path / f"{size}.ouro").exists()
    assert refused >= {4, 20, 70}


def changed(tmp_path: Path, name: str, field: int, value: int) -> Path:
    """The file `data.O0` with another number in the header of its section `name`, where
    that has the field."""
    held = bytearray((CORPUS / "elf-x86_64/data.O0").read_bytes())
    with BinaryBuffer(CORPUS / "elf-x86_64/data.O0") as buf:
        index = [section.name for section in Elf(buf).sections].index(name)
    (start,) = struct.unpack_from("<Q", held, 40)
    struct.pack_into("<Q", held, start + 64 * index + field, value)
    (tmp_path / "changed").write_bytes(held)
    return tmp_path / "changed"


def test_an_address_that_no_program_has_is_an_error_of_the_file(tmp_path: Path) -> None:
    with pytest.raises(LoaderError, match="damaged"):
        load_binary(changed(tmp_path, ".data", 16, 1 << 63), tmp_path / "p.ouro")


@pytest.mark.parametrize("name", [".plt", ".init_array"])
def test_a_section_has_no_more_entries_than_the_file_has_bytes(name: str, tmp_path: Path) -> None:
    file = changed(tmp_path, name, 32, 1 << 22)
    reads = []
    with pytest.MonkeyPatch.context() as patch:
        whole = ProgramDB.read_int
        patch.setattr(
            ProgramDB, "read_int", lambda *given, **more: reads.append(1) or whole(*given, **more)
        )
        program = load_binary(file, tmp_path / "p.ouro")
    with program:
        assert len(list(program.entries())) + len(reads) < file.stat().st_size // 4


def program_of(tmp_path: Path, *parts: tuple[int, int]) -> Path:
    """A small program of parts that each are the whole file, and a terabyte in memory. Of
    each: what may be done with it, and how many bytes of it the file says that it has."""
    numbers = (2, 62, 1, 0x400040, 64, 0, 0, 64, 56, len(parts), 64, 0, 0)
    held = b"\x7fELF\2\1\1" + bytes(9) + struct.pack("<HHIQQQIHHHHHH", *numbers)
    for index, (rights, says) in enumerate(parts):
        address = 0x400000 + (index << 40)
        held += struct.pack("<IIQQQQQQ", 1, rights, 0, address, 0, says, 1 << 40, 1)
    (tmp_path / "small").write_bytes(held)
    return tmp_path / "small"


@pytest.mark.parametrize("rights", [5, 6], ids=["code", "data"])
@pytest.mark.parametrize("says", [1 << 40, 120], ids=["damaged", "zeros after it"])
def test_what_only_memory_has_is_not_looked_through(
    rights: int, says: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = ProgramDB.read

    def near(program: ProgramDB, address: int, size: int) -> bytes:
        assert address + size < 0x400100, "nothing is there"
        return read(program, address, size)

    with load_binary(program_of(tmp_path, (rights, says)), tmp_path / "p.ouro") as program:
        (segment,) = program.segments()
        assert (segment.size, segment.file_size) == (1 << 40, 120)
        assert program.read(segment.stop - 4, 8) == bytes(4), "memory is as large as it says"
        monkeypatch.setattr(ProgramDB, "read", near)
        analysis = Analysis(program)
        Scheduler(analysis).run()
        superset.run(analysis, say=lambda _: None)


def test_a_program_of_the_same_bytes_again_and_again_is_refused(tmp_path: Path) -> None:
    few = program_of(tmp_path, *[(6, 1 << 40)] * 20)
    load_binary(few, tmp_path / "few.ouro").close()
    many = program_of(tmp_path, *[(6, 1 << 40)] * 200)
    with pytest.raises(LoaderError, match="again and again"):
        load_binary(many, tmp_path / "many.ouro")


def test_a_file_that_says_the_same_again_and_again_is_refused(tmp_path: Path) -> None:
    held = bytearray((CORPUS / "elf-x86_64/data.O0").read_bytes())
    with BinaryBuffer(CORPUS / "elf-x86_64/data.O0") as buf:
        index = [section.name for section in Elf(buf).sections].index(".symtab")
    # 65,535 headers of sections with no length, and so all of them that of the symbols.
    (start,) = struct.unpack_from("<Q", held, 40)
    struct.pack_into("<Q", held, 40, start + 64 * index)
    struct.pack_into("<HHH", held, 58, 0, 0xFFFF, 0)
    (tmp_path / "again").write_bytes(held)
    with pytest.raises(LoaderError, match="again and again"):
        load_binary(tmp_path / "again", tmp_path / "p.ouro")


@pytest.mark.parametrize(
    "table", [partial(PeLoader()._exports, size=40), partial(PeLoader()._unwind, size=1 << 20)]
)
def test_a_windows_table_is_no_longer_than_the_file(
    table: Callable[..., None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "small").write_bytes(bytes(600))
    with ProgramDB(tmp_path / "p.ouro", tmp_path / "small") as program:
        asked = []
        # Each number that the program holds is 65,536.
        monkeypatch.setattr(
            ProgramDB, "read", lambda _, at, size: asked.append(at) or (b"\0\0\1\0" * 128)[:size]
        )
        monkeypatch.setattr(ProgramDB, "add_entry", lambda *_: None)
        table(program, base=0, rva=0x1000)
    assert len(asked) < 5000


def test_patches_are_kept_in_order_as_they_come(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "p.ouro") as program:
        program.add_segment("ram", 0, 4096, 0, 0)
        said: list[str] = []
        assert program.read(0, 8) == bytes(8)
        program._db.set_trace_callback(said.append)
        for turn in range(200):
            at = turn * 1999 % 4088
            program.add_patch(at, struct.pack("<Q", turn + 1))
            assert program.read(at, 1) == bytes([turn + 1])
        program._db.set_trace_callback(None)
        # To read them all again for each new one takes as long as there are, squared.
        assert not any("SELECT address FROM patches" in one for one in said)
        kept = list(program._starts_of_patches())
        program._forget()
        assert kept == program._starts_of_patches()


def test_aarch64_elf_loader(tmp_path: Path) -> None:
    with load(tmp_path, "elf-aarch64/data.O1") as program:
        assert program.meta("language") == "AARCH64:LE:64:v8A"
        assert program.symbol_named("main") is not None


def test_raw_loader_needs_a_language(tmp_path: Path) -> None:
    with pytest.raises(LoaderError, match="language option"):
        load_binary(CORPUS / "raw-x86_64/blob.bin", tmp_path / "p.ouro", loader="raw")
    assert not (tmp_path / "p.ouro").exists(), "a failed load leaves no project file"
    with load(
        tmp_path, "raw-x86_64/blob.bin", language="x86:LE:64:default", base=0x4000
    ) as program:
        assert program.meta("loader") == "raw", "nothing else recognises the file"
        (segment,) = program.segments()
        assert (segment.start, segment.executable) == (0x4000, True)
        assert list(program.entries()) == [(0x4000, "entry")]


@pytest.mark.parametrize(("name", "loader"), [("blob.hex", "ihex"), ("blob.srec", "srec")])
def test_text_record_files_load_to_the_same_memory_as_the_raw_file(
    name: str, loader: str, tmp_path: Path
) -> None:
    raw = (CORPUS / "raw-x86_64/blob.bin").read_bytes()
    with load(tmp_path, f"raw-x86_64/{name}", language="x86:LE:64:default") as program:
        assert program.meta("loader") == loader, "the format is recognised by its first record"
        (segment,) = program.segments()
        assert (segment.start, segment.size) == (0x4000, len(raw))
        assert program.read(0x4000, len(raw)) == raw
        assert program.read(0x4005, 7) == raw[5:12], "a read may start inside a record"
        assert list(program.entries()) == [(0x4000, "entry")]


def test_a_damaged_record_is_refused(tmp_path: Path) -> None:
    text = (CORPUS / "raw-x86_64/blob.hex").read_text().splitlines()
    text[1] = text[1][:-2] + "00"
    bad = tmp_path / "bad.hex"
    bad.write_text("\n".join(text))
    with pytest.raises(LoaderError, match="line 2: the checksum is wrong"):
        load_binary(bad, tmp_path / "p.ouro", options={"language": "x86:LE:64:default"})


def test_records_in_any_order_and_an_entry_record() -> None:
    from ouroboros.loaders.hexfile import intel_hex, s_record

    hexed = b":020000040001F9\n:02001000BEEF41\n:0400000500010010E6\n:00000001FF\n"
    assert list(intel_hex(BinaryBuffer.from_bytes(hexed))) == [
        (0x10010, b"\xbe\xef"),
        (0x10010, None),
    ]
    srec = b"S1051000BEEF3D\nS9031000EC\n"
    assert list(s_record(BinaryBuffer.from_bytes(srec))) == [(0x1000, b"\xbe\xef"), (0x1000, None)]


def test_a_position_independent_file_takes_the_base_asked_for(tmp_path: Path) -> None:
    with load(tmp_path, "elf-x86_64/basic.O2") as program:
        usual = program.symbol_named("gcd").address - program.meta("base")
        code = program.read(program.symbol_named("gcd").address, 16)
    (tmp_path / "p.ouro").unlink()
    with load(tmp_path, "elf-x86_64/basic.O2", base=0x7F0000000000) as program:
        gcd = program.symbol_named("gcd").address
        assert program.meta("base") == 0x7F0000000000
        assert gcd == 0x7F0000000000 + usual
        assert program.read(gcd, 16) == code


def test_the_command_line_passes_loader_settings(tmp_path: Path, capsys) -> None:
    from ouroboros.__main__ import main

    blob = str(CORPUS / "raw-x86_64/blob.hex")
    project = ["--project", str(tmp_path / "p.ouro")]
    assert main(["analyze", blob, *project, "--language", "x86:LE:64:default"]) == 0
    assert main(["describe", blob, "0x4000", *project]) == 0
    assert "function entry, 0x0 from its entry" in capsys.readouterr().out


def test_a_project_reads_the_program_that_is_named_or_one_beside_it(tmp_path: Path) -> None:
    (tmp_path / "note").write_text("private")
    program = tmp_path / "sent" / "prog"
    program.parent.mkdir()
    shutil.copy(CORPUS / "elf-x86_64" / "basic.O0", program)
    project = program.with_name("prog.ouro")
    with load_binary(program, project) as made:
        made.set_meta("binary", "../note")
    with pytest.raises(LoaderError, match="note, which is not beside it"):
        open_project(project)
    with open_project(program) as opened:
        assert opened.binary_path == program and opened.buffer.read(0, 4) == b"\x7fELF"
    # From then on the project knows, and it goes along when both are moved.
    open_project(project).close()
    moved = program.parent.rename(tmp_path / "moved")
    with pytest.raises(LoaderError, match="not beside it"):
        open_project(moved / "prog.ouro")
    with open_project(moved / "prog") as opened:
        assert opened.binary_path == moved / "prog"
    # One that is kept elsewhere is opened by the name of its program.
    far = (moved / "prog.ouro").rename(tmp_path / "far.ouro")
    with pytest.raises(LoaderError, match="name that file, and the project with --project"):
        open_project(far)
    with open_project(moved / "prog", far) as opened:
        assert opened.buffer.read(0, 4) == b"\x7fELF"


def test_a_program_that_is_a_link_is_the_one_its_project_was_made_for(tmp_path: Path) -> None:
    link = tmp_path / "prog"
    link.symlink_to(CORPUS / "elf-x86_64" / "basic.O0")
    for _ in range(2):  # It is made, and then opened.
        open_project(link).close()
    (tmp_path / "note").write_text("private")
    link.unlink()
    link.symlink_to("note")
    with pytest.raises(LoaderError, match="prog is a link, and not to the file"):
        open_project(link)
    with ProgramDB(tmp_path / "prog.ouro") as made:
        made.set_meta("binary", "note")
    with pytest.raises(LoaderError, match="prog is a link, and not to the file"):
        open_project(link)


def test_existing_project_is_not_overwritten(tmp_path: Path) -> None:
    load(tmp_path, "elf-x86_64/data.O0").close()
    with pytest.raises(FileExistsError):
        load(tmp_path, "elf-x86_64/data.O0")

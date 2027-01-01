"""The exporters (`ouro export`, `api/export.py`): each format
against a golden of a project made by hand, and each on a corpus program, read back."""

from __future__ import annotations

import io
import json
import shlex
import shutil
from dataclasses import replace
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from tests.support import CORPUS, EXPORT_GOLDENS, export_sample, golden_c, golden_export

from ouroboros.__main__ import main
from ouroboros.analysis.session import Analysis
from ouroboros.api.export import (
    TABLES,
    compile_with,
    demangled,
    left_out,
    listing,
    startup,
    write,
)
from ouroboros.codegen.names import Naming
from ouroboros.core.text import Length
from ouroboros.db.program import ProgramDB

BASIC = CORPUS / "elf-x86_64" / "basic.O0"


def exported(project: Path, format: str, **options: Any) -> str:
    with ProgramDB(project) as program:
        analysis = Analysis(program)
        out = io.StringIO()
        try:
            write(analysis, format, out, **options)
        finally:
            analysis.close()
    return out.getvalue()


@pytest.fixture(scope="module")
def basic(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The project file of basic.O0, analysed."""
    target = tmp_path_factory.mktemp("basic") / "basic.O0"
    shutil.copy(BASIC, target)
    assert main(["analyze", str(target)]) == 0
    return target.with_name("basic.O0.ouro")


@pytest.mark.parametrize("format", EXPORT_GOLDENS)
def test_each_format_matches_its_golden(format: str, tmp_path: Path) -> None:
    golden = golden_export(format)
    assert golden.exists(), "see tools/golden/dump_export.py"
    assert exported(export_sample(tmp_path), format) == golden.read_text(encoding="utf-8")


def test_c_is_what_decompile_prints(basic: Path, tmp_path: Path) -> None:
    out = tmp_path / "basic.c"
    assert main(["export", str(basic), "--format", "c", "-o", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == golden_c(BASIC).read_text(encoding="utf-8")


def test_the_listing_shows_each_instruction_once(
    basic: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["export", str(basic), "--format", "ascii"]) == 0
    lines = capsys.readouterr().out.splitlines()
    with ProgramDB(basic) as program:
        for row in program.instructions():
            shown = [line for line in lines if line.startswith(f"    {row.address:08x}  ")]
            assert len(shown) == 1 and f"  {row.text}" in shown[0], row


class Page(HTMLParser):
    """The text of an HTML page, and the places and links it has."""

    def __init__(self) -> None:
        super().__init__()
        self.text: list[str] = []
        self.ids: list[str] = []
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.ids += [str(value) for name, value in attrs if name == "id"]
        self.links += [str(value) for name, value in attrs if name == "href"]

    def handle_data(self, data: str) -> None:
        self.text.append(data)


@pytest.mark.parametrize("which", ["sample", "basic"])
def test_the_html_is_the_listing_with_links(which: str, basic: Path, tmp_path: Path) -> None:
    project = export_sample(tmp_path) if which == "sample" else basic
    page = exported(project, "html")
    parsed = Page()
    parsed.feed(page[page.index("<pre>\n") + len("<pre>\n") : page.index("</pre>")])
    parsed.close()
    assert "".join(parsed.text) == exported(project, "ascii")
    assert len(parsed.ids) == len(set(parsed.ids))
    with ProgramDB(project) as program:
        rows = list(program.instructions())
        places = {f"a{row.address:x}" for row in rows}
        sources = {f"#a{xref.source:x}" for row in rows for xref in program.xrefs_to(row.address)}
    # Every instruction is a place, and a reference from one links to it.
    assert places <= set(parsed.ids)
    assert sources and sources <= set(parsed.links)


def test_the_json_holds_every_row(basic: Path) -> None:
    whole = json.loads(exported(basic, "json"))
    with ProgramDB(basic) as program:
        for table in TABLES:
            count = program.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            assert len(whole[table]) == count, table
        assert whole["meta"]["language"] == program.meta("language")
        entry = whole["functions"][0]["entry"]
        blocks = program.execute("SELECT start, stop FROM blocks WHERE function = ?", (entry,))
        assert sorted(map(tuple, whole["functions"][0]["blocks"])) == sorted(blocks.fetchall())


@pytest.mark.parametrize("which", ["sample", "basic"])
def test_the_sarif_holds_every_finding(which: str, basic: Path, tmp_path: Path) -> None:
    project = export_sample(tmp_path) if which == "sample" else basic
    sarif = json.loads(exported(project, "sarif"))
    assert sarif["version"] == "2.1.0"
    run = sarif["runs"][0]
    results = run["results"]
    found = [
        (
            result["locations"][0]["physicalLocation"]["address"]["absoluteAddress"],
            result["ruleId"],
            result["message"]["text"],
        )
        for result in results
    ]
    with ProgramDB(project) as program:
        assert found == list(program.findings()) and found
    rules = [rule["id"] for rule in run["tool"]["driver"]["rules"]]
    assert sorted(rules) == sorted({kind for _, kind, _ in found})


def unhex(text: str, sizes: list[int] | None = None) -> dict[int, int]:
    """The bytes Intel HEX records hold, by address, each record checked; the size of each
    data record goes into `sizes`."""
    lines = text.splitlines()
    assert lines[-1] == ":00000001FF"
    memory: dict[int, int] = {}
    high = 0
    for line in lines[:-1]:
        body = bytes.fromhex(line.removeprefix(":"))
        assert line.startswith(":") and sum(body) & 0xFF == 0 and body[0] == len(body) - 5
        offset, kind, data = int.from_bytes(body[1:3], "big"), body[3], body[4:-1]
        if kind == 4:
            high = int.from_bytes(data, "big") << 16
            continue
        assert kind == 0 and offset + len(data) <= 0x10000
        if sizes is not None:
            sizes.append(len(data))
        for index, byte in enumerate(data):
            assert memory.setdefault(high + offset + index, byte) == byte
    return memory


@pytest.mark.parametrize("size", [1, 5, 16, 255])
@pytest.mark.parametrize("which", ["sample", "basic"])
def test_intel_hex_holds_the_bytes_of_memory(
    which: str, size: int, basic: Path, tmp_path: Path
) -> None:
    project = export_sample(tmp_path) if which == "sample" else basic
    sizes: list[int] = []
    memory = unhex(exported(project, "ihex", record_size=size), sizes)
    expected: dict[int, int] = {}
    with ProgramDB(project) as program:
        for segment in program.segments():
            data = program.read(segment.start, segment.file_size)
            expected.update(zip(range(segment.start, segment.start + len(data)), data, strict=True))
        longest = max(segment.file_size for segment in program.segments())
    assert memory == expected
    # Records are as long as was asked, where a segment has the bytes for it.
    assert max(sizes) == min(size, longest)
    if which == "sample":
        # The patch is what is written, not the file's byte under it.
        assert memory[0x10000] == 2


def test_intel_hex_refuses_what_it_cannot_hold(tmp_path: Path) -> None:
    project = export_sample(tmp_path)
    for size in (0, 256):
        with pytest.raises(ValueError, match="1 to 255"):
            exported(project, "ihex", record_size=size)
    with ProgramDB(project) as program:
        program.add_segment("top", (1 << 32) - 16, 16, 0, 16)
    # A segment that ends at 4 GiB is held; its last byte is the file's sixteenth.
    assert unhex(exported(project, "ihex"))[(1 << 32) - 1] == 0xCC
    with ProgramDB(project) as program:
        program.add_segment("over", 1 << 32, 16, 0, 16)
    with pytest.raises(ValueError, match="32-bit"):
        exported(project, "ihex")
    # Past 4 GiB the listing gives every address sixteen digits.
    assert "\n; over: 0000000100000000 to 0000000100000010, r--\n" in exported(project, "ascii")
    assert "\n    0000000000001000  55 " in exported(project, "ascii")
    with pytest.raises(ValueError, match="no exporter"):
        exported(project, "xml")


def test_a_script_exports(tmp_path: Path) -> None:
    out = tmp_path / "found.sarif"
    words = ["-import", str(BASIC), "-postScript", "ExportProgram.py", "sarif", str(out)]
    assert main(["headless", str(tmp_path), "p", *words]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["runs"][0]["results"]


def test_the_name_a_language_writes_stands_right_above_its_function() -> None:
    program = SimpleNamespace(meta={"mangled.area": "_ZNK6Square4areaEv"}.get)
    analysis = cast(Any, SimpleNamespace(program=program))
    area = "uint32_t area(void)\n{\n    return area_part_1();\n}\n"
    part = "static uint32_t area_part_1(void)\n{\n    return 1;\n}\n\n"
    pair = "struct pair {\n    uint32_t low;\n};\n\n"
    for name, comment in (("area", "/* Square::area() const */\n"), ("other", "")):
        function = cast(Any, SimpleNamespace(name=name))
        for before in ("", pair, pair + pair, part, pair + part):
            text = demangled(analysis, function, before + area, "c")
            assert text == before + comment + area


def test_no_name_ends_the_comment_it_is_written_in(tmp_path: Path) -> None:
    end = "*/int/*"
    with ProgramDB(tmp_path / "p.ouro") as program:
        for start, name in ((0x1000, ".init"), (0x1200, ".text")):
            program.add_segment(name, start, 0x100, 0, 0, executable=True)
        for entry, name in ((0x1000, "start"), (0x1200, "jump"), (0x1210, "fail"), (0x1220, "f")):
            program.add_function(entry, name + end * (name != "f"))
        program.execute("UPDATE functions SET thunk = ? WHERE entry = ?", ("to" + end, 0x1200))
        program.execute("INSERT INTO decompile_state VALUES (?, '', ?)", (0x1210, "no" + end))
        program.add_library(f"lib{end}.so")
        program.set_meta("mangled.f", f"_Z{len(end) + 1}x{end}v")
        for entry in (0x1000, 0x1220):
            program.store_output(entry, "c", "void f(void)\n{\n}\n")
        analysis = cast(Analysis, SimpleNamespace(program=program))
        text = listing(analysis, "c", thunks=True)
    # The start-up code, the library, where the jump goes, what failed and why, and the
    # readable name.
    assert text.count("* /int/ *") == 6
    assert end not in text and text.count("/*") == text.count("*/") == 5


def test_a_library_is_one_word_of_the_line_that_compiles(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "p.ouro") as program:
        for name in ("libz.so.1", "lib$(date) -o x.so", "libit's.so"):
            program.add_library(name)
        line = compile_with(program, "c").removeprefix("/* Compile with: ").removesuffix(" */\n")
    assert shlex.split(line)[-3:] == ["-lz", "-l$(date) -o x", "-lit's"] and "'-l$(" in line


def test_start_up_code_is_known_by_its_section_its_name_and_the_entry(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "p.ouro") as program:
        for name, start in ((".init", 0x1000), (".plt.sec", 0x1100), (".text", 0x1200)):
            program.add_segment(name, start, 0x100, 0, 0, executable=True)
        program.add_segment(".fini", 0x1300, 0x100, 0, 0, executable=True)
        program.set_meta("entry", 0x1200)
        named = {0x1000: "_init", 0x1200: "entry", 0x1210: "frame_dummy", 0x1220: "work"}
        for entry in (0x1000, 0x1100, 0x1200, 0x1210, 0x1220, 0x1230, 0x1300):
            program.add_function(entry, named.get(entry, "main" if entry == 0x1230 else None))
        texts = {function.entry: "" for function in program.functions()}
        said = left_out(program, texts)
        assert said == [
            "/* Left out as start-up code the C library and the linker add: _init, FUN_00001100,"
            " entry,\n   frame_dummy, FUN_00001300. */\n"
        ]
        assert list(texts) == [0x1220, 0x1230]
        assert left_out(program, texts) == []
        # Where `main` is no function of its own, the entry point is the program's code.
        program.rename_function(0x1230, "go")
        entry = program.function_at(0x1200)
        assert entry is not None and not startup(program, entry)


def test_what_the_entry_point_does_after_its_last_call_is_part_of_it(tmp_path: Path) -> None:
    """The call that starts `main` does not come back, so what stands after it is found as
    a function of its own, unless it has a name or something else goes there too."""
    with ProgramDB(tmp_path / "p.ouro") as program:
        program.add_segment(".text", 0x1200, 0x100, 0, 0, executable=True)
        program.set_meta("entry", 0x1200)
        names = {0x1200: "entry", 0x1220: "main", 0x1240: "_dl_relocate_static_pie"}
        for entry in (0x1200, 0x1208, 0x1220, 0x1230, 0x1240):
            program.add_function(entry, names.get(entry))
        # The function after `main` is no part of the entry point.
        for start, stop in ((0x1200, 0x1208), (0x1220, 0x1230)):
            program.execute("INSERT INTO blocks VALUES (?, ?, ?)", (start, stop, start))
        program.add_xref(0x1208, 0x1208, "data")
        found = {function.entry: function for function in program.functions()}
        starting = [entry for entry, function in found.items() if startup(program, function)]
        assert starting == [0x1200, 0x1208, 0x1240]
        assert not startup(program, replace(found[0x1208], name="stop"))
        program.add_xref(0x1220, 0x1208, "call")
        assert not startup(program, found[0x1208])


def test_the_arithmetic_the_compiler_adds_is_left_out_and_named(tmp_path: Path) -> None:
    helping = [
        "__udivti3", "__umodti3", "__divdi3", "__modsi3", "__multi3", "__ashldi3", "__ashrti3",
        "__lshrti3", "__udivmodti4", "__divmoddi4", "compiler_rt.udivmod.udivmod__func_187",
    ]  # fmt: skip
    kept = ["main", "udivti3", "__divide", "compiler_rt"]
    with ProgramDB(tmp_path / "p.ouro") as program:
        program.add_segment(".init", 0x1000, 0x10, 0, 0, executable=True)
        program.add_segment(".text", 0x1010, 0x100, 0, 0, executable=True)
        for number, name in enumerate(["_init", *helping, *kept]):
            program.add_function(0x1000 + 16 * number, name)
        texts = {function.entry: function.name for function in program.functions()}
        (said,) = left_out(program, texts)
    assert list(texts.values()) == kept
    assert " ".join(said.split()) == (
        "/* Left out as start-up code the C library and the linker add: _init. Left out as code"
        f" the compiler adds to do arithmetic: {', '.join(helping)}. */"
    )


def test_what_a_listing_declares_follows_its_names_and_its_language(tmp_path: Path) -> None:
    with ProgramDB(tmp_path / "p.ouro") as program:
        program.add_segment(".text", 0x1200, 0x100, 0, 0, executable=True)
        for entry, text in (
            (0x1200, "void FUN_00001200(void)\n{\n    other(FUN_00001210());\n}\n"),
            (0x1210, "uint32_t FUN_00001210(void)\n{\n    return 1;\n}\n"),
        ):
            program.add_function(entry)
            program.store_output(entry, "c++", text)
        analysis = cast(Analysis, SimpleNamespace(program=program))
        text = listing(analysis, "c++", naming=Naming({"FUN_00001210": "answer"}))
    assert '\nextern "C" uint64_t other(uint64_t);\nuint32_t answer(void);\n' in text
    assert "other(answer());" in text and "FUN_00001210" not in text


@pytest.mark.parametrize(
    ("emitter", "line"),
    [
        ("c", "gcc -fno-strict-overflow -fno-strict-aliasing FILE.c -lz-1.2 -lm"),
        ("c-high", "gcc -fno-strict-overflow -fno-strict-aliasing FILE.c -lz-1.2 -lm"),
        ("c++", "g++ -fno-strict-overflow -fno-strict-aliasing FILE.cpp -lz-1.2 -lm"),
        ("rust", ""),
    ],
)
def test_a_c_listing_says_how_to_compile_it(tmp_path: Path, emitter: str, line: str) -> None:
    named = ("libz-1.2.so.1", "libm.so.6", "libc.so.6", "ld-linux-x86-64.so.2", "KERNEL32.dll")
    with ProgramDB(tmp_path / "p.ouro") as program:
        for name in named:
            program.add_library(name)
        text = listing(cast(Analysis, SimpleNamespace(program=program)), emitter)
    assert text.splitlines()[:1] == ([f"/* Compile with: {line} */"] if line else [])


@pytest.mark.parametrize("emitter", ["c", "c-high", "c++", "c++-high", "rust"])
def test_start_up_code_is_left_out_of_every_c_listing_unless_asked_for(
    tmp_path: Path, emitter: str
) -> None:
    with ProgramDB(tmp_path / "p.ouro") as program:
        program.add_segment(".init", 0x1000, 0x100, 0, 0, executable=True)
        program.add_segment(".text", 0x1200, 0x100, 0, 0, executable=True)
        program.set_meta("entry", 0x1200)
        for entry, name in ((0x1000, "_init"), (0x1200, "main")):
            program.add_function(entry, name)
            program.store_output(entry, emitter, f"int {name}(void) {{ }}\n")
        analysis = cast(Analysis, SimpleNamespace(program=program))
        said = "/* Left out as start-up code the C library and the linker add: _init. */\n"
        first = "int _init(void) { }\n" if emitter == "rust" else said
        text = listing(analysis, emitter)
        assert text.startswith(first + "\n") and text.endswith("\nint main(void) { }\n")
        assert ("_init(void)" in text) == (emitter == "rust")
        assert listing(analysis, emitter, only="_init") == "int _init(void) { }\n"


@pytest.mark.parametrize(
    ("name", "how"),
    [
        ("elf-x86_64/basic.O0", []),
        ("elf-x86_64/basic.O0", ["--high"]),
        ("bytecode/shapes.pyc", ["--to", "python"]),
    ],
)
def test_a_function_whose_text_has_no_end_says_so(
    name: str, how: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, out = tmp_path / Path(name).name, tmp_path / "out"
    shutil.copy(CORPUS / name, target)
    monkeypatch.setattr(Length, "SPARE", 40)
    assert main(["decompile", str(target), "-o", str(out), *how]) == 0
    assert "gcd: not decompiled: ValueError: its text would be longer than 40 letters" in (
        out.read_text()
    )


def test_all_texts_together_have_an_end(
    basic: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(Length, "SPARE", 100 - 64 * BASIC.stat().st_size)
    assert main(["export", str(basic), "--format", "c"]) == 1
    assert "longer than 100 letters" in capsys.readouterr().err

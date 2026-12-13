"""Programs written in C++ and Rust: their languages found and their names read."""

from __future__ import annotations

import shutil
from pathlib import Path

from tests.support import CORPUS, analysed

from ouroboros.__main__ import main
from ouroboros.abi import mangled
from ouroboros.analysis.languages import SOURCE_LANGUAGE, unique

LANG = CORPUS / "lang-elf-x86_64"


def test_a_mangled_name_gives_a_readable_one_and_a_c_identifier() -> None:
    area = mangled.read("_ZNK6Square4areaEv")
    assert area is not None and area.demangled == "Square::area() const"
    assert mangled.identifier(area) == "Square_area"
    largest = mangled.read("_Z7largestIiET_S0_S0_")
    assert largest is not None and largest.parameters == ("int", "int")
    assert mangled.identifier(largest) == "largest_int"
    gone = mangled.read("_ZN6SquareD0Ev")
    assert gone is not None and mangled.identifier(gone) == "Square_destroy_Square"
    rust = mangled.read("_ZN4core9panicking9panic_fmt17h0123456789abcdefE")
    assert rust is not None and rust.demangled == "core::panicking::panic_fmt"
    windows = mangled.read("?area@Square@@UEBAHXZ")
    assert windows is not None and mangled.identifier(windows) == "Square_area"
    # Names nobody mangled are left alone, whatever they look like.
    for plain in ("main", "printf", "_start", "_Z", "__libc_start_main", ""):
        assert mangled.read(plain) is None, plain


def test_runtime_helpers_that_never_return_are_known_by_name() -> None:
    assert mangled.never_returns("_ZN4core9panicking9panic_fmt17h0123456789abcdefE")
    assert mangled.never_returns("_ZSt9terminatev")
    assert mangled.never_returns("_ZSt20__throw_length_errorPKc")
    assert not mangled.never_returns("_ZNK6Square4areaEv")
    assert not mangled.never_returns("exit")


def test_two_functions_never_share_a_name() -> None:
    taken = {"main"}
    assert [unique("f", taken), unique("f", taken), unique("main", taken)] == ["f", "f_2", "main_2"]


def _languages(analysis) -> list[str]:
    rows = analysis.program.execute(
        "SELECT detail FROM findings WHERE kind = ?", (SOURCE_LANGUAGE,)
    )
    return [detail.split(":")[0] for (detail,) in rows.fetchall()]


def test_a_cxx_program_is_found_and_its_functions_named(tmp_path: Path) -> None:
    binary = shutil.copy(LANG / "shapes.cpp.O1", tmp_path)
    with analysed(tmp_path, Path(binary)) as analysis:
        program = analysis.program
        assert _languages(analysis) == ["C++"] and program.meta("source_language") == "C++"
        names = {function.name for function in program.functions()}
        # Both destructors of a class keep the readable name; the second is numbered.
        assert {"Square_area", "Strip_area", "Square_destroy_Square"} <= names
        assert "Square_destroy_Square_2" in names
        assert not any(name.startswith("_Z") for name in names)
        assert program.meta("mangled.Square_area") == "_ZNK6Square4areaEv"
    out = tmp_path / "shapes.c"
    assert main(["decompile", str(tmp_path / "shapes.cpp.O1"), "-o", str(out)]) == 0
    text = out.read_text()
    assert "/* Square::area() const */\nuint32_t Square_area(uint64_t param_1)" in text
    # A mangled import is called by a name C can read.
    assert "std_out_of_range_out_of_range(" in text and "operator_delete(" in text
    assert "_ZNSt12out_of_rangeC1EPKc(" not in text


def test_a_rust_program_is_found_and_its_panics_do_not_return(tmp_path: Path) -> None:
    binary = shutil.copy(LANG / "shapes.rs.O1", tmp_path)
    with analysed(tmp_path, Path(binary)) as analysis:
        program = analysis.program
        assert _languages(analysis) == ["Rust"]
        names = {function.name for function in program.functions()}
        assert {"shapes_main", "shapes_Square_as_shapes_Shape_area"} <= names
        written = program.meta("mangled.shapes_main")
        assert written is not None and mangled.read(written).demangled == "shapes::main"
        imported = {name for _, name, _ in program.imports()}
        panics = sorted(name for name in imported if mangled.never_returns(name))
        assert panics, "the fixture indexes a slice, so it imports a panic"
    out = tmp_path / "shapes.c"
    assert main(["decompile", str(tmp_path / "shapes.rs.O1"), "-o", str(out)]) == 0
    assert "/* shapes::main */\nuint64_t shapes_main(void)" in out.read_text()


def test_a_c_program_has_no_language_finding(tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / "elf-x86_64" / "basic.O2") as analysis:
        assert _languages(analysis) == []
        assert analysis.program.meta("source_language") is None

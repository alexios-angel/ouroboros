"""Library functions named from their code, and calls written with the library's interface."""

from __future__ import annotations

import importlib.util
from dataclasses import replace
from pathlib import Path

import pytest
from tests.support import CORPUS, analysed

from ouroboros.__main__ import main
from ouroboros.abi import prototypes
from ouroboros.abi.libraries import interfaces
from ouroboros.analysis.fingerprints import (
    LIBRARY_FUNCTION,
    Features,
    clear_winner,
    consistent,
    likeness,
)
from ouroboros.db.program import ProgramDB
from ouroboros.passes.pcode.types import called_as

ROOT = Path(__file__).resolve().parents[2]
STRIPPED = CORPUS / "libs-elf-x86_64" / "packs.O1"
IMPORTING = CORPUS / "libs-elf-x86_64" / "levels.O1"


def _harvest():
    spec = importlib.util.spec_from_file_location("harvest", ROOT / "tools/abi/harvest.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _as_features(name: str) -> Features:
    profile = interfaces().profiles[name]
    return Features(profile.shape, profile.size, profile.operations, profile.constants, ())


def test_a_header_declaration_is_read_into_types_and_names() -> None:
    read = _harvest().declaration
    assert read("extern int deflate(z_streamp strm, int flush)") == {
        "name": "deflate",
        "returns": "int",
        "parameters": [["z_streamp", "strm"], ["int", "flush"]],
        "variadic": False,
    }
    unnamed = read("extern const char * zError(int)")
    assert unnamed is not None
    assert (unnamed["returns"], unnamed["parameters"]) == ("const char *", [["int", ""]])
    variadic = read("extern int gzprintf(gzFile file, const char *format, ...)")
    assert variadic is not None and variadic["variadic"] and len(variadic["parameters"]) == 2
    assert read("extern const char * zlibVersion(void)")["parameters"] == []
    libc = read(
        "extern ssize_t read (int __fd, void *__buf, size_t __nbytes) "
        "__attribute__ ((__access__ (__write_only__, 2, 3)))"
    )
    assert libc is not None and libc["parameters"][1] == ["void *", "buf"]
    assert read("extern int (*signal(int, int (*)(int)))(int)") is None, "not read, not guessed"
    called = read(
        "extern int walk (const char *at, int (*__each) (const char *, ...), void (*) (void))"
    )
    assert called is not None and called["parameters"][1:] == [
        ["int (*)(const char *, ...)", "each"], ["void (*)(void)", ""]
    ]  # fmt: skip


def test_a_function_is_in_the_header_a_program_includes_for_it() -> None:
    """What the C preprocessor says of three files: a public header, a private one it
    includes, and another public one inside the first."""
    harvest = _harvest()
    text = "\n".join((
        '# 1 "/usr/include/time.h" 1 3', "extern int one (void);",
        '# 1 "/usr/include/bits/types.h" 1 3', "extern int two (int);",
        '# 2 "/usr/include/time.h" 2 3', '# 1 "/usr/include/sys/time.h" 1 3',
        'int three (void) __asm__ ("" "__three");', '# 3 "/usr/include/time.h" 2 3',
        "extern int f (int (*[2]) (void));", "struct s { int a; };",
    ))  # fmt: skip
    found = harvest.by_header(text, ["time.h", "sys/time.h"])
    functions, unread = harvest.functions_of(found["time.h"])
    assert (list(functions), unread) == (["one", "two"], 1)
    functions, unread = harvest.functions_of(found["sys/time.h"])
    assert (functions["three"]["symbols"], unread) == (["__three"], 0)


def test_a_variable_a_header_declares_is_read_with_its_type() -> None:
    text = """
        extern FILE *stdin; extern char *tzname[2]; extern const struct in6_addr any;
        extern int table[]; extern long old __attribute__ ((__deprecated__)); int here;
        extern int one, two; extern int f (void)"""
    read = _harvest().variables_of([statement.strip() for statement in text.split(";")])
    assert {name: said["type"] for name, said in read.items()} == {
        "stdin": "FILE *", "tzname": "char *[2]", "any": "const struct in6_addr", "table": "int[]",
        "old": "long",
    }  # fmt: skip
    known = interfaces().variables
    stdin, environ = known["stdin"], known["environ"]
    assert (stdin.type, stdin.headers, stdin.needs) == ("FILE *", ("stdio.h",), "")
    assert (environ.type, environ.headers, environ.needs) == ("char **", ("unistd.h",), "gnu")


def test_a_name_that_two_functions_have_is_that_of_the_one_the_linker_knows_by_it() -> None:
    functions: dict[str, dict[str, object]] = {}
    number = {"returns": "int", "symbols": ["__xpg_f"]}
    for read, symbol in ((number, "g99"), ({"returns": "char *"}, "g23"), (number, "g99")):
        found = {"f": dict(read), "g": {"returns": "int", "symbols": [symbol]}}
        _harvest().keep(functions, found)
    assert functions == {
        "f": {"returns": "char *"}, "__xpg_f": {"returns": "int", "needs": "checked"},
        # One function that goes by a symbol for each edition of the language.
        "g": {"returns": "int", "symbols": ["g23", "g99"]},
    }  # fmt: skip


def test_the_c_library_says_what_a_call_takes_and_which_header_shows_it() -> None:
    libc = interfaces().functions
    read = libc["read"]
    assert (read.library, read.headers, read.needs) == ("libc", ("unistd.h",), "")
    assert (read.takes, read.gives) == (("i4", "p8", "u8"), "i8")
    assert libc["__printf_chk"].needs == "checked" and libc["pipe2"].needs == "gnu"
    assert libc["pthread_create"].declaration == (
        "int pthread_create(pthread_t *newthread, const pthread_attr_t *attr,"
        " void *(*start_routine)(void *), void *arg)"
    )
    # What the project file would keep of such a function of the program's own.
    assert libc["ldexp"].signature == {
        "params": 2, "returns": True, "param_sizes": {"0": 8, "1": 4}, "reals": [0],
        "return_size": 8, "return_signed": False, "returns_real": True,
    }  # fmt: skip
    # A name the linker knows a function by leads to the function.
    assert libc["scanf"].name == "scanf" and libc["__isoc99_scanf"] is libc["scanf"]
    # Two functions go by this name, by how the program that calls it was compiled.
    text, number = libc["strerror_r"], libc["__xpg_strerror_r"]
    assert (text.gives, text.needs, number.gives, number.needs) == ("p8", "gnu", "i4", "checked")


# What is known of functions besides what a header declares: how many arguments are named, which
# of them is a format, and whether what follows is where to store what is read.
KNOWN = {
    "printf": (1, 0, False), "snprintf": (3, 2, False), "__snprintf_chk": (5, 4, False),
    "err": (2, 1, False), "syslog": (2, 1, False), "gzprintf": (2, 1, False),
    "sqlite3_log": (2, 1, False), "sscanf": (2, 1, True), "__isoc23_fscanf": (2, 1, True),
    "__stack_chk_fail": (0, None, False), "GetProcAddress": (2, None, False),
    "vprintf": None, "wprintf": None, "execl": None, "open": None, "strlen": None, "abort": None,
    "no_such_function": None, None: None,
}  # fmt: skip


@pytest.mark.parametrize("name", KNOWN)
def test_a_header_says_which_functions_take_a_format(name: str | None) -> None:
    assert prototypes.known(name) == KNOWN[name]


def test_a_library_is_called_as_its_header_says_and_the_program_as_was_found(
    tmp_path: Path,
) -> None:
    with ProgramDB(tmp_path / "p.ouro") as program:
        for entry, name in enumerate(("fork", "read", "strlen"), start=1):
            program.add_function(entry, name)
        program.set_function(1, thunk=0x100)
        program.set_function(2, signature='{"params": 1}')
        # `read` and `strlen` are the program's own here, though a library has them too.
        assert called_as(program, "fork")["return_size"] == 4
        assert called_as(program, "read") == {"params": 1}
        assert called_as(program, "strlen") == {}
        # One that is only a name, as a system call is, is the library's.
        assert called_as(program, "waitpid")["param_sizes"] == {"0": 4, "1": 8, "2": 4}
        assert called_as(program, "no_such_function") == {}


def test_the_committed_interface_says_what_the_header_says() -> None:
    zlib = interfaces().functions
    assert zlib["deflate"].declaration == "int deflate(z_streamp strm, int flush)"
    assert zlib["deflate"].constants[1].spell(4) == "Z_FINISH"
    assert zlib["compress2"].constants[4].names == {
        -1: "Z_DEFAULT_COMPRESSION",
        0: "Z_NO_COMPRESSION",
        1: "Z_BEST_SPEED",
        9: "Z_BEST_COMPRESSION",
    }
    assert zlib["gzprintf"].variadic and zlib["zlibVersion"].parameters == ()


def test_likeness_is_whole_for_the_same_code_and_falls_as_it_differs() -> None:
    deflate = interfaces().profiles["deflate"]
    same = _as_features("deflate")
    assert likeness(same, deflate) == pytest.approx(1.0)
    other = _as_features("inflate")
    assert likeness(other, deflate) < 0.9
    fewer = {op: count for op, count in list(same.operations.items())[:-3]}
    near = replace(same, operations=fewer, size=sum(fewer.values()))
    assert likeness(other, deflate) < likeness(near, deflate) < 1.0


def test_a_name_needs_a_clear_lead_and_a_profile_that_could_fit() -> None:
    assert clear_winner({"a": 0.95, "b": 0.60}, 0.9) == "a"
    assert clear_winner({"a": 0.95, "b": 0.93}, 0.9) is None, "two profiles too close to call"
    assert clear_winner({"a": 0.80}, 0.9) is None
    assert clear_winner({}, 0.0) is None
    deflate = interfaces().profiles["deflate"]
    same = _as_features("deflate")
    assert consistent(same, deflate, set())
    assert consistent(same, deflate, {deflate.calls[0]})
    assert not consistent(same, deflate, {"printf"}), "it calls something deflate does not"
    assert not consistent(replace(same, size=same.size * 2), deflate, set()), "twice the size"


def test_a_stripped_library_gets_its_names_back(tmp_path: Path) -> None:
    with analysed(tmp_path, STRIPPED) as analysis:
        program = analysis.program
        names = {function.name for function in program.functions()}
        found = dict(
            program.execute(
                "SELECT detail, address FROM findings WHERE kind = ?", (LIBRARY_FUNCTION,)
            ).fetchall()
        )
        leads = {
            program.function_at(address).name
            for detail, address in found.items()
            if detail.startswith("may be")
        }
    wanted = {"deflate", "deflateEnd", "deflate_fast", "longest_match", "fill_window", "build_tree"}
    assert wanted <= names
    exact = "zlib deflate (exact): its code is this build's, operation for operation"
    assert exact in found
    # Too short to tell by its code, it is the one function `deflate` calls
    # that was left without a name.
    assert "adler32" in names
    assert any(detail.startswith("zlib adler32 (deduced)") for detail in found)
    # Likeness with nothing behind it is reported and names nothing.
    assert any(detail.startswith("may be zlib compress2: ") for detail in found)
    assert all(name.startswith("FUN_") for name in leads)
    assert "compress2" not in names


@pytest.mark.parametrize(
    "name",
    ["elf-x86_64/basic.stripped", "crypto-elf-x86_64/digest.O1", "unpack-elf-x86_64/selfdecode.O1"],
)
def test_a_program_without_the_library_gets_no_names_from_it(name: str, tmp_path: Path) -> None:
    with analysed(tmp_path, CORPUS / name) as analysis:
        rows = analysis.program.execute(
            "SELECT detail FROM findings WHERE kind = ?", (LIBRARY_FUNCTION,)
        ).fetchall()
    assert rows == []


def test_calls_of_an_imported_library_are_written_as_its_header_would(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    project = ["--project", str(tmp_path / "p.ouro")]
    assert main(["decompile", str(IMPORTING), *project]) == 0
    text = capsys.readouterr().out
    given = "(Bytef *)param_2, (uLongf *)param_3, (Bytef *)param_1, (uLong)local_1"
    assert f"compress2({given}, Z_BEST_COMPRESSION);" in text
    assert "\n#include <zlib.h>\n" in text
    assert "deflate((z_streamp)param_1, Z_FINISH);" in text
    assert 'deflateInit_((z_streamp)frame_188, Z_BEST_SPEED, "1.3", 112);' in text
    assert "deflateEnd((z_streamp)param_1);" in text


def test_other_libraries_bring_flags_and_typed_options() -> None:
    known = interfaces().functions
    opened = known["sqlite3_open_v2"]
    assert opened.declaration == (
        "int sqlite3_open_v2(const char *filename, sqlite3 **ppDb, int flags, const char *zVfs)"
    )
    flags = opened.constants[2]
    assert flags.spell(6) == "SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE"
    assert flags.spell(1) == "SQLITE_OPEN_READONLY"
    # A bit nobody named leaves the whole number as it is.
    assert flags.spell(1 << 40 | 1) is None
    # A group is tied to a parameter by its type as well as by its name.
    option = known["curl_easy_setopt"]
    assert option.variadic and option.constants[1].spell(10002) == "CURLOPT_URL"
    assert option.constants[1].spell(10002 | 64) is None
    assert known["lzma_code"].constants[1].spell(3) == "LZMA_FINISH"
    assert {"bzip2", "xz", "lz4", "expat", "zlib"} <= {
        profile.library for profile in interfaces().profiles.values()
    }

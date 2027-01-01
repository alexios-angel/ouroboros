"""Java and Python bytecode: the readers, what they share, and how the two machines differ."""

from __future__ import annotations

import dis
import importlib.util
import json
import marshal
import shutil
import struct
import subprocess
from dataclasses import replace
from pathlib import Path
from time import process_time

import pytest
from tests.support import CORPUS

from ouroboros.__main__ import main
from ouroboros.analysis.scheduler import Scheduler
from ouroboros.analysis.session import Analysis
from ouroboros.core.io import BinaryBuffer
from ouroboros.core.registry import registry
from ouroboros.core.text import Length
from ouroboros.loaders import javaclass, pyc
from ouroboros.loaders.bytecode import BASE, READERS, Instruction, Unit, blocks
from ouroboros.loaders.common import LoaderError, load_binary

FIXTURES = CORPUS / "bytecode"
CLASS = FIXTURES / "Shapes.class"
PYC = FIXTURES / "shapes.pyc"

needs_this_python = pytest.mark.skipif(
    PYC.read_bytes()[:4] != importlib.util.MAGIC_NUMBER,
    reason="the fixture was compiled by another Python",
)


def units(frontend: str, path: Path) -> dict[str, tuple[Instruction, ...]]:
    with BinaryBuffer(path) as buf:
        return {unit.name: unit.instructions for unit in READERS[frontend](buf)}


def test_blocks_start_at_targets_and_after_every_jump() -> None:
    code = (
        Instruction(0, 1, "load"),
        Instruction(1, 3, "if 6", "b", True, (6,)),
        Instruction(4, 2, "return", "r", False),
        Instruction(6, 1, "return", "r", False),
    )
    assert list(blocks(code)) == [(0, 4), (4, 6), (6, 7)]
    assert list(blocks(())) == []


@pytest.mark.skipif(shutil.which("javap") is None, reason="needs the Java disassembler")
def test_java_instructions_sit_where_javap_puts_them() -> None:
    ran = subprocess.run(
        ["javap", "-c", "-p", "-cp", str(FIXTURES), "Shapes"], capture_output=True, text=True
    )
    if ran.returncode:
        # The Java machine reserves more address space than a capped shell gives it.
        pytest.skip(f"javap did not run: {ran.stderr.strip()[:80]}")
    printed = ran.stdout
    theirs = []
    for line in printed.splitlines():
        offset, colon, rest = line.strip().partition(": ")
        if colon and offset.isdigit() and rest and not rest[0].isdigit():
            theirs.append((int(offset), rest.split()[0]))
    ours = [
        (one.offset, one.text.split()[0])
        for instructions in units("jvm", CLASS).values()
        for one in instructions
    ]
    assert ours == theirs and len(ours) > 100


def test_a_jar_holds_the_same_methods_as_its_class() -> None:
    assert units("jvm", FIXTURES / "shapes.jar") == units("jvm", CLASS)


def test_java_switches_and_calls() -> None:
    found = units("jvm", CLASS)
    (table,) = [one for one in found["Shapes.classify"] if one.text.startswith("tableswitch")]
    (lookup,) = [one for one in found["Shapes.sparse"] if one.text.startswith("lookupswitch")]
    assert len(table.targets) == 5 and len(lookup.targets) == 4
    assert not table.fallthrough and table.flow == "j"
    assert "Shapes.gcd:(II)I" in [one.calls for one in found["Shapes.main"]]
    assert "zero" in [one.string for one in found["Shapes.classify"]]


def test_wide_comes_before_what_has_a_wide_form_and_nothing_else() -> None:
    def read(code: str) -> list[Instruction]:
        return list(javaclass.decoded(bytes.fromhex(code), javaclass.Pool(), "Owner"))

    load, step, leave = read("c4 15 012c  c4 84 012c ffff  c4 a9 012c")
    assert (load.text, step.text) == ("wide iload 300", "wide iinc 300 -1")
    assert (leave.text, leave.flow, leave.fallthrough) == ("wide ret 300", "r", False)
    # Before a `return`, and before a number that is no instruction's.
    for broken in ("c4 b1 0000", "c4 fe 0000"):
        with pytest.raises(LoaderError):
            read(broken)


def test_a_string_of_a_class_stays_on_its_line_and_can_be_read_back() -> None:
    held = 'say "a\\"\nthen é'
    text = javaclass.Pool([(0, None), (1, held), (8, 1)]).text(2)
    assert text == r'"say \"a\\\"\nthen é"' and json.loads(text) == held


@needs_this_python
def test_the_marshal_reader_agrees_with_pythons_own() -> None:
    data = PYC.read_bytes()
    theirs = marshal.loads(data[16:])
    with BinaryBuffer(PYC) as buf:
        ours = pyc.module_code(buf)
    assert ours.co_code == theirs.co_code and ours.co_names == theirs.co_names
    assert ours.co_varnames == theirs.co_varnames
    assert ours.co_qualname == theirs.co_qualname == "<module>"
    assert [c.co_qualname for c in ours.co_consts if isinstance(c, pyc.Code)] == [
        c.co_qualname for c in theirs.co_consts if hasattr(c, "co_code")
    ]


@needs_this_python
def test_python_units_are_every_function_class_body_and_nested_function() -> None:
    found = units("python", PYC)
    assert list(found)[:3] == ["<module>", "gcd", "classify"]
    assert {"Square.area", "total.<locals>.double", "evens", "later"} <= found.keys()
    # No instruction's text holds where something sat in memory.
    assert not any(" at 0x" in one.text for code in found.values() for one in code)
    assert "gcd" in [one.calls for one in found["<module>"]]


@pytest.mark.parametrize("cut", [3, 9, 40, 200, 700])
def test_a_class_file_cut_short_is_refused(cut: int, tmp_path: Path) -> None:
    broken = tmp_path / "Broken.class"
    broken.write_bytes(CLASS.read_bytes()[:cut] or b"\0")
    with BinaryBuffer(broken) as buf, pytest.raises(LoaderError):
        list(javaclass.units(buf))


@needs_this_python
@pytest.mark.parametrize("cut", [17, 40, 300])
def test_a_compiled_python_file_cut_short_is_refused(cut: int, tmp_path: Path) -> None:
    broken = tmp_path / "broken.pyc"
    broken.write_bytes(PYC.read_bytes()[:cut])
    with BinaryBuffer(broken) as buf, pytest.raises(LoaderError):
        list(pyc.units(buf))


def written(**changed: object) -> bytes:
    """A compiled module of one code object, with some of it as Python would never have it."""
    fields = {
        "argcount": 0, "posonly": 0, "kwonly": 0, "stacksize": 1, "flags": 0, "code": RETURNS,
        "consts": (7,), "names": ("a",), "localsplus": ("v",), "kinds": b"\x20",
        "filename": "x.py", "name": "f", "qualname": "f", "firstlineno": 1, "linetable": b"",
        "exceptiontable": b"",
    }  # fmt: skip
    parts = (
        struct.pack("<i", part) if isinstance(part, int) else marshal.dumps(part)
        for part in (fields | changed).values()
    )
    return importlib.util.MAGIC_NUMBER + bytes(12) + b"c" + b"".join(parts)


def does(*instructions: str | tuple[str, int]) -> bytes:
    """Instructions as bytes: a name, or a name and a number."""
    pairs = [(one, 0) if isinstance(one, str) else one for one in instructions]
    return bytes(part for name, number in pairs for part in (dis.opmap[name], number))


def reads(file: Path) -> bool:
    """Whether a file can be read to its end, and not as an object of Python's own."""
    with BinaryBuffer(file) as buf:
        try:
            return isinstance(pyc.module(buf), pyc.Code) and bool(list(pyc.units(buf)))
        except LoaderError:
            return False


RETURNS = does("LOAD_CONST", "RETURN_VALUE")
BELOW_ZERO = [("EXTENDED_ARG", 255)] * 3


@needs_this_python
@pytest.mark.parametrize(
    ("changed", "is_read"),
    [
        pytest.param({}, True, id="nothing is wrong"),
        pytest.param({"code": RETURNS + b"\x01"}, False, id="half an instruction"),
        pytest.param({"code": does("LOAD_ATTR")}, True, id="an instruction without its room"),
        pytest.param({"code": does(("EXTENDED_ARG", 1))}, True, id="a number without its own"),
        pytest.param({"code": does(("JUMP_FORWARD", 200))}, True, id="a jump out of the code"),
        pytest.param({"code": does(("JUMP_BACKWARD", 200))}, True, id="a jump to before it"),
        pytest.param({"code": does(("LOAD_CONST", 9))}, False, id="no such constant"),
        pytest.param({"code": does(*BELOW_ZERO, ("LOAD_CONST", 9))}, False, id="one below zero"),
        pytest.param({"code": does(("LOAD_NAME", 9))}, False, id="no such name"),
        pytest.param({"code": does(("LOAD_FAST", 9))}, False, id="no such variable"),
        pytest.param({"code": does(*BELOW_ZERO, ("LOAD_FAST", 9))}, False, id="far below zero"),
        pytest.param({"stacksize": -1}, True, id="less than no stack"),
        pytest.param({"stacksize": (1 << 31) - 1}, True, id="a stack that nobody has"),
        pytest.param({"argcount": -1}, False, id="less than no parameter"),
        pytest.param({"argcount": (1 << 31) - 1}, False, id="more parameters than names"),
        pytest.param({"kwonly": -1, "argcount": 1}, False, id="less than none by name"),
        pytest.param({"posonly": 2, "argcount": 1}, False, id="more by place than there are"),
        pytest.param({"argcount": 1, "flags": 4}, False, id="no name for the rest"),
        pytest.param({"kinds": b""}, False, id="variables without a kind"),
        pytest.param({"names": (1,)}, False, id="a number for a name"),
        pytest.param({"linetable": b"\xff"}, True, id="lines cut off"),
        pytest.param({"exceptiontable": b"\xff\xff"}, True, id="handlers cut off"),
    ],
)
def test_nothing_out_of_a_file_is_a_code_object_of_pythons_own(
    changed: dict[str, object], is_read: bool, tmp_path: Path
) -> None:
    # The C of Python trusts those: it reads and writes past the end of a broken one.
    alone = written(**changed)
    within = written().replace(marshal.dumps((7,)), b"(\x01\0\0\0" + alone[16:])
    assert len(within) > len(alone)
    for name, held in (("alone", alone), ("within", within)):
        file = tmp_path / f"{name}.pyc"
        file.write_bytes(held)
        assert reads(file) == is_read
        words = ["decompile", str(file), "--to", "python", "-o", str(tmp_path / "out.py")]
        assert main(words) == (not is_read)


def test_another_pythons_file_is_refused_and_says_why(tmp_path: Path) -> None:
    other = tmp_path / "other.pyc"
    other.write_bytes(struct.pack("<H", 3394) + b"\r\n" + PYC.read_bytes()[4:])
    with BinaryBuffer(other) as buf, pytest.raises(LoaderError, match=r"another Python.*3394"):
        list(pyc.units(buf))


def test_marshalled_data_nested_too_deep_is_refused() -> None:
    with pytest.raises(LoaderError):
        pyc.Marshal(b"(\x01\x00\x00\x00" * 500 + b"N").value()


def test_marshalled_references_are_counted_as_what_they_stand_for() -> None:
    # Each tuple holds the one before it a hundred times.
    first = b"\xe1\x01\x00\x00\x00a"
    tuples = [b"\xa9\x64" + (b"r" + struct.pack("<i", level)) * 100 for level in range(8)]
    with pytest.raises(LoaderError, match="too much"):
        pyc.Marshal(b")\x09" + first + b"".join(tuples)).value()
    assert pyc.Marshal(b")\x02" + first + tuples[0]).value() == ("a", ("a",) * 100)


def test_a_marshalled_number_is_read_at_once() -> None:
    for number in (0, 1 << 15, 7**3000, -(7**3000)):
        assert pyc.Marshal(marshal.dumps(number)).value() == number
    began = process_time()
    pyc.Marshal(b"l" + struct.pack("<i", 500_000) + b"\x01\x00" * 500_000).value()
    assert process_time() - began < 5
    with pytest.raises(LoaderError, match="not one that Python writes"):
        pyc.Marshal(b"l\x01\x00\x00\x00\xff\xff").value()


@needs_this_python
def test_a_constant_is_not_written_out_without_an_end(monkeypatch: pytest.MonkeyPatch) -> None:
    with BinaryBuffer(PYC) as buf:
        whole = pyc.module_code(buf)
    load = bytes([dis.opmap["LOAD_CONST"], 0, dis.opmap["POP_TOP"], 0])
    code = replace(whole, co_code=load * 50, co_consts=("a" * 100,))
    assert len(list(pyc.decoded(code))) == 100
    monkeypatch.setattr(pyc, "LARGEST", 1000)
    with pytest.raises(LoaderError, match="too long"):
        list(pyc.decoded(code))


def test_a_method_is_not_written_out_without_an_end(monkeypatch: pytest.MonkeyPatch) -> None:
    pool = javaclass.Pool([(0, None), (1, "a" * 100), (8, 1)])
    code = bytes([javaclass.NAMES.index("ldc"), 2]) * 50
    assert len(list(javaclass.decoded(code, pool, "A"))) == 50
    monkeypatch.setattr(Length, "SPARE", 1000)
    with pytest.raises(ValueError, match="longer than 1,000 letters"):
        list(javaclass.decoded(code, pool, "A"))


def test_all_that_a_file_of_bytecode_says_has_an_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def says(*letters: int) -> None:
        texts = ((Instruction(0, 1, "a" * count, "r", False),) for count in letters)
        monkeypatch.setitem(READERS, "jvm", lambda _: (Unit("a", "a", b"a", one) for one in texts))
        load_binary(CLASS, tmp_path / f"{letters[0]}.ouro").close()

    monkeypatch.setattr(Length, "SPARE", 0)
    most = 64 * CLASS.stat().st_size
    says(most - 1, 1)
    with pytest.raises(LoaderError, match=f"longer than {most:,} letters"):
        says(most, 1)


def loaded(tmp_path: Path, path: Path) -> Analysis:
    return Analysis(load_binary(path, tmp_path / "p.ouro"))


def test_a_class_file_is_a_whole_project_as_soon_as_it_is_loaded(tmp_path: Path) -> None:
    analysis = loaded(tmp_path, CLASS)
    program = analysis.program
    try:
        assert analysis.frontend == "jvm" and program.meta("loader") == "class"
        named = {function.name: function.entry for function in program.functions()}
        assert named["Shapes.gcd"] == BASE and len(named) == 8
        # The call in main reaches gcd, and a jump stays inside its method.
        callers = {x.source for x in program.xrefs_to(named["Shapes.gcd"]) if x.kind == "call"}
        assert len(callers) == 1 and min(callers) > named["Shapes.main"]
        # Nothing made for machine code runs: there is no processor to ask about.
        scheduler = Scheduler(analysis)
        scheduler.seed()
        assert scheduler.pending() == 0 and not hasattr(analysis, "language")
    finally:
        analysis.close()
        program.close()


def concurrency(tmp_path: Path, path: Path) -> dict[str, set[str]]:
    analysis = loaded(tmp_path, path)
    program = analysis.program
    try:
        names = {function.entry: function.name for function in program.functions()}
        rows = program.execute(
            "SELECT function, detail FROM findings WHERE kind = 'concurrency'"
        ).fetchall()
    finally:
        analysis.close()
        program.close()
    found: dict[str, set[str]] = {}
    for function, detail in rows:
        found.setdefault(names[function], set()).add(detail.split(":")[0].split(" (")[0])
    return found


def test_java_shares_through_monitors_and_threads(tmp_path: Path) -> None:
    assert concurrency(tmp_path, CLASS) == {
        "Shapes.bump": {"synchronized method"},
        "Shapes.read": {"takes an object's monitor", "gives an object's monitor back"},
        "Shapes.main": {"starts a thread"},
    }


@needs_this_python
def test_python_shares_through_threads_generators_and_coroutines(tmp_path: Path) -> None:
    assert concurrency(tmp_path, PYC) == {
        "<module>": {"uses threads"},
        "evens": {"generator"},
        "later": {"coroutine"},
        "total.<locals>.<genexpr>": {"generator"},
    }


def test_each_front_end_says_what_its_machine_is_like() -> None:
    models = {name: registry.get("frontends", name).model for name in ("machine", "jvm", "python")}
    assert len({model.memory for model in models.values()}) == 3
    assert len({model.concurrency for model in models.values()}) == 3
    assert "monitor" in models["jvm"].concurrency and "lock" in models["python"].concurrency
    assert registry.get("frontends", "machine").emitter == "c"
    assert registry.get("frontends", "jvm").emitter == "bytecode"


@pytest.mark.parametrize("path", [CLASS, pytest.param(PYC, marks=needs_this_python)])
def test_the_lifted_function_is_valid_ir_in_its_own_dialect(path: Path, tmp_path: Path) -> None:
    analysis = loaded(tmp_path, path)
    program = analysis.program
    try:
        frontend = registry.get("frontends", analysis.frontend)
        dialect = {"jvm": "jvm", "python": "pybc"}[analysis.frontend]
        for function in program.functions():
            module = frontend.lift(analysis, function.entry)
            module.verify()
            kinds = {op.name for op in module.walk()} - {"builtin.module", "func.func"}
            assert kinds <= {f"{dialect}.instruction", f"{dialect}.flow"}
    finally:
        analysis.close()
        program.close()

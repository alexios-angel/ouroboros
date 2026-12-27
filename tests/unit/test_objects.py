"""Ghidra's objects for scripts (`api/ghidra/objects.py`): a Python script for Ghidra, run
unchanged by `ouro headless`, prints what it prints when Ghidra's PyGhidra runs it."""

from __future__ import annotations

import decimal
import sys
import types
from pathlib import Path

import pytest
from tests.support import (
    DATA_BASE,
    OBJECT_LANGUAGES,
    OBJECT_SCRIPTS,
    equate_sample,
    golden_objects,
    object_options,
)

from ouroboros.__main__ import main
from ouroboros.api.ghidra.addresses import Address, AddressFactory, AddressSpace
from ouroboros.api.ghidra.instructions import Register
from ouroboros.api.java import Object
from ouroboros.api.script import Headless
from ouroboros.api.script import run as run_script
from ouroboros.sleigh.language import Space


@pytest.mark.parametrize("language", OBJECT_LANGUAGES)
@pytest.mark.parametrize("script", sorted(path.name for path in OBJECT_SCRIPTS.glob("*.py")))
def test_a_script_for_ghidra_prints_what_it_prints_under_ghidra(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], script: str, language: str
) -> None:
    sample = tmp_path / "sample.bin"
    sample.write_bytes(equate_sample())
    options = object_options(sample, script, language)
    assert main(["headless", str(tmp_path), "objects", *options]) == 0
    assert capsys.readouterr().out == golden_objects(script, language).read_text()
    # Ghidra's packages were there for the script only.
    assert not [name for name in sys.modules if name.split(".")[0] == "ghidra"]


def run(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    text: str,
    args: tuple[str, ...] = (),
    processor: str = "x86:LE:64:default",
) -> str:
    """What a script of `text` prints, run on the sample loaded as `processor` and given
    `args`."""
    scripts = tmp_path / "scripts"
    scripts.mkdir(exist_ok=True)
    (scripts / "Inline.py").write_text(text)
    sample = tmp_path / "sample.bin"
    sample.write_bytes(equate_sample())
    words = [str(tmp_path), "objects", "-import", str(sample), "-loader", "BinaryLoader"]
    words += ["-loader-baseAddr", hex(DATA_BASE), "-processor", processor]
    words += ["-noanalysis", "-scriptPath", str(scripts), "-postScript", "Inline.py", *args]
    assert main(["headless", *words, "-deleteProject"]) == 0
    return capsys.readouterr().out


def test_the_listing_walks_the_functions_as_ghidra_s_objects(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = (
        "from ghidra.program.model.listing import Function\n"
        "start = toAddr(0x10000)\n"
        "disassemble(start)\n"
        "createFunction(start, 'one')\n"
        "walked = list(currentProgram.getListing().getFunctions(True))\n"
        "print([one.getName() for one in walked], isinstance(walked[0], Function))\n"
    )
    assert run(tmp_path, capsys, text) == "['one'] True\n"


def test_an_instruction_at_the_end_of_the_space_falls_through_to_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = (
        "last = toAddr(0xFFFFFFFF)\n"
        "createMemoryBlock('end', toAddr(0xFFFFFFF0), b'\\x90' * 16, False)\n"
        "disassemble(last)\n"
        "print(getInstructionAt(last), getInstructionAt(last).getFallThrough())\n"
    )
    # The project file keeps addresses as signed 64-bit numbers, so the end of a 32-bit space.
    assert run(tmp_path, capsys, text, ("-processor", "x86:LE:32:default")) == "NOP None\n"


def test_a_script_has_its_arguments_and_its_folder_and_leaves_python_s_as_they_were(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv, path = list(sys.argv), list(sys.path)
    text = "import os, sys\nprint(sys.argv[1:], os.path.basename(sys.path[0]))\n"
    assert run(tmp_path, capsys, text, ("one", "two")) == "['one', 'two'] scripts\n"
    assert sys.argv == argv and sys.path == path


def test_a_script_run_with_no_program_has_none_of_a_program_s_names(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "Bare.py").write_text(
        "print(currentProgram, currentAddress, currentLocation, getState().getCurrentLocation())\n"
    )
    run_script(Headless([tmp_path]), None, "Bare.py")
    assert capsys.readouterr().out == "None None None None\n"


def test_a_package_or_class_ouro_has_not_is_not_found_by_its_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    printed = run(
        tmp_path,
        capsys,
        "for package, name in [('ghidra.app.decompiler', 'DecompInterface'),\n"
        "                      ('ghidra.program.model.address', 'AddressSetView')]:\n"
        "    try:\n"
        "        getattr(__import__(package, fromlist=[name]), name)\n"
        "    except (ImportError, AttributeError) as error:\n"
        "        print(type(error).__name__, error)\n",
    )
    assert printed.splitlines() == [
        "ModuleNotFoundError No module named 'ghidra.app'",
        "AttributeError module 'ghidra.program.model.address' has no attribute 'AddressSetView'",
    ]


def test_a_script_method_is_given_ghidra_objects_and_a_record_reads_through(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # `println` is the script's own method, so the block it is given stays Ghidra's object
    # and prints as Ghidra prints it. A field of `ouro`'s record that Ghidra's object has no
    # getter for still reads, as a script written for the records reads it.
    printed = run(
        tmp_path,
        capsys,
        "block = getMemoryBlock('ram')\n"
        "println(block)\n"
        "print(block.file_offset, block.file_size, block.name)\n",
    )
    size = len(equate_sample())
    assert printed.splitlines() == [
        f"ram({DATA_BASE:08x} - {DATA_BASE + size - 1:08x})",
        f"0 {size} ram",
    ]


def test_a_wrapper_is_copied_without_reading_its_private_names_through(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # `copy` asks a new wrapper for `__setstate__` before it holds a record; reading that
    # name through to the record would ask for the record without end.
    text = "import copy\nblock = getMemoryBlock('ram')\nprint(copy.copy(block) == block)\n"
    assert run(tmp_path, capsys, text) == "True\n"


def test_the_factory_has_one_space_and_the_whole_of_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Ghidra's has its register, stack, constant, unique and `OTHER` spaces as well.
    printed = run(
        tmp_path,
        capsys,
        "factory = currentProgram.getAddressFactory()\n"
        "print(factory.getNumAddressSpaces(), factory.getAddressSet())\n",
    )
    assert printed == "1 [[00000000, ffffffffffffffff]]\n"


def test_the_exception_of_a_refusal_is_found_by_ghidras_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # What `ouro` refuses (a namespace other than the global one) raises Java's own, which a
    # script catches by its name. JPype names the class by its package as well
    # (JavaThroughJPype's golden).
    printed = run(
        tmp_path,
        capsys,
        "from java.lang import UnsupportedOperationException\n"
        "print(UnsupportedOperationException.__name__)\n",
    )
    assert printed == "java.lang.UnsupportedOperationException\n"


def test_a_module_of_a_package_name_there_before_a_script_is_put_back(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    before = types.ModuleType("java")
    monkeypatch.setitem(sys.modules, "java", before)
    run(tmp_path, capsys, "from java.lang import IllegalArgumentException\n")
    assert sys.modules["java"] is before


def test_what_a_script_method_gives_is_ghidra_s_object(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Java's bytes are signed.
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "Inline.properties").write_text("Ask Bytes = 80 01\n")
    printed = run(tmp_path, capsys, "print(list(askBytes('Ask', 'Bytes')))\n")
    assert printed == "[-128, 1]\n"


def test_a_set_given_by_its_keyword_is_taken_as_its_ranges(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    printed = run(
        tmp_path,
        capsys,
        "from ghidra.program.model.address import AddressSet\n"
        "createByte(toAddr(0x10000))\n"
        "clearListing(start=AddressSet(toAddr(0x10000), toAddr(0x10002)))\n"
        "print(getDataAt(toAddr(0x10000)))\n",
    )
    assert printed == "None\n"


def test_a_number_pyghidra_cannot_pass_is_the_address_java_s_long_gives(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # PyGhidra gives every number to `toAddr(int)`, and refuses a wider one with an
    # OverflowError; `ouro` gives the address Java's `toAddr(long)` gives.
    printed = run(tmp_path, capsys, "print(toAddr(0x80000000), toAddr(-0x80000001))\n")
    assert printed == "80000000 ffffffff7fffffff\n"


def test_an_expression_too_wide_to_print_or_to_make_is_said_as_java_says_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Java writes every digit of a value no address can be, past the 4,300 Python's `str`
    # writes, and shifts to 2**31 bits, where `ouro` stops a number at 2**20 with Java's
    # message for a number too wide.
    printed = run(
        tmp_path,
        capsys,
        "from ghidra.program.model.address import AddressOutOfBoundsException\n"
        "from java.lang import ArithmeticException\n"
        "for text in ['1<<4000', '-(1<<4000)', '1<<100000']:\n"
        "    try:\n"
        "        toAddr(text)\n"
        "    except (AddressOutOfBoundsException, ArithmeticException) as error:\n"
        "        print(error.getMessage())\n",
    )
    large, negative, wider = printed.splitlines()
    assert large.startswith("Address out of bounds. Expression evaluated to a value larger than")
    assert negative.startswith("Address out of bounds. Expression evaluated to a negative value")
    said = [decimal.Decimal(line.rsplit(" ", 1)[1]) for line in (large, negative)]
    assert said == [1 << 0x4000, -(1 << 0x4000)]
    assert wider == "BigInteger would overflow supported range"


def test_java_s_identity_hash_is_its_31_low_bits() -> None:
    class Plain(Object):
        def __hash__(self) -> int:
            return 0xFFFFFFFF

    assert Plain().hashCode() == 0x7FFFFFFF


def test_a_space_of_ghidra_s_other_kind_is_memory_that_is_not_loaded() -> None:
    # Every language has one; only p-code could name it.
    other = AddressSpace(Space(1, "OTHER", "other", 8, False))
    assert other.getType() == 7
    assert other.isMemorySpace() and other.isNonLoadedMemorySpace()
    assert not other.isLoadedMemorySpace()
    assert Address(0, other).isNonLoadedMemoryAddress()


def test_two_registers_of_one_name_at_two_places_are_two() -> None:
    # x86's ESP is at 0x20 on x86-64 and at 0x10 on x86-32.
    space = AddressSpace(Space(4, "register", "ram", 4, False))
    assert Register("ESP", Address(0x20, space), 4) != Register("ESP", Address(0x10, space), 4)


def test_the_p_code_of_one_operand_is_refused_by_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    text = (
        "from java.lang import UnsupportedOperationException\n"
        "disassemble(toAddr(0x10000))\n"
        "try:\n"
        "    getInstructionAt(toAddr(0x10000)).getPcode(0)\n"
        "except UnsupportedOperationException:\n"
        "    print('refused')\n"
    )
    assert run(tmp_path, capsys, text) == "refused\n"


def test_a_big_endian_register_at_a_place_ends_where_the_bytes_asked_for_end(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # On big-endian AArch64, w0 is the last 4 bytes of x0: 2 bytes at its start are in no
    # register Ghidra knows by that size, and its last 2 are in w0, which starts 2 before them.
    text = (
        "language = currentProgram.getLanguage()\n"
        "w0 = language.getRegister('w0')\n"
        "for at in (w0.getAddress(), w0.getAddress().add(2)):\n"
        "    found = language.getRegister(at, 2)\n"
        "    print(found, found and found.getAddress())\n"
    )
    printed = run(tmp_path, capsys, text, processor="AARCH64:BE:64:v8A")
    assert printed == "None None\nw0 register:00004004\n"


def test_a_load_from_an_address_named_outright_reads_that_address(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # AArch64's load of a literal: Ghidra lists the address it reads, not the number.
    text = (
        "at = toAddr(0x40000)\n"
        "createMemoryBlock('code', at, bytes.fromhex('1a21f698'), False)\n"
        "disassemble(at)\n"
        "instruction = getInstructionAt(at)\n"
        "print(instruction, instruction.getInputObjects(), instruction.getResultObjects())\n"
    )
    printed = run(tmp_path, capsys, text, processor="AARCH64:LE:64:v8A")
    assert printed == "ldrsw x26,0x2c420 [0002c420] [x26]\n"


def test_two_spaces_are_one_where_ghidra_takes_them_as_one() -> None:
    # Ghidra compares spaces by size and name, so two programs' `ram` of one size meet.
    made = [AddressSpace(Space(3, "ram", "ram", size, False)) for size in (8, 8, 4)]
    ram, again, narrow = made
    assert ram == again and Address(1, ram).equals(Address(1, again))
    assert not Address(1, ram).equals(Address(1, narrow))
    assert not Address(1, ram).hasSameAddressSpace(Address(1, narrow))
    assert not AddressFactory(ram).isValidAddress(Address(1, narrow))

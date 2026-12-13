"""The Rust printer: the same functions the C printer writes, in Rust's spelling."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from tests.support import CORPUS

from ouroboros.__main__ import main
from ouroboros.codegen.c_printer import CSyntax
from ouroboros.codegen.printer import Printer
from ouroboros.codegen.rust_printer import RustSyntax, rust_type

GCD = """pub unsafe extern "C" fn gcd(param_1: u32, param_2: u32) -> u32 {
    let mut local_1: u32 = 0;
    let mut local_2: u32 = 0;
    let mut local_3: u32 = 0;

    local_1 = param_2;
    local_2 = param_1;
    while local_1 != 0 {
        local_3 = local_2 % local_1;
        local_2 = local_1;
        local_1 = local_3;
    }
    return local_2;
}
"""
# The default passes without the one that finds loops and branches.
UNSTRUCTURED = (
    'passes = ["heritage", "double_prec", "mba", "known_bits", "atomics", "system", "types",'
    ' "shared", "merge"]\nemitter = "rust"\n'
)


def printed(folder: Path, function: str, *options: str) -> str:
    binary = folder / "basic.O0"
    if not binary.exists():
        shutil.copy(CORPUS / "elf-x86_64" / "basic.O0", binary)
    out = folder / f"{function}.rs"
    wanted = ["decompile", str(binary), "--function", function, "-o", str(out), *options]
    assert main(wanted) == 0
    return out.read_text()


def test_both_languages_are_spellings_of_one_printer() -> None:
    assert issubclass(CSyntax, Printer) and issubclass(RustSyntax, Printer)
    # Neither leaves a spelling unsaid.
    assert not CSyntax.__abstractmethods__ and not RustSyntax.__abstractmethods__
    assert [rust_type(1), rust_type(8), rust_type(32, True), rust_type(128)] == [
        "bool",
        "u8",
        "i32",
        "u128",
    ]


def test_a_loop_and_a_choice_read_as_rust(tmp_path: Path) -> None:
    assert printed(tmp_path, "gcd", "--emitter", "rust") == GCD
    choice = printed(tmp_path, "classify", "--emitter", "rust")
    assert "match param_1 {" in choice and "        0 => {" in choice and "        _ => {" in choice
    assert "switch" not in choice and "case" not in choice
    counted = printed(tmp_path, "sum_to", "--emitter", "rust")
    # Rust has no three-part `for` and no `++`.
    assert "while local_2 <= param_1 {" in counted and "local_2 += 1;" in counted
    # A number is not a truth in Rust, and a cast is written after its value.
    tested = printed(tmp_path, "collatz", "--emitter", "rust")
    assert "if (((local_1 as u32) & 0x1) as u64) == 0 {" in tested


def test_a_function_that_was_not_structured_is_a_block_machine(tmp_path: Path) -> None:
    settings = tmp_path / "flat.toml"
    settings.write_text(UNSTRUCTURED)
    text = printed(tmp_path, "gcd", "--passes", str(settings))
    assert "goto" not in text
    assert "    let mut block_1: u32 = 0;" in text
    assert "    block_1 = 1;\n    'blocks_1: loop {\n        match block_1 {" in text
    assert "                    block_1 = 4;\n                    continue 'blocks_1;" in text
    assert "            _ => unreachable!()," in text


def test_an_unknown_emitter_is_refused(tmp_path: Path) -> None:
    binary = tmp_path / "basic.O0"
    shutil.copy(CORPUS / "elf-x86_64" / "basic.O0", binary)
    assert main(["decompile", str(binary), "--emitter", "cobol"]) != 0


@pytest.mark.skipif(shutil.which("rustc") is None, reason="needs rustc, a dev tool")
def test_rustc_accepts_what_is_printed(tmp_path: Path) -> None:
    settings = tmp_path / "flat.toml"
    settings.write_text(UNSTRUCTURED)
    machine = printed(tmp_path, "gcd", "--passes", str(settings)).replace("fn gcd", "fn gcd_flat")
    parts = [
        printed(tmp_path, name, "--emitter", "rust") for name in ("gcd", "collatz", "classify")
    ]
    source = tmp_path / "printed.rs"
    source.write_text("#![allow(warnings)]\n" + "\n".join([*parts, machine]))
    asked = ["rustc", "--edition", "2024", "--crate-type", "lib", "--emit", "metadata"]
    done = subprocess.run(
        [*asked, "--out-dir", str(tmp_path / "out"), str(source)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr

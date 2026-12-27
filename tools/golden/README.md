# Golden test data from Ghidra

Ghidra runs here and nowhere else. Its output is committed under
`tests/corpus/golden/`, so the tests never need it.

Pinned version: Ghidra 12.2 (see `src/ouroboros/_specs/VERSION`). Set
`GHIDRA_INSTALL_DIR` to the folder that holds `Ghidra/` and `support/`.

## P-code

```bash
cd tools/golden
JAVA_TOOL_OPTIONS=-Xmx1500m uv run --no-project --python 3.13 \
    --find-links "$GHIDRA_INSTALL_DIR/Ghidra/Features/PyGhidra/pypkg/dist" \
    --with pyghidra==3.2.0 python dump_pcode.py \
    --out-dir ../../tests/corpus/golden/pcode ../../tests/corpus/elf-x86_64/*.O[02]
```

Add `--unique` for a large binary such as `basic.static`: it keeps one
instruction per distinct byte string.

PyGhidra prints `Java slot is null` tracebacks while it starts. They come from
its Swing helpers and do not affect the output.

## SLEIGH

```bash
uv run tools/golden/dump_sleigh.py
```

runs Ghidra's own compiler, `support/sleigh`, on each specification under
`tests/corpus/sleigh/` with the options `tests.support.SLEIGH_CASES` gives it,
and writes what it makes under `tests/corpus/golden/sleigh/`. It runs Java with a
heap of 512 MiB.

`dump_sla_types.py` wrote `src/ouroboros/sleigh/slatypes.py`, the type Ghidra
gives each attribute of a `.sla` file, from the vendored `.sla` files; Ghidra
is not run for it.

## Strings

```bash
uv run tools/golden/dump_strings.py
```

loads `tests.support.strings_sample` raw for each case of
`tests.support.STRING_CASES` in `support/analyzeHeadless`, with no analysis, and
runs `ghidra/DumpStrings.java`, which writes what `findStrings` and
`findPascalStrings` find under `tests/corpus/golden/strings/`. It runs Java with
a heap of 768 MiB.

## Operands

```bash
cd tools/golden
JAVA_TOOL_OPTIONS=-Xmx1500m uv run --no-project --python 3.13 \
    --find-links "$GHIDRA_INSTALL_DIR/Ghidra/Features/PyGhidra/pypkg/dist" \
    --with pyghidra==3.2.0 python dump_operands.py \
    --out-dir ../../tests/corpus/golden/operands ../../tests/corpus/elf-x86_64/basic.O0
```

writes what `Instruction.getOpObjects` gives for each operand of every
instruction, one JSON line each, as the p-code script does; `--unique` is for a
large binary here too.

## References

```bash
JAVA_TOOL_OPTIONS=-Xmx1500m uv run --no-project --python 3.13 \
    --find-links "$GHIDRA_INSTALL_DIR/Ghidra/Features/PyGhidra/pypkg/dist" \
    --with pyghidra==3.2.0 python tools/golden/dump_references.py \
    --out-dir tests/corpus/golden/references tests/corpus/golden/operands/*.jsonl.gz
```

has Ghidra disassemble each instruction of the operand goldens alone, at its
address in a program of its language, and writes beside its bytes the flow type,
the flows and the references Ghidra gives it (`getFlowType`, `getFlows`,
`getReferencesFrom`), one JSON line each.

## Data and equates

```bash
uv run tools/golden/dump_data.py
```

loads `tests.support.data_sample` raw for each case of `tests.support.DATA_CASES`,
and `tests.support.equate_sample` for each case of `tests.support.EQUATE_CASES`
and `tests.support.BLOCK_CASES`,
in `support/analyzeHeadless`, with no analysis, and runs `ghidra/DumpData.java`
with the case's steps, which writes what each step gave under
`tests/corpus/golden/data/`. It runs Java with a heap of 768 MiB.

## Objects

```bash
GHIDRA_INSTALL_DIR=<ghidra>/libexec uv run tools/golden/dump_objects.py
```

runs each Python script under `tests/corpus/scripts/` in Ghidra's PyGhidra, on
`tests.support.equate_sample` loaded raw as each language of
`tests.support.OBJECT_LANGUAGES`, with no analysis, and writes what the script
prints under `tests/corpus/golden/objects/`. `pyghidra_printed.py` starts Ghidra
with only the script's printing going to the file. PyGhidra is installed by uv from
the wheel Ghidra ships (`Ghidra/Features/PyGhidra/pypkg/dist`, which the script
gives uv as `UV_FIND_LINKS`) and JPype from PyPI, for this run alone: neither is a
dependency of `ouro`. It runs Java with a heap of 768 MiB.

None of these writes over what exists: to make a file again, delete it first and
say why in the commit.

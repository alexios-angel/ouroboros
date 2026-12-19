# Golden test data from Ghidra

Ghidra runs here and nowhere else. Its output is committed under
`tests/corpus/golden/`, so the tests never need it.

Pinned version: Ghidra 12.2 (see `vendor/ghidra-data/VERSION`). Set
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

None of these writes over what exists: to make a file again, delete it first and
say why in the commit.

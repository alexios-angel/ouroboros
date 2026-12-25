# Ouroboros (`ouro`)

A reverse engineering and decompilation suite in Python, modelled on Ghidra's
architecture and written from scratch. It needs no Java and no compiler: only
Python 3.12 or newer and four Python packages, [xDSL](https://xdsl.dev),
[lark](https://github.com/lark-parser/lark), demangle and esprima. The slowest
parts are written a second time in Rust, in [native/](native/);
`uv run tools/build_native.py` builds them if you want the speed.

**Status:** work in progress. It loads ELF, PE, Mach-O and raw files, lifts
x86-64 and AArch64 to p-code from Ghidra's processor definitions, and
decompiles to C.

## Use

```bash
uv run ouro decompile program            # analyse, decompile, print C
uv run ouro decompile program --function main
uv run ouro decompile firmware.hex --language ARM:LE:32:v8   # raw, Intel HEX and S-record need a processor
uv run ouro decompile program --base 0x7f0000000000   # place a position-independent file
uv run ouro status program               # what is done, left and failed
uv run ouro report program               # raw system calls, system structures, cryptography, libraries
uv run ouro describe program 0x401000    # what is at an address or symbol
uv run ouro similar program gcd --with other   # the functions most like one, with each view's score
uv run ouro diff old new                 # two programs matched function by function
uv run tools/abi/harvest.py tools/abi/hints/zlib.toml   # (dev) rebuild a library's interface file from its header
uv run ouro profile program main          # what each block of a function costs symbolic execution
uv run ouro unpack program               # recover and print code the program unpacks at run time
uv run ouro decompile program -j 4       # the same output, on four cores
uv run ouro link a b -o both.json        # what two analysed programs have to do with each other
uv run ouro slice program 0x401136 --register RAX   # the instructions a value at an address depends on
uv run ouro resume program               # carry on after a stop or a kill
uv run ouro suggest program --export names.json   # propose better names
uv run ouro decompile program --names names.json  # print C under those names
uv run ouro tui program                  # browse in the terminal
uv run ouro shell program                # Python's console, with the names Ghidra's scripts use
uv run ouro export program --format html -o program.html   # also c, ascii, json, sarif, ihex
uv run ouro headless projects demo -import program -postScript ListFunctions.py   # after analyzeHeadless
uv run ouro ghidra analyzeHeadless projects demo -import program   # Ghidra's own command line
uv run ouro sleigh x86-64.slaspec        # compile a SLEIGH specification, as Ghidra's sleigh does
uv run ouro bsim generatesigs program --bsim file:/tmp/sigs   # into a database, as Ghidra's bsim (createdatabase first)
uv run ouro bsim query file:/tmp/sigs other   # the functions most like each of other's, and why
uv run ouro decompile program --passes tests/corpus/structures.toml   # with p->field structure types
```

Work is kept in `program.ouro` beside the binary, so nothing is done twice.

`ouro decompile program --to rust` prints Rust instead of C (raw pointers and
`unsafe`; what the machine code does, not the original source). `--to` takes
a language and, if wanted, a version: `c23`, `c++:20`, `rust:2018`.
`ouro languages` lists what can be read, what can be printed, and which pairs
work today.

Java (`.class`, `.jar`) and Python (`.pyc`, written by the Python `ouro` runs
under) are read too: `ouro decompile Shapes.class` prints each method as a
listing by block, with what it does with threads, monitors, generators and
coroutines noted above it. `ouro decompile Shapes.class --to java` prints the
methods as Java statements (what the bytecode does, not a class that compiles).
`--to python` does the same for Python compiled by CPython
3.14, and for Python source, which is read by compiling it and never run.

JavaScript source is read, never run: `ouro decompile script.js` prints it
with constants built from pieces folded (`"ev" + "al"` becomes `"eval"`), and
`--to javascript:es5` rewrites newer spellings an older edition can say
another way, refusing by name what it cannot yet. Syntax up to ES2017 reads
out of the box; newer syntax needs the optional parser:
`uv sync --extra js`. (The package called `ouroboros` on PyPI is another
project.) Comments are not kept.

C source (`.c`, `.i`) is read through your own `clang`, which only parses it:
`ouro decompile program.c` prints it as readable C, and `--abstract`,
`--to c++` and `--to rust` work on it as well. Where `ouro` has no clang to
ask, give it the tree clang prints: in the file's own folder,
`clang -fsyntax-only -Xclang -ast-dump=json ./program.c > program.json`
writes one, and `ouro decompile program.json` reads it.

C++, Rust and Microsoft C++ names are read: a function is printed as
`Square_area` with `/* Square::area() const */` above it, and `ouro report`
says which languages the program was written in.

`ouro suggest` asks the built-in rule-based suggester by default and sends
nothing anywhere. `--provider http` asks a language model at
`OURO_SUGGEST_URL`; it sends each decompiled function there and asks first.
`--provider claude-code` asks through your own Claude Code subscription (the
`claude` command, no tools, answers held to a fixed JSON schema;
`OURO_SUGGEST_MODEL` picks the model, `sonnet` by default).
Either way a suggester only proposes names: `ouro` checks each one, and the
code under the names is never changed.

Set `OURO_SLEIGH=source` to compile the processor definitions from their
SLEIGH source here, instead of reading the files Ghidra's compiler wrote.

## Development

```bash
uv sync
pre-commit install      # checks each commit's Python and message in the Linux kernel's style
uv run tools/check.py   # every check a change has to pass
```

A second viewer, built with Ink on bun, is in [tui/](tui/).

## License

Apache-2.0 with the LLVM exception: see [LICENSE](LICENSE). What comes from
other projects, and under which terms, is in
[THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES). Ouroboros is not connected with
Ghidra or the National Security Agency.

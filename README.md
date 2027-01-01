<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset=".github/ouroboros.png">
    <img src=".github/ouroboros.gif" width="100%" alt="Ouroboros turns machine code back into C you can read. A round, spotted snake sleeps with its chin on its tail and is a zero. It wakes up, lifts its head and is a C, and 31 c0 c3 becomes return 0;">
  </picture>
</p>

<p align="center">
  <a href="https://github.com/alexios-angel/ouroboros/releases"><img alt="Latest release" src="https://img.shields.io/github/v/release/alexios-angel/ouroboros?color=2c8a73"></a>
  <a href="LICENSE"><img alt="License: Apache-2.0 WITH LLVM-exception" src="https://img.shields.io/badge/license-Apache--2.0%20WITH%20LLVM--exception-2c8a73"></a>
  <img alt="Python 3.12 or later" src="https://img.shields.io/badge/Python-3.12%2B-2c8a73">
  <img alt="Linux, macOS and Windows" src="https://img.shields.io/badge/platforms-Linux%20%7C%20macOS%20%7C%20Windows-2c8a73">
</p>

# Ouroboros

Ouroboros is a reverse engineering and decompilation suite. It reads compiled
programs for Linux, Windows and macOS and writes them as C, C++ or Rust that a
person can read: one function at a time, or a whole program as a folder of
source files. It is made for security research, malware analysis, and work on
programs whose source code is lost.

[Installation](#installation) ·
[Quick start](#quick-start) ·
[Commands](#commands) ·
[Supported inputs](#supported-inputs) ·
[Advanced use](#advanced-use) ·
[Limitations](#limitations) ·
[Development](#development)

## Features

- **Readable C.** Loops, conditions, types, structures and library calls are
  recovered, and the tricks of optimising compilers are undone.
- **Whole programs.** `ouro source` writes a program as source files and headers,
  on all cores. Chromium (379 MB) takes about a minute and a half and 4.4 GB of
  memory on a four-core machine from 2020.
- **Deobfuscation.** Mixed boolean-arithmetic, opaque predicates, control-flow
  flattening, and code or imports that only appear at run time.
- **Emulation.** A program runs against a model of Linux, Windows or macOS and is
  never started for real. The debugger can step backwards.
- **Ghidra compatibility.** Many Ghidra scripts in Python and its command lines
  work, without Java and without Ghidra.
- **Open results.** Each analysis is one SQLite file. Exports include JSON, SARIF,
  STIX and HTML.

## Installation

The [releases page](https://github.com/alexios-angel/ouroboros/releases) has
packages for Linux, macOS and Windows, and the command that installs them with uv
or pip. They need Python 3.12 or later.

`pip install ouroboros` installs an unrelated project with the same name.

To build from source you need [git](https://git-scm.com/downloads),
[uv](https://docs.astral.sh/uv/getting-started/installation/) and
[Rust](https://rustup.rs) 1.95 or later:

```bash
git clone https://github.com/alexios-angel/ouroboros.git
cd ouroboros
uv run ouro --help
```

The first start takes a few minutes, because it builds the Rust parts. In a
source checkout, put `uv run` in front of every `ouro` command below.

## Quick start

Print a whole program as C:

```bash
ouro decompile path/to/program --high
```

Write it as a folder of source files and headers:

```bash
ouro source path/to/program -o folder
```

Print a single function. This sample is in the repository:

```bash
ouro decompile tests/corpus/elf-x86_64/basic.O2 --function gcd --high
```

```c
uint32_t gcd(uint32_t param_1, uint32_t param_2)
{
    while (param_2 != 0) {
        uint32_t local_1 = param_2;
        param_2 = param_1 % param_2;
        param_1 = local_1;
    }
    return param_1;
}
```

A compiled program rarely holds the names of parameters and variables, so
`param_1` and `local_1` are made up. The original is in
[basic.c](tests/corpus/src/basic.c).

`ouro decompile` keeps its work in `program.ouro`, next to the program. You can
stop it with Ctrl+C at any time, and the same command continues from there.

## Example

This program checks a password, and its names were stripped. A disassembler shows
machine code and the instructions it stands for:

```
83 ff 02                cmp    $0x2,%edi
75 39                   jne    10e3
48 8b 7e 08             mov    0x8(%rsi),%rdi
48 8d 35 65 0f 00 00    lea    0xf65(%rip),%rsi
e8 c6 ff ff ff          call   1080
89 c3                   mov    %eax,%ebx
85 c0                   test   %eax,%eax
74 15                   je     10d5
```

Ouroboros shows what the program does:

```console
$ ouro decompile vault --high
```

```c
int main(int argc, char **argv)
{
    if (argc != 2) {
        printf("usage: %s <password>\n", *argv);
        return 1;
    }
    if ((uint32_t)strcmp(argv[1], "tail-eater") == 0) {
        puts("The vault opens. Well done!");
        return 0;
    }
    puts("Nope.");
    return 1;
}
```

The comments and `#include` lines at the top are left out here. The emulator
follows the same program without starting it, and records the comparison:

```console
$ ouro emulate vault --argument hello
...
      80  0x00101084  library call: strcmp("hello", "tail-eater") = 0xffffffff
      98  0x00101074  library call: puts("Nope.") = 1
     110  0x001010d4  end: main returned 1
...
```

<details>
<summary><b>Build this example</b></summary>

On Linux with `gcc`, save this as `vault.c`:

```c
#include <stdio.h>
#include <string.h>

int main(int argc, char **argv)
{
    if (argc != 2) {
        printf("usage: %s <password>\n", argv[0]);
        return 1;
    }
    if (strcmp(argv[1], "tail-eater") == 0) {
        puts("The vault opens. Well done!");
        return 0;
    }
    puts("Nope.");
    return 1;
}
```

```bash
gcc -O2 vault.c -o vault
strip vault          # removes the names, as in many released programs
ouro decompile vault --high
```

The output can differ slightly with the version of `gcc`.

</details>

## Output styles

| Option | Output |
| --- | --- |
| none | C that follows the machine code step by step |
| `--high` | C as a person would write it; the best place to start |
| `--abstract` | as `--high`, with known idioms under their names, such as `max`, `abs` and `swap` |
| `--to c++`, `--to rust` | C++ or Rust |

To compile the C again, give `gcc` or `clang` the options
`-fno-strict-overflow -fno-strict-aliasing`, as the comment at its top says.
Numbers and addresses wrap around in a processor, and C leaves that undefined.

## Commands

| Task | Command |
| --- | --- |
| decompile a program | `ouro decompile program --high` |
| decompile one function | `ouro decompile program --function main --high` |
| write a program as source files and headers | `ouro source program -o folder` |
| browse a program in the terminal | `ouro tui program` |
| list system calls, cryptography and libraries | `ouro report program` |
| emulate a program | `ouro emulate program` |
| compare two versions | `ouro diff old new` |
| find similar functions | `ouro similar program gcd --with other` |
| recover code that is unpacked at run time | `ouro unpack program` |
| suggest better names | `ouro suggest program --export names.json` |
| export as a web page | `ouro export program --format html -o program.html` |
| list every command | `ouro --help` |

<details>
<summary><b>More commands</b></summary>

```bash
ouro decompile program -j 4       # the same output, on four cores
ouro decompile program --base 0x7f0000000000   # place a position-independent file
ouro decompile firmware.hex --language x86:LE:32:default   # raw, Intel HEX and S-record need a processor
ouro source program -o folder --memory 8G   # the whole program as source files and headers, on all cores
ouro decompile program --names names.json   # print C under the names `ouro suggest` exported
ouro decompile program --passes tests/corpus/structures.toml   # with p->field structure types
ouro status program               # what is done, left and failed
ouro resume program               # carry on after a stop or a kill
ouro describe program 0x401000    # what is at an address or symbol
ouro slice program 0x401136 --register RAX   # the instructions a value at an address depends on
ouro profile program main         # what each block of a function costs symbolic execution
ouro link a b -o both.json        # what two analysed programs have to do with each other
ouro export program --format json -o program.json   # also c, ascii, html, sarif, ihex
```

Ghidra's command lines work as well, and so do
[many of its Python scripts](#ghidra-scripts):

```bash
ouro shell program                # Python's console, with the names Ghidra's scripts use
ouro headless projects demo -import program -postScript ListFunctions.py   # after analyzeHeadless
ouro ghidra analyzeHeadless projects demo -import program   # Ghidra's own command line
ouro sleigh x86-64.slaspec        # compile a SLEIGH specification, as Ghidra's sleigh does
ouro bsim generatesigs program --bsim file:/tmp/sigs   # into a database, as Ghidra's bsim (createdatabase first)
ouro bsim query file:/tmp/sigs other   # the functions most like each of other's, and why
```

</details>

<details>
<summary><b>Name suggestions</b></summary>

`ouro suggest` asks the built-in rule-based suggester by default and sends
nothing anywhere.

- `--provider http` asks a language model at `OURO_SUGGEST_URL`. It sends each
  decompiled function there, and asks you first.
- `--provider claude-code` asks through your own Claude Code subscription (the
  `claude` command, no tools, answers held to a fixed JSON schema;
  `OURO_SUGGEST_MODEL` picks the model, `sonnet` by default).

Either way a suggester only proposes names. `ouro` checks each one, and the code
under the names is never changed.

</details>

## Supported inputs

| You have | Files |
| --- | --- |
| a program for Linux, Windows or macOS | ELF, PE and Mach-O, for x86 and 64-bit ARM processors |
| plain bytes, such as firmware | raw files, Intel HEX and S-record; name the processor with `--language` |
| Java | `.class`, `.jar`; source, `.java` (needs a JDK) |
| Python | `.pyc`, `.py` |
| JavaScript | `.js` |
| C that is hard to read | `.c`, `.i` (needs `clang`) |

`ouro languages` lists what can be read, what can be printed, and which pairs
work today.

<details>
<summary><b>Notes on each language</b></summary>

**Printing.** `--to` takes a language and, if wanted, a version: `c23`,
`c++:20`, `rust:2018`. Rust comes out with raw pointers and `unsafe`: it says
what the machine code does, not what the original source looked like.

**Names from C++, Rust and Microsoft C++** are read: a function is printed as
`Square_area` with `/* Square::area() const */` above it, and `ouro report`
says which languages the program was written in.

**C source** is read through your own `clang`, which only parses it. It may
include what lies below its own folder and the headers of your system. If it
includes any other file of yours, it is not read, because that file would then
be part of what is printed.
`--abstract`, `--to c++` and `--to rust` work on it as well. Where `ouro` has no
clang to ask, give it the tree clang prints: in the file's own folder,
`clang -fsyntax-only -Xclang -ast-dump=json ./program.c > program.json` writes
one, and `ouro decompile program.json` reads it.

**Java source** is read through your own JDK, whose compiler is asked for its
syntax tree and runs nothing of the program. Set `CLASSPATH` to what the file
needs besides itself. What lies there is only looked at, and never run. A method
that uses a class the compiler does not know is left out by name, and so is one
with a `try`, a `synchronized` block or a lambda.
It is printed as Java, with the names the source has.

**Java and Python** are printed method by method as a listing by block, with
what each does with threads, monitors, generators and coroutines noted above
it. `--to java` prints Java statements (what the bytecode does, not a class that
compiles). `--to python` does the same for Python compiled by CPython 3.14, and
for Python source, which is read by compiling it and never run. A `.pyc` has to
come from the Python version `ouro` runs under.

**JavaScript** is read, never run. It is printed with constants built from
pieces folded (`"ev" + "al"` becomes `"eval"`). `--to javascript:es5` rewrites
newer spellings an older edition can say another way, and refuses by name what
it cannot yet. Syntax up to ES2017 reads out of the box; newer syntax needs the
optional parser: `uv sync --extra js`. Comments are not kept.

**Processors.** Set `OURO_SLEIGH=source` to compile the processor definitions
from their SLEIGH source here, instead of reading the files Ghidra's compiler
wrote.

</details>

## How it works

```mermaid
flowchart LR
    A([your program]) --> B[load] --> C[lift] --> D[clean up] --> E[rebuild] --> F([C, C++ or Rust])
```

1. **Load.** Open the file and find out where the code and the data are.
2. **Lift.** Turn each processor instruction into tiny, simple steps called
   *p-code*. The recipes for this come from
   [Ghidra](https://github.com/NationalSecurityAgency/ghidra). From here on it
   hardly matters which processor the program was made for.
3. **Clean up.** Small *passes* do one job each: find the variables, work out
   their types, undo the compiler's tricks.
4. **Rebuild.** Turn jumps from one place to another back into `if`, `while`
   and `switch`.

Compilers replace slow operations with faster ones that are hard to read. A
division such as `seconds / 60` becomes `seconds * 2290649225 >> 37`, for example.
The passes recognise such patterns and restore the original operation:

```c
uint32_t minutes(uint32_t param_1)
{
    return param_1 / 60;
}
```

## Advanced use

Every command here works on a sample in this repository. The output is what it
prints, shortened where you see `...`.

| | |
| --- | --- |
| **Reads** | ELF, PE, Mach-O and Actually Portable Executables for x86, x86-64 and AArch64; raw images, Intel HEX, S-records |
| **Semantics** | Ghidra 12.2's SLEIGH files, decoded and lifted by `ouro` itself; `ouro sleigh` compiles `.slaspec` source |
| **Middle form** | p-code in SSA form, as MLIR-style dialects on [xDSL](https://xdsl.dev); `--emitter mlir` prints it |
| **Analyses** | strided value sets for jump tables, known bits, symbolic execution on [Zorn](https://github.com/alexios-angel/zorn), a solver in pure Rust (`uv sync --extra z3` adds Z3 behind it), and `ouro analyze --superset`, which decodes at every byte offset |
| **Writes** | C, C++ and Rust; JSON, SARIF 2.1, STIX 2.1, HTML, Intel HEX |
| **Keeps** | one SQLite file next to the program, which survives Ctrl+C and answers SQL |

### Deobfuscation

| Technique | What `ouro` does with it |
| --- | --- |
| mixed boolean-arithmetic | works a linear expression out for inputs that are all zeros or all ones, which settles it for every input, and writes a short one that gives the same |
| opaque predicates | follows which bits of a value are settled; a test with one possible answer becomes a plain jump |
| control-flow flattening | finds out which block each block hands over to, joins the two, and drops the dispatcher |
| code decrypted at run time | follows the stub in its emulator, then decompiles what the stub wrote (`ouro unpack`) |
| imports looked up by walking export tables | answers the call in its model of Windows and tells you the name |
| obfuscated C source | parses it with your `clang` and sends it down the same passes |
| bytecode virtual machines | gives back the hidden function's own control flow, from Python only for now; the interpreter stays |

For example, the source of this function is
[a state machine inside a loop](tests/corpus/src/obf/flatten.c):

```console
$ ouro decompile tests/corpus/obf-x86_64/flatten.O0 --function flat_gcd --high
```

```c
uint32_t flat_gcd(uint32_t param_1, uint32_t param_2)
{
    while (param_2 != 0) {
        uint32_t local_1 = param_1 % param_2;
        param_1 = param_2;
        param_2 = local_1;
    }
    return param_1;
}
```

Two more samples are in the same folder: `mba_three` in `mba.O1`, which is
`x + y + z` in mixed boolean-arithmetic, and `opaque_even` in `mba.O0`, which
always returns 1.

**Limits.** In `flatten.O1`, the state machine of `flat_gcd` remains. With optimisation on, `gcc` calculates the next state, as
`(b == 0) + 1`, and `ouro` only rewrites a dispatcher it understands completely.
What it does not understand, it leaves as it is.

### Emulation

`ouro emulate` interprets a program against models of Linux, Windows and macOS.
Its files, registry, threads and network exist only in the model. With `--both`
it runs again for every question the program asks about its surroundings, gives
the other answer, and shows you what changes:

```console
$ ouro emulate tests/corpus/env-pe-x86_64/envwin.O1.exe --both
...
    1401  0x1400014b0  environment check: PEB.BeingDebugged: read 0  [T1497]
    1424  0x140001494  environment check: is a debugger attached (IsDebuggerPresent): told 0  [T1497]
...
asked: is a debugger attached (IsDebuggerPresent)
  only when told 0:
    library call: IsDebuggerPresent() = 0
    library call: puts("no debugger") = 1
  only when told 1:
    library call: IsDebuggerPresent() = 1
    library call: puts("a debugger is attached") = 1
```

The codes in brackets are ATT&CK techniques: evidence, not a verdict.
`--techniques` adds them up, `--stix` writes the indicators as a bundle,
`--artefacts DIR` keeps the bytes the program made, and `--json` is for your own
tools.

### Reverse debugging

`ouro debug` runs a program in the same model. A run always repeats exactly, so
you can step back out of a check and change the answer it gets:

```console
$ ouro analyze tests/corpus/env-pe-x86_64/envwin.O1.exe
...
$ ouro debug tests/corpus/env-pe-x86_64/envwin.O1.exe
...
(ouro) catch environment check
stop 1: catch environment check
(ouro) continue
stop 1: environment check: PEB.BeingDebugged: read 0
step 1403  0x1400014b4 <debug_flag+0xd>  RET
(ouro) continue
stop 1: environment check: is a debugger attached (IsDebuggerPresent): told 0
step 1425  0x14000149a <debugger_attached+0xa>  TEST EAX,EAX
(ouro) reverse-step 3
step 1408  0x140001511 <main+0x11>  CALL 0x140001490
(ouro) answer IsDebuggerPresent 1
from step 1408: answer IsDebuggerPresent 1
```

`analyze` comes first so that addresses have names. `writes ADDRESS` tells you
which instruction stored a byte, and `help` lists the rest.

### Ghidra scripts

Python scripts run without Java and without Ghidra:

```python
# Callers.py: who calls each function
for function in currentProgram.getFunctionManager().getFunctions(True):
    callers = [f.getName() for f in function.getCallingFunctions(monitor)]
    if callers:
        print(function.getEntryPoint(), function.getName(), "<-", ", ".join(callers))
```

```bash
mkdir projects
ouro ghidra analyzeHeadless projects demo -import tests/corpus/obf-x86_64/mba.O1 -scriptPath . -postScript Callers.py
```

The flat API is there, and so are the listing, symbols, references, memory,
data, bookmarks, equates and p-code; `import pyghidra` works too. The tests hold
`ouro` to what Ghidra itself printed for [these scripts](tests/corpus/scripts).
Not supported: `DecompInterface` (`decompile(function)` gives you the C instead),
anything with a window, and scripts written in Java.

### SQL queries

All results are in `program.ouro`, a plain SQLite file. This query lists which
function uses which string:

```console
$ sqlite3 vault.ouro "
    SELECT DISTINCT f.name, s.value
    FROM strings s
    JOIN xrefs x ON x.target = s.address
    JOIN blocks b ON x.source >= b.start AND x.source < b.stop
    JOIN functions f ON f.entry = b.function"
main|tail-eater
...
```

### Plugins

Loaders, calling conventions, analyzers, passes, printers, solvers, front ends
and observers of the emulator are plugins: a class with a name and a method or
two, found through Python entry points such as `ouroboros.passes`.
`ouro plugins list` shows what is there, and `--passes FILE.toml` chooses which
passes run, and in what order.

## Architecture

Ouroboros began in Python and is moving to Rust step by step. Each step is compared
with the Python it replaces over the whole test corpus, and the output stays the
same, byte for byte, unless a bug is fixed.

| Crate | Does |
| --- | --- |
| [`ouro-core`](crates/ouro-core) | knows the operations of p-code, and what each makes of known numbers |
| [`ouro-sleigh`](crates/ouro-sleigh) | turns instruction bytes into p-code |
| [`ouro-ir`](crates/ouro-ir) | holds a function, and has the passes that work on p-code: SSA form, arguments and results, the stack frame, known bits, mixed boolean-arithmetic, loops and branches |
| [`ouro-analysis`](crates/ouro-analysis) | works out which values a register can hold, which is how a jump table is read |
| [`ouro-solver`](crates/ouro-solver) | asks [Zorn](https://github.com/alexios-angel/zorn), an SMT solver in pure Rust, whether conditions can hold together |
| [`ouro-tree`](crates/ouro-tree) | holds a function as the syntax tree of C's family, and has the passes that make it read as people write |
| [`ouro-print`](crates/ouro-print) | writes that tree as C and C++ |
| [`ouro-program`](crates/ouro-program) | reads a program file: its segments, functions, names and imports |
| [`ouro-library`](crates/ouro-library) | knows what the headers of libraries say of their functions |
| [`ouro-files`](crates/ouro-files) | tells which functions were in one source file |
| [`ouro-engine`](crates/ouro-engine) | takes a whole program through all of it on every core, and writes source files with their headers |
| [`ouro-python`](crates/ouro-python) | makes one Python module of the others |

- **In Rust:** everything from the bytes of a function to its loops and branches,
  the solver, and `ouro-engine`, which takes a whole program from its file to its
  C. `ouro source` uses it. `ouro decompile` doesn't yet, because some passes are
  only in Python.
- **In Python:** types, the C printer, the loaders and the emulator of the other
  commands, the command line, the Ghidra interface, and the readers for C, Java
  and JavaScript source. They build on [xDSL](https://xdsl.dev),
  [lark](https://github.com/lark-parser/lark), demangle and esprima.

[crates/README.md](crates/README.md) describes each crate and its dependencies.

## Limitations

Ouroboros is under active development, and it is developed and tested mainly on
Linux. The C can be wrong, so check what matters to you.

- **Debug information.** Names come from the symbols. Types and parameter names
  in DWARF and PDB files are not used yet.
- **Structures and classes.** Fields are named by their offset, such as `field_8`.
  Classes are written as structures, and virtual calls go through the table.
- **Processors.** x86, x86-64 and AArch64 are supported.
- **Emulator.** It models ordinary programs, not drivers or kernels.
- **User interface.** There is a terminal viewer, `ouro tui`, and no graphical one.

## Untrusted files

`ouro` never starts the program you give it and never changes its file. Still,
analyse files from people you don't trust in a folder of their own or in a virtual
machine.

- If a `program.ouro` came together with the program, delete it first. It holds
  results, and shows you what its author wants you to see.
- A program can be made to use up memory, disk or time. `ouro source` has the
  options `--memory` and `--storage` to limit both.
- `ouro headless -import` unpacks everything in an archive. Check its unpacked
  size first.
- C from a malicious program is no safer than the program. Read it before you
  compile it or copy a command out of it.

Nothing leaves your computer unless you ask an outside model for names. Only
analyse programs that you are allowed to.

<details>
<summary><b>Glossary</b></summary>

| Word | Meaning |
| --- | --- |
| source code | a program as people write it |
| compiler | turns source code into machine code |
| binary | a finished program, made of machine code |
| assembly | machine code spelled out, one instruction on each line |
| function | a piece of a program that does one job and can be called by others |
| stripped | said of a binary whose names were thrown away |
| obfuscated | made hard to read on purpose |

</details>

## Development

```bash
uv sync                 # builds the Rust parts, and again after a change to them
pre-commit install      # checks each commit's style, and that it names the AI model that helped
cargo test              # the tests of the Rust parts
./check                 # every check a change has to pass
```

`uv build --wheel` makes a package that runs without Rust.
[src/ouroboros/README.md](src/ouroboros/README.md) describes how the code is laid
out, and how to add a language, a file format or a pass. [tui/](tui/) has a second
viewer, built with Ink on bun.

## License

Apache-2.0 with the LLVM exception: see [LICENSE](LICENSE).
[THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES) lists what comes from other projects,
and under which terms. Ouroboros is not connected with Ghidra or the National
Security Agency.

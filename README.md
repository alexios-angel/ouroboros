<p align="center">
  <picture>
    <source media="(prefers-reduced-motion: reduce)" srcset=".github/ouroboros.png">
    <img src=".github/ouroboros.gif" width="100%" alt="Ouroboros turns machine code back into C you can read. A round, spotted snake sleeps with its chin on its tail and is a zero. It wakes up, lifts its head and is a C, and 31 c0 c3 becomes return 0;">
  </picture>
</p>

# Feed it a program. Get back C you can read. 😎

Most programs reach you as *machine code*: long rows of numbers that a
processor understands and people don't. `ouro` reads those numbers and writes
the program down again as C. That is called **decompiling**, and it answers one
question: *what does this program really do?*

People ask that when they hunt for bugs, check a suspicious file, rescue an old
program whose source code is lost, or solve hacking puzzles for fun.

**Two ways in:**

- 🐣 **New to this?** Read on. In two minutes you will have cracked a vault.
- 🤿 **Do this for a living?** Jump to [the deep end](#-the-deep-end):
  deobfuscation, an emulated Windows that can lie, a debugger that runs
  backwards, your Ghidra scripts, and a plain list of what is missing.

> An *ouroboros* is a snake that eats its own tail. A compiler turns C into
> machine code, and `ouro` turns machine code back into C. Full circle. 🐍

## 🔐 Watch it crack a vault

Here is a small program that guards a secret:

```console
$ ./vault hello
Nope.
```

Nobody gave us its source code. Open the program itself, and this is what you
find:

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

The numbers are on the left. On the right is the same thing spelled out, which
is called *assembly*. Somewhere in there, a password is checked. Good luck!

Or ask `ouro`:

```console
$ uv run ouro decompile vault --high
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

Spotted the password? 😎 This is what `ouro` really prints, without the
comments and `#include` lines at the top.

It can also play the program inside a pretend computer. The real one never
starts, and you still catch it comparing your guess with the answer:

```console
$ uv run ouro emulate vault --argument hello
...
      80  0x00101084  library call: strcmp("hello", "tail-eater") = 0xffffffff
      98  0x00101074  library call: puts("Nope.") = 1
     110  0x001010d4  end: main returned 1
...
```

Moral of the story: programs are bad at keeping secrets. 🤫

<details>
<summary><b>Build this vault yourself</b></summary>

You need Linux and `gcc`. Get `ouro` first (see below), then save this as
`vault.c` in its folder:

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
strip vault          # throws the names away, as many finished programs do
uv run ouro decompile vault --high
```

Another version of `gcc` may give slightly different numbers.

</details>

## 🚀 Try it yourself

In a hurry? The [releases page](https://github.com/alexios-angel/ouroboros/releases)
has `ouro` ready to install for Linux, macOS and Windows, with one command and
without Rust.

To build it yourself, with the practice programs beside it, you need three things:
[git](https://git-scm.com/downloads),
[uv](https://docs.astral.sh/uv/getting-started/installation/), which fetches
Python and everything else for you, and [Rust](https://rustup.rs) 1.95 or newer,
which the fast parts are written in. The first start takes a few minutes, because
it builds them. No Java, no account.

```bash
git clone https://github.com/alexios-angel/ouroboros.git
cd ouroboros
uv run ouro decompile tests/corpus/elf-x86_64/basic.O2 --function gcd --high
```

The last line opens a practice program that comes with the project and prints
one piece of it. Say hello to Euclid's way of finding the greatest common
divisor, a recipe more than 2,000 years old:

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

`param_1` and `local_1` are names `ouro` made up, because the real ones are
gone once a program is built. Have a look at
[the original](tests/corpus/src/basic.c). How close did it get?

Now try a program of your own:

```bash
uv run ouro decompile path/to/program --high
```

Big programs take a while. Press Ctrl+C whenever you like: the work so far is
kept in `program.ouro`, next to the program, and the same command carries on
from there. It tells you so: `going on with program.ouro`. If somebody sent you
that file together with the program, delete it first, because it shows you what
they want you to see.

(`pip install ouroboros` gets you somebody else's project with the same name.)

## 👓 Three ways to read the same program

| Add | and you get |
| --- | --- |
| nothing | careful C that follows the machine step by step |
| `--high` | C the way a person would write it. **Start here.** |
| `--abstract` | the same, with well-known tricks called by their names, such as `max`, `abs` and `swap` |

Rather read C++ or Rust? Add `--to c++` or `--to rust`.

Want to compile that C again? Give `gcc` or `clang` the options
`-fno-strict-overflow -fno-strict-aliasing`, as the comment at the top says. In a
processor, a number or an address that gets too big starts again from zero. C
leaves open what happens then, and a compiler may make something else of it.

## 🥷 Compilers are sneaky

Processors are slow at dividing, so compilers avoid it. You write
`seconds / 60`, and what ends up in the program is
`seconds * 2290649225 >> 37`. Same answer, less work, impossible to read.

`ouro` knows the trick and undoes it:

```c
uint32_t minutes(uint32_t param_1)
{
    return param_1 / 60;
}
```

## 🔧 How it works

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

The parts that work hardest are written in Rust, and the rest in Python:
[how the two share the work](#-rust-inside-python-around-it).

## 🧰 What do you want to do?

Put `uv run` in front of each of these:

| I want to… | Type |
| --- | --- |
| read a whole program | `ouro decompile program --high` |
| read one function | `ouro decompile program --function main --high` |
| look around in the terminal | `ouro tui program` |
| see what it uses: system calls, cryptography, libraries | `ouro report program` |
| watch what it would do, without running it | `ouro emulate program` |
| see what changed between two versions | `ouro diff old new` |
| find functions that look alike | `ouro similar program gcd --with other` |
| uncover code that is only unpacked while running | `ouro unpack program` |
| get better names for things | `ouro suggest program --export names.json` |
| save it as a web page | `ouro export program --format html -o program.html` |
| see everything `ouro` can do | `ouro --help` |

<details>
<summary><b>More commands, for when you know your way around</b></summary>

```bash
uv run ouro decompile program -j 4       # the same output, on four cores
uv run ouro decompile program --base 0x7f0000000000   # place a position-independent file
uv run ouro decompile firmware.hex --language x86:LE:32:default   # raw, Intel HEX and S-record need a processor
uv run ouro source program -o folder --memory 8G   # the whole program as source files and headers, on all cores
uv run ouro decompile program --names names.json   # print C under the names `ouro suggest` exported
uv run ouro decompile program --passes tests/corpus/structures.toml   # with p->field structure types
uv run ouro status program               # what is done, left and failed
uv run ouro resume program               # carry on after a stop or a kill
uv run ouro describe program 0x401000    # what is at an address or symbol
uv run ouro slice program 0x401136 --register RAX   # the instructions a value at an address depends on
uv run ouro profile program main         # what each block of a function costs symbolic execution
uv run ouro link a b -o both.json        # what two analysed programs have to do with each other
uv run ouro export program --format json -o program.json   # also c, ascii, html, sarif, ihex
```

Coming from Ghidra? Its command lines work here too, and
[many of its Python scripts](#-bring-your-ghidra-scripts):

```bash
uv run ouro shell program                # Python's console, with the names Ghidra's scripts use
uv run ouro headless projects demo -import program -postScript ListFunctions.py   # after analyzeHeadless
uv run ouro ghidra analyzeHeadless projects demo -import program   # Ghidra's own command line
uv run ouro sleigh x86-64.slaspec        # compile a SLEIGH specification, as Ghidra's sleigh does
uv run ouro bsim generatesigs program --bsim file:/tmp/sigs   # into a database, as Ghidra's bsim (createdatabase first)
uv run ouro bsim query file:/tmp/sigs other   # the functions most like each of other's, and why
```

</details>

## 📚 What it reads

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
<summary><b>The fine print for each language</b></summary>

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

## 💡 Good to know

- **It never starts the program you give it**, and never changes the file. Be
  careful with suspicious files anyway.
- **It is a work in progress**, developed and tested on Linux. The C can be
  clumsy and is sometimes wrong, so check what matters to you.
- **Nothing leaves your computer** unless you ask an outside model for names.
- **Play fair.** Only take programs apart that you are allowed to.

<details>
<summary><b>Better names, with or without an AI model</b></summary>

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

## 📖 Words you will meet

| Word | In plain English |
| --- | --- |
| source code | a program as people write it |
| compiler | turns source code into machine code |
| binary | a finished program, made of machine code |
| assembly | machine code spelled out, one instruction on each line |
| function | a piece of a program that does one job and can be called by others |
| stripped | said of a binary whose names were thrown away |
| obfuscated | made hard to read on purpose |

## 🤿 The deep end

For people who read assembly before breakfast. Every command here works on a
sample that comes with this repository, and every output is what it prints, cut
where you see `...`.

| | |
| --- | --- |
| **Reads** | ELF, PE, Mach-O and Actually Portable Executables for x86, x86-64 and AArch64; raw images, Intel HEX, S-records |
| **Semantics** | Ghidra 12.2's SLEIGH files, decoded and lifted by `ouro` itself; `ouro sleigh` compiles `.slaspec` source |
| **Middle form** | p-code in SSA form, as MLIR-style dialects on [xDSL](https://xdsl.dev); `--emitter mlir` prints it |
| **Analyses** | strided value sets for jump tables, known bits, symbolic execution on [Zorn](https://github.com/alexios-angel/zorn), a solver in pure Rust (`uv sync --extra z3` adds Z3 behind it), and `ouro analyze --superset`, which decodes at every byte offset |
| **Writes** | C, C++ and Rust; JSON, SARIF 2.1, STIX 2.1, HTML, Intel HEX |
| **Keeps** | one SQLite file next to the program, which survives Ctrl+C and answers SQL |

### 🧩 Obfuscation it takes apart

| Trick | What `ouro` does with it |
| --- | --- |
| mixed boolean-arithmetic | works a linear expression out for inputs that are all zeros or all ones, which settles it for every input, and writes a short one that gives the same |
| opaque predicates | follows which bits of a value are settled; a test with one possible answer becomes a plain jump |
| control-flow flattening | finds out which block each block hands over to, joins the two, and drops the dispatcher |
| code decrypted at run time | follows the stub in its emulator, then decompiles what the stub wrote (`ouro unpack`) |
| imports looked up by walking export tables | answers the call in its model of Windows and tells you the name |
| obfuscated C source | parses it with your `clang` and sends it down the same passes |
| bytecode virtual machines | gives back the hidden function's own control flow, from Python only for now; the interpreter stays |

The source of this one is [a state machine inside a loop](tests/corpus/src/obf/flatten.c):

```console
$ uv run ouro decompile tests/corpus/obf-x86_64/flatten.O0 --function flat_gcd --high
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

Next, try `mba_three` in `mba.O1` (it says `x + y + z`, the long way round) and
`opaque_even` in `mba.O0` (it always gives 1, and pretends not to).

**Where this ends:** ask for `flat_gcd` from `flatten.O1`, and the state machine
is still there. With optimisation on, `gcc` calculates the next state, as
`(b == 0) + 1`, and `ouro` only rewrites a dispatcher it understands completely.
What it does not understand, it leaves as it is.

### 🎭 A model that can lie

`ouro emulate` interprets a program against models of Linux, Windows and macOS.
Its files, registry, threads and network exist only in the model. With `--both`
it runs again for every question the program asks about its surroundings, gives
the other answer, and shows you what changes:

```console
$ uv run ouro emulate tests/corpus/env-pe-x86_64/envwin.O1.exe --both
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

### ⏪ A debugger that runs backwards

The same model, under your control. A run always repeats exactly, so you can
walk back out of a check and change the answer it gets:

```console
$ uv run ouro analyze tests/corpus/env-pe-x86_64/envwin.O1.exe
...
$ uv run ouro debug tests/corpus/env-pe-x86_64/envwin.O1.exe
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

`analyze` comes first so that the places have names. `writes ADDRESS` tells you
which instruction stored a byte, and `help` lists the rest.

### 🐉 Bring your Ghidra scripts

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
uv run ouro ghidra analyzeHeadless projects demo -import tests/corpus/obf-x86_64/mba.O1 -scriptPath . -postScript Callers.py
```

The flat API is there, and so are the listing, symbols, references, memory,
data, bookmarks, equates and p-code; `import pyghidra` works too. The tests hold
`ouro` to what Ghidra itself printed for [these scripts](tests/corpus/scripts).
Not there: `DecompInterface` (`decompile(function)` gives you the C instead),
anything with a window, and scripts written in Java.

### 🗃️ Ask in SQL

Everything `ouro` finds out goes into `program.ouro`, a plain SQLite file. Which
function uses which string? Here is the vault's password again, in one query:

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

### 🦀 Rust inside, Python around it

`ouro` began as Python and is moving to Rust piece by piece. What it prints stays
the same on the way, byte for byte, unless a bug is fixed: every step is compared
with the Python it replaces over the whole test corpus.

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

- **Done so far:** everything from the bytes of a function to its loops and
  branches: reading instructions, turning them into p-code, finding where a
  computed jump leads, SSA form, tidying up, and the solver. Each exists once, in
  Rust.
- **Being built:** `ouro-engine`, the whole way in Rust. It writes C for a
  stripped Chromium, 802,698 functions, in 33 seconds with 24 threads, and
  `ouro source` uses it. `ouro decompile` does not yet: some passes are only in
  Python.
- **Still Python in `ouro`:** types, the C printer, the loaders and the emulator.
- **Staying in Python:** the command line, everything that speaks Ghidra, the
  readers for C, Java and JavaScript source, and the place to try out a new pass.
  It stands on [xDSL](https://xdsl.dev), [lark](https://github.com/lark-parser/lark),
  demangle and esprima.

`uv build --wheel` makes a package that runs without Rust.
[crates/README.md](crates/README.md) has the details, and says what each crate
from elsewhere is for.

### 🔩 Make it yours

Loaders, calling conventions, analyzers, passes, printers, solvers, front ends
and observers of the emulator are plugins: a class with a name and a method or
two, found through Python entry points such as `ouroboros.passes`.
`ouro plugins list` shows what is there, and `--passes FILE.toml` chooses which
passes run, and in what order.

### 🕳️ What is missing

- **Debug types.** Names come from the symbols. Types and parameter names in
  DWARF or PDB files are not used yet.
- **More processors.** x86, x86-64 and AArch64 are all there is.
- **Drivers and kernels** in the emulator: it models ordinary programs.
- **A window to click in.** `ouro tui` is the viewer.
- **A promise.** This is version 0.1. Check what the C says before you bet on
  it.

## 🛠️ Work on `ouro` itself

```bash
uv sync                 # builds the Rust as well, and again after a change to it
pre-commit install      # checks each commit's style, and that it names the AI model that helped
cargo test              # the Rust's own tests
./check                 # every check a change has to pass
```

How the code is laid out, and how to add a language, a file format or a pass to
it, is in [src/ouroboros/README.md](src/ouroboros/README.md).

A second viewer, built with Ink on bun, is in [tui/](tui/).

## 📄 License

Apache-2.0 with the LLVM exception: see [LICENSE](LICENSE). What comes from
other projects, and under which terms, is in
[THIRD_PARTY_NOTICES](THIRD_PARTY_NOTICES). Ouroboros is not connected with
Ghidra or the National Security Agency.

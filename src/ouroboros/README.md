# Inside ouro

For those who change `ouro` or add to it. What it does and how to use it is in
the [README at the top](../../README.md).

## From a file to source code

1. A **loader** (`loaders/`) knows a file format. It writes the file's segments,
   symbols and entry points into a project file, an SQLite database
   (`db/program.py`).
2. **Analyzers** (`analysis/`) take addresses off a queue, decode what is there
   and write down functions, references and names. All they find is in the
   project file, so a run that was stopped goes on where it was.
3. A **front end** makes one function into IR: operations in blocks, in dialects
   of [xDSL](https://xdsl.dev), which is MLIR in Python (`dialects/`).
4. **Passes** (`passes/`) rewrite that IR in place, one after another. Which run
   for which output is data, in `passes/roads.py`; `passes/pipeline.py` runs them.
5. An **emitter** (`codegen/`) prints the result.

```
C source ──────── clike ──┐
machine code ───────────── p-code ─ SSA ─ types ─┬─ structured blocks ─ C, C++, Rust
                                                 └──┐
Java, its bytecode ─ stack values ──────────────── clike ─ shared passes ─ C, C++, Java
Python bytecode ─ stack values ─────────────────────────────────────────── Python
JavaScript ────── jsir ─────────────────────────────────────────────────── JavaScript
```

The passes on `clike` are shared, but each writer takes one kind of input so far: Java
comes out as Java, and machine code and C source as C or C++.

`ouro decompile --emitter mlir` prints the IR a function ends in, and `--passes FILE.toml`
runs passes of your choice, so any step can be looked at.

## The folders

A folder may import from its own row and from the rows above it.

| Folders | What they hold |
| --- | --- |
| `core`, `db`, `solver` | plugins and their interfaces, the table of languages; the project file; a solver for bits and words |
| `sleigh`, `loaders`, `abi` | processors, as Ghidra's SLEIGH describes them; file formats; calling conventions, and what the functions of the system's libraries take and give |
| `analysis`, `emulation`, `symbolic` | what finds functions, strings and values; an emulator with models of Linux and Windows; symbolic execution |
| `dialects`, `passes` | the IR, and what rewrites it |
| `codegen`, `api`, `ui` | what prints source code; Ghidra's scripting interface and its commands; the terminal and the viewer's server |

`passes/` is sorted by what a pass has to know. `graph` and `clike` are shared: they
know nothing of a machine or of any one language.

| Folder | Works on | May also use |
| --- | --- | --- |
| `graph` | blocks and branches of any dialect | |
| `clike` | the syntax tree of C's family | `graph` |
| `pcode` | what machine code does | `graph`, `clike` |
| `bytecode` | stack machines: Java's and Python's | `graph`, `clike` |
| `c`, `java`, `js` | what one language needs | `graph`, `clike`; `c` also `pcode` |
| `machine` | the tree, with facts of a machine or a compiler | `graph`, `clike`, `c` |

## One tree for C's family

`dialects/clike.py` is a function as a syntax tree: places and values, expressions,
statements, types. What reads a program ends in it, and what writes a language
starts from it. A language is therefore added once, and not once for each kind of
input.

- **`passes/clike/raiser.py`** makes the tree. A front end says what its own
  operations mean, in four methods. Variables, copies, loops, choices and jumps are
  made for it (`structure.py`, `nested.py`).
- **The passes of `passes/clike/`** make the tree read well: `copies`, `coalesce`,
  `operators`, `loops`, `branches`, `guards`, `declare` and others.
- **The last pass of a language** (`c/convert.py`, `java/convert.py`) writes the casts
  that language insists on, so that no writer has to reason about types.
- **`codegen/tree_writer.py`** prints the tree: one method for each operation, `e_*` for
  an expression, `p_*` for a place, `s_*` for a statement. A language overrides those
  it spells in its own way.

### Adding a language

Java is the one to copy. It was added in these steps:

1. **Name it.** One row in `core/languages.py`: its versions, other spellings, and the words
   that no name may be.
2. **Read it**, if programs come in it. A loader (`loaders/javaclass.py`), a front end
   (`Jvm` in `passes/frontends.py`), and a pass that raises its operations with a
   `Raiser` (`passes/bytecode/jvm_to_clike.py`).
3. **Write it**, if programs go out in it. Its last pass (`passes/java/convert.py`), and
   a `TreeWriter` with the emitter (`codegen/java_writer.py`, under 200 lines).
4. **List its passes** in `passes/roads.py` (`JAVA_PASSES`). A language without `goto`
   has `labelled` among them, which makes each jump a way out of a named block.
5. **Name its abstractions**, if `--abstract` is to work for it: `dialects/cs.py` says what
   `max` or a rotation is called in each language and version.
6. **Register it.** Every module with a plugin is a line in `BUILTIN_MODULES` of
   `core/registry.py`; a test tells you when one is missing.

Source is the shorter way in, since nothing has to be raised: a loader asks the
language's own compiler for its tree (`loaders/javac.py`), and the front end makes the
shared tree of it a node at a time (`passes/java/statements.py` and `expressions.py`).
What the source says in one word and the tree in several, such as a `for` over a list,
is written out there; the shared passes write it well again.

What the tree has no operation for yet: `try` and `catch`, classes with their
methods, closures. The loader of class files drops the table that says what a handler
guards, so Java's `try` starts there. JavaScript is parsed to a dialect of its own
(`jsir`), and Rust is printed by the short road below; each would come to the tree by
the steps above.

## Adding something else

| To add | Write | Look at |
| --- | --- | --- |
| a file format | a class with `sniff` and `load` | `loaders/raw.py` |
| a processor | nothing: its SLEIGH files go into `src/ouroboros/_specs/`, and its number into the loaders | `loaders/elf.py` |
| a pass | a class with `apply`, and its name in a list of `passes/roads.py` | `passes/clike/labelled.py` |
| a rule that every pass on p-code goes by | a function in Rust, and its place in a table | `crates/ouro-ir/src/rules.rs` |
| an analysis | a class with `seed` and `run` | `analysis/packing.py` |
| an answer of the emulated system | a function under `@library`, `@windows` or `@both` | `emulation/os/libc.py`, `emulation/os/windows/declare.py` |
| an abstraction | a row in `dialects/cs.py`, and where it is found | `passes/clike/abstractions.py` |

Loaders, analyzers, passes, emitters and the other kinds in `core/interfaces.py` are
plugins. One can live in a package of its own, named by an entry point such as
`ouroboros.passes`.

## Two roads for machine code

Without `--high` or `--abstract`, machine code takes a short road: its structured blocks
are printed as they are, by `codegen/printer.py` with `c_printer.py` or `rust_printer.py`.
The tree gives better code and takes about twice as long. A fix to how C is written may
therefore have to be made twice; one to what a function does belongs before the two part,
in `passes/pcode/`.

## Compiled code

`crates/` has the Rust. Most of it does its work alone: the decoder, the lifting of a function
to p-code, `heritage`, which puts it into SSA form and finds its arguments and its stack frame,
`simplify` and its rules, the raising to loops and branches, the solver, and what a
computation makes of known numbers. The value sets are still the twin of a Python module that
does the same, slower. It is the twin that runs. Their tests ask both the same questions, so
change both sides together. `OURO_PURE=1` in the environment runs the Python instead.

## Before a commit

`./check` runs every check and ends in `ALL PASS`. `./check quality architecture` runs only
those named.

When a pass changes what is printed:

1. Raise `PASS_SET_VERSION` in `passes/pipeline.py`, or projects keep showing the old output.
2. Delete the goldens that change under `tests/corpus/golden/`, write them again
   (`tools/golden/README.md`), read the difference, and say in the commit why it is right.

Tests hold the code to its order: the rows above, no import cycle, no module over 1000
lines, and nothing imported but the standard library, xDSL, lark, demangle and esprima.

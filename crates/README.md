# The Rust in ouro

These crates make one Python module, `ouroboros._ouro`, which is built with the
package. The Python calls it. Nothing is written in both, but for one clean-up named below.

| Crate | Does | Reaches Python as |
| --- | --- | --- |
| `crates/ouro-core` | the operations of p-code, by number and by name (`sleigh/types.py`): one enum that the other crates share. What a computation makes of known numbers is worked out here, for the Python too | `evaluate` |
| `crates/ouro-sleigh` | instruction bytes to p-code and text, to what each operand shows and stands for, and to where control can go; and the context that each address is decoded in | `Image`, `Decoder`, `Decoded`, `Operand`, `Handle`, `ContextDatabase` |
| `crates/ouro-ir` | `lift`, which makes a function from the p-code of its instructions; `heritage`, which puts a decoded function into SSA form, cuts each call down to the arguments it passes, finds what the function itself takes and gives, takes out the check of the stack guard and recovers the stack frame; `simplify`, which is its clean-ups and the rules of four groups (`simplify`, `known_bits`, `mba` and `double_prec`); `settle`, which runs that and folds what is settled (loads of memory that cannot change, jumps through a table, branches on what is known, and values that are one number on every way that can run); `structure`, which raises a function's blocks and branches to `scf.if`, `scf.index_switch` and `scf.while`; and a function read from its text and written as text. Its clean-up of blocks and branches is in `passes/graph/simplify_regions.py` too, for the passes that are still Python | `lift`, `heritage`, `simplify`, `settle`, `promote`, `structure`, `Function` |
| `crates/ouro-analysis` | the value sets of one function: what each register and frame slot can hold at each of its instructions, and where its computed jumps can go; and which addresses the data of the whole program may hold | `value_sets`, `Pointers` |
| `crates/ouro-program` | a program's file: its memory, its functions, their names and what it takes from other programs | |
| `crates/ouro-tree` | the syntax tree of the languages of C's family: how a function becomes one, and the passes that make it read better | |
| `crates/ouro-print` | that tree written as C or C++ | |
| `crates/ouro-engine` | a whole program at once, on all cores: every function through all of the above, each after those it calls. It has a program of its own, which needs no Python and writes the C as source files with their headers | |
| `crates/ouro-files` | which functions of a program came from one source file and what that file is called, for a program that has lost all symbols: by the order of the linker, the calls, the data, the tables of functions and the names of source files in the data | |
| `crates/ouro-library` | what the headers of well-known libraries say: what each function takes and gives, the named constants it accepts and what to include for it; which functions never return; and what a format of `printf` says of the arguments after it | |
| `crates/ouro-python` | the bindings only: no other crate knows Python | the extension module `_ouro` |
| `crates/ouro-solver` | bit-vector expressions, and whether conditions on them can hold together, which it asks of [Zorn](https://github.com/alexios-angel/zorn). `solver/expr.py` is made from it | `Expr`, `Exprs` |

## Commands

Nothing has to be built by hand. `uv run` and `uv sync` build the module again
when a file here has changed, with [maturin](https://www.maturin.rs), and put it
into `src/ouroboros/`. The first build fetches the crates `Cargo.lock` pins from
crates.io. `.cargo/config.toml` allows two compilers at a time, which keeps a
build under 3 GB of memory.

```sh
cargo test                            # the crates' own tests
cargo clippy --workspace --all-targets
uv build --wheel                      # what people install, in dist/
```

To time the decoder with no Python in the way:

```sh
cargo run --release -p ouro-sleigh --example lift_time -- <image> <rows>
```

## Crates from elsewhere

Each comes from crates.io, but for the last, and is pinned by `Cargo.lock`. One joins only where it makes the code faster
or plainer to read than writing the same thing here would.

| Crate | Used by | For |
| --- | --- | --- |
| `pyo3` | `ouro-python` | the extension module |
| `num-bigint` | `ouro-python`, `ouro-ir` | a number wider than 64 bits, to and from a Python integer; and the numbers with a sign and no widest that the rule of `mba` finds its multipliers with |
| `num-integer` | `ouro-ir`, `ouro-analysis`, `ouro-tree` | division that rounds down, as Python's does, for those; and the greatest common divisor that is a set's stride, or how far apart all that a pointer reaches is |
| `indexmap` | `ouro-analysis`, `ouro-ir`, `ouro-solver` | a map or a set that keeps its keys in the order they were put in, as a Python dictionary does: what the value sets find depends on that order, and so does what the lifting makes of the blocks of a cycle |
| `logos` | `ouro-ir`, `ouro-library`, `ouro-tree` | the words and signs in the text form of a function, and the pieces of a format of `printf` and of a function's type |
| `chumsky` | `ouro-ir` | the grammar of that text |
| `clap` | `ouro-engine`, an example of `ouro-sleigh` | the arguments of the programs |
| `lz4_flex` | `ouro-engine` | the C of each function, packed until its source file is written: that of a large program is gigabytes |
| `rayon` | `ouro-engine` | the work on all cores |
| `cpp_demangle`, `msvc-demangler`, `rustc-demangle` | `ouro-library` | the names of functions in the source, read out of the symbols that compilers of C++ and Rust make of them |
| `plimsoll-number` | `ouro-print` | the decimal digits of a `long double`. The release of [Plimsoll](https://github.com/alexios-angel/plimsoll) is not on crates.io, so `Cargo.toml` names its commit |
| `postcard` | `ouro-library` | what the headers say, in a form that is read four times faster than the JSON it is made from |
| `ruint` | `ouro-core`, `ouro-ir`, `ouro-analysis` | a known number: 512 bits, as wide as the widest register, or 128 where a set lists them |
| `bytemuck` | `ouro-sleigh` | a language image's rows, read as they lie |
| `smallvec` | several | a short list kept where it stands, without a heap |
| `rustc-hash` | several | a fast hash for small keys |
| `thiserror` | `ouro-ir`, `ouro-sleigh`, `ouro-analysis` | the reasons a function can't be worked on, as error types |
| `zorn-solver`, `zorn-term` | `ouro-solver` | whether conditions can hold together, and numbers of any width. [Zorn](https://github.com/alexios-angel/zorn) has no release yet, so `Cargo.toml` names a commit |

`ruint` is taken without its default features. With them `Cargo.lock` would
name some 150 crates that are never built.

## How a function gets here and back

- A pass works on a copy of the function that `passes/pcode/flat.py` writes out as
  numbers, and its answer is put onto the Python's objects only when it is
  whole. A pass that cannot go on raises `IrError`, a fault of its own included, and
  the function is still what it was.
- A function may stay here from one pass to the next, as a `Function`. No Python object
  is made for what is in it until a pass needs one.
- `heritage` is given a decoded function written whole: the same numbers, and with
  each operation all that it carries (the address it came from, the place it reads or
  writes, where a call goes). It answers with the function as the pass leaves it,
  written the same way, and with the signature and the stack frame it found.
  `rebuild.build` makes that anew in place of the decoded one: most of what was decoded
  is gone by then.
- Lifting is given the bytes of each of the function's blocks and decodes them itself.
  It goes straight on into `heritage`, so no Python object is made for the function as
  decoded. Where one read does not give a block's bytes, it asks for those of each
  instruction. What cannot be decoded is a `DecodeError`.
- Some passes ask the Python while they work. Lifting asks `Facts` of
  `passes/pcode/lift.py` where a call really goes, whether it comes back, where a
  computed jump leads and which service a system call asks for. `heritage` asks `Calls` of
  `passes/pcode/prototype.py` what is known of a callee: its name, how its arguments
  are counted, how many values a format's text asks for. `settle` asks what the program
  has stored at an address, and only where the program cannot change it. The value sets ask
  `Known` of `analysis/vsa.py` that too, and whether a callee leaves memory as it is. What the
  Python raises then is raised again once the pass has ended, and the function is still
  what it was.

What took the place of Python is held to what that Python answered:
`tests/recorded/` has its answers, for every function of the corpus and for those the
tests build. `tests/answers.py` says how they are kept, and written anew where they
are meant to change.

## Adding to it

A crate that computes knows nothing of Python; `ouro-python` only
translates. Keep modules small, and leave a
unit test beside any rule that is easy to get wrong.

A rule is a function that is given a computation and answers with the value that
should stand in for it, or with nothing. It stands in the file of its group
(`rules.rs`, `known_bits.rs`, `mba.rs` or `double_prec.rs` of `ouro-ir`), and the table
at the top of that file says which computations it is asked of.

An operation is declared once, in the table of its dialect in
`crates/ouro-ir/src/dialects.rs`: its name, what it carries, reads and makes,
and what it does besides. To add one, add an entry. The compiler then names
every `match` that has to say what it does with it, and the Python writes and
reads it by the same table (`_ouro.OPERATIONS`).

No crate here may have `unsafe` code.

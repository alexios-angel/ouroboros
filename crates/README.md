# The Rust in ouro

These crates make one Python module, `ouroboros._ouro`, which is built with the
package. Some of what is in it is there alone, and the Python calls it. The rest are
*twins*: they repeat some of `ouro`'s Python modules step for step, for speed. A test
gives both the same questions and requires the same answers.

| Crate | Does alone, and repeats | Reaches Python as |
| --- | --- | --- |
| `crates/ouro-core` | the operations of p-code, by number and by name (`sleigh/types.py`): one enum that the other crates share. What a computation makes of known numbers is worked out here alone, for the Python too | `evaluate` |
| `crates/ouro-sleigh` | `sleigh/decoder.py`: instruction bytes to p-code | (nothing; it knows no Python) |
| `crates/ouro-ir` | alone: `simplify`, which is its clean-ups and the rules of four groups (`simplify`, `known_bits`, `mba` and `double_prec`), and a function read from its text and written as text. It repeats `simplify_regions.py`; `passes/pcode/heritage.py` with what it runs: the steps of `passes/pcode/ssa.py` that put a decoded function into SSA form, `passes/pcode/prototype.py`, the taking out of the stack guard's check and `passes/pcode/frame.py`, with the `simplify` after each; `passes/pcode/lift.py`: one function made from the p-code of its instructions, which `ouro-sleigh` decodes for it; what the constant propagation of `passes/pcode/dataflow.py` finds in a function; and `passes/pcode/structuring.py`: its clean-ups, `lift` of `passes/graph/cfg_to_scf.py`, which raises blocks and branches to `scf.if`, `scf.index_switch` and `scf.while`, `recover_loop_guards` of `passes/graph/loop_guards.py` and `tidy` of `passes/pcode/tidy_scf.py` | `simplify`, `Held` |
| `crates/ouro-analysis` | `analysis/vsa.py`: the value sets of one function, with the worklist engine of `analysis/dataflow/engine.py` and the order `analysis/dataflow/graph.py` gives a function's nodes | (nothing; it knows no Python) |
| `crates/ouro-python` | (bindings only) | the extension module `_ouro` |
| `crates/ouro-solver` | alone: bit-vector expressions, and whether conditions on them can hold together, which it asks of [Zorn](https://github.com/alexios-angel/zorn). `solver/expr.py` is made from it | `Expr`, `Exprs` |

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
| `num-integer` | `ouro-ir`, `ouro-analysis` | division that rounds down, as Python's does, for those; and the greatest common divisor that is a set's stride |
| `indexmap` | `ouro-analysis`, `ouro-ir`, `ouro-solver` | a map or a set that keeps its keys in the order they were put in, as a Python dictionary does: what the value sets find depends on that order, and so does what the lifting makes of the blocks of a cycle |
| `logos` | `ouro-ir` | the words and signs in the text form of a function |
| `chumsky` | `ouro-ir` | the grammar of that text |
| `clap` | an example of `ouro-sleigh` | the arguments of the program that times the decoder |
| `ruint` | `ouro-core`, `ouro-ir`, `ouro-analysis` | a known number: 512 bits, as wide as the widest register, or 128 where a set lists them |
| `bytemuck` | `ouro-sleigh` | a language image's rows, read as they lie |
| `smallvec` | several | a short list kept where it stands, without a heap |
| `rustc-hash` | several | a fast hash for small keys |
| `thiserror` | `ouro-ir`, `ouro-sleigh`, `ouro-analysis` | the reasons a twin stops, as error types |
| `zorn-solver`, `zorn-term` | `ouro-solver` | whether conditions can hold together, and numbers of any width. [Zorn](https://github.com/alexios-angel/zorn) has no release yet, so `Cargo.toml` names a commit |

`ruint` is taken without its default features. With them `Cargo.lock` would
name some 150 crates that are never built.

## How a function gets here and back

- A pass works on a copy of the function that `passes/pcode/flat.py` writes out as
  numbers, and its answer is put onto the Python's objects only when it is
  whole. A pass that cannot go on raises `IrError`, a fault of its own included, and
  the function is still what it was.
- A function may stay here from one pass to the next, as `Held`: the numbers it is
  written whole in. No Python object is made for it until a pass needs one.
- After a `simplify` that `settle` of `passes/pcode/known_bits.py` asks for, the answer
  says which of the four folds `settle` runs next would find nothing in the function
  as it was left, and `settle` leaves those out. It says so only where that is sure;
  where it is not, the fold looks for itself.

What took the place of Python is held to what that Python answered:
`tests/recorded/` has its answers, for every function of the corpus and for those the
tests build. `tests/answers.py` says how they are kept, and written anew where they
are meant to change.

## How a twin is kept honest

- Where the Python would do something a crate does not repeat, the crate
  stops (`Stop::Unsupported` in the decoder, `Stop::NotRepeated` in the others)
  and the Python does that one piece of work: one instruction, or one function. A
  panic is caught and treated the same way, and counted.
- The constant propagation of `passes/pcode/dataflow.py` asks the twin which
  blocks can run and which values are one number, in place of xDSL's
  solver, and writes what was found itself. Every rule of that analysis
  only ever lets more run or says less of a value, so there is one answer
  whatever order the rules are asked in, and the twin asks them block
  after block.
- `heritage` is given a decoded function written whole: the same numbers,
  and with each operation all that it carries (the address it came from,
  the place it reads or writes, where a call goes). It answers with
  the function as the pass leaves it (in SSA form, each call cut down to
  the arguments it passes, the stack frame recovered), written the same
  way, and with the signature and the frame it found. `rebuild.build` makes
  that anew in place of the decoded one. Most of what was decoded is gone
  by then, so no Python object is made for it. What the twin has to know
  of a callee (its name, how its arguments are counted, how many values a
  format's text asks for) it asks the Python: `Calls` of
  `passes/pcode/prototype.py`, which answers the Python's own pass too. A stop
  leaves the decoded function as it was, and the Python's own pass runs.
- Lifting is given the bytes of each of the function's blocks and decodes
  them itself. What else it has to know of the program (where a call really
  goes, whether it comes back, where a computed jump leads, which service a
  system call asks for) it asks the Python: `Facts` of `passes/pcode/lift.py`,
  which answers the Python's own lifter too. It goes straight on into
  `heritage`, so no Python object is made for the function as decoded. A
  stop (an instruction the compiled decoder does not take, an answer there
  is no room for) leaves the function to the Python's lifter, which meets
  there whatever the twin stopped at.
- The value sets are given a function's graph node by node, and what
  `Known` of `analysis/vsa.py` tells of the language and the calling
  convention. What the file fixes at an address, and whether a callee
  leaves memory as it is, they ask that same `Known`, which answers the
  Python's own solve too. A number is a `u128` there. Where the Python
  would hold a wider one, or would fail, the twin stops and says why in
  words, and the Python solves that function.
- Structuring is given a function as `simplify` is, and answers region by
  region, for `rebuild.put_nested` to give the function that shape. It stops
  where the Python's lifting would refuse the function or leave a branch in
  it, and the Python then does the whole pass.
- `OURO_PURE=1` in the environment turns every twin off, so that a test can
  ask the Python.

## Adding to it

A crate that computes knows nothing of Python; `ouro-python` only
translates. Keep modules small, say in each what it repeats, and leave a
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

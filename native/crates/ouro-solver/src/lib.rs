//! The solver of `ouro`, compiled.
//!
//! This crate is a *twin* of the Python in `src/ouroboros/solver/`: it repeats
//! `blast.py` and `sat.py`, and with them the cheap layers of `check` in
//! `solve.py` (its guesses and `known_bits`) and `evaluate` of `expr.py`. The
//! Python is the reference and the only place where the method is decided;
//! this is the same method, faster. A question gets the same clauses in the
//! same order, the same variable numbers, the same answer, the same values and
//! the same count of steps from both, and `tests/unit/test_native_solver.py`
//! holds the two to that. When one of those Python files changes, change this
//! crate to match and build it again (`tools/build_native.py`); until then the
//! stale library is not loaded.
//!
//! A question passes through the modules in this order:
//!
//! 1. [`ffi`] is what Python calls. It is the only module with `unsafe` code,
//!    and it hands every call to the one [`solver`] that is kept.
//! 2. [`store`] keeps every expression node Python has handed over, so a node
//!    crosses once and a question names its conditions by their places.
//! 3. [`layout`] lays a question out: the nodes under its conditions, in the
//!    order the Python would walk them.
//! 4. [`cheap`] tries the answers that need no search: four guesses, then
//!    single bits that are known. It works on [`words`] of 128 bits.
//! 5. [`search`] is the last layer: [`blast`] turns the nodes into clauses,
//!    one variable a bit, and [`sat`] searches them.
//!
//! # Where this is laid out differently, and why the result is the same
//!
//! - Clauses lie back to back in one array, not each in a list of its own.
//! - The Python keeps the variables waiting to be decided in a heap it never
//!   cleans; [`sat`] keeps a queue that holds each once. Both give the free
//!   variable of greatest activity, the lowest number among equals (the
//!   queue's own module says why).
//! - Memory is kept from one question to the next and cleared, not given back.
//! - The Python walks its expressions anew for every question; the walk in
//!   [`layout`] is the same walk over nodes that are kept.
//! - The cheap layers work on words of 128 bits. A question with a wider
//!   value is refused, and the Python answers it.
//!
//! # What is left to the Python
//!
//! Wherever the reference would raise, and wherever a question is not what
//! this crate expects, nothing is guessed: the step gives [`Refused`], and the
//! caller asks the Python that one question instead.

mod blast;
mod cheap;
#[expect(
    unsafe_code,
    reason = "Python hands its arrays over as C pointers, and finds the functions by name"
)]
pub mod ffi;
mod layout;
mod ops;
mod sat;
mod search;
mod solver;
mod store;
#[cfg(test)]
mod testing;
mod words;

/// A literal: a variable's number, or that number negated for "not the
/// variable". Variables are numbered from 1, so no literal is 0.
type Lit = i32;

/// The bits of one value as literals, the lowest bit first.
type Bits = Vec<Lit>;

/// A step that raises in the Python, or a question that is malformed. The
/// question goes back to the Python, which answers or raises as it always did.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Refused;

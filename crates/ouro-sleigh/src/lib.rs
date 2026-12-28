//! The instruction decoder of `ouro`, compiled.
//!
//! This crate is a *twin* of the Python in `src/ouroboros/sleigh/decoder.py`
//! and `language.py`: it repeats what they do, step for step, and must give
//! the same p-code, the same text and the same errors for every instruction.
//! The Python stays the reference. When the two disagree the Rust is wrong.
//!
//! Decoding has three steps, each a module of [`decoder`]:
//!
//! 1. *Resolution* picks a constructor for the instruction and, through its
//!    operands, a tree of constructors below it.
//! 2. *Handles* work out what each operand stands for: a register, a
//!    constant, or memory at a computed address.
//! 3. *Emission* fills in the p-code templates of the tree with those handles.
//!
//! A language is read from an [`image`]: one flat run of 64-bit words that the
//! Python lays out once from a `.psla` file (`sleigh/image.py`).
//!
//! # What is left to the Python
//!
//! Python's integers have no width, and its lists answer negative indexes.
//! Wherever the reference would lean on either, or would fail with anything
//! but a `DecodeError`, this crate does not guess: it stops with
//! [`decoder::Stop::Unsupported`], and the caller asks the Python that one
//! instruction instead. So the crate is free to be simple, and is still exact.
//!
//! Nothing here knows about Python objects. The `ouro-python` crate wraps this
//! one for the interpreter.

#![forbid(unsafe_code)]

mod bytes;
pub mod context;
pub mod decoder;
pub mod image;
pub mod pcode;

/// A number as a specification computes with it.
///
/// The reference computes in Python's unbounded integers. Every value it can
/// reach from 64-bit fields with the operators a specification has fits in
/// 66 bits (`decoder::eval` says why), so 128 bits repeat it exactly.
pub type Number = i128;

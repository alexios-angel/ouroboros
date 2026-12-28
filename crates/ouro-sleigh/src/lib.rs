//! The instruction decoder of `ouro`.
//!
//! `src/ouroboros/sleigh/decoder.py` does the same in Python, for the modules
//! beside it that walk the tree of an instruction. A test holds the two to the
//! same p-code, the same text and the same errors.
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

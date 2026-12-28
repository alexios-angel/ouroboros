//! What every other crate of ouro is written with.

#![forbid(unsafe_code)]

pub mod floating;
mod opcode;

pub use opcode::Opcode;

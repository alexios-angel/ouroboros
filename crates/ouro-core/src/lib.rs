//! What every other crate of ouro is written with.

#![forbid(unsafe_code)]

mod evaluate;
pub mod floating;
pub mod number;
mod opcode;

pub use evaluate::evaluate;
pub use number::Number;
pub use opcode::Opcode;

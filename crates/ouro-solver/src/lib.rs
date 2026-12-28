//! Bit-vector expressions, and whether conditions on them can hold together.
//!
//! - [`Exprs`] is a table of expressions. They are simplified as they are
//!   built, and the same one is only there once.
//! - [`values`] works out what expressions come to.
//! - [`check`] asks whether conditions can all be one.
//!
//! A condition is an expression of one bit.

mod check;
mod expr;
#[cfg(test)]
mod testing;
mod values;

pub use check::{Answer, Model};
pub use expr::{Binary, Expr, Exprs, Node};
pub use values::Known;
pub use zorn_term::Bits;

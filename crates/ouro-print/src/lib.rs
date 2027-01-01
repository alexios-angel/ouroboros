//! The syntax tree of a function written as C or C++.
//!
//! What the text says is all in the tree, so this is spelling: brackets where
//! precedence needs them, indentation, how a loop or a choice looks.
//!
//! | Module        | What it is                                        |
//! |---------------|---------------------------------------------------|
//! | `number`      | how C writes a number                             |
//! | `long_double` | the digits of a `long double`                     |
//! | `text`        | how C writes a string, and a name it may not have |
//! | `ty`          | how C writes a type and what is declared as one   |
//! | `layout`      | how C defines a structure                         |
//! | `writer`      | the function itself                               |

#![forbid(unsafe_code)]

mod layout;
mod long_double;
mod number;
mod text;
mod ty;
mod writer;

pub use layout::write_layout;
pub use number::write_number;
pub use ouro_tree::Language;
pub use text::{fits, fitting, quote};
pub use writer::{LONGEST, Names, Printer, write_type};

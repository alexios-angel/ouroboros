//! What is known of the functions of libraries that a program calls.
//!
//! | Module    | What it is                                               |
//! |-----------|----------------------------------------------------------|
//! | `file`    | the file there is for each library                       |
//! | `headers` | what each function takes and gives, as its header says   |
//! | `printf`  | what a format of `printf` says of the arguments after it |
//! | `returns` | which functions never come back to where they are called |

#![forbid(unsafe_code)]

mod file;
mod headers;
pub mod printf;
mod returns;

pub use file::{Constants, Variable};
pub use headers::{Function, Held, Parameter, Type, function, is_built_in, variable};
pub use returns::never_returns;

//! What is known of the functions of libraries that a program calls.
//!
//! | Module    | What it is                                               |
//! |-----------|----------------------------------------------------------|
//! | `calls`   | what a name says of a call: its arguments, if it returns |
//! | `file`    | the file there is for each library                       |
//! | `headers` | what each function takes and gives, as its header says   |
//! | `printf`  | what a format of `printf` says of the arguments after it |
//! | `returns` | which functions never come back, and which give nothing  |

#![forbid(unsafe_code)]

mod calls;
mod file;
mod headers;
pub mod printf;
mod returns;
pub mod scanf;

pub use calls::{Arguments, Called, arguments, called};
pub use file::{Constants, Variable};
pub use headers::{
    Function, Held, Parameter, Type, function, is_built_in, is_plain, user_of, variable,
};
pub use returns::{is_for_an_object, never_returns};

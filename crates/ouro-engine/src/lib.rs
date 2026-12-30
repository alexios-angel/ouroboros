//! Decompiles a whole program at once, on all cores of the processor.
//!
//! | Module   | What is in it                                              |
//! |----------|------------------------------------------------------------|
//! | `target` | a processor, and how its functions call one another        |
//! | `ground` | the program, and what is found of each function            |
//! | `flow`   | where control can go from one instruction                  |
//! | `body`   | the instructions and the blocks of one function            |
//! | `jumps`  | where a jump through a table can go                        |
//! | `tables` | whether a jump can be one through a table                 |
//! | `around` | what the steps on one function ask about the program       |
//! | `maker`  | one function, from its bytes to its C                      |
//! | `order`  | who is worked on after whom                                |
//! | `whole`  | all functions, each after those it calls                   |

mod around;
mod body;
mod flow;
mod ground;
mod jumps;
mod maker;
mod order;
mod tables;
mod target;
mod whole;

pub use maker::Refused;
pub use target::{Target, Untold};
pub use whole::{Made, Report, Taker, Whole};

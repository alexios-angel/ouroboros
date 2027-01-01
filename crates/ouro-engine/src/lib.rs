//! Decompiles a whole program at once, on all cores of the processor.
//!
//! | Module     | What is in it                                             |
//! |------------|-----------------------------------------------------------|
//! | `target`   | a processor, and how its functions call one another       |
//! | `ground`   | the program, and what is found of each function           |
//! | `flow`     | where control can go from one instruction                 |
//! | `body`     | the instructions and the blocks of one function           |
//! | `way`      | how control gets from one instruction to another          |
//! | `slice`    | what a register holds at the end of a way                 |
//! | `code`     | what a register holds at a place in a function            |
//! | `tables`   | whether a jump can be one through a table                 |
//! | `switches` | where the jump of a `switch` goes                         |
//! | `kernel`   | the services that a program asks the kernel for           |
//! | `passing`  | the registers in which functions hand over values         |
//! | `reach`    | what one function does with those registers               |
//! | `holders`  | the registers that can hold an address                    |
//! | `acts`     | the things that can be done with an address               |
//! | `fields`   | what one function does with those that it gets            |
//! | `structures`| what those are the addresses of, as all functions tell   |
//! | `varying`  | the functions that take any number of arguments           |
//! | `calls`    | whom each function calls, and what goes to and fro        |
//! | `results`  | whose results are read                                    |
//! | `arguments`| how many arguments each function has at most              |
//! | `around`   | what the steps on one function ask about the program      |
//! | `maker`    | one function, from its bytes to its C                     |
//! | `survey`   | the first look at all functions                           |
//! | `order`    | who is worked on after whom                               |
//! | `names`    | what the C calls the functions and the data               |
//! | `whole`    | all functions, each after those it calls                  |
//! | `project`  | a folder of source files with their headers               |
//! | `limits`   | how much memory and storage a run may take                |

mod acts;
mod arguments;
mod around;
mod body;
mod calls;
mod code;
mod fields;
mod flow;
mod ground;
mod holders;
mod kernel;
mod known;
mod library;
mod limits;
mod maker;
mod names;
mod order;
mod passing;
mod project;
mod reach;
mod results;
mod slice;
mod structures;
mod survey;
mod switches;
mod tables;
mod target;
#[cfg(test)]
mod testing;
mod varying;
mod way;
mod whole;

pub use limits::{Limits, end_above, size};
pub use maker::Refused;
pub use project::Written;
pub use target::{Target, Untold};
pub use whole::{Made, Report, Taker, Whole};

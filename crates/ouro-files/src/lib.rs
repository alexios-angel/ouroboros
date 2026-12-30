//! Which source file each function of a program came from.
//!
//! A compiler makes one object file of each source file, and a linker puts the
//! object files one after the other. So the functions of a source file stand
//! together, and what has to be found is where a file ends and the next one
//! begins. Only a part of these borders can be seen for sure (`order`). But
//! two functions of one file have more to do with each other than others: they
//! call each other, use the same data, and their data stands in the order of
//! the functions. Such links are gathered (`links`), and the program is
//! divided so that as many as possible hold (`divide`).
//!
//! Some functions use the name of their source file: `assert` does, and so does
//! what writes a log (`said`). A file is called what most of its functions say,
//! and one without a name lies in the folder of its neighbours (`names`).
//!
//! What each kind of link says was counted in programs whose files are known
//! (`weights`). How often there are links is counted in the program at hand,
//! and so is how many of them lead across a sure border (`weigh`).
//!
//! # What does not work
//!
//! - Where a small file that says its name is not told apart from a large one
//!   that says none, both together have the name of the small one.
//! - An object file of Rust has functions of many source files, and gets the
//!   name of one of them.

mod calls;
mod data;
mod divide;
mod evidence;
mod filling;
mod groups;
mod links;
mod names;
mod order;
mod origins;
mod paths;
mod pointers;
mod reached;
mod said;
mod source_name;
mod starts;
mod tables;
#[cfg(test)]
mod tests;
mod weigh;
mod weights;

use ouro_program::Program;

use evidence::Evidence;
use order::Order;
use starts::Starts;

/// What is known of a program.
///
/// A function is meant by its number: its place in the list of starts.
#[derive(Clone, Copy, Debug)]
pub struct Facts<'a> {
    /// What the file of the program says.
    pub program: &'a Program<'a>,
    /// Where the functions start: each address once, from low to high.
    pub starts: &'a [u64],
    /// Which function calls which other: each pair once, and sorted.
    pub calls: &'a [(u32, u32)],
    /// Which function uses which address of the data, or which function's
    /// address it takes: each pair once, and sorted.
    pub refers: &'a [(u32, u64)],
}

/// The source files of a program.
#[derive(Clone, PartialEq, Eq, Debug, Default)]
pub struct Files {
    /// The file of each function: its place in the list of names. The stubs,
    /// which only lead to other programs, have one of their own.
    pub of: Vec<u32>,
    /// What each file is called, in the order in which the files stand in the
    /// program.
    pub names: Vec<String>,
}

impl Files {
    /// A path for the header of each file: its own with another ending. Where
    /// that is not free, or is one of those `taken`, it gets a number.
    #[must_use]
    pub fn headers(&self, taken: &[&str]) -> Vec<String> {
        names::headers(&self.names, taken)
    }
}

impl Facts<'_> {
    /// Find out which functions came from one source file.
    ///
    /// # Panics
    ///
    /// When there is a number in `calls` or `refers` that no function has.
    #[must_use]
    pub fn files(&self) -> Files {
        let starts = Starts::new(self.starts);
        let order = Order::of(self, &starts);
        let evidence = Evidence::of(self, &starts, &order);
        let mut begins = evidence.files();
        begins.extend(&order.begins[order.count..]);
        let mut sure = order.begins;
        origins::mark(&evidence.known, &begins, &mut sure);
        names::join_same(&evidence.said, &sure, &mut begins);
        let numbers = names::numbers(&begins);
        let mut of = vec![0; self.starts.len()];
        for (function, file) in order.functions.iter().zip(&numbers) {
            of[*function as usize] = *file;
        }
        Files {
            of,
            names: names::all(self.program, &evidence, &numbers),
        }
    }
}

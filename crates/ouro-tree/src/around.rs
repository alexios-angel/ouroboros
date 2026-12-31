//! The program around a function, as whoever works on the function sees it.

use ouro_ir::Place;
use ouro_library::printf::Widths;

use crate::prototype::Prototype;
use crate::raise::Called;
use crate::structure::{Structure, There};

/// What raising and the passes ask of the program around a function.
pub trait Around {
    /// Whether one of the program's functions starts at an address.
    fn is_function(&self, address: u64) -> bool;

    /// What a register is called, by where it is.
    fn register(&self, place: Place) -> Option<&str>;

    /// What is known of the program's function at an address.
    fn called(&self, address: u64) -> Called;

    /// Whether the function of this name splits the process that calls it in
    /// two, which both go on from there.
    fn forks(&self, name: &str) -> bool;

    /// The library function that the program's function at an address hands on
    /// to. None for one of the program's own.
    fn library(&self, address: u64) -> Option<&str>;

    /// What the program's own function at an address takes and gives. None
    /// where that is not known.
    fn prototype(&self, _: u64) -> Option<&Prototype> {
        None
    }

    /// Which of the arguments that the function has no name for comes in a
    /// register, counted from zero.
    fn unnamed(&self, _: Place) -> Option<usize> {
        None
    }

    /// The structure with a number.
    fn structure(&self, _number: u32) -> Option<&Structure> {
        None
    }

    /// What an argument of the function at `entry` is the address of, by its
    /// place among them, which begins at 0. None where that is not sure.
    fn takes(&self, _entry: u64, _index: u32) -> Option<There> {
        None
    }

    /// What the function at `entry` gives the address of. None where that is
    /// not sure.
    fn gives(&self, _entry: u64) -> Option<There> {
        None
    }

    /// The number of the structure that lies in the frame of the function at
    /// `entry`, so many bytes from where the stack pointer is at its start.
    fn stands(&self, _entry: u64, _offset: i64) -> Option<u32> {
        None
    }

    /// How wide two types of C are for the program.
    fn widths(&self) -> Widths;
}

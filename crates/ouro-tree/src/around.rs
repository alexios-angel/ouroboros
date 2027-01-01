//! The program around a function, as whoever works on the function sees it.

use ouro_ir::Place;
use ouro_library::printf::Widths;

use crate::prototype::Prototype;
use crate::raise::Called;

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

    /// What the variable of a library at an address is called, and its type, as its
    /// header has them. None for one that no header has, and for the program's own.
    fn variable(&self, _: u64) -> Option<(&str, ouro_library::Type)> {
        None
    }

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

    /// How wide two types of C are for the program.
    fn widths(&self) -> Widths;
}

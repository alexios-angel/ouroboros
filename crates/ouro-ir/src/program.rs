//! The program that a function is read from, as this crate sees it.

use ouro_sleigh::pcode::{Ops, Pcode, Varnode};

use crate::Stop;
use crate::attribute::Name;

/// What lifting is told of the language and of the program's settings.
#[derive(Clone, Debug)]
pub struct Machine {
    /// The space memory is in: the language's default space.
    pub ram: u32,
    /// How many address spaces the language has.
    pub spaces: u32,
    /// How many bytes wide an address is.
    pub pointer_size: u32,
}

/// Where a call of an address really goes.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Callee {
    /// To the function at this address.
    Function(u64),
    /// To whatever this register holds: the address called is a stub that
    /// jumps there.
    Held(Varnode),
}

/// What a `CALLOTHER` stands for.
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Userop {
    /// What the language declares under this name.
    Named(Name),
    /// A raw system call, lifted as a call of the service by name.
    Service {
        /// The service's name.
        label: Name,
        /// The registers its arguments are in.
        taken: Vec<Varnode>,
        /// The register its result comes back in.
        result: Varnode,
    },
}

/// What lifting asks of the program. What was decoded before stays for `'held`.
pub trait Program<'held> {
    /// Give the length of the instruction at `address`, and its p-code if it was decoded
    /// before. If not, put that into `ops`, in place of what is there. `span` says which
    /// of the function's blocks the address is in.
    ///
    /// # Errors
    ///
    /// When there is no instruction at the address.
    fn pcode(
        &mut self,
        span: usize,
        address: u64,
        ops: &mut Pcode,
    ) -> Result<(u32, Option<Ops<'held>>), Stop>;

    /// Where a call of `target` really goes.
    ///
    /// # Errors
    ///
    /// When whoever is asked fails, or answers what this crate does not hold.
    fn callee(&mut self, target: u64) -> Result<Callee, Stop>;

    /// Whether the call at `address` never comes back. `direct` is where the
    /// call goes, when the instruction says so itself.
    ///
    /// # Errors
    ///
    /// As [`Program::callee`].
    fn no_return(&mut self, address: u64, direct: Option<u64>) -> Result<bool, Stop>;

    /// Where the computed jump at `address` is known to lead, in any order.
    ///
    /// # Errors
    ///
    /// As [`Program::callee`].
    fn jumps(&mut self, address: u64) -> Result<Vec<u64>, Stop>;

    /// What the `CALLOTHER` at `address` stands for. It names what the
    /// language declares at `index`, and has an output or has none.
    ///
    /// # Errors
    ///
    /// As [`Program::callee`].
    fn userop(&mut self, address: u64, index: u64, has_output: bool) -> Result<Userop, Stop>;
}

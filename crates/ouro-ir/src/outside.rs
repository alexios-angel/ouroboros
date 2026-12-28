//! A function as whoever is outside this crate has it.
//!
//! It comes in as numbers, which `flat.py` writes, and goes out as numbers. In
//! between it is worked on in place, so an operation keeps its [`OpId`]
//! through every pass, for as long as it is part of the function.
//!
//! [`OpId`]: crate::function::OpId

use crate::function::Function;
use crate::rewrite::Apply;
use crate::{Group, Memory, Stop, folds, rewrite, simplify, wire};

impl Function {
    /// The function these numbers are, written whole as `flat.py` writes one.
    ///
    /// # Errors
    ///
    /// [`Stop::Malformed`], when they are none.
    pub fn from_numbers(written: &[i64]) -> Result<Self, Stop> {
        wire::read(written)
    }

    /// The function as numbers, written whole.
    ///
    /// # Errors
    ///
    /// A [`Stop`], when something in it reads what is no longer there.
    pub fn to_numbers(&self) -> Result<Vec<i64>, Stop> {
        wire::write_whole(self)
    }

    /// The rules of `groups` and the clean-ups, round after round, until
    /// nothing changes. Gives whether the function came to rest: run again on
    /// it then, with the same groups or fewer, this would change nothing.
    ///
    /// # Errors
    ///
    /// A [`Stop`], when a step cannot go on. The function is then of no more
    /// use.
    pub fn simplify(&mut self, groups: &[Group]) -> Result<bool, Stop> {
        simplify::simplify(self, &mut Apply::new(groups))
    }

    /// Fold everything that is settled, until nothing more is:
    /// [`Function::simplify`], loads of what `memory` says is stored for good,
    /// jumps through a table made switches, and what is one number on every
    /// way that can run. Gives whether the function came to rest.
    ///
    /// # Errors
    ///
    /// A [`Stop`], when a step cannot go on. The function is then of no more
    /// use.
    pub fn settle(&mut self, groups: &[Group], memory: &mut Memory<'_>) -> Result<bool, Stop> {
        folds::settle(self, &mut Apply::new(groups), memory)
    }

    /// Whether a rule of `groups` has an answer for some computation. It is
    /// left as it was.
    ///
    /// # Errors
    ///
    /// A [`Stop`], when a rule cannot go on.
    pub fn fits(&mut self, groups: &[Group]) -> Result<bool, Stop> {
        rewrite::any_fits(self, groups)
    }
}

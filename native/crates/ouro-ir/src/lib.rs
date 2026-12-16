//! `simplify` of `ouro`'s decompiler, the lifting of a function and the steps
//! that put it into SSA form, compiled.
//!
//! This crate is a *twin* of the Python in `src/ouroboros/passes/`. It repeats
//! what that code does to one function, in the order it does it, and must
//! leave the same function: the same operations in the same blocks, and every
//! value's readers in the same order. The Python stays the reference. When
//! the two disagree the Rust is wrong.
//!
//! | Module         | Repeats                                             |
//! |----------------|-----------------------------------------------------|
//! | `wire`         | the layout of `flat.py`                             |
//! | `function`     | the lists xDSL keeps (`xdsl/ir/core.py`)            |
//! | `carried`      | an operation's attributes and properties            |
//! | `dialect`      | the operations `dialects/pcode.py` makes            |
//! | `lift`         | `lift.py`: one function as decoded                  |
//! | `ssa`          | the steps of `ssa.py`, which `heritage.py` runs     |
//! | `number`       | the Python's whole numbers, in 512 bits             |
//! | `worklist`     | `xdsl/utils/worklist.py`                            |
//! | `rewrite`      | how a rule is applied (`rules.py`, xDSL's rewriter) |
//! | `rules`        | the rules of the group `simplify` (`simplify.py`)   |
//! | `known_bits`   | those of the group `known_bits` (`known_bits.py`)   |
//! | `mba`          | the one of the group `mba` (`mba.py`)               |
//! | `cleanups`     | the three clean-ups of `simplify.py`                |
//! | `dominance`    | `dominance.py`                                      |
//! | `regions`      | `clean_regions` of `simplify_regions.py`            |
//! | `liveness`     | what is live there, and the deleting of the rest    |
//! | `merge_blocks` | the merging of blocks that do the same, there       |
//! | `simplify`     | the rounds of `simplify.py`                         |
//!
//! # How a function comes in and goes out
//!
//! `flat.py` writes one function's region as a list of whole numbers, and
//! [`run`] gives back a list that describes the function as it then is. The
//! Python puts that onto its own objects. Nothing here holds a Python object,
//! so until the answer is put, the function on the Python side is untouched.
//!
//! [`heritage`] takes a function written whole, with all that its operations
//! carry, and gives it back whole, for the Python to make anew.
//!
//! [`lift()`] makes the decoded function itself, from the p-code a
//! [`Program`] gives it, and then does as [`heritage`] does.
//!
//! # What is left to the Python
//!
//! The twin never guesses. Where the Python would do something this crate
//! does not repeat (a constant wider than 512 bits, an edge out of a branch it
//! does not know, anything that would raise an error there), it stops with a
//! [`Stop`], and the Python runs on the function it still has. So the crate
//! is free to be simple, and is still exact.
//!
//! Two things the twin asks of the Python while it works, through a [`Host`]:
//! what a computation of constants comes to, and whether two operations it
//! knows nothing more of carry the same attributes.

#![forbid(unsafe_code)]

mod carried;
mod cleanups;
mod dialect;
mod dominance;
mod function;
pub mod kinds;
mod known_bits;
mod lift;
mod liveness;
mod mba;
mod merge_blocks;
mod number;
mod regions;
mod rewrite;
mod rules;
mod simplify;
mod ssa;
mod wire;
mod worklist;

pub use carried::Place;
pub use lift::{Callee, Machine, Program, Userop};
pub use number::Number;
pub use rules::Rule;
pub use ssa::Conventions;

/// Why the twin gave a function back untouched.
#[derive(Clone, Debug, PartialEq, Eq, thiserror::Error)]
pub enum Stop {
    /// The numbers are not a function as `passes/flat.py` writes one.
    #[error("not a written function: {0}")]
    Malformed(&'static str),
    /// The Python would do something here that this crate does not repeat.
    #[error("left to the Python: {0}")]
    NotRepeated(&'static str),
}

/// What the twin asks of the Python while it works.
pub trait Host {
    /// What the computation `opcode` makes of constant inputs: `evaluate` of
    /// `emulation/vm.py`. `sizes` are the widths of the inputs in bytes and
    /// `size` that of the result. `None` when it is not worked out there.
    ///
    /// # Errors
    ///
    /// When the Python fails, or answers with what is no [`Number`].
    fn evaluate(
        &mut self,
        opcode: u32,
        values: &[Number],
        sizes: &[u32],
        size: u32,
    ) -> Result<Option<Number>, Stop>;

    /// A number that two written operations share exactly when their
    /// attributes and properties are equal, but for the ones this crate
    /// holds itself: a constant's number and what a branch hands on. Zero
    /// means an operation has none, as one made here never has.
    ///
    /// # Errors
    ///
    /// When the Python fails.
    fn extras(&mut self, op: u32) -> Result<u32, Stop>;
}

/// Which part of `simplify` to run. The parts exist so that a test can hold
/// each against the Python's alone; `ouro` itself only asks for the whole.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Step {
    /// `simplify`: every part below, round after round, until nothing changes.
    Simplify,
    /// `run_rules`, for the groups asked.
    Rules,
    /// `narrow_arguments`.
    NarrowArguments,
    /// `merge_repeats`.
    MergeRepeats,
    /// `drop_unused_loads`.
    DropUnusedLoads,
    /// `clean_regions`.
    CleanRegions,
}

impl Step {
    /// The step the Python names by this number.
    #[must_use]
    pub const fn from_number(number: u32) -> Option<Self> {
        Some(match number {
            0 => Self::Simplify,
            1 => Self::Rules,
            2 => Self::NarrowArguments,
            3 => Self::MergeRepeats,
            4 => Self::DropUnusedLoads,
            5 => Self::CleanRegions,
            _ => return None,
        })
    }
}

/// A group of rules, as `passes/rules.py` keeps them under a name.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Group {
    /// `simplify`: the rules of `passes/simplify.py`.
    Simplify,
    /// `known_bits`: the rules of `passes/known_bits.py`.
    KnownBits,
    /// `mba`: the rule of `passes/mba.py`.
    Mba {
        /// `mba.variables` as it stands for this run: the most variables an
        /// expression may have.
        variables: i64,
    },
}

impl Group {
    /// The group the Python names by this number, with the setting it tells
    /// with it. Only `mba` has one.
    #[must_use]
    pub const fn from_number(number: u32, setting: i64) -> Option<Self> {
        Some(match number {
            0 => Self::Simplify,
            1 => Self::KnownBits,
            2 => Self::Mba { variables: setting },
            _ => return None,
        })
    }

    /// The rules the group has for a kind of operation, in the order they are
    /// asked: what `rules._GROUPS` holds for the group once its module is
    /// loaded. A test on the Python side holds the two against each other by
    /// name.
    #[must_use]
    pub fn rules(self, kind: kinds::Kind) -> &'static [Rule] {
        match self {
            Self::Simplify => rules::of(kind),
            Self::KnownBits => known_bits::of(kind),
            Self::Mba { .. } => mba::of(kind),
        }
    }
}

/// Run one step on a written function and describe what is left of it. Where
/// the step asks rules, they are those of `groups`, a group after the other.
///
/// The second number of the answer is what the step itself answered. For
/// [`Step::Simplify`] it is 1 when the function came to rest. For the others
/// it is 1 when the step changed something; [`Step::CleanRegions`] adds 2
/// when an argument went that did not count as a change.
///
/// # Errors
///
/// A [`Stop`], when this crate cannot do what the Python would. Nothing has
/// happened then that the caller could see.
pub fn run(
    written: &[i64],
    step: Step,
    groups: &[Group],
    host: &mut dyn Host,
) -> Result<Vec<i64>, Stop> {
    let mut function = wire::read(written)?;
    let mut apply = rewrite::Apply::new(groups);
    let answered = match step {
        Step::Simplify => i64::from(simplify::simplify(&mut function, host, &mut apply)?),
        Step::Rules => i64::from(rewrite::run_rules(&mut function, host, &mut apply)?),
        Step::NarrowArguments => i64::from(cleanups::narrow_arguments(&mut function)?),
        Step::MergeRepeats => i64::from(cleanups::merge_repeats(&mut function)?),
        Step::DropUnusedLoads => i64::from(cleanups::drop_unused_loads(&mut function)?),
        Step::CleanRegions => {
            let cleaned = regions::clean_regions(&mut function, host)?;
            i64::from(cleaned.changed) | (i64::from(cleaned.uncounted) << 1)
        }
    };
    wire::write(&function, answered)
}

/// How far [`heritage`] goes. The stops before the last exist so that a test
/// can hold each step against the Python's; `ouro` itself asks for them all.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub enum Upto {
    /// Nothing is done: the function is read and written back.
    Written,
    /// `to_cf`.
    ToCf,
    /// `call_effects`.
    CallEffects,
    /// `cover`.
    Cover,
    /// `clobber`.
    Clobber,
    /// `promote`.
    Promote,
    /// The first `simplify` of `heritage`, with the rules of its own group.
    Simplify,
}

impl Upto {
    /// The stop the Python names by this number.
    #[must_use]
    pub const fn from_number(number: u32) -> Option<Self> {
        Some(match number {
            0 => Self::Written,
            1 => Self::ToCf,
            2 => Self::CallEffects,
            3 => Self::Cover,
            4 => Self::Clobber,
            5 => Self::Promote,
            6 => Self::Simplify,
            _ => return None,
        })
    }
}

/// Put a function as decoded into SSA form and simplify it once: the first
/// half of `Heritage.apply` in `passes/heritage.py`, as far as `upto` says.
///
/// `written` is the function written whole. Gives whether `simplify` left it
/// at rest (false when it was not run) and the function as it then is,
/// written whole.
///
/// # Errors
///
/// A [`Stop`], when this crate cannot do what the Python would. Nothing has
/// happened then that the caller could see.
pub fn heritage(
    written: &[i64],
    conventions: &Conventions,
    upto: Upto,
    host: &mut dyn Host,
) -> Result<(bool, Vec<i64>), Stop> {
    let mut function = wire::read(written)?;
    if upto >= Upto::ToCf {
        ssa::to_cf(&mut function)?;
    }
    if upto >= Upto::CallEffects {
        ssa::call_effects(&mut function, conventions)?;
    }
    if upto >= Upto::Cover {
        let places = ssa::cover(&mut function, conventions)?;
        if upto >= Upto::Clobber {
            ssa::clobber(&mut function, conventions, &places)?;
        }
        if upto >= Upto::Promote {
            ssa::promote(&mut function, conventions, &places)?;
        }
    }
    let mut rested = false;
    if upto >= Upto::Simplify {
        let mut apply = rewrite::Apply::new(&[Group::Simplify]);
        rested = simplify::simplify(&mut function, host, &mut apply)?;
    }
    Ok((rested, wire::write_whole(&function)?))
}

/// Lift the function at `entry` and do with it as [`heritage`] does: all of
/// `lift_function` of `passes/lift.py`, and then the first half of
/// `Heritage.apply`, as far as `upto` says.
///
/// `spans` are the function's blocks as the program has them, each from its
/// first address to one past its last, in the order of where they start.
///
/// # Errors
///
/// A [`Stop`], when this crate cannot do what the Python would. Nothing has
/// happened then that the caller could see.
pub fn lift(
    program: &mut dyn Program,
    machine: &Machine,
    entry: u64,
    spans: &[(u64, u64)],
    conventions: &Conventions,
    upto: Upto,
    host: &mut dyn Host,
) -> Result<(bool, Vec<i64>), Stop> {
    let function = lift::lift(program, machine, entry, spans)?;
    // ponytail: the function is written out and read back, so the steps after
    // see exactly what they see of a function the Python wrote. Hand it over
    // as it is when a profile shows the round trip.
    heritage(&wire::write_whole(&function)?, conventions, upto, host)
}

/// What the tests of more than one module share.
#[cfg(test)]
pub(crate) mod testing {
    use crate::kinds::opcode::{INT_ADD, INT_MULT, INT_SUB};
    use crate::number::{Number, mask};
    use crate::{Host, Stop};

    /// A host that can add, take away and multiply, which is all the tests
    /// fold. Of any other computation it says what `evaluate` says of one it
    /// does not work out.
    pub(crate) struct Arithmetic;

    impl Host for Arithmetic {
        fn evaluate(
            &mut self,
            opcode: u32,
            values: &[Number],
            _: &[u32],
            size: u32,
        ) -> Result<Option<Number>, Stop> {
            let mask = mask(size).ok_or(Stop::NotRepeated("too wide for this test"))?;
            let operate: fn(Number, Number) -> Number = match opcode {
                INT_ADD => Number::wrapping_add,
                INT_SUB => Number::wrapping_sub,
                INT_MULT => Number::wrapping_mul,
                _ => return Ok(None),
            };
            Ok(values
                .iter()
                .copied()
                .reduce(operate)
                .map(|found| found & mask))
        }

        fn extras(&mut self, _: u32) -> Result<u32, Stop> {
            Ok(0)
        }
    }
}

#[cfg(test)]
mod tests {
    use super::testing::Arithmetic;
    use super::*;
    use crate::carried::{Carried, More};
    use crate::function::testing::Build;
    use crate::kinds::{CALL, JUMP, READ, RETURN, WRITE};

    const REGISTER: u32 = 2;

    const fn register(offset: u64, size: u32) -> Place {
        Place {
            space: REGISTER,
            offset,
            size,
        }
    }

    /// Two registers for arguments, the first of them for the result, and
    /// one a callee keeps.
    fn conventions() -> Conventions {
        Conventions {
            bigendian: false,
            register: Some(REGISTER),
            unique: Some(1),
            ranks: vec![0, 3, 2, 1],
            arguments: vec![register(0, 8), register(8, 8)],
            results: vec![register(0, 8)],
            unaffected: vec![register(16, 8)],
            pointer: register(32, 8),
            extra_pop: 0,
        }
    }

    /// A function as decoded on which every step has something to do: it
    /// jumps to a block that reads half a register, calls, writes the half
    /// to another register and returns.
    fn decoded() -> Vec<i64> {
        let of = |place| Carried {
            at: None,
            more: More::Place(place),
        };
        let at = |address, more| Carried {
            at: Some(address),
            more,
        };
        let mut build = Build::new(&[64, 32]);
        let (entry, body) = (build.block(&[]), build.block(&[]));
        build.carrying(entry, JUMP, at(0x1000, More::Nothing), &[], &[], &[body]);
        let half = build.carrying(body, READ, of(register(0, 4)), &[], &[1], &[]);
        let half = build.result(half);
        let known = at(0x1004, More::Target(0x2000));
        build.carrying(body, CALL, known, &[], &[], &[]);
        build.carrying(body, WRITE, of(register(8, 4)), &[half], &[], &[]);
        build.carrying(body, RETURN, at(0x1009, More::Nothing), &[], &[], &[]);
        wire::write_whole(&build.done()).unwrap()
    }

    #[test]
    fn each_stop_runs_the_steps_before_it_and_no_other() {
        let written = decoded();
        let conventions = conventions();
        let whole = |function: &function::Function| wire::write_whole(function).unwrap();

        // The function after each step, the steps run here one by one.
        let mut function = wire::read(&written).unwrap();
        let mut after = vec![written.clone()];
        ssa::to_cf(&mut function).unwrap();
        after.push(whole(&function));
        ssa::call_effects(&mut function, &conventions).unwrap();
        after.push(whole(&function));
        let places = ssa::cover(&mut function, &conventions).unwrap();
        after.push(whole(&function));
        ssa::clobber(&mut function, &conventions, &places).unwrap();
        after.push(whole(&function));
        ssa::promote(&mut function, &conventions, &places).unwrap();
        after.push(whole(&function));
        let mut apply = rewrite::Apply::new(&[Group::Simplify]);
        let rested = simplify::simplify(&mut function, &mut Arithmetic, &mut apply).unwrap();
        after.push(whole(&function));
        // Every step changed the function, so no stop is held against what
        // another stop gives.
        assert!(after.windows(2).all(|pair| pair[0] != pair[1]));

        for (number, expected) in after.iter().enumerate() {
            let upto = Upto::from_number(number as u32).unwrap();
            let found = heritage(&written, &conventions, upto, &mut Arithmetic).unwrap();
            let rests = upto == Upto::Simplify && rested;
            assert_eq!(found, (rests, expected.clone()), "stopped at {upto:?}");
        }
        assert_eq!(Upto::from_number(after.len() as u32), None);
    }
}

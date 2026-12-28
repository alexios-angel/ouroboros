//! A function in `ouro`'s decompiler, and the passes that work on one: the
//! lifting of a function, its `heritage`, its simplification and its raising
//! to structured control flow.
//!
//! Where the table below names a Python file, that part is a *twin* of the
//! file, which is in `src/ouroboros/passes/`. It does to a function what the
//! Python does, in the order it does it, and must leave the same function: the
//! same operations in the same blocks, and every value's readers in the same
//! order. When the two disagree the Rust is wrong. The other parts are here
//! alone.
//!
//! | Module         | What it is                                          |
//! |----------------|-----------------------------------------------------|
//! | `wire`         | the layout of `flat.py`                             |
//! | `function`     | the lists xDSL keeps (`xdsl/ir/core.py`)            |
//! | `dialects`     | every operation there is, declared once             |
//! | `kinds`        | what an operation is: one of those, or an open one  |
//! | `attribute`    | what an operation carries, as it looks from outside |
//! | `place`        | a run of bytes in a register, a temporary, the stack |
//! | `make`         | the operations the steps make often                 |
//! | `lift`         | `lift.py`: one function as decoded                  |
//! | `ssa`          | the steps of `ssa.py`, which `heritage.py` runs     |
//! | `prototype`    | `prototype.py`: what calls pass and a function takes |
//! | `reals`        | when `reals.py` and `lanes.py` have something to do |
//! | `frame`        | `frame.py`: the stack frame                         |
//! | `heritage`     | `Heritage.apply` of `heritage.py`: those, in order  |
//! | `simplify`     | the rules and the clean-ups, round after round      |
//! | `rewrite`      | how the rules are applied all over a function       |
//! | `worklist`     | the operations still to be looked at                |
//! | `rules`        | the rules of the group `simplify`                   |
//! | `known_bits`   | those of the group `known_bits`                     |
//! | `mba`          | the one of the group `mba`                          |
//! | `double_prec`  | those of the group `double_prec`                    |
//! | `cleanups`     | the clean-ups beside the rules                      |
//! | `dominance`    | `dominance.py`                                      |
//! | `regions`      | `clean_regions` of `simplify_regions.py`            |
//! | `liveness`     | what is live there, and the deleting of the rest    |
//! | `merge_blocks` | the merging of blocks that do the same, there       |
//! | `constants`    | `dataflow.py`: what can run, and what is one number |
//! | `folds`        | what `settle` of `known_bits.py` would still find   |
//! | `cfg_to_scf`   | `cfg_to_scf.py`: branches made `scf` operations     |
//! | `structuring`  | `Structuring.apply` of `structuring.py`             |
//! | `nested`       | what xDSL tells of operations that hold regions     |
//! | `loop_guards`  | `loop_guards.py`: a loop's guard made its test      |
//! | `tidy_scf`     | `tidy_scf.py`: what the lifting left over           |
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
//! Nothing here guesses. A pass that cannot go on stops with a [`Stop`], and
//! the function is what it was before. Where the pass is a twin, the Python
//! then runs on the function it still has. Where it is not, the function is
//! not decompiled, and the reason is told.
//!
//! Lifting asks a [`Program`] what the program holds, and `heritage` asks
//! [`Calls`] where each call goes. Nothing else is asked of the Python while
//! this crate works.

#![forbid(unsafe_code)]

use ouro_core::Opcode;
use rules::Rule;

mod attribute;
mod calls;
mod cfg_to_scf;
mod cleanups;
mod constants;
mod dialects;
mod dominance;
mod double_prec;
mod folds;
mod frame;
mod frame_sums;
mod function;
mod heritage;
pub mod kinds;
mod known_bits;
mod lanes;
mod lift;
mod liveness;
mod loop_guards;
mod make;
mod mba;
mod merge_blocks;
mod nested;
mod pairs;
mod place;
mod prototype;
mod reals;
mod regions;
mod rewrite;
mod rules;
mod simplify;
mod ssa;
mod structuring;
#[cfg(test)]
mod testing;
#[cfg(test)]
mod text;
mod tidy_scf;
mod wire;
mod worklist;

pub use attribute::{Attr, Attributes, Name};
pub use calls::{Called, Calls, Count, REAL};
pub use constants::Seen;
pub use folds::FOLDS;
pub use heritage::{Done, Upto};
pub use lift::{Callee, Machine, Program, Userop};
pub use ouro_core::Number;
pub use pairs::{Gives, Second};
pub use place::Place;
pub use prototype::Signature;
pub use ssa::{Conventions, Runs, StackArguments};
pub use structuring::Until;

/// Why a function was given back untouched.
#[derive(Clone, Debug, PartialEq, Eq, thiserror::Error)]
pub enum Stop {
    /// The numbers are not a function as `passes/pcode/flat.py` writes one.
    #[error("not a written function: {0}")]
    Malformed(&'static str),
    /// This crate cannot go on from here. The Python does where the pass is a
    /// twin.
    #[error("stopped: {0}")]
    NotRepeated(&'static str),
}

/// Which part of `simplify` to run. The parts exist so that a test can look at
/// each alone; `ouro` itself only asks for the whole.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Step {
    /// `simplify`: every part below, round after round, until nothing changes.
    Simplify,
    /// The rules of the groups asked, until none has an answer.
    Rules,
    /// Arguments of blocks made as narrow as they are read.
    NarrowArguments,
    /// A computation made twice kept once.
    MergeRepeats,
    /// Reads of memory that nobody reads taken out.
    DropUnusedLoads,
    /// What is dead taken out, and blocks merged.
    CleanRegions,
    /// `simplify`, and then a look at what is left in the function for the
    /// folds that `settle` of `passes/pcode/known_bits.py` runs after it.
    SimplifyAndLook,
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
            6 => Self::SimplifyAndLook,
            _ => return None,
        })
    }
}

/// A group of rules, which a pass asks for by its name.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Group {
    /// Constants folded, what does nothing dropped, comparisons found again.
    Simplify,
    /// What follows from the bits of a value that are known.
    KnownBits,
    /// Arithmetic that was hidden in bitwise operations.
    Mba {
        /// The most variables an expression may have.
        variables: usize,
    },
    /// The halves of a wide number put together again.
    DoublePrec,
}

impl Group {
    /// The group of a name. Only `mba` goes by `variables`.
    #[must_use]
    pub fn named(name: &str, variables: usize) -> Option<Self> {
        Some(match name {
            "simplify" => Self::Simplify,
            "known_bits" => Self::KnownBits,
            "mba" => Self::Mba { variables },
            "double_prec" => Self::DoublePrec,
            _ => return None,
        })
    }

    /// The rules the group has for a computation, in the order they are asked.
    fn rules(self, opcode: Opcode) -> &'static [Rule] {
        match self {
            Self::Simplify => rules::of(opcode),
            Self::KnownBits => known_bits::of(opcode),
            Self::Mba { .. } => mba::of(opcode),
            Self::DoublePrec => double_prec::of(opcode),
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
/// [`Step::SimplifyAndLook`] answers as [`Step::Simplify`] does, and adds the
/// bit of each of the [`FOLDS`] that would find nothing in the function as
/// it is left.
///
/// # Errors
///
/// A [`Stop`], when the numbers are no function or a step cannot go on.
pub fn run(written: &[i64], step: Step, groups: &[Group]) -> Result<Vec<i64>, Stop> {
    let mut function = wire::read(written)?;
    let mut apply = rewrite::Apply::new(groups);
    let answered = match step {
        Step::Simplify => simplified(&mut function, &mut apply, false)?,
        Step::SimplifyAndLook => simplified(&mut function, &mut apply, true)?,
        Step::Rules => i64::from(rewrite::run_rules(&mut function, &mut apply)?),
        Step::NarrowArguments => i64::from(cleanups::narrow_arguments(&mut function)?),
        Step::MergeRepeats => i64::from(cleanups::merge_repeats(&mut function)?),
        Step::DropUnusedLoads => i64::from(cleanups::drop_unused_loads(&mut function)?),
        Step::CleanRegions => {
            let cleaned = regions::clean_regions(&mut function)?;
            i64::from(cleaned.changed) | (i64::from(cleaned.uncounted) << 1)
        }
    };
    wire::write(&function, answered)
}

/// `simplify` of a function, and what [`run`] answers for it: 1 when the
/// function came to rest and, after a `look`, the bit of each of the
/// [`FOLDS`] that would find nothing in the function as it is left.
fn simplified(
    function: &mut function::Function,
    apply: &mut rewrite::Apply,
    look: bool,
) -> Result<i64, Stop> {
    let rested = i64::from(simplify::simplify(function, apply)?);
    Ok(if look {
        rested | folds::nothing_for(function)
    } else {
        rested
    })
}

/// `simplify` of a function written whole, for one that is kept as its
/// numbers from one pass to the next: [`Step::Simplify`], or with `look`
/// [`Step::SimplifyAndLook`]. Gives what [`run`] answers for that step as its
/// second number, and the function as it then is, written whole.
///
/// # Errors
///
/// A [`Stop`], when the numbers are no function or a step cannot go on.
pub fn simplify_whole(
    written: &[i64],
    groups: &[Group],
    look: bool,
) -> Result<(i64, Vec<i64>), Stop> {
    let mut function = wire::read(written)?;
    let mut apply = rewrite::Apply::new(groups);
    let answered = simplified(&mut function, &mut apply, look)?;
    Ok((answered, wire::write_whole(&function)?))
}

/// Whether a rule of `groups` has an answer for some computation of a
/// written function. Nothing is changed.
///
/// # Errors
///
/// A [`Stop`], when the numbers are no function or a rule cannot go on.
pub fn fits(written: &[i64], groups: &[Group]) -> Result<bool, Stop> {
    let mut function = wire::read(written)?;
    rewrite::any_fits(&mut function, groups)
}

/// What [`constants`] found of a written function.
#[derive(Debug)]
pub struct Found {
    /// Whether each block can run, the blocks in the order they were written.
    pub runs: Vec<bool>,
    /// What is known of each value, the values in the order they were written.
    pub seen: Vec<Seen>,
}

/// Which blocks of a written function can run, and which of its values are
/// one number whichever way they are reached: `run` of `passes/pcode/dataflow.py`.
/// Nothing is changed; `propagate_constants` of the Python writes what this
/// finds.
///
/// # Errors
///
/// A [`Stop`], when this crate cannot say what the Python would find.
pub fn constants(written: &[i64]) -> Result<Found, Stop> {
    let function = wire::read(written)?;
    let found = constants::Constants::of(&function)?;
    Ok(Found {
        runs: found.runs,
        seen: found.seen,
    })
}

/// Take a function as decoded through `Heritage.apply` of
/// `passes/pcode/heritage.py`, as far as `upto` says: into SSA form, each call cut
/// down to the arguments it passes, the check of the stack guard taken out
/// and the stack frame recovered, with a `simplify` after each.
///
/// `written` is the function written whole, and `entry` where it starts.
/// `calls` answers where each call goes.
///
/// # Errors
///
/// A [`Stop`], when this crate cannot do what the Python would. Nothing has
/// happened then that the caller could see.
pub fn heritage(
    written: &[i64],
    conventions: &Conventions,
    entry: u64,
    upto: Upto,
    calls: &mut dyn Calls,
) -> Result<Done, Stop> {
    let mut function = wire::read(written)?;
    heritage::apply(&mut function, conventions, entry, upto, calls)
}

/// Take a written function through `Structuring.apply` of
/// `passes/pcode/structuring.py`, as far as `until` says, and describe what is left
/// of it: its blocks and branches raised to `scf.if`, `scf.index_switch` and
/// `scf.while`. The function has to be the body of a `func.func` that gives
/// no value back.
///
/// # Errors
///
/// A [`Stop`], when this crate cannot do what the Python would, and where
/// the Python would refuse the function or leave it as it is. Nothing has
/// happened then that the caller could see.
pub fn structure(written: &[i64], until: Until) -> Result<Vec<i64>, Stop> {
    let mut function = wire::read(written)?;
    structuring::apply(&mut function, until)
}

/// How a function is laid out in the program: where it is entered, and its
/// blocks.
#[derive(Clone, Copy, Debug)]
pub struct Layout<'a> {
    /// The address the function is entered at.
    pub entry: u64,
    /// Its blocks as the program has them, each from its first address to
    /// one past its last, in the order of where they start.
    pub spans: &'a [(u64, u64)],
}

/// Lift a function and do with it as [`heritage`] does: all of
/// `lift_function` of `passes/pcode/lift.py`, and then `Heritage.apply`, as far as
/// `upto` says.
///
/// # Errors
///
/// A [`Stop`], when this crate cannot do what the Python would. Nothing has
/// happened then that the caller could see.
pub fn lift(
    program: &mut dyn Program,
    machine: &Machine,
    layout: Layout<'_>,
    conventions: &Conventions,
    upto: Upto,
    calls: &mut dyn Calls,
) -> Result<Done, Stop> {
    let function = lift::lift(program, machine, layout.entry, layout.spans)?;
    // ponytail: the function is written out and read back, so the steps after
    // see exactly what they see of a function the Python wrote. Hand it over
    // as it is when a profile shows the round trip.
    let written = wire::write_whole(&function)?;
    heritage(&written, conventions, layout.entry, upto, calls)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::NewOp;
    use crate::function::testing::{Build, text};
    use crate::kinds::Pcode;
    use ouro_core::Opcode::IntAdd;

    /// What is left of a function that was written as these numbers.
    fn shown(numbers: &[i64]) -> Vec<String> {
        text(&wire::read(numbers).unwrap())
    }

    #[test]
    fn a_function_comes_out_as_numbers_like_it_went_in() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[]);
        let [two, three] = [2, 3].map(|number| build.constant(entry, number, 0));
        let five = build.op(entry, IntAdd, &[two, three], 0);
        build.append(entry, NewOp::reading(Pcode::Store, &[five, five]));
        build.append(entry, NewOp::reading(Pcode::RETURN, &[]));
        let numbers = wire::write_whole(&build.done()).unwrap();
        let groups = [Group::Simplify];

        let (rested, left) = simplify_whole(&numbers, &groups, false).unwrap();
        assert_eq!(rested, 1);
        assert_eq!(
            shown(&left),
            ["^0(): v0 = const 5; store(v0, v0); return()"]
        );
        // The other door gives a list of what changed, with the answer second.
        let answer = run(&numbers, Step::Simplify, &groups).unwrap();
        assert_eq!(answer[..2], [1, 1]);
        assert!(answer.len() > 2);
        assert_eq!(structure(&numbers, Until::Lifted).unwrap()[0], 2);
    }
}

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
//! | `outside`      | a function as whoever is outside this crate has it  |
//! | `edit`         | a function changed from there, an operation at a time |
//! | `dialects`     | every operation there is, declared once             |
//! | `stop`         | why the work on a function ended before it was done |
//! | `kinds`        | what an operation is: one of those, or an open one  |
//! | `attribute`    | what an operation carries, as it looks from outside |
//! | `place`        | a run of bytes in a register, a temporary, the stack |
//! | `make`         | the operations the steps make often                 |
//! | `program`      | what is asked of the program a function is read from |
//! | `flow`         | what a function does, as its p-code says it         |
//! | `conventions`  | what the language and the calling convention say    |
//! | `lift`         | one function as decoded                             |
//! | `direct`       | one function in SSA form, without the steps between |
//! | `ssa`          | the steps that put a function into SSA form         |
//! | `calls`        | what each call passes                               |
//! | `restored`     | there: registers put back before a call              |
//! | `pairs`        | results that take two registers                     |
//! | `prototype`    | what a function takes and gives                     |
//! | `reals`        | which registers carry floating-point numbers        |
//! | `lanes`        | such numbers taken out of the wide registers        |
//! | `same_work`    | what every way to a block works out alike           |
//! | `frame`        | the stack frame                                     |
//! | `stack_parameters` | there: what the function itself takes from the stack |
//! | `heritage`     | those steps in their order                          |
//! | `known`        | what the two below go by, and ask of the program    |
//! | `objects`      | where each global object of the program lies        |
//! | `types`        | what the addresses in a function are addresses of   |
//! | `addresses`    | there: what a number is the address of              |
//! | `texts`        | there: the text at an address                       |
//! | `accesses`     | there: reads across the end of an object, in halves |
//! | `bases`        | there: addresses an index is added to               |
//! | `places`       | there: addresses that are kept or compared          |
//! | `differences`  | there: addresses taken from one another             |
//! | `widths`       | there: how much is used of what is passed and given |
//! | `structures`   | what the parameters that are pointers point at      |
//! | `unread`       | parts of registers forgotten that nothing reads     |
//! | `results`      | results taken away that are left over from before   |
//! | `simplify`     | the rules and the clean-ups, round after round      |
//! | `rewrite`      | how the rules are applied all over a function       |
//! | `worklist`     | the operations still to be looked at                |
//! | `inputs`       | what a computation and its inputs were given        |
//! | `rules`        | the rules of the group `simplify`                   |
//! | `known_bits`   | those of the group `known_bits`                     |
//! | `mba`          | the one of the group `mba`                          |
//! | `double_prec`  | those of the group `double_prec`                    |
//! | `cleanups`     | the clean-ups beside the rules                      |
//! | `repeats`      | there: what is worked out twice                     |
//! | `dominance`    | `dominance.py`                                      |
//! | `regions`      | `clean_regions` of `simplify_regions.py`            |
//! | `liveness`     | what is live there, and the deleting of the rest    |
//! | `wanted`       | there: whether anything depends on every argument   |
//! | `merge_blocks` | the merging of blocks that do the same, there       |
//! | `folds`        | what is settled put in its place, with the rules    |
//! | `switches`     | jumps through a table made switches                 |
//! | `constants`    | what can run, and what is one number wherever it does |
//! | `structuring`  | a function raised to structured control flow        |
//! | `cfg_to_scf`   | its first step: branches made `scf` operations      |
//! | `loop_guards`  | then: a loop's guard made its test                  |
//! | `tidy_scf`     | and last: what the lifting left over taken out      |
//! | `nested`       | what those steps ask of a function with regions     |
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
//! Lifting asks a [`Program`] what the program holds, `heritage` asks
//! [`Calls`] where each call goes, and [`settle`] asks a [`Memory`] what is
//! stored where the program cannot change it. Nothing else is asked of the
//! Python while this crate works.

#![forbid(unsafe_code)]

use answer::Rule;
use ouro_core::Opcode;

mod accesses;
mod addresses;
mod answer;
mod attribute;
mod bases;
mod calls;
mod cfg_to_scf;
mod cleanups;
mod constants;
mod conventions;
mod dialects;
mod differences;
mod direct;
mod dominance;
mod double_prec;
pub mod edit;
mod flow;
mod folds;
mod frame;
mod frame_sums;
mod function;
mod given;
mod heritage;
mod inputs;
pub mod kinds;
mod known;
mod known_bits;
mod lanes;
mod lift;
mod liveness;
mod loop_guards;
mod make;
mod mba;
mod merge_blocks;
mod nested;
pub mod objects;
mod outside;
mod pairs;
mod place;
mod places;
mod program;
mod prototype;
mod reals;
mod redundant;
mod regions;
mod repeats;
mod restored;
mod results;
mod rewrite;
mod rules;
mod same_sum;
mod same_work;
mod simplify;
mod sought;
mod ssa;
mod stack_checks;
mod stack_parameters;
mod stop;
mod structures;
mod structuring;
mod switches;
#[cfg(test)]
mod testing;
mod text;
mod texts;
mod tidy_scf;
#[cfg(test)]
mod told;
mod types;
mod unread;
mod wanted;
mod web;
mod widths;
mod wire;
mod worklist;

pub use attribute::{Attr, Attributes, Name};
pub use calls::{Called, Calls, Count, REAL};
pub use conventions::{Conventions, StackArguments};
pub use folds::Memory;
pub use frame::reaches::{Reach, Reached};
pub use function::{Block, BlockId, Function, Op, OpId, Use, ValueId};
pub use heritage::{Done, Upto};
pub use known::{Context, Known, Referred};
pub use ouro_core::Number;
pub use pairs::{Gives, Second};
pub use place::{Place, Runs};
pub use program::{Callee, Machine, Program, Userop};
pub use prototype::{Signature, Structure};
pub use stop::Stop;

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
    /// Branches on what is known gone one way: one of the folds of [`settle`],
    /// which a pass of the Python's asks for alone.
    FoldBranches,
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
            6 => Self::FoldBranches,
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
/// The first number of the answer is what the step itself answered. For
/// [`Step::Simplify`] it is 1 when the function came to rest. For the others
/// it is 1 when the step changed something; [`Step::CleanRegions`] adds 2
/// when an argument went that did not count as a change.
///
/// # Errors
///
/// A [`Stop`], when the numbers are no function or a step cannot go on.
pub fn run(written: &[i64], step: Step, groups: &[Group]) -> Result<Vec<i64>, Stop> {
    let mut function = wire::read(written)?;
    let mut apply = rewrite::Apply::new(groups);
    let answered = match step {
        Step::Simplify => i64::from(simplify::simplify(&mut function, &mut apply)?),
        Step::Rules => i64::from(rewrite::run_rules(&mut function, &mut apply)?),
        Step::NarrowArguments => i64::from(cleanups::narrow_arguments(&mut function)?),
        Step::MergeRepeats => i64::from(repeats::merge_repeats(&mut function)?),
        Step::DropUnusedLoads => i64::from(cleanups::drop_unused_loads(&mut function)?),
        Step::CleanRegions => {
            let cleaned = regions::clean_regions(&mut function)?;
            i64::from(cleaned.changed) | (i64::from(cleaned.uncounted) << 1)
        }
        Step::FoldBranches => i64::from(folds::fold_branches(&mut function)?),
    };
    wire::write(&function, answered)
}

/// Fold everything that is settled in a written function until nothing more
/// is, and describe what is left of it: `simplify` with the rules of `groups`,
/// loads of what `memory` says is stored for good, jumps through a table made
/// switches, and what is one number on every way that can run. The second
/// number of the answer is 1 when the function came to rest. Run again on it
/// then, with the same groups or fewer, this would change nothing.
///
/// # Errors
///
/// A [`Stop`], when the numbers are no function or a step cannot go on.
pub fn settle(
    written: &[i64],
    groups: &[Group],
    memory: &mut Memory<'_>,
) -> Result<Vec<i64>, Stop> {
    let mut function = wire::read(written)?;
    let rested = folds::settle(&mut function, &mut rewrite::Apply::new(groups), memory)?;
    wire::write(&function, i64::from(rested))
}

/// Make values of the variables a written function reads and writes by their
/// places, and `simplify` what that gives. A variable read before anything
/// wrote it is 0. The first number of the answer is 1 when the function came
/// to rest.
///
/// # Errors
///
/// A [`Stop`], when the numbers are no function or a step cannot go on.
pub fn promote(written: &[i64]) -> Result<Vec<i64>, Stop> {
    let mut function = wire::read(written)?;
    ssa::promote_all(&mut function)?;
    let mut apply = rewrite::Apply::new(&[Group::Simplify]);
    let rested = simplify::simplify(&mut function, &mut apply)?;
    wire::write(&function, i64::from(rested))
}

/// Take a function as decoded as far as `upto` says: into SSA form, each call
/// cut down to the arguments it passes, the check of the stack guard taken
/// out and the stack frame recovered, with a `simplify` after each.
///
/// `written` is the function written whole, and `entry` where it starts.
/// `calls` answers where each call goes.
///
/// # Errors
///
/// A [`Stop`], when the numbers are no function or a step cannot go on.
pub fn heritage(
    written: &[i64],
    conventions: &Conventions,
    entry: u64,
    upto: Upto,
    calls: &mut dyn Calls,
) -> Result<Done, Stop> {
    let begun = heritage::Begun::decoded(wire::read(written)?);
    heritage::apply(begun, (conventions, entry), upto, calls)
}

/// Raise a written function's blocks and branches to `scf.if`,
/// `scf.index_switch` and `scf.while`, and describe what is left of it. Gives
/// with it why the function is left as blocks and branches, for one that is:
/// then it is only cleaned up. The function must give no value back by its
/// `func.func`.
///
/// # Errors
///
/// A [`Stop`], when the numbers are no function or the pass cannot go on.
pub fn structure(written: &[i64]) -> Result<(Option<&'static str>, Vec<i64>), Stop> {
    let mut function = wire::read(written)?;
    let why = structuring::structure(&mut function)?;
    Ok((why, wire::write(&function, 0)?))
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

/// Lift a function from its p-code, and do with it as [`heritage`] does.
///
/// # Errors
///
/// A [`Stop`], when `program` gives one, when its p-code is not such as an
/// instruction has, or when a step cannot go on.
pub fn lift_by_steps(
    program: &mut dyn Program<'_>,
    machine: &Machine,
    layout: Layout<'_>,
    conventions: &Conventions,
    upto: Upto,
    calls: &mut dyn Calls,
) -> Result<Done, Stop> {
    let flow = flow::of(program, machine, (layout.entry, layout.spans))?;
    let begun = heritage::Begun::decoded(lift::decoded(&flow)?);
    heritage::apply(begun, (conventions, layout.entry), upto, calls)
}

/// The same in less time. What nothing depends on is never made, where the
/// steps make it and take it out again. So the operations of a block may
/// stand in another order.
///
/// # Errors
///
/// As [`lift_by_steps`].
pub fn lift(
    program: &mut dyn Program<'_>,
    machine: &Machine,
    layout: Layout<'_>,
    conventions: &Conventions,
    upto: Upto,
    calls: &mut dyn Calls,
) -> Result<Done, Stop> {
    if upto < Upto::Simplify {
        return lift_by_steps(program, machine, layout, conventions, upto, calls);
    }
    let flow = flow::of(program, machine, (layout.entry, layout.spans))?;
    let around = (conventions, layout.entry);
    let begun = match direct::of(&flow, around, calls)? {
        Some(begun) => begun,
        None => heritage::Begun::decoded(lift::decoded(&flow)?),
    };
    heritage::apply(begun, around, upto, calls)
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

        let five = ["^0(): v0 = const 5; store(v0, v0); return()"];
        let mut function = Function::from_numbers(&numbers).unwrap();
        assert_eq!(function.fits(&groups), Ok(true));
        assert_eq!(function.to_numbers().unwrap(), numbers);
        assert_eq!(function.simplify(&groups), Ok(true));
        assert_eq!(shown(&function.to_numbers().unwrap()), five);
        assert_eq!(function.fits(&groups), Ok(false));
        let mut function = Function::from_numbers(&numbers).unwrap();
        assert_eq!(function.settle(&groups, &mut |_, _| None), Ok(true));
        assert_eq!(shown(&function.to_numbers().unwrap()), five);
        // The other door gives a list of what changed, with the answer first.
        let answer = run(&numbers, Step::Simplify, &groups).unwrap();
        assert_eq!(answer[0], 1);
        assert!(answer.len() > 1);
    }
}

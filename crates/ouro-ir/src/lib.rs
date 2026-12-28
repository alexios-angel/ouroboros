//! `simplify` of `ouro`'s decompiler, the lifting of a function, all of its
//! `heritage` and its raising to structured control flow, compiled.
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
//! | `number`       | the Python's whole numbers, in 512 bits             |
//! | `worklist`     | `xdsl/utils/worklist.py`                            |
//! | `rewrite`      | how a rule is applied (`rules.py`, xDSL's rewriter) |
//! | `rules`        | the rules of the group `simplify` (`simplify.py`)   |
//! | `known_bits`   | those of the group `known_bits` (`known_bits.py`)   |
//! | `mba`          | the one of the group `mba` (`mba.py`)               |
//! | `double_prec`  | those of the group `double_prec` (`double_prec.py`) |
//! | `cleanups`     | the three clean-ups of `simplify.py`                |
//! | `dominance`    | `dominance.py`                                      |
//! | `regions`      | `clean_regions` of `simplify_regions.py`            |
//! | `liveness`     | what is live there, and the deleting of the rest    |
//! | `merge_blocks` | the merging of blocks that do the same, there       |
//! | `simplify`     | the rounds of `simplify.py`                         |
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
//! The twin never guesses. Where the Python would do something this crate
//! does not repeat (a constant wider than 512 bits, an edge out of a branch it
//! does not know, anything that would raise an error there), it stops with a
//! [`Stop`], and the Python runs on the function it still has. So the crate
//! is free to be simple, and is still exact.
//!
//! Two things the twin asks of the Python while it works, through a [`Host`]:
//! what a computation of constants comes to, and whether two operations it
//! knows nothing more of carry the same attributes. Lifting asks a
//! [`Program`] what the program holds, and `heritage` asks [`Calls`] where
//! each call goes.

#![forbid(unsafe_code)]

use ouro_core::Opcode;

mod attribute;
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
mod lift;
mod liveness;
mod loop_guards;
mod make;
mod mba;
mod merge_blocks;
mod nested;
mod number;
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
mod text;
mod tidy_scf;
mod wire;
mod worklist;

pub use attribute::{Attr, Attributes, Name};
pub use constants::Seen;
pub use folds::FOLDS;
pub use heritage::{Done, Upto};
pub use lift::{Callee, Machine, Program, Userop};
pub use number::Number;
pub use place::Place;
pub use prototype::{Called, Calls, Count, Gives, Signature};
pub use rules::Rule;
pub use ssa::{Conventions, Runs};
pub use structuring::Until;

/// Why the twin gave a function back untouched.
#[derive(Clone, Debug, PartialEq, Eq, thiserror::Error)]
pub enum Stop {
    /// The numbers are not a function as `passes/pcode/flat.py` writes one.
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
        opcode: Opcode,
        values: &[Number],
        sizes: &[u32],
        size: u32,
    ) -> Result<Option<Number>, Stop>;

    /// A number that two operations of the Python's own tree share exactly
    /// when what they carry is equal, but for what this crate holds itself:
    /// a constant's number and what a branch hands on. Zero means an
    /// operation carries nothing, as one made here never does.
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

/// A group of rules, as `passes/pcode/rules.py` keeps them under a name.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Group {
    /// `simplify`: the rules of `passes/pcode/simplify.py`.
    Simplify,
    /// `known_bits`: the rules of `passes/pcode/known_bits.py`.
    KnownBits,
    /// `mba`: the rule of `passes/pcode/mba.py`.
    Mba {
        /// `mba.variables` as it stands for this run: the most variables an
        /// expression may have.
        variables: i64,
    },
    /// `double_prec`: the rules of `passes/pcode/double_prec.py`.
    DoublePrec,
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
            3 => Self::DoublePrec,
            _ => return None,
        })
    }

    /// The rules the group has for a computation, in the order they are
    /// asked: what `rules._GROUPS` holds for the group once its module is
    /// loaded. A test on the Python side holds the two against each other by
    /// name.
    #[must_use]
    pub fn rules(self, opcode: Opcode) -> &'static [Rule] {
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
        Step::Simplify => simplified(&mut function, &mut apply, false, host)?,
        Step::SimplifyAndLook => simplified(&mut function, &mut apply, true, host)?,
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

/// `simplify` of a function, and what [`run`] answers for it: 1 when the
/// function came to rest and, after a `look`, the bit of each of the
/// [`FOLDS`] that would find nothing in the function as it is left.
fn simplified(
    function: &mut function::Function,
    apply: &mut rewrite::Apply,
    look: bool,
    host: &mut dyn Host,
) -> Result<i64, Stop> {
    let rested = i64::from(simplify::simplify(function, host, apply)?);
    Ok(if look {
        rested | folds::nothing_for(function, host)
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
/// A [`Stop`], when this crate cannot do what the Python would. Nothing has
/// happened then that the caller could see.
pub fn simplify_whole(
    written: &[i64],
    groups: &[Group],
    look: bool,
    host: &mut dyn Host,
) -> Result<(i64, Vec<i64>), Stop> {
    let mut function = wire::read(written)?;
    let mut apply = rewrite::Apply::new(groups);
    let answered = simplified(&mut function, &mut apply, look, host)?;
    Ok((answered, wire::write_whole(&function)?))
}

/// Whether a rule of `groups` has an answer for some computation of a
/// written function: `any_fits` of `passes/pcode/rules.py`. Nothing is changed.
///
/// # Errors
///
/// A [`Stop`], when this crate cannot say what the Python would find.
pub fn fits(written: &[i64], groups: &[Group], host: &mut dyn Host) -> Result<bool, Stop> {
    let mut function = wire::read(written)?;
    rewrite::any_fits(&mut function, host, groups)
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
pub fn constants(written: &[i64], host: &mut dyn Host) -> Result<Found, Stop> {
    let function = wire::read(written)?;
    let found = constants::Constants::of(&function, host)?;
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
    host: &mut dyn Host,
    calls: &mut dyn Calls,
) -> Result<Done, Stop> {
    let mut function = wire::read(written)?;
    heritage::apply(&mut function, conventions, entry, upto, host, calls)
}

/// Take a written function through `Structuring.apply` of
/// `passes/pcode/structuring.py`, as far as `until` says, and describe what is left
/// of it: its blocks and branches raised to `scf.if`, `scf.index_switch` and
/// `scf.while`.
///
/// `exits` answers which class of way out a written operation is: a number
/// that two share exactly when they have one name and carry the same once
/// where a return came from is left out, and zero for a `func.return` that
/// carries nothing. The function has to be the body of a `func.func` that
/// gives no value back.
///
/// # Errors
///
/// A [`Stop`], when this crate cannot do what the Python would, and where
/// the Python would refuse the function or leave it as it is. Nothing has
/// happened then that the caller could see.
pub fn structure(
    written: &[i64],
    until: Until,
    host: &mut dyn Host,
    exits: &mut dyn FnMut(u32) -> Result<u32, Stop>,
) -> Result<Vec<i64>, Stop> {
    let mut function = wire::read(written)?;
    structuring::apply(&mut function, until, host, exits)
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
    host: &mut dyn Host,
    calls: &mut dyn Calls,
) -> Result<Done, Stop> {
    let function = lift::lift(program, machine, layout.entry, layout.spans)?;
    // ponytail: the function is written out and read back, so the steps after
    // see exactly what they see of a function the Python wrote. Hand it over
    // as it is when a profile shows the round trip.
    let written = wire::write_whole(&function)?;
    heritage(&written, conventions, layout.entry, upto, host, calls)
}

/// What the tests of more than one module share.
#[cfg(test)]
pub(crate) mod testing {
    use ouro_core::Opcode;
    use rustc_hash::FxHashMap;

    use crate::number::{Number, mask};
    use crate::{Called, Calls, Conventions, Count, Gives, Host, Place, Runs, Stop};

    /// The spaces of the language these tests make their functions in.
    pub(crate) const TEMPORARY: u32 = 1;
    pub(crate) const REGISTER: u32 = 2;
    pub(crate) const MEMORY: u32 = 3;
    /// The function that reports an overwritten stack guard.
    pub(crate) const GUARD: &str = "__stack_chk_fail";
    /// A function that writes where its first argument says as many bytes as
    /// its second says.
    pub(crate) const WRITER: &str = "snprintf";

    /// The names of the spaces, by their numbers.
    pub(crate) fn spaces() -> [crate::Name; 4] {
        ["const", "unique", "register", "ram"].map(Into::into)
    }

    pub(crate) const fn register(offset: u64, size: u32) -> Place {
        Place {
            space: REGISTER,
            offset,
            size,
        }
    }

    /// Two registers for arguments, the first of them for the result, one a
    /// callee keeps, and the stack pointer. The least significant byte comes
    /// first, in a register and in memory.
    pub(crate) fn conventions() -> Conventions {
        Conventions {
            bigendian: false,
            register: Some(REGISTER),
            unique: Some(TEMPORARY),
            ranks: vec![0, 3, 2, 1],
            arguments: vec![register(0, 8), register(8, 8)],
            results: vec![register(0, 8)],
            unaffected: vec![register(16, 8)],
            pointer: register(32, 8),
            extra_pop: 0,
            integers: vec![register(0, 8), register(8, 8)],
            integer_result: Some(register(0, 8)),
            reals: vec![register(64, 16)],
            guards: vec![GUARD.into()],
            writes: vec![(WRITER.into(), 0, 1)],
            memory_bigendian: false,
            entered: vec![],
        }
    }

    /// What a test's program says of a callee it does not know.
    pub(crate) const NOBODY: Called = Called {
        name: None,
        count: Count::AsSet,
        gives: Gives::Unknown,
    };

    /// One thing [`Callees`] was asked.
    #[derive(Clone, Copy, PartialEq, Eq, Debug)]
    pub(crate) enum Question {
        At(u64),
        Through(u64),
        Nobody,
        Overwrites(u64),
        Conversions(u64),
        Depth,
    }

    /// A program as a test says it is: the functions at addresses, what is
    /// imported at slots, which registers functions leave changed, and how
    /// many values the format texts at addresses ask for. Of anything else it
    /// knows nothing. It keeps what it was asked, in order.
    #[derive(Default)]
    pub(crate) struct Callees {
        pub at: FxHashMap<u64, Called>,
        pub through: FxHashMap<u64, Called>,
        pub overwrites: FxHashMap<u64, Runs>,
        pub formats: FxHashMap<u64, u32>,
        pub depth: i64,
        pub asked: Vec<Question>,
    }

    impl Calls for Callees {
        fn at(&mut self, target: u64) -> Result<Called, Stop> {
            self.asked.push(Question::At(target));
            Ok(self.at.get(&target).cloned().unwrap_or(NOBODY))
        }

        fn through(&mut self, slot: u64) -> Result<Called, Stop> {
            self.asked.push(Question::Through(slot));
            Ok(self.through.get(&slot).cloned().unwrap_or(NOBODY))
        }

        fn nobody(&mut self) -> Result<Called, Stop> {
            self.asked.push(Question::Nobody);
            Ok(NOBODY)
        }

        fn overwrites(&mut self, target: u64) -> Result<Option<Runs>, Stop> {
            self.asked.push(Question::Overwrites(target));
            Ok(self.overwrites.get(&target).cloned())
        }

        fn conversions(&mut self, address: u64) -> Result<Option<u32>, Stop> {
            self.asked.push(Question::Conversions(address));
            Ok(self.formats.get(&address).copied())
        }

        fn depth(&mut self) -> Result<i64, Stop> {
            self.asked.push(Question::Depth);
            Ok(self.depth)
        }
    }

    /// A host that can add, take away and multiply, which is all the tests
    /// fold. Of any other computation it says what `evaluate` says of one it
    /// does not work out.
    pub(crate) struct Arithmetic;

    impl Host for Arithmetic {
        fn evaluate(
            &mut self,
            opcode: Opcode,
            values: &[Number],
            _: &[u32],
            size: u32,
        ) -> Result<Option<Number>, Stop> {
            let mask = mask(size).ok_or(Stop::NotRepeated("too wide for this test"))?;
            let operate: fn(Number, Number) -> Number = match opcode {
                Opcode::IntAdd => Number::wrapping_add,
                Opcode::IntSub => Number::wrapping_sub,
                Opcode::IntMult => Number::wrapping_mul,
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

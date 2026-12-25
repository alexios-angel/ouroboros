//! `Heritage.apply` of `passes/heritage.py`: the steps that take a function
//! as decoded to the form the passes after it work on, in their order.
//!
//! | Steps                                     | What they leave                      |
//! |-------------------------------------------|--------------------------------------|
//! | `to_cf` to `promote`, then `simplify`     | SSA form ([`crate::ssa`])            |
//! | `trim_calls`, `simplify`, `own_signature` | each call with the arguments it passes, and what the function itself takes ([`crate::prototype`]) |
//! | [`drop_stack_checks`], `simplify`         | no check of the stack guard          |
//! | `recover_frame`, `simplify`               | the stack frame ([`crate::frame`])   |

use crate::carried::More;
use crate::frame::recover_frame;
use crate::frame_sums::gather_constants;
use crate::function::{BlockId, Function, NewOp};
use crate::kinds::{BRANCH, HIGH_CALL, SPLIT};
use crate::prototype::{Calls, Signature, own_signature, trim_calls, trim_returns};
use crate::regions::erase_unreachable_blocks;
use crate::ssa::{self, Changes, Conventions, Runs, Variables};
use crate::{Group, Host, Stop, rewrite, simplify, wire};

/// How far [`apply`] goes. The stops before the last exist so that a test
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
    /// The `simplify` that ends `into_ssa`.
    Simplify,
    /// `trim_calls` and `join_returns`.
    TrimCalls,
    /// The `simplify` of `recover_prototypes`.
    Trimmed,
    /// `own_signature`.
    Signature,
    /// `drop_stack_checks`.
    StackChecks,
    /// The `simplify` after it.
    Checked,
    /// `recover_frame`.
    Frame,
    /// The last `simplify`.
    Framed,
}

impl Upto {
    /// Every stop, in the order of the steps.
    pub const ALL: [Self; 14] = [
        Self::Written,
        Self::ToCf,
        Self::CallEffects,
        Self::Cover,
        Self::Clobber,
        Self::Promote,
        Self::Simplify,
        Self::TrimCalls,
        Self::Trimmed,
        Self::Signature,
        Self::StackChecks,
        Self::Checked,
        Self::Frame,
        Self::Framed,
    ];

    /// The stop the Python names by this number.
    #[must_use]
    pub fn from_number(number: u32) -> Option<Self> {
        Self::ALL.get(number as usize).copied()
    }
}

/// A function as [`apply`] leaves it, and what was found of it on the way.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Done {
    /// Whether the function is at rest: the step it stopped after was a
    /// `simplify`, and that one changed nothing in its last round.
    pub rested: bool,
    /// The function, written whole.
    pub function: Vec<i64>,
    /// What `own_signature` found, once it ran.
    pub signature: Option<Signature>,
    /// Which registers a call of the function may leave changed, once that
    /// was looked for. `None` as well where it is not known.
    pub overwrites: Option<Runs>,
    /// What `recover_frame` found, once it ran: where each object in the
    /// stack frame starts, counted from the stack pointer on entry, and how
    /// many bytes it is.
    pub frame: Option<Vec<(i64, i64)>>,
}

/// `drop_stack_checks`: take out the compiler's check of its stack guard,
/// which is not the program's logic. A branch one of whose ways starts by
/// reporting the guard overwritten goes the other way.
pub(crate) fn drop_stack_checks(
    function: &mut Function,
    conventions: &Conventions,
) -> Result<(), Stop> {
    let mut changed = false;
    let blocks: Vec<BlockId> = function.blocks_in_order().collect();
    for block in blocks {
        let Some(last) = function[block].last_op else {
            continue;
        };
        if function[last].kind != SPLIT {
            continue;
        }
        let handed = function
            .handed(last)
            .ok_or(Stop::Malformed("a branch two ways that hands nothing on"))?;
        let [then, other] = function[last].successors[..] else {
            return Err(Stop::Malformed("a branch two ways that has not two"));
        };
        // A way that may fail, the way then left, and which of the two that is.
        for (failing, left, which) in [(then, other, 1), (other, then, 0)] {
            if !reports_the_guard(function, failing, conventions)? {
                continue;
            }
            let (first, count) = handed[which];
            let passed = function[last]
                .operands
                .get(first..first + count)
                .ok_or(Stop::NotRepeated(
                    "a branch that says it hands more than it reads",
                ))?
                .to_vec();
            // `Rewriter.replace_op`: the new branch goes in after the old
            // one, which is then taken out.
            let made = function.create(NewOp::reading(BRANCH, &passed).leading_to(&[left]));
            function.insert_after(made, last)?;
            function.erase_op(last, true)?;
            changed = true;
            break;
        }
    }
    if changed {
        erase_unreachable_blocks(function)?;
    }
    Ok(())
}

/// Whether a block starts with a call of one of `GUARD_FAILURES`: the
/// functions a compiler calls when its stack guard was overwritten.
fn reports_the_guard(
    function: &Function,
    block: BlockId,
    conventions: &Conventions,
) -> Result<bool, Stop> {
    let Some(first) = function[block].first_op else {
        return Ok(false);
    };
    if function[first].kind != HIGH_CALL {
        return Ok(false);
    }
    match function.carried(first)?.more {
        More::Named(name) => Ok(conventions.guards.contains(&name)),
        _ => Err(Stop::Malformed("a call by name that has none")),
    }
}

/// One `simplify`, with the rules of its own group. True when the function
/// came to rest.
fn simplify_once(function: &mut Function, host: &mut dyn Host) -> Result<bool, Stop> {
    let mut apply = rewrite::Apply::new(&[Group::Simplify]);
    simplify::simplify(function, host, &mut apply)
}

/// Take a function as decoded, which starts at `entry`, through the steps of
/// `Heritage.apply`, as far as `upto` says.
pub(crate) fn apply(
    function: &mut Function,
    conventions: &Conventions,
    entry: u64,
    upto: Upto,
    host: &mut dyn Host,
    calls: &mut dyn Calls,
) -> Result<Done, Stop> {
    let mut rested = false;
    let mut signature = None;
    let mut frame = None;
    // The registers and temporaries, which `cover` finds and the two steps
    // after it work on.
    let mut places = Vec::new();
    let mut changes = Changes::default();
    for step in Upto::ALL {
        if step > upto {
            break;
        }
        // Only a `simplify` leaves a function at rest, and any step after
        // it ends that.
        rested = false;
        match step {
            Upto::Written => {}
            Upto::ToCf => ssa::to_cf(function)?,
            Upto::CallEffects => {
                changes = ssa::overwritten(function, conventions, entry, calls)?;
                ssa::call_effects(function, conventions, &changes)?;
            }
            Upto::Cover => places = ssa::cover(function, Variables::registers(conventions))?,
            Upto::Clobber => ssa::clobber(function, conventions, &places, &changes)?,
            Upto::Promote => ssa::promote(function, conventions, &places)?,
            Upto::Simplify | Upto::Trimmed | Upto::Checked | Upto::Framed => {
                rested = simplify_once(function, host)?;
            }
            Upto::TrimCalls => {
                trim_calls(function, conventions, calls)?;
                trim_returns(function)?;
            }
            Upto::Signature => signature = Some(own_signature(function, conventions)?),
            Upto::StackChecks => drop_stack_checks(function, conventions)?,
            Upto::Frame => {
                if gather_constants(function, conventions)? {
                    simplify_once(function, host)?;
                }
                frame = Some(recover_frame(function, conventions)?);
            }
        }
    }
    Ok(Done {
        rested,
        function: wire::write_whole(function)?,
        signature,
        overwrites: changes.remove(&entry).flatten(),
        frame,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::carried::{Carried, Place};
    use crate::function::ValueId;
    use crate::function::testing::{Build, readers, text};
    use crate::kinds::opcode::INT_ADD;
    use crate::kinds::{CALL, CJUMP, JUMP, LOAD, READ, RETURN, STORE, WRITE};
    use crate::prototype::{Called, Count, Gives};
    use crate::testing::{Arithmetic, Callees, GUARD, conventions, register};

    /// The one type the functions of the first tests have: 64 bits.
    const QUAD: usize = 0;
    /// Where the functions of these tests start.
    const ENTRY: u64 = 0x1000;

    /// What a call by name carries.
    fn named(name: u32) -> Carried {
        Carried {
            at: None,
            more: More::Named(name),
        }
    }

    /// A function that goes one of two ways by a flag: to a block that calls
    /// the function named `name` and is handed the flag, or to one that
    /// returns the five it is handed. `swapped` puts the call on the second
    /// way, and `first` makes the call the first thing its block does.
    fn guarded(name: u32, swapped: bool, first: bool) -> Function {
        let mut build = Build::new(&[64]);
        let entry = build.block(&[]);
        let failed = build.block(&[QUAD]);
        let left = build.block(&[QUAD]);
        let flag = build.constant(entry, 1, QUAD);
        let five = build.constant(entry, 5, QUAD);
        let (fails, goes_on) = ((failed, &[flag][..]), (left, &[five][..]));
        if swapped {
            build.split(entry, flag, goes_on, fails);
        } else {
            build.split(entry, flag, fails, goes_on);
        }
        if !first {
            build.constant(failed, 3, QUAD);
        }
        build.carrying(failed, HIGH_CALL, named(name), &[], &[], &[]);
        build.carrying(failed, RETURN, Carried::default(), &[], &[], &[]);
        let handed = build.argument(left, 0);
        build.carrying(left, RETURN, Carried::default(), &[handed], &[], &[]);
        build.done()
    }

    #[test]
    fn a_branch_to_the_report_of_an_overwritten_guard_goes_the_other_way() {
        // The block that reported is gone, and the branch hands on what the
        // way that is left was handed.
        let expected = [
            "^0(): v2 = const 1; v3 = const 5; br(v3) -> ^2",
            "^2(v1): return(v1)",
        ];
        for swapped in [false, true] {
            let mut function = guarded(GUARD, swapped, true);
            drop_stack_checks(&mut function, &conventions()).unwrap();
            assert_eq!(text(&function), expected, "swapped: {swapped}");
            // The new branch is the only reader of what it hands on.
            let five = ValueId::new(3);
            assert_eq!(readers(&function, five).len(), 1);
        }
    }

    #[test]
    fn any_other_branch_stays_as_it_is() {
        let untouched = |mut function: Function| {
            let before = text(&function);
            drop_stack_checks(&mut function, &conventions()).unwrap();
            assert_eq!(text(&function), before);
        };
        // A call of a function that reports nothing of the guard.
        untouched(guarded(GUARD + 1, false, true));
        // A block that does something before it reports.
        untouched(guarded(GUARD, false, false));
        untouched(guarded(GUARD, true, false));

        // A branch one way to the report.
        let mut build = Build::new(&[64]);
        let (entry, failed) = (build.block(&[]), build.block(&[]));
        build.branch(entry, failed, &[]);
        build.carrying(failed, HIGH_CALL, named(GUARD), &[], &[], &[]);
        build.carrying(failed, RETURN, Carried::default(), &[], &[], &[]);
        untouched(build.done());
    }

    #[test]
    fn when_both_ways_report_the_first_is_the_one_that_goes() {
        let mut build = Build::new(&[64]);
        let entry = build.block(&[]);
        let (one, other) = (build.block(&[]), build.block(&[]));
        let flag = build.constant(entry, 1, QUAD);
        build.split(entry, flag, (one, &[]), (other, &[]));
        for block in [one, other] {
            build.carrying(block, HIGH_CALL, named(GUARD), &[], &[], &[]);
            build.carrying(block, RETURN, Carried::default(), &[], &[], &[]);
        }
        let mut function = build.done();
        drop_stack_checks(&mut function, &conventions()).unwrap();
        let expected = [
            "^0(): v0 = const 1; br() -> ^2",
            "^2(): high.call[named#9](); return()",
        ];
        assert_eq!(text(&function), expected);
    }

    #[test]
    fn every_stop_has_its_number() {
        for (number, stop) in Upto::ALL.into_iter().enumerate() {
            assert_eq!(Upto::from_number(number as u32), Some(stop));
        }
        assert_eq!(Upto::from_number(14), None);
        assert!(Upto::ALL.windows(2).all(|pair| pair[0] < pair[1]));
    }

    /// Two registers for results, as a convention has that gives whole
    /// numbers back in one and fractions in another.
    fn two_results() -> Conventions {
        Conventions {
            results: vec![register(0, 8), register(24, 8)],
            ..conventions()
        }
    }

    /// A function as decoded on which every step has something to do. It
    /// keeps half a register on the stack, puts it into the low half of the
    /// result register, and then checks a flag: one way reports the stack
    /// guard overwritten, and the other returns.
    fn decoded() -> Vec<i64> {
        let of = |place: Place| Carried {
            at: None,
            more: More::Place(place),
        };
        let at = |address, more| Carried {
            at: Some(address),
            more,
        };
        let nothing = Carried::default;
        let (quad, half, byte) = (0, 1, 2);
        let mut build = Build::new(&[64, 32, 8]);
        let (entry, body) = (build.block(&[]), build.block(&[]));
        let (failed, left) = (build.block(&[]), build.block(&[]));
        build.carrying(entry, JUMP, at(0x1000, More::Nothing), &[], &[], &[body]);

        let pointer = build.carrying(body, READ, of(conventions().pointer), &[], &[quad], &[]);
        let pointer = build.result(pointer);
        let step = build.constant(body, (-8_i64) as u64, quad);
        let slot = build.op(body, INT_ADD, &[pointer, step], quad);
        let read = build.carrying(body, READ, of(register(40, 4)), &[], &[half], &[]);
        let read = build.result(read);
        build.carrying(body, STORE, nothing(), &[slot, read], &[], &[]);
        let back = build.op(body, LOAD, &[slot], half);
        build.carrying(body, WRITE, of(register(0, 4)), &[back], &[], &[]);
        let flag = build.carrying(body, READ, of(register(16, 1)), &[], &[byte], &[]);
        let flag = build.result(flag);
        let ways = [failed, left];
        build.carrying(body, CJUMP, at(0x1008, More::Nothing), &[flag], &[], &ways);

        build.carrying(
            failed,
            CALL,
            at(0x1010, More::Target(0x2000)),
            &[],
            &[],
            &[],
        );
        build.carrying(failed, RETURN, at(0x1015, More::Nothing), &[], &[], &[]);
        build.carrying(left, RETURN, at(0x1020, More::Nothing), &[], &[], &[]);
        wire::write_whole(&build.done()).unwrap()
    }

    /// A program whose function at 0x2000 reports the guard overwritten and
    /// takes no arguments.
    fn reporting() -> Callees {
        let mut calls = Callees::default();
        let reports = Called {
            name: Some(GUARD),
            count: Count::Exactly(0),
            gives: Gives::Unknown,
        };
        calls.at.insert(0x2000, reports);
        // It sets the first of the two results, and one register more.
        calls.overwrites.insert(0x2000, vec![(0, 8), (40, 44)]);
        calls
    }

    #[test]
    fn each_stop_runs_the_steps_before_it_and_no_other() {
        let written = decoded();
        let conventions = two_results();
        let mut calls = reporting();
        let host = &mut Arithmetic;

        // The function after each step, the steps run here one by one, and
        // whether each left it at rest.
        let mut function = wire::read(&written).unwrap();
        let mut after = vec![written.clone()];
        let mut rested = vec![false];
        let mut note = |function: &Function, rests: bool| {
            after.push(wire::write_whole(function).unwrap());
            rested.push(rests);
        };
        ssa::to_cf(&mut function).unwrap();
        note(&function, false);
        let changes = ssa::overwritten(&function, &conventions, ENTRY, &mut calls).unwrap();
        ssa::call_effects(&mut function, &conventions, &changes).unwrap();
        note(&function, false);
        let places = ssa::cover(&mut function, Variables::registers(&conventions)).unwrap();
        note(&function, false);
        ssa::clobber(&mut function, &conventions, &places, &changes).unwrap();
        note(&function, false);
        ssa::promote(&mut function, &conventions, &places).unwrap();
        note(&function, false);
        let rests = simplify_once(&mut function, host).unwrap();
        note(&function, rests);
        trim_calls(&mut function, &conventions, &mut calls).unwrap();
        trim_returns(&mut function).unwrap();
        note(&function, false);
        let rests = simplify_once(&mut function, host).unwrap();
        note(&function, rests);
        let signature = own_signature(&mut function, &conventions).unwrap();
        note(&function, false);
        drop_stack_checks(&mut function, &conventions).unwrap();
        note(&function, false);
        let rests = simplify_once(&mut function, host).unwrap();
        note(&function, rests);
        let frame = recover_frame(&mut function, &conventions).unwrap();
        note(&function, false);
        let rests = simplify_once(&mut function, host).unwrap();
        note(&function, rests);

        let overwrites = changes[&ENTRY].clone();
        assert_eq!(overwrites, Some(vec![(0, 8), (40, 44)]));

        // Every step changed the function, so no stop is held against what
        // another stop gives. Some `simplify` left it at rest, so a stop
        // that forgot to say so would show.
        assert_eq!(after.len(), Upto::ALL.len());
        assert!(after.windows(2).all(|pair| pair[0] != pair[1]));
        assert!(rested.contains(&true));
        assert_eq!(
            signature,
            Signature {
                params: 1,
                returns: true
            }
        );

        for (stop, (expected, rests)) in Upto::ALL.into_iter().zip(after.iter().zip(rested)) {
            let found =
                crate::heritage(&written, &conventions, ENTRY, stop, host, &mut calls).unwrap();
            let expected = Done {
                rested: rests,
                function: expected.clone(),
                signature: (stop >= Upto::Signature).then_some(signature),
                overwrites: overwrites.clone().filter(|_| stop >= Upto::CallEffects),
                frame: (stop >= Upto::Frame).then(|| frame.clone()),
            };
            assert_eq!(found, expected, "stopped at {stop:?}");
        }
    }
}

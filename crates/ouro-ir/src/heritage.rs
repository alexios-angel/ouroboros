//! The steps that take a function as decoded to the form the passes after them
//! work on, in their order.
//!
//! | Steps                                     | What they leave                      |
//! |-------------------------------------------|--------------------------------------|
//! | `to_cf` to `promote`, then `simplify`     | SSA form ([`crate::ssa`])            |
//! | `trim_calls`, `join_returns`, `simplify`  | each call with the arguments it passes ([`crate::calls`]), and results that take two registers ([`crate::pairs`]) |
//! | `find_pairs`, `recover_signature`         | what the function itself takes ([`crate::prototype`]), its floating-point numbers among it ([`crate::reals`]) |
//! | `take_from_lanes`                         | such numbers out of the wide registers they are kept in ([`crate::lanes`]) |
//! | [`drop_stack_checks`], `simplify`         | no check of the stack guard          |
//! | `recover_frame`, `simplify`               | the stack frame ([`crate::frame`])   |

use crate::calls::{Calls, trim_calls};
use crate::frame::recover_frame;
use crate::function::{BlockId, Function, NewOp, OpId};
use crate::kinds::{Cf, High, Kind};
use crate::lanes::take_from_lanes;
use crate::pairs::{Second, find_pairs, join_returns};
use crate::place::Place;
use crate::prototype::{Signature, recover_signature};
use crate::regions::erase_unreachable_blocks;
use crate::ssa::{self, Changes, Conventions, Runs, Variables};
use crate::{Group, Stop, rewrite, simplify};
use rustc_hash::FxHashMap;

/// How far [`apply`] goes. The stops before the last exist so that a test
/// can look at what each step leaves; `ouro` itself asks for them all.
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
    /// `find_pairs`, `recover_signature` and `take_from_lanes`.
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
pub struct Done {
    /// Whether the function is at rest: the step it stopped after was a
    /// `simplify`, and that one changed nothing in its last round.
    pub rested: bool,
    /// The function.
    pub function: Function,
    /// What `recover_signature` found, once it ran.
    pub signature: Option<Signature>,
    /// The functions a call takes a result of two registers from.
    pub pairs: Vec<u64>,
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
        if !matches!(function[last].kind, Kind::Cf(Cf::CondBranch { .. })) {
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
            if !reports_the_guard(function, failing, conventions) {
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
            let made = function.create(NewOp::reading(Cf::Branch, &passed).leading_to(&[left]));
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
fn reports_the_guard(function: &Function, block: BlockId, conventions: &Conventions) -> bool {
    let first = function[block].first_op.map(|first| &function[first].kind);
    matches!(first, Some(Kind::High(High::Call { callee, .. })) if conventions.guards.contains(callee))
}

/// One `simplify`, with the rules of its own group. True when the function
/// came to rest.
pub(crate) fn simplify_once(function: &mut Function) -> Result<bool, Stop> {
    let mut apply = rewrite::Apply::new(&[Group::Simplify]);
    simplify::simplify(function, &mut apply)
}

/// Work out what the function takes and gives, once its calls are cut down.
/// `pairs` are the functions whose results were just joined out of two
/// registers.
fn sign(
    function: &mut Function,
    conventions: &Conventions,
    (second, pairs): (Second, &[u64]),
) -> Result<Signature, Stop> {
    if !pairs.is_empty() {
        simplify_once(function)?;
    }
    let signature = recover_signature(function, conventions, second, &mut simplify_once)?;
    if take_from_lanes(function, conventions)? {
        simplify_once(function)?;
    }
    Ok(signature)
}

/// What the steps of [`apply`] work on and with, and what they found so far.
struct Steps<'a> {
    function: &'a mut Function,
    conventions: &'a Conventions,
    /// Where the function starts.
    entry: u64,
    calls: &'a mut dyn Calls,
    /// The registers and temporaries, which `cover` finds and the two steps
    /// after it work on.
    places: Vec<Place>,
    changes: Changes,
    /// Where each call goes that was cut down.
    targets: FxHashMap<OpId, u64>,
    second: Second,
    pairs: Vec<u64>,
    signature: Option<Signature>,
    frame: Option<Vec<(i64, i64)>>,
}

impl Steps<'_> {
    /// Run one step. Says whether it left the function at rest, which only a
    /// `simplify` does.
    fn run(&mut self, step: Upto) -> Result<bool, Stop> {
        let (function, conventions) = (&mut *self.function, self.conventions);
        match step {
            Upto::Written => {}
            Upto::ToCf => ssa::to_cf(function)?,
            Upto::CallEffects => {
                self.changes = ssa::overwritten(function, conventions, self.entry, self.calls)?;
                ssa::call_effects(function, conventions, &self.changes)?;
            }
            Upto::Cover => self.places = ssa::cover(function, Variables::registers(conventions))?,
            Upto::Clobber => ssa::clobber(function, conventions, &self.places, &self.changes)?,
            Upto::Promote => ssa::promote(function, conventions, &self.places)?,
            Upto::Simplify | Upto::Trimmed | Upto::Checked | Upto::Framed => {
                return simplify_once(function);
            }
            Upto::TrimCalls => {
                self.targets = trim_calls(function, conventions, self.calls)?;
                self.second = join_returns(function, conventions, self.calls.gives_pair()?)?;
            }
            Upto::Signature => {
                self.pairs = find_pairs(function, &self.targets)?;
                let found = (self.second, &self.pairs[..]);
                self.signature = Some(sign(function, conventions, found)?);
            }
            Upto::StackChecks => drop_stack_checks(function, conventions)?,
            Upto::Frame => {
                let frame = recover_frame(function, conventions, self.calls, &mut simplify_once)?;
                self.frame = Some(frame);
            }
        }
        Ok(false)
    }
}

/// A function some way along the steps.
pub(crate) struct Begun {
    pub function: Function,
    /// The last step it was taken through.
    pub after: Upto,
    /// What a call of each function may leave changed, once that was looked
    /// for.
    pub changes: Changes,
}

impl Begun {
    /// A function as decoded.
    pub(crate) fn decoded(function: Function) -> Self {
        Self {
            function,
            after: Upto::Written,
            changes: Changes::default(),
        }
    }
}

/// Take a function, which starts at `entry`, through the steps it has not
/// been through, as far as `upto` says.
pub(crate) fn apply(
    mut begun: Begun,
    (conventions, entry): (&Conventions, u64),
    upto: Upto,
    calls: &mut dyn Calls,
) -> Result<Done, Stop> {
    let mut steps = Steps {
        function: &mut begun.function,
        conventions,
        entry,
        calls,
        places: Vec::new(),
        changes: begun.changes,
        targets: FxHashMap::default(),
        second: Second::default(),
        pairs: Vec::new(),
        signature: None,
        frame: None,
    };
    let mut rested = false;
    let left = |step: &Upto| begun.after < *step && *step <= upto;
    for step in Upto::ALL.into_iter().filter(left) {
        rested = steps.run(step)?;
    }
    let (signature, pairs, frame) = (steps.signature, steps.pairs, steps.frame);
    let overwrites = steps.changes.remove(&entry).flatten();
    Ok(Done {
        rested,
        function: begun.function,
        signature,
        pairs,
        overwrites,
        frame,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::ValueId;
    use crate::function::testing::{Build, readers, text};
    use crate::kinds::Pcode;
    use crate::testing::{
        Callees, GUARD, NOBODY, back, conventions, printed, register, x86, x86_function,
    };
    use crate::wire;
    use crate::{Called, Count};
    use ouro_core::Opcode::IntAdd;

    /// The one type the functions of the first tests have: 64 bits.
    const QUAD: usize = 0;
    /// Where the functions of these tests start.
    const ENTRY: u64 = 0x1000;

    /// A block that calls the function of a name and returns nothing.
    fn calls(build: &mut Build, block: BlockId, name: &str) {
        build.append(block, NewOp::reading(High::call(name.into()), &[]));
        build.append(block, NewOp::reading(Pcode::RETURN, &[]));
    }

    /// A function that goes one of two ways by a flag: to a block that calls
    /// the function named `name` and is handed the flag, or to one that
    /// returns the five it is handed. `swapped` puts the call on the second
    /// way, and `first` makes the call the first thing its block does.
    fn guarded(name: &str, swapped: bool, first: bool) -> Function {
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
        calls(&mut build, failed, name);
        let handed = build.argument(left, 0);
        build.append(left, NewOp::reading(Pcode::RETURN, &[handed]));
        build.done()
    }

    #[test]
    fn what_joining_two_results_leaves_is_tidied_up_before_the_signature_is_read() {
        let body = "%n = \"pcode.int_add\"(%eight, %eight) : (i64, i64) -> i64\n";
        let body = body.to_owned() + &back(&["n", "rax"]);
        let signed = |pairs: &[u64]| {
            let mut function = x86_function(&body);
            let found = (Second::Unsaid, pairs);
            sign(&mut function, &x86(), found).unwrap();
            printed(&function)
        };
        assert!(signed(&[]).contains("int_add"));
        assert!(!signed(&[ENTRY]).contains("int_add"));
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
        untouched(guarded("abort", false, true));
        // A block that does something before it reports.
        untouched(guarded(GUARD, false, false));
        untouched(guarded(GUARD, true, false));

        // A branch one way to the report.
        let mut build = Build::new(&[64]);
        let (entry, failed) = (build.block(&[]), build.block(&[]));
        build.branch(entry, failed, &[]);
        calls(&mut build, failed, GUARD);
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
            calls(&mut build, block, GUARD);
        }
        let mut function = build.done();
        drop_stack_checks(&mut function, &conventions()).unwrap();
        let expected = [
            "^0(): v0 = const 1; br() -> ^2",
            "^2(): high.call[named#__stack_chk_fail](); return()",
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
        let of = |varnode: Place| Pcode::Read { varnode };
        let (quad, half, byte) = (0, 1, 2);
        let mut build = Build::new(&[64, 32, 8]);
        let (entry, body) = (build.block(&[]), build.block(&[]));
        let (failed, left) = (build.block(&[]), build.block(&[]));
        build.noted(entry, (Pcode::Branch, Some(0x1000)), &[], &[], &[body]);

        let pointer = build.op(body, of(conventions().pointer), &[], quad);
        let step = build.constant(body, (-8_i64) as u64, quad);
        let slot = build.op(body, IntAdd, &[pointer, step], quad);
        let read = build.op(body, of(register(40, 4)), &[], half);
        build.append(body, NewOp::reading(Pcode::Store, &[slot, read]));
        let back = build.op(body, Pcode::Load, &[slot], half);
        let varnode = register(0, 4);
        build.append(body, NewOp::reading(Pcode::Write { varnode }, &[back]));
        let flag = build.op(body, of(register(16, 1)), &[], byte);
        let split = (Pcode::CBranch, Some(0x1008));
        build.noted(body, split, &[flag], &[], &[failed, left]);

        let reports = (Pcode::call(0x2000), Some(0x1010));
        build.noted(failed, reports, &[], &[], &[]);
        build.noted(failed, (Pcode::RETURN, Some(0x1015)), &[], &[], &[]);
        build.noted(left, (Pcode::RETURN, Some(0x1020)), &[], &[], &[]);
        wire::write_whole(&build.done()).unwrap()
    }

    /// A program whose function at 0x2000 reports the guard overwritten and
    /// takes no arguments.
    fn reporting() -> Callees {
        let mut calls = Callees::default();
        let reports = Called {
            name: Some(GUARD.into()),
            count: Count::Exactly(0),
            ..NOBODY
        };
        calls.at.insert(0x2000, reports);
        // It sets the first of the two results, and one register more.
        calls.overwrites.insert(0x2000, vec![(0, 8), (40, 44)]);
        calls
    }

    /// The function of [`decoded`], taken through the steps one by one here.
    struct ByHand {
        function: Function,
        conventions: Conventions,
        calls: Callees,
        /// The function after each step, and whether that left it at rest.
        after: Vec<(Vec<i64>, bool)>,
    }

    impl ByHand {
        fn note(&mut self, rests: bool) {
            let written = wire::write_whole(&self.function).unwrap();
            self.after.push((written, rests));
        }

        fn simplify(&mut self) {
            let rests = simplify_once(&mut self.function).unwrap();
            self.note(rests);
        }

        /// The steps to SSA form. Gives which registers the function leaves changed.
        fn make_values(&mut self) -> Option<Runs> {
            ssa::to_cf(&mut self.function).unwrap();
            self.note(false);
            let conventions = self.conventions.clone();
            let changes = ssa::overwritten(&self.function, &conventions, ENTRY, &mut self.calls);
            let changes = changes.unwrap();
            ssa::call_effects(&mut self.function, &conventions, &changes).unwrap();
            self.note(false);
            let variables = Variables::registers(&conventions);
            let places = ssa::cover(&mut self.function, variables).unwrap();
            self.note(false);
            ssa::clobber(&mut self.function, &conventions, &places, &changes).unwrap();
            self.note(false);
            ssa::promote(&mut self.function, &conventions, &places).unwrap();
            self.note(false);
            self.simplify();
            changes[&ENTRY].clone()
        }

        /// The steps to what the function takes and gives.
        fn sign(&mut self) -> Signature {
            let (function, conventions) = (&mut self.function, &self.conventions);
            let targets = trim_calls(function, conventions, &mut self.calls).unwrap();
            let second = join_returns(function, conventions, false).unwrap();
            self.note(false);
            self.simplify();
            let (function, conventions) = (&mut self.function, &self.conventions);
            let pairs = find_pairs(function, &targets).unwrap();
            let found = sign(function, conventions, (second, &pairs)).unwrap();
            self.note(false);
            found
        }

        /// The steps to the stack frame. Gives the objects in it.
        fn frame(&mut self) -> Vec<(i64, i64)> {
            drop_stack_checks(&mut self.function, &self.conventions).unwrap();
            self.note(false);
            self.simplify();
            let rests = &mut |_: &mut Function| Ok(false);
            let (function, conventions) = (&mut self.function, &self.conventions);
            let frame = recover_frame(function, conventions, &mut self.calls, rests).unwrap();
            self.note(false);
            self.simplify();
            frame
        }
    }

    #[test]
    fn each_stop_runs_the_steps_before_it_and_no_other() {
        let written = decoded();
        let mut steps = ByHand {
            function: wire::read(&written).unwrap(),
            conventions: two_results(),
            calls: reporting(),
            after: vec![(written.clone(), false)],
        };
        let overwrites = steps.make_values();
        let signature = steps.sign();
        let frame = steps.frame();
        assert_eq!(overwrites, Some(vec![(0, 8), (40, 44)]));
        assert_eq!((signature.params, signature.returns), (1, true));

        // Every step changed the function, so no stop is held against what
        // another stop gives. Some `simplify` left it at rest, so a stop
        // that forgot to say so would show.
        let after = &steps.after;
        assert_eq!(after.len(), Upto::ALL.len());
        assert!(after.windows(2).all(|pair| pair[0].0 != pair[1].0));
        assert!(after.iter().any(|(_, rested)| *rested));

        for (stop, (function, rested)) in Upto::ALL.into_iter().zip(after) {
            let calls = &mut steps.calls;
            let found = crate::heritage(&written, &steps.conventions, ENTRY, stop, calls);
            let found = found.unwrap();
            let left = found.function.to_numbers();
            assert_eq!(left.as_ref(), Ok(function), "stopped at {stop:?}");
            let signature = (stop >= Upto::Signature).then(|| signature.clone());
            let overwrites = overwrites.clone().filter(|_| stop >= Upto::CallEffects);
            let frame = (stop >= Upto::Frame).then(|| frame.clone());
            assert_eq!((found.rested, found.pairs), (*rested, Vec::new()));
            assert_eq!(found.signature, signature, "stopped at {stop:?}");
            assert_eq!(found.overwrites, overwrites, "stopped at {stop:?}");
            assert_eq!(found.frame, frame, "stopped at {stop:?}");
        }
    }
}

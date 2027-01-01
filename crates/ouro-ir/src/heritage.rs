//! The steps that take a function as decoded to the form the passes after them
//! work on, in their order.
//!
//! | Steps                                     | What they leave                      |
//! |-------------------------------------------|--------------------------------------|
//! | `to_cf` to `promote`, then `simplify`     | SSA form ([`crate::ssa`])            |
//! | `trim_calls`, `join_returns`, `simplify`  | each call with the arguments it passes ([`crate::calls`]), and results that take two registers ([`crate::pairs`]) |
//! | `drop_stack_checks`                       | no check of the stack guard ([`crate::stack_checks`]) |
//! | `find_pairs`, `recover_signature`         | what the function itself takes ([`crate::prototype`]), its floating-point numbers among it ([`crate::reals`]) |
//! | `take_from_lanes`, `simplify`             | such numbers out of the wide registers they are kept in ([`crate::lanes`]) |
//! | `join_same_work`, `recover_frame`         | the stack frame ([`crate::frame`])   |
//! | `take_from_the_stack`, `simplify`         | what the function takes from the stack ([`crate::stack_parameters`]) |

use crate::calls::{Calls, trim_calls};
use crate::cleanups::narrow_arguments;
use crate::conventions::Conventions;
use crate::frame::recover_frame;
use crate::function::{Function, OpId};
use crate::lanes::take_from_lanes;
use crate::pairs::{Second, find_pairs, join_returns};
use crate::place::Place;
use crate::prototype::{Signature, forget_unset, leave_out_unset, recover_signature};
use crate::same_work::join_same_work;
use crate::ssa::{self, Changes, Runs, Variables};
use crate::stack_checks::drop_stack_checks;
use crate::stack_parameters::take_from_the_stack;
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
    /// `drop_stack_checks`, and a `simplify` where it took one out.
    StackChecks,
    /// `find_pairs`, `recover_signature` and `take_from_lanes`.
    Signature,
    /// The `simplify` after it.
    Signed,
    /// `recover_frame` and `take_from_the_stack`.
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
        Self::StackChecks,
        Self::Signature,
        Self::Signed,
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

/// One `simplify`, with the rules of its own group. True when the function
/// came to rest.
pub(crate) fn simplify_once(function: &mut Function) -> Result<bool, Stop> {
    let mut apply = rewrite::Apply::new(&[Group::Simplify]);
    simplify::simplify(function, &mut apply)
}

/// Work out what the function takes and gives, once its calls are cut down.
/// `pairs` are the functions whose results were just joined out of two
/// registers. The rest is for [`recover_signature`].
fn sign(
    function: &mut Function,
    conventions: &Conventions,
    (second, pairs, is_read): (Second, &[u64], bool),
) -> Result<Signature, Stop> {
    if !pairs.is_empty() {
        simplify_once(function)?;
    }
    let signature =
        recover_signature(function, conventions, (second, is_read), &mut simplify_once)?;
    if take_from_lanes(function, conventions)? {
        simplify_once(function)?;
    }
    Ok(signature)
}

/// The same for a function that any number of arguments may be passed to, of
/// which only so many have a name. All of these are parameters, read or not:
/// C finds the others from behind the last of them.
fn sign_named(
    function: &mut Function,
    (conventions, named): (&Conventions, usize),
    found: (Second, &[u64], bool),
) -> Result<Signature, Stop> {
    let mut own = conventions.clone();
    own.integers.truncate(named);
    let mut signature = sign(function, &own, found)?;
    signature.params = (signature.reals.len() + named) as u32;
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
            Upto::Simplify | Upto::Trimmed | Upto::Signed | Upto::Framed => {
                return simplify_once(function);
            }
            Upto::TrimCalls => {
                self.targets = trim_calls(function, (conventions, &self.changes), self.calls)?;
                self.second = join_returns(function, conventions, self.calls.gives_pair()?)?;
            }
            Upto::Signature => {
                if let Some(handed) = self.calls.handed()? {
                    forget_unset(function, conventions, handed)?;
                }
                leave_out_unset(function);
                // Nobody may read more than a part of what a call that is now cut
                // down was passed. The rest of it is no result that anybody reads.
                if narrow_arguments(function)? {
                    simplify_once(function)?;
                }
                self.pairs = find_pairs(function, &self.targets)?;
                let found = (self.second, &self.pairs[..], self.calls.is_result_read());
                self.signature = Some(match self.calls.named() {
                    Some(named) => sign_named(function, (conventions, named), found)?,
                    None => sign(function, conventions, found)?,
                });
            }
            Upto::StackChecks => {
                if drop_stack_checks(function, conventions, self.calls)? {
                    simplify_once(function)?;
                }
            }
            Upto::Frame => self.find_frame()?,
        }
        Ok(false)
    }

    /// Find what is in the stack frame, and what the function takes from above
    /// it.
    fn find_frame(&mut self) -> Result<(), Stop> {
        let (function, conventions) = (&mut *self.function, self.conventions);
        if join_same_work(function)? {
            simplify_once(function)?;
        }
        let frame = recover_frame(function, conventions, self.calls, &mut simplify_once)?;
        self.frame = Some(frame);
        if let Some(signature) = &mut self.signature {
            take_from_the_stack(function, conventions, signature)?;
        }
        Ok(())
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
    use crate::function::NewOp;
    use crate::function::testing::Build;
    use crate::kinds::Pcode;
    use crate::testing::{
        Callees, GUARD, NOBODY, back, conventions, on_the_stack, printed, register, x86,
        x86_function,
    };
    use crate::wire;
    use crate::{Called, Count};
    use ouro_core::Opcode::IntAdd;

    /// Where the functions of these tests start.
    const ENTRY: u64 = 0x1000;

    #[test]
    fn what_joining_two_results_leaves_is_tidied_up_before_the_signature_is_read() {
        let body = "%n = \"pcode.int_add\"(%eight, %eight) : (i64, i64) -> i64\n";
        let body = body.to_owned() + &back(&["n", "rax"]);
        let signed = |pairs: &[u64]| {
            let mut function = x86_function(&body);
            let found = (Second::Unsaid, pairs, true);
            sign(&mut function, &x86(), found).unwrap();
            printed(&function)
        };
        assert!(signed(&[]).contains("int_add"));
        assert!(!signed(&[ENTRY]).contains("int_add"));
    }

    #[test]
    fn a_result_of_which_the_second_register_is_not_read_is_no_pair() {
        // What both registers hold is handed on, and of that this much is read.
        let given = |read: u32| {
            let call = "%a, %x, %d = \"pcode.call\"() <{target = 4096 : ui64}> : \
                        () -> (i64, i64, i64)\n";
            let joined = "%both = \"pcode.piece\"(%d, %a) : (i64, i64) -> i128\n\
                          cf.br ^next(%both : i128)\n^next(%v: i128):\n";
            let part = format!(
                "%p = \"pcode.subpiece\"(%v, %zero) : (i128, i32) -> i{read}\n\
                 \"pcode.store\"(%address, %p) : (i64, i{read}) -> ()\n"
            );
            let done = handed_over(&[call, joined, &part].concat(), None);
            let mut ops = done.function.every_op();
            let call = ops.find(|op| done.function[*op].kind.is_call()).unwrap();
            let results = done.function.results(call);
            let sizes = results.map(|result| done.function.size_of(result).unwrap());
            sizes.collect::<Vec<_>>()
        };
        assert_eq!(given(128), [16]);
        assert_eq!(given(8), [8, 8, 8]);
    }

    /// What two registers for whole numbers and two for others held is stored.
    const STORED: &str = "\"pcode.store\"(%address, %rdi) : (i64, i64) -> ()\n\
        \"pcode.store\"(%address, %rsi) : (i64, i64) -> ()\n\
        \"pcode.store\"(%address, %xmm0) : (i64, i128) -> ()\n\
        \"pcode.store\"(%address, %xmm1) : (i64, i128) -> ()\n";
    /// So is the first word its caller put on the stack for it.
    const LOADED: &str = "%p = \"pcode.int_add\"(%rsp, %eight) : (i64, i64) -> i64\n\
        %v = \"pcode.load\"(%p) : (i64) -> i64\n\
        \"pcode.store\"(%address, %v) : (i64, i64) -> ()\n";

    /// What becomes of a function whose callers hand it so many arguments.
    fn handed_over(body: &str, handed: Option<(usize, usize)>) -> Done {
        let mut begun = Begun::decoded(x86_function(&(body.to_owned() + &back(&[]))));
        begun.after = Upto::StackChecks;
        let calls = &mut Callees {
            handed,
            ..Callees::default()
        };
        apply(begun, (&on_the_stack(), ENTRY), Upto::Framed, calls).unwrap()
    }

    /// How many parameters that function has, and how often it reads nothing
    /// known.
    fn taken(body: &str, handed: Option<(usize, usize)>) -> (u32, usize) {
        let done = handed_over(body, handed);
        let unknown = printed(&done.function).matches("pcode.undef").count();
        (done.signature.unwrap().params, unknown)
    }

    #[test]
    fn just_the_arguments_with_a_name_are_parameters() {
        let taken = |body: &str, named: Option<usize>| {
            let mut begun = Begun::decoded(x86_function(&(body.to_owned() + &back(&[]))));
            begun.after = Upto::StackChecks;
            let calls = &mut Callees {
                named,
                ..Callees::default()
            };
            let done = apply(begun, (&on_the_stack(), ENTRY), Upto::Framed, calls).unwrap();
            assert!(!printed(&done.function).contains("pcode.undef"));
            let signature = done.signature.unwrap();
            (signature.params, signature.registers.len())
        };
        let registers = on_the_stack().integers.len();
        assert_eq!(taken(STORED, None), (2, registers));
        assert_eq!(taken(STORED, Some(1)), (1, 1));
        // Those without one come behind them all, also behind one nobody reads.
        assert_eq!(taken("", None), (0, registers));
        assert_eq!(taken("", Some(2)), (2, 2));
    }

    #[test]
    fn a_register_no_caller_sets_holds_no_argument() {
        for (handed, expected) in [
            (None, (2, 0)),
            (Some((2, 2)), (2, 0)),
            (Some((1, 2)), (1, 1)),
            (Some((2, 1)), (2, 1)),
            (Some((0, 0)), (0, 4)),
        ] {
            assert_eq!(taken(STORED, handed), expected, "{handed:?}");
        }
        // A structure is passed on the stack whether registers are left or not.
        // It comes after them all.
        let loaded = LOADED.to_owned() + STORED;
        assert_eq!(taken(&loaded, Some((1, 2))), (3, 1));
        // The return address is no argument.
        let returned = loaded.replace("load\"(%p)", "load\"(%rsp)");
        assert_eq!(taken(&returned, Some((1, 2))), (1, 1));
    }

    #[test]
    fn a_system_call_takes_nothing_unset_at_its_end() {
        let asked = |values: &str, handed: usize| {
            let count = values.split(", ").count();
            let types = vec!["i64"; count].join(", ");
            let name = "<{userop = \"sys_futex\"}>";
            let call = format!("\"pcode.callother\"({values}) {name} : ({types}) -> ()\n");
            let done = handed_over(&call, Some((handed, 0)));
            let mut ops = done.function.every_op();
            let call = ops.find(|op| !done.function[*op].operands.is_empty());
            call.map_or(0, |call| done.function[call].operands.len())
        };
        assert_eq!(asked("%rdi, %eight, %rsi", 2), 3);
        assert_eq!(asked("%rdi, %eight, %rsi", 1), 2);
        // What is between those that are set keeps its place.
        assert_eq!(asked("%rdi, %rsi, %eight, %rsi", 1), 3);
        assert_eq!(asked("%rdi, %rsi", 0), 0);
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
            let targets = trim_calls(
                function,
                (conventions, &Changes::default()),
                &mut self.calls,
            )
            .unwrap();
            let second = join_returns(function, conventions, false).unwrap();
            self.note(false);
            self.simplify();
            let (function, conventions) = (&mut self.function, &self.conventions);
            assert_eq!(
                drop_stack_checks(function, conventions, &Callees::default()),
                Ok(true)
            );
            simplify_once(function).unwrap();
            self.note(false);
            let (function, conventions) = (&mut self.function, &self.conventions);
            let pairs = find_pairs(function, &targets).unwrap();
            let found = sign(function, conventions, (second, &pairs, true)).unwrap();
            self.note(false);
            self.simplify();
            found
        }

        /// The steps to the stack frame. Gives the objects in it.
        fn frame(&mut self) -> Vec<(i64, i64)> {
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

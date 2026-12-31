//! Taking out the checks of the stack guard.
//!
//! The guard is a number nobody can guess. A compiler has a function keep it
//! between its arrays and the return address, and look before it returns
//! whether it is still there. That is not the program's logic. So a branch
//! one of whose ways starts by reporting the guard overwritten goes the other
//! way. A program that takes nothing from libraries has the function that
//! reports it itself.
//!
//! The check leaves the two numbers it compared, or their difference, in
//! registers. Where one of those is the register for a result, the function
//! would seem to hand it back. So nothing is known of them once the check is
//! gone.

use ouro_core::Opcode::{IntEqual, IntNotEqual, IntSub, IntXor};

use crate::calls::Calls;
use crate::conventions::Conventions;
use crate::function::{BlockId, Edge, Function, NewOp, OpId, Operands, ValueId};
use crate::kinds::{Cf, High, Kind, Pcode};
use crate::pairs::lost;
use crate::regions::erase_unreachable_blocks;
use crate::stop::Stop;

/// Take out every check of the stack guard. Says whether there were any.
pub(crate) fn drop_stack_checks(
    function: &mut Function,
    conventions: &Conventions,
    calls: &dyn Calls,
) -> Result<bool, Stop> {
    let mut changed = false;
    let blocks: Vec<BlockId> = function.blocks_in_order().collect();
    for source in blocks {
        let reports = |kind: &Kind| reports_the_guard(kind, conventions, calls);
        let Some((check, index)) = function.check_in(source, &reports) else {
            continue;
        };
        forget_the_guard(function, check)?;
        let left = Edge { source, index };
        let (next, passed) = (function.successor(left)?, function.edge_operands(left)?);
        let made = function.create(NewOp::reading(Cf::Branch, &passed).leading_to(&[next]));
        function.insert_after(made, check)?;
        function.erase_op(check, true)?;
        changed = true;
    }
    if changed {
        erase_unreachable_blocks(function)?;
    }
    Ok(changed)
}

impl Function {
    /// The branch at the end of a block, when it checks the guard, and which of
    /// its ways it goes when that is as it was. The other way starts with an
    /// operation that `reports` the guard overwritten.
    fn check_in(&self, block: BlockId, reports: &dyn Fn(&Kind) -> bool) -> Option<(OpId, usize)> {
        let branch = self[block].last_op?;
        if !matches!(self[branch].kind, Kind::Cf(Cf::CondBranch { .. })) {
            return None;
        }
        let mut ways = self.successors(block).iter();
        let failing = ways.position(|way| {
            // A call that gives nothing has the registers for results hold what
            // nobody knows, which is written before it.
            let mut kinds = self.ops_of(*way).map(|op| &self[op].kind);
            kinds
                .find(|kind| **kind != Pcode::Undef)
                .is_some_and(reports)
        })?;
        Some((branch, usize::from(failing == 0)))
    }
}

/// Have what reads one of the two numbers a check compares, or their
/// difference, read nothing known. Only what puts the guard on the stack
/// keeps it, which may be one of the two.
fn forget_the_guard(function: &mut Function, check: OpId) -> Result<(), Stop> {
    let Some(sides) = compared_by(function, check) else {
        return Ok(());
    };
    let differences = function.readers(sides[0]).filter(|reader| {
        let op = &function[reader.op];
        matches!(op.kind.opcode(), Some(IntSub | IntXor)) && op.operands.contains(&sides[1])
    });
    let differences = differences.map(|reader| function.result(reader.op));
    let left: Vec<ValueId> = differences.chain(sides.iter().copied()).collect();
    for value in left {
        let Some(maker) = function.maker(value) else {
            continue;
        };
        let nothing = lost(function, value, maker)?;
        function.replace_uses_with_if(value, nothing, |function, reader| {
            function[reader.op].kind != Pcode::Store
        });
    }
    Ok(())
}

/// The two values a branch goes one way for when they are equal, and the
/// other when they are not.
fn compared_by(function: &Function, branch: OpId) -> Option<Operands> {
    let maker_of = |op: OpId| function.maker(*function[op].operands.first()?);
    // The branch goes by a truth value, which is made of the test's result.
    let test = maker_of(maker_of(branch)?)?;
    let is_equality = matches!(function[test].kind.opcode(), Some(IntEqual | IntNotEqual));
    is_equality.then(|| function[test].operands.clone())
}

/// Whether an operation calls the function that a compiler has called when its
/// stack guard was overwritten.
fn reports_the_guard(kind: &Kind, conventions: &Conventions, calls: &dyn Calls) -> bool {
    match kind {
        Kind::High(High::Call { callee, .. }) => conventions.guards.contains(callee),
        Kind::Pcode(Pcode::Call { target, .. }) => calls.reports_the_guard(*target),
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::number::Number;

    use super::*;
    use crate::function::testing::{Build, readers, text};
    use crate::testing::{Callees, GUARD, RDI, back, conventions, x86, x86_function};

    /// The one type the functions of these tests have: 64 bits.
    const QUAD: usize = 0;

    /// The call of a function by its name.
    fn named(name: &str) -> Kind {
        High::call(name.into()).into()
    }

    /// Take the checks out of a function that takes the report from a library.
    fn taken_out(function: &mut Function) -> bool {
        drop_stack_checks(function, &conventions(), &Callees::default()).unwrap()
    }

    /// A block that does a call and returns nothing.
    fn calls(build: &mut Build, block: BlockId, call: Kind) {
        build.append(block, NewOp::reading(call, &[]));
        build.append(block, NewOp::reading(Pcode::RETURN, &[]));
    }

    /// A function that goes one of two ways by a flag: to a block that does
    /// `call` and is handed the flag, or to one that returns the five it is
    /// handed. `swapped` puts the call on the second way, and `before` is what
    /// its block does before that.
    fn guarded(call: Kind, swapped: bool, before: Option<Kind>) -> Function {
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
        if let Some(before) = before {
            build.op(failed, before, &[], QUAD);
        }
        calls(&mut build, failed, call);
        let handed = build.argument(left, 0);
        build.append(left, NewOp::reading(Pcode::RETURN, &[handed]));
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
            let mut function = guarded(named(GUARD), swapped, None);
            assert!(taken_out(&mut function));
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
            assert!(!taken_out(&mut function));
            assert_eq!(text(&function), before);
        };
        // A call of a function that reports nothing of the guard.
        untouched(guarded(named("abort"), false, None));
        // A block that does something before it reports.
        let three = Kind::from(Pcode::Const {
            value: Number::from(3_u64),
        });
        for swapped in [false, true] {
            untouched(guarded(named(GUARD), swapped, Some(three.clone())));
        }

        // A branch one way to the report.
        let mut build = Build::new(&[64]);
        let (entry, failed) = (build.block(&[]), build.block(&[]));
        build.branch(entry, failed, &[]);
        calls(&mut build, failed, named(GUARD));
        untouched(build.done());
    }

    #[test]
    fn a_program_may_report_it_itself() {
        let own = Callees {
            report: Some(0x2000),
            ..Callees::default()
        };
        for (target, expected) in [(0x2000, true), (0x3000, false)] {
            // Nobody knows what it leaves in the register for a result.
            let nothing = Some(Pcode::Undef.into());
            let mut function = guarded(Pcode::call(target).into(), false, nothing);
            let changed = drop_stack_checks(&mut function, &conventions(), &own);
            assert_eq!(changed, Ok(expected));
            assert_eq!(text(&function).join(" ").contains("call"), !expected);
        }
    }

    #[test]
    fn when_both_ways_report_the_first_is_the_one_that_goes() {
        let mut build = Build::new(&[64]);
        let entry = build.block(&[]);
        let (one, other) = (build.block(&[]), build.block(&[]));
        let flag = build.constant(entry, 1, QUAD);
        build.split(entry, flag, (one, &[]), (other, &[]));
        for block in [one, other] {
            calls(&mut build, block, named(GUARD));
        }
        let mut function = build.done();
        assert!(taken_out(&mut function));
        let expected = [
            "^0(): v0 = const 1; br() -> ^2",
            "^2(): high.call[named#__stack_chk_fail](); return()",
        ];
        assert_eq!(text(&function), expected);
    }

    /// What a function loads from the stack, from where the guard is kept,
    /// and what it makes of the two. It fails unless they are equal.
    const CHECK: &str = "%kept = \"pcode.load\"(%rsp) : (i64) -> i64\n\
        %guard = \"pcode.load\"(%address) : (i64) -> i64\n\
        \"pcode.store\"(%rsp, %guard) : (i64, i64) -> ()\n\
        %apart = \"pcode.int_sub\"(%kept, %guard) : (i64, i64) -> i64\n\
        %mixed = \"pcode.int_xor\"(%guard, %kept) : (i64, i64) -> i64\n\
        %next = \"pcode.int_sub\"(%kept, %rdi) : (i64, i64) -> i64\n\
        %test = \"pcode.int_notequal\"(%kept, %guard) : (i64, i64) -> i8\n\
        %fails = \"pcode.bool\"(%test) : (i8) -> i1\n\
        cf.cond_br %fails, ^failed, ^left\n^failed:\n\
        \"high.call\"() <{callee = \"__stack_chk_fail\"}> : () -> ()\n\
        \"pcode.return\"() : () -> ()\n^left:\n";

    /// What makes the value `left` of [`CHECK`], once that is taken out, and
    /// what makes the one the function stores.
    fn makers(left: &str) -> [Kind; 2] {
        makers_in(CHECK, left)
    }

    /// The same for another check.
    fn makers_in(check: &str, left: &str) -> [Kind; 2] {
        let mut function = x86_function(&(check.to_owned() + &back(&[left])));
        let changed = drop_stack_checks(&mut function, &x86(), &Callees::default());
        assert_eq!(changed, Ok(true));
        let store = |op: &OpId| function[*op].kind == Pcode::Store;
        let stores = function.ops_in_order().into_iter().find(store).unwrap();
        let read = [
            function[function.exits()[0]].operands[0],
            function[stores].operands[1],
        ];
        read.map(|value| function[function.maker(value).unwrap()].kind.clone())
    }

    #[test]
    fn nothing_is_known_of_what_a_check_leaves_behind() {
        for left in ["kept", "guard", "apart", "mixed"] {
            assert_eq!(makers(left)[0], Pcode::Undef, "{left}");
        }
        assert_eq!(makers("next")[0], IntSub);
        assert_eq!(makers("rdi")[0], Pcode::Input { varnode: RDI });
    }

    #[test]
    fn what_another_test_compares_is_known_as_before() {
        let check = CHECK.replace("int_notequal", "int_less");
        assert_eq!(makers_in(&check, "kept")[0], Pcode::Load);
        assert_eq!(makers_in(&check, "apart")[0], IntSub);
    }

    #[test]
    fn the_guard_is_still_put_on_the_stack() {
        assert_eq!(makers("guard")[1], Pcode::Load);
    }
}

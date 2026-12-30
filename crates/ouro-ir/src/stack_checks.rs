//! Taking out the checks of the stack guard.
//!
//! The guard is a number nobody can guess. A compiler has a function keep it
//! between its arrays and the return address, and look before it returns
//! whether it is still there. That is not the program's logic. So a branch
//! one of whose ways starts by reporting the guard overwritten goes the other
//! way.

use crate::conventions::Conventions;
use crate::function::{BlockId, Edge, Function, NewOp, OpId};
use crate::kinds::{Cf, High, Kind};
use crate::regions::erase_unreachable_blocks;
use crate::stop::Stop;

/// Take out every check of the stack guard.
pub(crate) fn drop_stack_checks(
    function: &mut Function,
    conventions: &Conventions,
) -> Result<(), Stop> {
    let mut changed = false;
    let blocks: Vec<BlockId> = function.blocks_in_order().collect();
    for source in blocks {
        let Some((check, index)) = check_in(function, source, conventions) else {
            continue;
        };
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
    Ok(())
}

/// The branch at the end of a block, when it checks the guard, and which of
/// its ways it goes when that is as it was.
fn check_in(
    function: &Function,
    block: BlockId,
    conventions: &Conventions,
) -> Option<(OpId, usize)> {
    let branch = function[block].last_op?;
    if !matches!(function[branch].kind, Kind::Cf(Cf::CondBranch { .. })) {
        return None;
    }
    let mut ways = function.successors(block).iter();
    let failing = ways.position(|way| reports_the_guard(function, *way, conventions))?;
    Some((branch, usize::from(failing == 0)))
}

/// Whether a block starts with a call of one of `GUARD_FAILURES`: the
/// functions a compiler calls when its stack guard was overwritten.
fn reports_the_guard(function: &Function, block: BlockId, conventions: &Conventions) -> bool {
    let first = function[block].first_op.map(|first| &function[first].kind);
    matches!(first, Some(Kind::High(High::Call { callee, .. })) if conventions.guards.contains(callee))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::ValueId;
    use crate::function::testing::{Build, readers, text};
    use crate::kinds::Pcode;
    use crate::testing::{GUARD, conventions};

    /// The one type the functions of these tests have: 64 bits.
    const QUAD: usize = 0;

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
}

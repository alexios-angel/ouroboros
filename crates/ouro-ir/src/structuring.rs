//! A function's blocks and branches raised to structured control flow.

use crate::function::{Function, Op};
use crate::kinds::{Cf, Kind, Pcode};
use crate::{Stop, cfg_to_scf, loop_guards, regions, tidy_scf};

/// Clean a function up and raise it to structured control flow. Gives why it
/// is left as blocks and branches, for one that is.
pub(crate) fn structure(function: &mut Function) -> Result<Option<&'static str>, Stop> {
    regions::clean_regions(function)?;
    // Returns that differ only in where they came from are one way out.
    for op in function.exits() {
        function[op].at = None;
    }
    function.due.ends = true;
    let why = why_not(function);
    if why.is_none() {
        cfg_to_scf::lift(function)?;
        loop_guards::recover_loop_guards(function)?;
        tidy_scf::tidy(function)?;
    }
    Ok(why)
}

/// Why a function cannot be raised, for one that cannot: something in it
/// goes on elsewhere and is no branch whose arms are known.
fn why_not(function: &Function) -> Option<&'static str> {
    let ops = function.ops_in_order();
    let any = |found: fn(&Op) -> bool| ops.iter().any(|op| found(&function[*op]));
    if any(|op| matches!(op.kind, Kind::Pcode(Pcode::BranchInd { .. }))) {
        return Some("a computed jump is not resolved");
    }
    let unknown = any(|op| {
        !op.successors.is_empty()
            && !matches!(
                op.kind,
                Kind::Cf(Cf::Branch | Cf::CondBranch { .. } | Cf::Switch { .. })
            )
    });
    unknown.then_some("an unknown kind of branch")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::BlockId;
    use crate::function::testing::{Build, text};

    #[test]
    fn a_function_is_cleaned_and_then_raised() {
        // The first block leads to the second, and nothing reaches the third.
        let mut build = Build::new(&[32]);
        let (entry, after, orphan) = (build.block(&[]), build.block(&[]), build.block(&[]));
        build.branch(entry, after, &[]);
        build.other(after, &[], &[]);
        build.branch(orphan, after, &[]);
        let mut function = build.done();
        assert_eq!(structure(&mut function), Ok(None));
        assert_eq!(text(&function), ["^0(): other0()"]);
    }

    #[test]
    fn returns_from_two_places_are_one_way_out() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let ways = [1, 2].map(|at| {
            let block = build.block(&[]);
            build.noted(block, (Pcode::RETURN, Some(at)), &[], &[], &[]);
            block
        });
        build.computed_jump(entry, build.argument(entry, 0), &ways);
        let mut function = build.done();
        assert!(structure(&mut function).unwrap().is_some());
        assert_eq!(function.blocks_in_order().count(), 3);
        // They do the same now, for whoever looks again.
        assert!(regions::clean_regions(&mut function).unwrap().changed);
    }

    #[test]
    fn a_function_is_left_as_blocks_where_the_arms_are_not_known() {
        // Why, and how many blocks are left: nothing reaches the third.
        let left = |lead: fn(&mut Build, BlockId, BlockId)| {
            let mut build = Build::new(&[32]);
            let (entry, after) = (build.block(&[0]), build.block(&[]));
            build.block(&[]);
            lead(&mut build, entry, after);
            build.other(after, &[], &[]);
            let mut function = build.done();
            let why = structure(&mut function).unwrap().unwrap();
            (why, function.blocks_in_order().count())
        };
        let jump = "a computed jump is not resolved";
        let one_known = left(|build, entry, after| {
            build.computed_jump(entry, build.argument(entry, 0), &[after]);
        });
        assert_eq!(one_known, (jump, 2));
        let none_known = left(|build, entry, _| {
            build.computed_jump(entry, build.argument(entry, 0), &[]);
        });
        assert_eq!(none_known, (jump, 1));
        let unknown = left(|build, entry, after| {
            build.other(entry, &[], &[after]);
        });
        assert_eq!(unknown, ("an unknown kind of branch", 2));
    }
}

//! What is settled in a function, put in its place: a load of memory that
//! cannot change is the number there, a branch on what is known goes one way,
//! a jump through a table is a switch, and a value that is one number on every
//! way that can run is that number.
//!
//! What one of these does may be for the rules to go on with, and what they do
//! for another of these. So they take turns.

use crate::Stop;
use crate::constants::{may_be_a_number, propagate_constants};
use crate::function::{BlockId, Edge, Function, NewOp, OpId, ValueId};
use crate::inputs::at;
use crate::kinds::{Cf, Kind, Pcode, sorts};
use crate::make::constant_of;
use crate::regions::erase_unreachable_blocks;
use crate::rewrite::Apply;
use crate::simplify::simplify;
use crate::switches::recover_switches;
use ouro_core::number::{Number, ZERO};

/// How many rounds are run at most before the function is said not to have
/// come to rest.
const ROUNDS: usize = 8;

/// What is stored at an address, so many bytes of it, where the program
/// cannot change it.
pub type Memory<'a> = dyn FnMut(u64, u32) -> Option<Number> + 'a;

/// Run `simplify` with the rules of the groups asked, and then every fold,
/// until none finds anything.
///
/// True when the function came to rest: `simplify` did, and then no fold
/// found anything. Run again on a function left like that, with the same
/// groups or fewer, this would change nothing.
pub(crate) fn settle(
    function: &mut Function,
    apply: &mut Apply,
    memory: &mut Memory<'_>,
) -> Result<bool, Stop> {
    for _ in 0..ROUNDS {
        let rested = simplify(function, apply)?;
        let mut changed = fold_loads(function, memory)?;
        changed |= recover_switches(function, memory)?;
        changed |= fold_branches(function)?;
        // Some of these hold only because some way can never run.
        let can_tell = rested && apply.folds_constants();
        if !can_tell || may_be_a_number(function)? {
            changed |= propagate_constants(function)?;
        }
        if !changed {
            return Ok(rested);
        }
    }
    Ok(false)
}

/// What is stored at an address that was worked out. There is nothing at one
/// that is longer than addresses are.
pub(crate) fn stored(memory: &mut Memory<'_>, address: Number, size: u32) -> Option<Number> {
    memory(u64::try_from(address).ok()?, size)
}

/// Put what is stored in the place of each load from an address that is known.
/// True if there was one.
fn fold_loads(function: &mut Function, memory: &mut Memory<'_>) -> Result<bool, Stop> {
    let mut changed = false;
    for op in function.all_of(sorts::LOADS) {
        let Some(address) = function.constant(at(&function[op].operands, 0)?) else {
            continue;
        };
        let size = function.size_of(function.result(op))?;
        if let Some(number) = stored(memory, address, size) {
            let made = constant_of(function, number, size)?;
            function.replace_op(op, made)?;
            changed = true;
        }
    }
    Ok(changed)
}

/// Make a jump of each branch on whether a constant is anything but zero, and
/// drop what that cuts off. True if there was one.
pub(crate) fn fold_branches(function: &mut Function) -> Result<bool, Stop> {
    let blocks: Vec<BlockId> = function.blocks_in_order().collect();
    let mut changed = false;
    for block in blocks {
        let settled = tested(function, block).and_then(|number| function.constant(number));
        if let Some(number) = settled {
            go_one_way(function, block, number != ZERO)?;
            changed = true;
        }
    }
    if changed {
        erase_unreachable_blocks(function)?;
    }
    Ok(changed)
}

/// The branch two ways that a block ends in, if it does.
pub(crate) fn fork_of(function: &Function, block: BlockId) -> Option<OpId> {
    let last = function[block].last_op?;
    matches!(function[last].kind, Kind::Cf(Cf::CondBranch { .. })).then_some(last)
}

/// The number that such a branch asks whether it is anything but zero.
pub(crate) fn tested(function: &Function, block: BlockId) -> Option<ValueId> {
    let condition = function[fork_of(function, block)?].operands.first()?;
    let flag = &function[function.maker(*condition)?];
    let number = flag.operands.first().copied();
    number.filter(|_| flag.kind == Pcode::Bool)
}

/// Have a block that ends in a branch two ways only go the first, which it
/// goes where the condition holds, or only the second.
pub(crate) fn go_one_way(
    function: &mut Function,
    source: BlockId,
    holds: bool,
) -> Result<(), Stop> {
    let index = usize::from(!holds);
    let way = Edge { source, index };
    let (to, handed) = (function.successor(way)?, function.edge_operands(way)?);
    if let Some(branch) = function[source].last_op {
        let at = function[branch].at;
        let jump = NewOp::reading(Cf::Branch, &handed).from(at);
        let jump = function.create(jump.leading_to(&[to]));
        function.replace_op(branch, jump)?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Group;
    use crate::function::testing::{Build, text};
    use ouro_core::Opcode::{IntAdd, IntAnd, IntMult};
    use ouro_core::number::ONE;

    /// The types of these tests, by their place.
    const WIDTHS: &[i32] = &[64, 32, 1];
    const WORD: usize = 0;
    const HALF: usize = 1;
    const FLAG: usize = 2;

    /// Where the memory of these tests is.
    const MEMORY: u64 = 0x2000;

    /// What is stored there: at each address how far it is from the first.
    fn counted(address: u64, _: u32) -> Option<Number> {
        address.checked_sub(MEMORY).map(Number::from)
    }

    /// What is left of a function that comes to rest. It does the second time
    /// as well, and is the same then.
    fn settled(function: &mut Function) -> Vec<String> {
        let mut apply = Apply::new(&[Group::Simplify]);
        assert_eq!(settle(function, &mut apply, &mut counted), Ok(true));
        let left = text(function);
        assert_eq!(settle(function, &mut apply, &mut counted), Ok(true));
        assert_eq!(text(function), left);
        left
    }

    /// Store a value where the argument of the function's first block says.
    fn keep(build: &mut Build, block: BlockId, value: ValueId) {
        let to = build.argument(BlockId::new(0), 0);
        build.noted(block, (Pcode::Store, None), &[to, value], &[], &[]);
    }

    #[test]
    fn a_load_from_a_known_address_is_the_number_there() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let x = build.argument(entry, 0);
        for address in [MEMORY + 7, 5] {
            let address = build.constant(entry, address, WORD);
            build.op(entry, Pcode::Load, &[address], HALF);
        }
        build.op(entry, Pcode::Load, &[x], HALF);
        let mut function = build.done();

        let mut asked = Vec::new();
        let mut memory = |address, size| {
            asked.push((address, size));
            counted(address, size)
        };
        assert_eq!(fold_loads(&mut function, &mut memory), Ok(true));
        assert_eq!(fold_loads(&mut function, &mut memory), Ok(false));
        assert_eq!(asked, [(MEMORY + 7, 4), (5, 4), (5, 4)]);
        let left =
            "^0(v0): v1 = const 8199; v6 = const 7; v3 = const 5; v4 = load(v3); v5 = load(v0)";
        assert_eq!(text(&function), [left]);
    }

    #[test]
    fn nothing_is_stored_past_the_last_address() {
        let mut asked = 0;
        let mut memory = |_, _| {
            asked += 1;
            Some(ONE)
        };
        let last = Number::from(u64::MAX);
        assert_eq!(stored(&mut memory, last, 4), Some(ONE));
        assert_eq!(stored(&mut memory, last + ONE, 4), None);
        assert_eq!(asked, 1);
    }

    /// The first block branches on whether `number` is anything but zero, or
    /// on the argument where there is none. Each way hands on a number of its
    /// own, and the second leads through a block of its own.
    fn branching(number: Option<u64>) -> Function {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let (left, right) = (build.block(&[WORD]), build.block(&[WORD]));
        let tested = match number {
            Some(number) => build.constant(entry, number, WORD),
            None => build.argument(entry, 0),
        };
        let handed = [6, 7].map(|number| build.constant(entry, number, WORD));
        let flag = build.op(entry, Pcode::Bool, &[tested], FLAG);
        build.split(entry, flag, (left, &handed[..1]), (right, &handed[1..]));
        for block in [left, right] {
            let handed = build.argument(block, 0);
            build.other(block, &[handed], &[]);
        }
        build.done()
    }

    #[test]
    fn a_branch_on_a_constant_goes_the_way_it_says() {
        for (number, way, end) in [
            (0, "br[@9](v5) -> ^2", "^2(v2): other0(v2)"),
            (2, "br[@9](v4) -> ^1", "^1(v1): other0(v1)"),
        ] {
            let mut function = branching(Some(number));
            let branch = fork_of(&function, BlockId::new(0)).unwrap();
            function[branch].at = Some(9);
            assert_eq!(fold_branches(&mut function), Ok(true));
            // The block it cuts off is gone.
            let left = text(&function);
            assert_eq!(left[1..], [end]);
            assert!(left[0].ends_with(way), "{}", left[0]);
            assert_eq!(fold_branches(&mut function), Ok(false));
        }
        assert_eq!(fold_branches(&mut branching(None)), Ok(false));
    }

    #[test]
    fn only_a_branch_two_ways_on_a_flag_of_a_number_tests_one() {
        let first = BlockId::new(0);
        let function = branching(None);
        assert_eq!(tested(&function, first), Some(function[first].args[0]));
        // The others end in what is no branch.
        assert_eq!(fork_of(&function, BlockId::new(1)), None);
        assert_eq!(tested(&function, BlockId::new(1)), None);

        // The flag is a number itself, or nobody knows what made it.
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[FLAG]);
        let (after, end) = (build.block(&[]), build.block(&[]));
        let given = build.argument(entry, 0);
        build.split(entry, given, (after, &[]), (end, &[]));
        let made = build.constant(after, 1, FLAG);
        build.split(after, made, (end, &[]), (end, &[]));
        let function = build.done();
        for block in [entry, after] {
            assert!(fork_of(&function, block).is_some());
            assert_eq!(tested(&function, block), None);
        }
    }

    /// Each load is from what the last one read and a number more.
    fn chain(links: u32) -> Function {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let mut address = build.constant(entry, MEMORY, WORD);
        for _ in 0..links {
            let read = build.op(entry, Pcode::Load, &[address], WORD);
            let more = build.constant(entry, MEMORY + 1, WORD);
            address = build.op(entry, IntAdd, &[read, more], WORD);
        }
        keep(&mut build, entry, address);
        build.other(entry, &[], &[]);
        build.done()
    }

    #[test]
    fn a_function_has_so_many_rounds_to_come_to_rest() {
        // The last round has to find nothing.
        let left = settled(&mut chain(7));
        assert!(left[0].contains("const 8199; store(v0, "), "{}", left[0]);
        let mut apply = Apply::new(&[Group::Simplify]);
        let rested = settle(&mut chain(8), &mut apply, &mut counted);
        assert_eq!(rested, Ok(false));
    }

    #[test]
    fn a_function_the_rules_did_not_leave_at_rest_is_not() {
        // To take away the argument nobody reads is all there is to do.
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let after = build.block(&[WORD]);
        let x = build.argument(entry, 0);
        build.branch(entry, after, &[x]);
        build.other(after, &[x], &[]);
        let mut function = build.done();
        let mut apply = Apply::new(&[Group::Simplify]);
        let rested = settle(&mut function, &mut apply, &mut counted);
        assert_eq!(rested, Ok(false));
        settled(&mut function);
    }

    /// What a table has for the last bit of the argument.
    fn from_a_table(build: &mut Build, entry: BlockId) -> ValueId {
        let mut value = build.argument(entry, 0);
        for (opcode, number) in [(IntAnd, 1), (IntMult, 8), (IntAdd, MEMORY)] {
            let number = build.constant(entry, number, WORD);
            value = build.op(entry, opcode, &[value, number], WORD);
        }
        build.op(entry, Pcode::Load, &[value], WORD)
    }

    /// A jump to there.
    fn jumping(build: &mut Build, entry: BlockId) {
        let ways = [(); 2].map(|()| build.block(&[]));
        let x = build.argument(entry, 0);
        let target = from_a_table(build, entry);
        let targets = vec![0, 8];
        let jump = (Pcode::BranchInd { targets }, None);
        build.noted(entry, jump, &[target], &[], &ways);
        for way in ways {
            build.other(way, &[x], &[]);
        }
    }

    /// A branch on a number that is known.
    fn settled_branch(build: &mut Build, entry: BlockId) {
        let ways = [(); 2].map(|()| build.block(&[]));
        let six = build.constant(entry, 6, WORD);
        let flag = build.op(entry, Pcode::Bool, &[six], FLAG);
        build.split(entry, flag, (ways[0], &[]), (ways[1], &[]));
        for way in ways {
            build.other(way, &[], &[]);
        }
    }

    /// Two ways hand a block the same number, each its own.
    fn one_number(build: &mut Build, entry: BlockId) {
        let ways = [(); 2].map(|()| build.block(&[]));
        let end = build.block(&[WORD]);
        let x = build.argument(entry, 0);
        let flag = build.op(entry, Pcode::Bool, &[x], FLAG);
        build.split(entry, flag, (ways[0], &[]), (ways[1], &[]));
        for (number, way) in (1..).zip(ways) {
            // What sets the two apart: blocks that are alike are made one.
            let own = build.constant(way, number, WORD);
            keep(build, way, own);
            let six = build.constant(way, 6, WORD);
            build.branch(way, end, &[six]);
        }
        let taken = build.argument(end, 0);
        build.other(end, &[taken], &[]);
    }

    /// Settle a function that `finds` ends, with or without a load from a
    /// known address before that, and look for `left` in what is left of it.
    fn settles(finds: fn(&mut Build, BlockId), with_a_load: bool, left: &str) {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        if with_a_load {
            let address = build.constant(entry, MEMORY + 7, WORD);
            let read = build.op(entry, Pcode::Load, &[address], WORD);
            keep(&mut build, entry, read);
        }
        finds(&mut build, entry);
        let lines = settled(&mut build.done()).join("\n");
        assert!(lines.contains(left), "{lines}");
        assert!(!lines.contains("load"), "{lines}");
    }

    /// A branch by a number itself, not by the flag of one.
    fn by_a_number(build: &mut Build, entry: BlockId) {
        let number = build.constant(entry, 1, FLAG);
        two_ends(build, entry, number);
    }

    /// Two ways hand on the flag of a number, each its own, and the next branch goes by it.
    fn by_what_is_handed_on(build: &mut Build, entry: BlockId) {
        let ways = [(); 2].map(|()| build.block(&[]));
        let next = build.block(&[FLAG]);
        let x = build.argument(entry, 0);
        let flag = build.op(entry, Pcode::Bool, &[x], FLAG);
        build.split(entry, flag, (ways[0], &[]), (ways[1], &[]));
        for (number, way) in (1..).zip(ways) {
            let own = build.constant(way, number, WORD);
            keep(build, way, own);
            let flag = build.op(way, Pcode::Bool, &[own], FLAG);
            build.branch(way, next, &[flag]);
        }
        let handed = build.argument(next, 0);
        two_ends(build, next, handed);
    }

    /// End a block with a branch to one of two ends, which are not alike.
    fn two_ends(build: &mut Build, block: BlockId, flag: ValueId) {
        let ends = [(); 2].map(|()| build.block(&[]));
        build.split(block, flag, (ends[0], &[]), (ends[1], &[]));
        for (number, end) in (3..).zip(ends) {
            let own = build.constant(end, number, WORD);
            build.other(end, &[own], &[]);
        }
    }

    #[test]
    fn a_branch_by_a_number_goes_one_way_when_no_fold_finds_anything() {
        let forks_left = |finds: fn(&mut Build, BlockId)| {
            let mut build = Build::new(WIDTHS);
            let entry = build.block(&[WORD]);
            finds(&mut build, entry);
            let lines = settled(&mut build.done()).join("\n");
            lines.matches("cond_br").count()
        };
        assert_eq!(forks_left(by_a_number), 0);
        assert_eq!(forks_left(by_what_is_handed_on), 1);
    }

    #[test]
    fn whatever_a_fold_finds_gives_the_rules_another_round() {
        // Each leaves something that nobody reads any more. A load that is
        // found in the same round changes nothing about that.
        for with_a_load in [false, true] {
            settles(jumping, with_a_load, "switch[0](");
            settles(settled_branch, with_a_load, "other0()");
            settles(one_number, with_a_load, " = const 6; other0(v");
        }
    }
}

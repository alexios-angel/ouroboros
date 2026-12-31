//! Jumps through a table made switches.
//!
//! Of a switch with many cases a compiler makes a jump to an address that it
//! reads from a table. The jump knows the blocks it may lead to, but not for
//! which number it leads to which. That is worked out here, by trying every
//! number the jump can go by. It takes something that keeps the numbers few,
//! and a table the program cannot write.
//!
// ponytail: a number is only known to be small from the test right before the
// jump or from a mask in the jump's own block; value sets could tell of others.

use rustc_hash::{FxHashMap, FxHashSet};
use smallvec::SmallVec;

use crate::Stop;
use crate::constants::made_of;
use crate::folds::{Memory, stored, tested};
use crate::function::{BlockId, Edge, Function, NewOp, OpId, Operands, ValueId};
use crate::inputs::{apart, at, inputs_of, sides};
use crate::kinds::{Cf, Does, Kind, Pcode};
use crate::make::{Before, Case, compute, switch};
use crate::ssa::split_by_one_bit;
use ouro_core::Opcode::{IntAnd, IntEqual, IntLess, IntZExt};
use ouro_core::number::{Number, ONE, ZERO, below, low_ones, signed};

/// The most cases a switch made here may have.
const MOST_CASES: u32 = 4096;

/// The widest number a switch may go by, in bytes.
const WIDEST: u32 = 8;

/// A computed jump at the end of a block.
#[derive(Clone, Copy)]
struct Jump {
    op: OpId,
    block: BlockId,
}

/// What a switch goes by, and where it leads.
struct Ways {
    number: ValueId,
    cases: Vec<Case>,
    /// Where the test before it leads for numbers that have no case.
    others: Option<Edge>,
}

/// The number that a switch can go by.
struct Goes {
    number: ValueId,
    /// What is added to it to get the index.
    added: Number,
    /// The largest that the index can be.
    largest: u32,
}

/// What keeps the index of a jump small.
struct Bound {
    index: ValueId,
    /// The largest it can be where the jump is.
    largest: u32,
    /// Where the test that keeps it small leads for all that is larger. A
    /// mask leaves nothing that is.
    others: Option<Edge>,
}

/// Make a switch of every computed jump that is known to lead somewhere for
/// each number it can go by. True if there was one.
pub(crate) fn recover_switches(
    function: &mut Function,
    memory: &mut Memory<'_>,
) -> Result<bool, Stop> {
    let blocks: Vec<BlockId> = function.blocks_in_order().collect();
    let mut changed = false;
    for block in blocks {
        changed |= function.recover_switch(block, memory)?;
    }
    Ok(changed)
}

impl Function {
    /// The same for the jump at the end of one block, if there is one.
    fn recover_switch(&mut self, block: BlockId, memory: &mut Memory<'_>) -> Result<bool, Stop> {
        let Some(jump) = Jump::of(self, block) else {
            return Ok(false);
        };
        let Some(bound) = jump.bound(self)? else {
            return Ok(false);
        };
        // An index is most often how far a number is from the least that has a
        // case. Then the switch goes by that number.
        let (number, added) = apart(self, bound.index)?;
        let goes = Goes {
            number,
            added,
            largest: bound.largest,
        };
        let Some(table) = jump.table(self, number)? else {
            return Ok(false);
        };
        let Some(cases) = table.cases(&goes, memory)? else {
            return Ok(false);
        };
        let others = bound.others;
        let ways = Ways {
            number,
            cases,
            others,
        };
        jump.put_switch(self, ways)?;
        Ok(true)
    }
}

/// The computed jump at the end of a block, if there is one.
pub(crate) fn jump_of(function: &Function, block: BlockId) -> Option<OpId> {
    let is_jump = |op: &OpId| matches!(function[*op].kind, Kind::Pcode(Pcode::BranchInd { .. }));
    function[block].last_op.filter(is_jump)
}

/// Have each jump that is left go by its address, where it is known which
/// places it may lead to. True if there was one.
///
/// This is for the end: a switch by a number says more, and may still be found
/// as long as anything changes.
pub(crate) fn go_by_address(function: &mut Function) -> Result<bool, Stop> {
    let blocks: Vec<BlockId> = function.blocks_in_order().collect();
    let mut changed = false;
    for block in blocks {
        if let Some(jump) = Jump::of(function, block) {
            changed |= jump.tell_addresses_apart(function)?;
        }
    }
    Ok(changed)
}

impl Jump {
    /// The one at the end of a block, if there is one.
    fn of(function: &Function, block: BlockId) -> Option<Self> {
        jump_of(function, block).map(|op| Self { op, block })
    }

    /// What keeps the index of the jump small: the test on the one way to its
    /// block or, where that is no such test, a mask.
    fn bound(self, function: &Function) -> Result<Option<Bound>, Stop> {
        let Some((index, largest, others)) = test_before(function, self.block)? else {
            return self.mask(function);
        };
        // The table may be read by the number itself where the test looks at it
        // widened.
        let index = match inputs_of(function, index, IntZExt) {
            Some(narrow) => at(&narrow, 0)?,
            None => index,
        };
        Ok(below(largest, MOST_CASES).map(|largest| Bound {
            index,
            largest,
            others: Some(others),
        }))
    }

    /// A value made in the jump's block that its target is worked out from and that
    /// a mask keeps below a power of two.
    fn mask(self, function: &Function) -> Result<Option<Bound>, Stop> {
        let mut seen = FxHashSet::default();
        let mut work = vec![at(&function[self.op].operands, 0)?];
        while let Some(value) = work.pop() {
            let maker = function
                .maker(value)
                .filter(|maker| function[*maker].block == Some(self.block));
            let Some(maker) = maker.filter(|_| seen.insert(value)) else {
                continue;
            };
            if let Some(largest) = mask_of(function, value) {
                return Ok(Some(Bound {
                    index: value,
                    largest,
                    others: None,
                }));
            }
            work.extend(&function[maker].operands);
        }
        Ok(None)
    }

    /// How the jump's target is worked out from a number. None where it hangs on
    /// something else that is not known.
    fn table(self, function: &Function, number: ValueId) -> Result<Option<Table<'_>>, Stop> {
        let held = &function[self.op];
        let Kind::Pcode(Pcode::BranchInd { targets }) = &held.kind else {
            return Ok(None);
        };
        let target = at(&held.operands, 0)?;
        let mut given = self.read_again(function, number)?;
        given.push(number);
        let successors = held.successors.iter().copied();
        Ok(function.steps_to(target, &given).map(|steps| Table {
            function,
            given,
            steps,
            target,
            blocks: targets.iter().copied().zip(successors).collect(),
        }))
    }

    /// The loads in the jump's block of the memory `number` was loaded from, where
    /// nothing could change it since.
    ///
    // ponytail: only a load in the block right before is followed on to this one.
    fn read_again(self, function: &Function, number: ValueId) -> Result<Vec<ValueId>, Stop> {
        let is_load = |op: &OpId| function[*op].kind == Pcode::Load;
        let leaves_memory = |op: &OpId| is_load(op) || function[*op].kind.does() != Does::Acts;
        let first = function.maker(number).filter(is_load);
        let Some(first) = first else {
            return Ok(Vec::new());
        };
        let ways = function.predecessors(self.block)?;
        let before = function[first].block;
        let is_the_way = !ways.is_empty() && ways.iter().all(|way| Some(way.source) == before);
        let mut since = before
            .into_iter()
            .flat_map(|before| function.ops_of(before))
            .skip_while(|op| *op != first);
        if !is_the_way || !since.all(|op| leaves_memory(&op)) {
            return Ok(Vec::new());
        }
        let loaded = |op: OpId| (&function[op].operands, function[function.result(op)].ty);
        let again = function
            .ops_of(self.block)
            .take_while(leaves_memory)
            .filter(|op| is_load(op) && loaded(*op) == loaded(first))
            .map(|op| function.result(op));
        Ok(again.collect())
    }

    /// Go by the address the jump goes to, where it is known which places it may
    /// lead to. False where that is not known.
    fn tell_addresses_apart(self, function: &mut Function) -> Result<bool, Stop> {
        let held = &function[self.op];
        let Kind::Pcode(Pcode::BranchInd { targets }) = &held.kind else {
            return Ok(false);
        };
        let address = at(&held.operands, 0)?;
        let ways = targets.iter().copied().zip(held.successors.iter().copied());
        let ways: Vec<(u64, BlockId)> = ways.collect();
        match ways[..] {
            [] => return Ok(false),
            [(_, only)] => {
                let at = function[self.op].at;
                let onward = NewOp::reading(Cf::Branch, &[]).from(at);
                let onward = function.create(onward.leading_to(&[only]));
                function.replace_op(self.op, onward)?;
            }
            [(first, _), _] => self.split_by_address(function, first)?,
            _ => {
                let case = |(target, way): &(u64, BlockId)| (*target as i64, *way, Vec::new());
                let ways = Ways {
                    number: address,
                    cases: ways.iter().map(case).collect(),
                    others: None,
                };
                self.put_switch(function, ways)?;
            }
        }
        Ok(true)
    }

    /// Make a branch two ways of a jump to one of two places, the first of which
    /// is at this address.
    fn split_by_address(self, function: &mut Function, first: u64) -> Result<(), Stop> {
        let jump = self.op;
        let address = at(&function[jump].operands, 0)?;
        let size = function.size_of(address)?;
        let mut before = Before { function, op: jump };
        let first = before.constant(Number::from(first), size)?;
        let is_first = compute(before.function, IntEqual, &[address, first], 1)?;
        before.put(is_first)?;
        function.set_operand(jump, 0, function.result(is_first));
        let split = split_by_one_bit(function, jump)?;
        function.replace_op(jump, split)?;
        Ok(())
    }

    /// Put a switch in the place of the jump. Its default leads to where the test
    /// before it led for numbers that have no case, so the test goes.
    fn put_switch(self, function: &mut Function, ways: Ways) -> Result<(), Stop> {
        let mut cases = ways.cases;
        let default = if let Some(way) = ways.others {
            (function.successor(way)?, function.edge_operands(way)?)
        } else {
            // Every number has a case; the last one stands for the default.
            let last = cases.pop();
            let last = last.ok_or(Stop::NotRepeated("a jump that goes by no number"))?;
            (last.1, Operands::new())
        };
        // A case that only goes where the default goes is the default.
        cases.retain(|case| !function.only_goes_on_to(case.1, default.0));
        let made = switch(function, ways.number, &cases, (default.0, &default.1));
        function[made].at = function[self.op].at;
        function.replace_op(self.op, made)?;
        if let Some(test) = ways.others.and_then(|way| function[way.source].last_op) {
            let onward = function.create(NewOp::reading(Cf::Branch, &[]).leading_to(&[self.block]));
            function.replace_op(test, onward)?;
        }
        Ok(())
    }
}

impl Function {
    /// Whether a block does nothing but go on to another, which it hands nothing.
    fn only_goes_on_to(&self, block: BlockId, to: BlockId) -> bool {
        self[block].first_op.is_some_and(|first| {
            let held = &self[first];
            held.kind == Cf::Branch && held.successors[..] == [to] && held.operands.is_empty()
        })
    }
}

/// The test at the end of the only block that leads to this one: what it
/// keeps small here, how large that can be, and the test's other way.
fn test_before(
    function: &Function,
    block: BlockId,
) -> Result<Option<(ValueId, Number, Edge)>, Stop> {
    let ways = function.predecessors(block)?;
    let [way] = ways[..] else {
        return Ok(None);
    };
    let test = tested(function, way.source).filter(|_| function[block].args.is_empty());
    let Some(test) = test else {
        return Ok(None);
    };
    let Some((low, high)) = sides(function, test, IntLess)? else {
        return Ok(None);
    };
    let index = usize::from(way.index == 0);
    let others = Edge { index, ..way };
    Ok(
        match (way.index, function.constant(low), function.constant(high)) {
            // `bound < index` leads elsewhere, and the rest come here.
            (1, Some(bound), _) => Some((high, bound, others)),
            // `index < bound` leads here.
            (0, _, Some(bound)) if bound > ZERO => Some((low, bound - ONE, others)),
            _ => None,
        },
    )
}

/// The mask that keeps a value below a power of two, if one does.
fn mask_of(function: &Function, value: ValueId) -> Option<u32> {
    inputs_of(function, value, IntAnd)?.iter().find_map(|side| {
        let mask = below(function.constant(*side)?, MOST_CASES)?;
        (mask > 0 && mask & (mask + 1) == 0).then_some(mask)
    })
}

/// How a jump's target is worked out from the number the jump goes by.
struct Table<'a> {
    function: &'a Function,
    /// The values that are that number.
    given: Vec<ValueId>,
    /// What makes the target of it, each operation after those it reads from.
    steps: Vec<OpId>,
    target: ValueId,
    /// The blocks the jump may lead to, by their addresses.
    blocks: FxHashMap<u64, BlockId>,
}

impl Table<'_> {
    /// A case for each number a jump can go by, from the one with the least index
    /// on. None unless it is known for all of them where the jump leads.
    ///
    /// The table may well be read by the
    /// number itself: its address is then where an entry for zero would be.
    fn cases(&self, goes: &Goes, memory: &mut Memory<'_>) -> Result<Option<Vec<Case>>, Stop> {
        let size = self.function.size_of(goes.number)?;
        let every_bit = low_ones(8 * size);
        if size > WIDEST || Number::from(goes.largest) > every_bit {
            return Ok(None);
        }
        let mut cases = Vec::new();
        for index in 0..=goes.largest {
            let number = Number::from(index).wrapping_sub(goes.added) & every_bit;
            let block = self.block_for(number, memory)?;
            let (Some(block), Some(number)) = (block, signed(number, size)) else {
                return Ok(None);
            };
            cases.push((number, block, Vec::new()));
        }
        Ok(Some(cases))
    }

    /// The block the jump leads to for a number, when that is known.
    fn block_for(&self, number: Number, memory: &mut Memory<'_>) -> Result<Option<BlockId>, Stop> {
        let given = self.given.iter().map(|value| (*value, number));
        let mut trial = Trial {
            function: self.function,
            memory,
            known: given.collect(),
        };
        for step in &self.steps {
            let Some(made) = trial.work_out(*step)? else {
                return Ok(None);
            };
            trial.known.insert(self.function.result(*step), made);
        }
        let address = trial.known.get(&self.target).copied().map(u64::try_from);
        Ok(address.and_then(|address| self.blocks.get(&address.ok()?).copied()))
    }
}

/// The working out of a target for one number.
struct Trial<'a, 'm> {
    function: &'a Function,
    memory: &'a mut Memory<'m>,
    /// The numbers that are known so far.
    known: FxHashMap<ValueId, Number>,
}

impl Trial<'_, '_> {
    /// What a step makes of the numbers that are known by then.
    fn work_out(&mut self, step: OpId) -> Result<Option<Number>, Stop> {
        let held = &self.function[step];
        let numbers = held.operands.iter();
        let numbers = numbers.map(|value| self.known.get(value).copied());
        let Some(numbers) = numbers.collect::<Option<SmallVec<[Number; 2]>>>() else {
            return Ok(None);
        };
        if held.kind != Pcode::Load {
            return made_of(self.function, step, &numbers);
        }
        let size = self.function.size_of(self.function.result(step))?;
        let address = numbers.first();
        Ok(address.and_then(|address| stored(self.memory, *address, size)))
    }
}

impl Function {
    /// The operations that make `target`, each after those it reads from, back to
    /// the values that are `given`. None when it hangs on anything but them,
    /// constants and memory.
    fn steps_to(&self, target: ValueId, given: &[ValueId]) -> Option<Vec<OpId>> {
        let mut met: FxHashSet<ValueId> = given.iter().copied().collect();
        let mut steps = Vec::new();
        // Each value is met before what it is made from, and its maker is a step
        // once all of that was.
        let mut work = vec![(target, false)];
        while let Some((value, is_step)) = work.pop() {
            if is_step {
                steps.push(self.maker(value)?);
                continue;
            }
            if !met.insert(value) {
                continue;
            }
            let maker = &self[self.maker(value)?];
            let (Kind::Compute(_) | Kind::Pcode(Pcode::Const { .. } | Pcode::Load)) = maker.kind
            else {
                return None;
            };
            work.push((value, true));
            work.extend(maker.operands.iter().map(|operand| (*operand, false)));
        }
        Some(steps)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::{Build, OTHER, text};
    use crate::testing::register;
    use ouro_core::Opcode::{IntAdd, IntMult, SubPiece};

    /// The types of these tests, by their place.
    const WIDTHS: &[i32] = &[64, 1, 8, 128];
    const WORD: usize = 0;
    const FLAG: usize = 1;
    const BYTE: usize = 2;
    const WIDE: usize = 3;

    /// Where the table is, and the addresses of the two blocks it leads to.
    const TABLE: u64 = 0x2000;
    const LEFT: u64 = 0x10;
    const RIGHT: u64 = 0x20;

    /// A function with a jump through a table, written a piece at a time. Its
    /// text calls the blocks ^0 to ^4, in the order they have here, and `x` v0.
    struct Jump {
        build: Build,
        /// Is given `x`.
        entry: BlockId,
        /// Ends in the jump.
        jumps: BlockId,
        /// What the jump may lead to.
        ends: [BlockId; 2],
        /// Where numbers go that have no case.
        others: BlockId,
        x: ValueId,
    }

    impl Jump {
        /// One by an `x` of the type at that place.
        fn by(ty: usize) -> Self {
            let mut build = Build::new(WIDTHS);
            let entry = build.block(&[ty]);
            let [jumps, left, right, others] = [(); 4].map(|()| build.block(&[]));
            Self {
                x: build.argument(entry, 0),
                build,
                entry,
                jumps,
                ends: [left, right],
                others,
            }
        }

        /// The first block ends in a test of `low < high`, one way of which
        /// leads to the jump.
        fn test(&mut self, low: ValueId, high: ValueId, way: usize) {
            let less = self.build.op(self.entry, IntLess, &[low, high], BYTE);
            let flag = self.build.op(self.entry, Pcode::Bool, &[less], FLAG);
            let mut ways = [self.others; 2];
            ways[way] = self.jumps;
            self.build
                .split(self.entry, flag, (ways[0], &[]), (ways[1], &[]));
        }

        /// A test of `x < bound` that leads to the jump where it holds.
        fn below(&mut self, x: ValueId, bound: u64) {
            let bound = self.build.constant(self.entry, bound, WORD);
            self.test(x, bound, 0);
        }

        /// A block ends in a jump to where the table says for an index.
        fn jump(&mut self, block: BlockId, index: ValueId) {
            let build = &mut self.build;
            let eight = build.constant(block, 8, WORD);
            let table = build.constant(block, TABLE, WORD);
            let offset = build.op(block, IntMult, &[index, eight], WORD);
            let entry = build.op(block, IntAdd, &[offset, table], WORD);
            let target = build.op(block, Pcode::Load, &[entry], WORD);
            self.jump_to(block, target);
        }

        fn jump_to(&mut self, block: BlockId, target: ValueId) {
            let targets = vec![LEFT, RIGHT];
            let jump = (Pcode::BranchInd { targets }, Some(7));
            self.build.noted(block, jump, &[target], &[], &self.ends);
        }

        /// The function. A block without an operation gets one that ends it.
        fn done(self) -> Function {
            let mut function = self.build.done();
            let blocks: Vec<BlockId> = function.blocks_in_order().collect();
            for block in blocks {
                if function[block].last_op.is_none() {
                    let end = function.create(NewOp::reading(OTHER, &[]));
                    function.add_last(block, end);
                }
            }
            function
        }

        /// The switch that is made of the jump where the table has these
        /// addresses, if one is.
        fn made(self, table: &[u64]) -> Option<String> {
            made(&mut self.done(), table)
        }
    }

    /// The same for a function that is done. Nothing changes without one.
    fn made(function: &mut Function, table: &[u64]) -> Option<String> {
        let before = text(function);
        let mut memory = |address: u64, size: u32| {
            assert_eq!(size, 8);
            let place = address.checked_sub(TABLE)? / 8;
            table.get(place as usize).copied().map(Number::from)
        };
        let changed = recover_switches(function, &mut memory).unwrap();
        let after = text(function);
        assert_eq!(changed, after != before);
        let last = after[1].rsplit("; ").next();
        last.filter(|_| changed).map(str::to_owned)
    }

    /// A jump by `x`, below 3 where it is.
    fn plain() -> Jump {
        let mut jump = Jump::by(WORD);
        jump.below(jump.x, 3);
        jump.jump(jump.jumps, jump.x);
        jump
    }

    /// A jump by what a mask leaves of `x`.
    fn masked(mask: u64) -> Jump {
        let mut jump = Jump::by(WORD);
        jump.build.branch(jump.entry, jump.jumps, &[]);
        let mask = jump.build.constant(jump.jumps, mask, WORD);
        let left = jump.build.op(jump.jumps, IntAnd, &[jump.x, mask], WORD);
        jump.jump(jump.jumps, left);
        jump
    }

    /// The table of most of these tests.
    const THREE: &[u64] = &[LEFT, RIGHT, LEFT];

    /// What is made of a jump by `x` with it.
    const SWITCH: &str = "switch[@7][0, 1, 2](v0) -> ^4 ^2 ^3 ^2";

    #[test]
    fn a_test_says_which_numbers_a_jump_goes_by() {
        assert_eq!(plain().made(THREE).as_deref(), Some(SWITCH));

        // Whatever is above 2 goes elsewhere.
        let mut jump = Jump::by(WORD);
        let two = jump.build.constant(jump.entry, 2, WORD);
        jump.test(two, jump.x, 1);
        jump.jump(jump.jumps, jump.x);
        assert_eq!(jump.made(THREE).as_deref(), Some(SWITCH));
    }

    #[test]
    fn a_test_that_lets_the_large_numbers_on_says_nothing() {
        for (bound_first, way) in [(false, 1), (true, 0)] {
            let mut jump = Jump::by(WORD);
            let two = jump.build.constant(jump.entry, 2, WORD);
            let (low, high) = if bound_first {
                (two, jump.x)
            } else {
                (jump.x, two)
            };
            jump.test(low, high, way);
            jump.jump(jump.jumps, jump.x);
            assert_eq!(jump.made(THREE), None);
        }
        // No number is below zero.
        let mut jump = Jump::by(WORD);
        jump.below(jump.x, 0);
        jump.jump(jump.jumps, jump.x);
        assert_eq!(jump.made(THREE), None);
    }

    #[test]
    fn the_switch_is_where_the_jump_was_and_the_test_goes() {
        let mut function = plain().done();
        let test = function[BlockId::new(0)].last_op.unwrap();
        function[test].at = Some(5);
        made(&mut function, THREE).unwrap();
        let lines = text(&function);
        assert!(lines[0].ends_with("; br() -> ^1"), "{}", lines[0]);
        assert!(lines[1].ends_with(SWITCH), "{}", lines[1]);
    }

    #[test]
    fn numbers_without_a_case_are_handed_on_as_the_test_did() {
        let mut function = plain().done();
        let (entry, others) = (BlockId::new(0), BlockId::new(4));
        let x = function[entry].args[0];
        function.add_arg(others, function[x].ty);
        let index = 1;
        let source = entry;
        function.append(Edge { source, index }, &[x]).unwrap();
        let switch = made(&mut function, THREE);
        let wanted = "switch[@7][0, 1, 2](v0, v0) -> ^4 ^2 ^3 ^2";
        assert_eq!(switch.as_deref(), Some(wanted));
    }

    #[test]
    fn only_a_test_on_the_one_way_to_a_jump_is_a_bound() {
        // Another block leads there as well.
        let mut jump = plain();
        let another = jump.build.block(&[]);
        jump.build.branch(another, jump.jumps, &[]);
        assert_eq!(jump.made(THREE), None);

        // Both ways of the test do.
        let mut function = plain().done();
        let (source, jumps) = (BlockId::new(0), BlockId::new(1));
        function.redirect(Edge { source, index: 1 }, jumps).unwrap();
        assert_eq!(made(&mut function, THREE), None);

        // The block takes a value, which may be the number.
        let mut function = plain().done();
        let x = function[source].args[0];
        function.add_arg(jumps, function[x].ty);
        function.append(Edge { source, index: 0 }, &[x]).unwrap();
        assert_eq!(made(&mut function, THREE), None);
    }

    #[test]
    fn a_switch_has_so_many_cases_at_most() {
        let table = vec![LEFT; 5000];
        for (bound, found) in [(4096, true), (4097, false)] {
            let mut jump = Jump::by(WORD);
            jump.below(jump.x, bound);
            jump.jump(jump.jumps, jump.x);
            assert_eq!(jump.made(&table).is_some(), found, "{bound}");
        }
        assert!(masked(0xfff).made(&table).is_some());
        assert_eq!(masked(0x1fff).made(&table), None);
    }

    #[test]
    fn a_number_has_no_more_cases_than_it_can_be() {
        // The test looks at a byte that is widened, as the jump does.
        for (bound, found) in [(256, true), (257, false)] {
            let mut jump = Jump::by(BYTE);
            let wide = jump.build.op(jump.entry, IntZExt, &[jump.x], WORD);
            jump.below(wide, bound);
            let index = jump.build.op(jump.jumps, IntZExt, &[jump.x], WORD);
            jump.jump(jump.jumps, index);
            let switch = jump.made(&[LEFT; 300]);
            assert_eq!(switch.is_some(), found, "{bound}");
            // The upper half of a byte is below zero.
            let turn = switch.is_none_or(|switch| switch.contains("126, 127, -128, -127, "));
            assert!(turn);
        }
    }

    #[test]
    fn a_number_wider_than_a_case_may_be_has_no_switch() {
        let mut jump = Jump::by(WIDE);
        let bound = jump.build.constant(jump.entry, 3, WIDE);
        jump.test(jump.x, bound, 0);
        let zero = jump.build.constant(jump.jumps, 0, WORD);
        let low = jump.build.op(jump.jumps, SubPiece, &[jump.x, zero], WORD);
        jump.jump(jump.jumps, low);
        assert_eq!(jump.made(THREE), None);
    }

    #[test]
    fn the_least_number_with_a_case_need_not_be_zero() {
        let mut jump = Jump::by(WORD);
        let five = jump.build.constant(jump.entry, 5, WORD);
        let index = jump.build.op(jump.entry, IntAdd, &[jump.x, five], WORD);
        jump.below(index, 3);
        jump.jump(jump.jumps, index);
        let wanted = "switch[@7][-5, -4, -3](v0) -> ^4 ^2 ^3 ^2";
        assert_eq!(jump.made(THREE).as_deref(), Some(wanted));
    }

    #[test]
    fn the_last_number_a_mask_leaves_stands_for_the_default() {
        let table = [LEFT, RIGHT, LEFT, RIGHT];
        let wanted = "switch[@7][0, 1, 2](v2) -> ^3 ^2 ^3 ^2";
        assert_eq!(masked(3).made(&table).as_deref(), Some(wanted));
        // It leaves more numbers than the table has.
        assert_eq!(masked(7).made(&table), None);
        // Of these the numbers left are not all there are below the largest.
        for mask in [0, 5, 6] {
            assert_eq!(masked(mask).made(&[LEFT; 8]), None, "{mask}");
        }
    }

    #[test]
    fn a_mask_in_another_block_is_not_looked_for() {
        let mut jump = Jump::by(WORD);
        let mask = jump.build.constant(jump.entry, 3, WORD);
        let left = jump.build.op(jump.entry, IntAnd, &[mask, jump.x], WORD);
        jump.build.branch(jump.entry, jump.jumps, &[]);
        jump.jump(jump.jumps, left);
        assert_eq!(jump.made(&[LEFT; 4]), None);
    }

    #[test]
    fn a_case_that_only_goes_on_to_the_default_is_none() {
        // The block for 1 goes on, to the default or to another, and may do
        // something first.
        let kept = Some(SWITCH);
        let dropped = Some("switch[@7][0, 2](v0) -> ^4 ^2 ^2");
        for (goes_on, does_more, wanted) in [
            (true, false, dropped),
            (false, false, kept),
            (true, true, kept),
        ] {
            let mut jump = plain();
            let [left, right] = jump.ends;
            if does_more {
                jump.build.constant(right, 1, WORD);
            }
            let to = if goes_on { jump.others } else { left };
            jump.build.branch(right, to, &[]);
            assert_eq!(jump.made(THREE).as_deref(), wanted);
        }
    }

    #[test]
    fn a_case_that_hands_the_default_a_value_is_one() {
        let mut jump = plain();
        let [_, right] = jump.ends;
        jump.build.branch(right, jump.others, &[]);
        let mut function = jump.done();
        let (entry, others) = (BlockId::new(0), BlockId::new(4));
        let x = function[entry].args[0];
        function.add_arg(others, function[x].ty);
        for (source, index) in [(entry, 1), (right, 0)] {
            function.append(Edge { source, index }, &[x]).unwrap();
        }
        let switch = made(&mut function, THREE).unwrap();
        assert!(switch.contains("[0, 1, 2]"), "{switch}");
    }

    #[test]
    fn every_number_has_to_lead_somewhere_known() {
        assert_eq!(plain().made(&[LEFT, RIGHT]), None);
        assert_eq!(plain().made(&[LEFT, 0x30, RIGHT]), None);
    }

    #[test]
    fn every_jump_of_a_function_is_looked_at() {
        let mut jump = plain();
        let one = jump.build.constant(jump.others, 1, WORD);
        let left = jump.build.op(jump.others, IntAnd, &[one, jump.x], WORD);
        jump.jump(jump.others, left);
        let mut function = jump.done();
        assert_eq!(made(&mut function, THREE).as_deref(), Some(SWITCH));
        let last = &text(&function)[4];
        assert!(last.ends_with("switch[@7][0](v10) -> ^3 ^2"), "{last}");
    }

    /// How a block ends with a jump by `x` to these places once it goes by its
    /// address, if it does.
    fn by_address(targets: &[u64]) -> Option<String> {
        let mut jump = Jump::by(WORD);
        jump.build.branch(jump.entry, jump.jumps, &[]);
        let ways = [jump.ends[0], jump.ends[1], jump.others];
        let (ways, targets) = (&ways[..targets.len()], targets.to_vec());
        let through = (Pcode::BranchInd { targets }, Some(7));
        jump.build.noted(jump.jumps, through, &[jump.x], &[], ways);
        let mut function = jump.done();
        let changed = go_by_address(&mut function).unwrap();
        assert!(!go_by_address(&mut function).unwrap(), "none is left");
        changed.then(|| text(&function)[1].clone())
    }

    #[test]
    fn a_jump_that_is_left_goes_by_its_address() {
        let of_two =
            "v1 = const 16; v2 = INT_EQUAL(v0, v1); v3 = bool(v2); cond_br[@7](v3) -> ^2 ^3";
        let of_three = "switch[@7][16, 32](v0) -> ^4 ^2 ^3";
        for (targets, wanted) in [
            (&[LEFT, RIGHT][..], of_two),
            (&[LEFT, RIGHT, 0x30], of_three),
            (&[LEFT], "br[@7]() -> ^2"),
        ] {
            let left = by_address(targets);
            assert_eq!(left, Some(format!("^1(): {wanted}")));
        }
        assert_eq!(by_address(&[]), None, "nobody knows where it goes");
    }

    /// A jump by a number that is in memory where `x` says and is read again
    /// for the jump. `between` is given the block and `x`, and says what is
    /// read for it.
    fn read_twice(between: impl Fn(&mut Build, BlockId, ValueId) -> ValueId) -> Option<String> {
        let mut jump = Jump::by(WORD);
        let number = jump.build.op(jump.entry, Pcode::Load, &[jump.x], WORD);
        jump.below(number, 3);
        let again = between(&mut jump.build, jump.jumps, jump.x);
        jump.jump(jump.jumps, again);
        jump.made(THREE)
    }

    fn load(build: &mut Build, block: BlockId, address: ValueId) -> ValueId {
        build.op(block, Pcode::Load, &[address], WORD)
    }

    fn store(build: &mut Build, block: BlockId, address: ValueId) {
        let store = (Pcode::Store, None);
        build.noted(block, store, &[address, address], &[], &[]);
    }

    #[test]
    fn a_number_is_known_where_it_is_read_from_memory_again() {
        let wanted = "switch[@7][0, 1, 2](v1) -> ^4 ^2 ^3 ^2";
        assert_eq!(read_twice(load).as_deref(), Some(wanted));
        let stored_after = read_twice(|build, block, x| {
            let again = load(build, block, x);
            store(build, block, x);
            again
        });
        assert_eq!(stored_after.as_deref(), Some(wanted));
    }

    #[test]
    fn what_else_is_read_from_memory_is_not_the_number() {
        let stored_before = read_twice(|build, block, x| {
            store(build, block, x);
            load(build, block, x)
        });
        assert_eq!(stored_before, None);
        let from_elsewhere = read_twice(|build, block, x| {
            let next = build.op(block, IntAdd, &[x, x], WORD);
            load(build, block, next)
        });
        assert_eq!(from_elsewhere, None);
        let of_another_width = read_twice(|build, block, x| {
            let narrow = build.op(block, Pcode::Load, &[x], BYTE);
            build.op(block, IntZExt, &[narrow], WORD)
        });
        assert_eq!(of_another_width, None);
    }

    #[test]
    fn a_number_that_may_be_another_by_the_time_of_the_test_is_not_known() {
        let mut jump = Jump::by(WORD);
        let number = load(&mut jump.build, jump.entry, jump.x);
        store(&mut jump.build, jump.entry, jump.x);
        jump.below(number, 3);
        let again = load(&mut jump.build, jump.jumps, jump.x);
        jump.jump(jump.jumps, again);
        assert_eq!(jump.made(THREE), None);
    }

    #[test]
    fn a_target_that_hangs_on_anything_else_is_not_known() {
        // On the whole number, where a mask says which its last bits are.
        let mut jump = Jump::by(WORD);
        jump.build.branch(jump.entry, jump.jumps, &[]);
        let mask = jump.build.constant(jump.jumps, 3, WORD);
        let left = jump.build.op(jump.jumps, IntAnd, &[jump.x, mask], WORD);
        let target = jump.build.op(jump.jumps, IntAdd, &[left, jump.x], WORD);
        jump.jump_to(jump.jumps, target);
        assert_eq!(jump.made(THREE), None);

        // On a register that is read.
        let mut jump = Jump::by(WORD);
        jump.below(jump.x, 3);
        let varnode = register(0, 8);
        let read = jump
            .build
            .op(jump.jumps, Pcode::Read { varnode }, &[], WORD);
        let target = jump.build.op(jump.jumps, IntAdd, &[jump.x, read], WORD);
        jump.jump_to(jump.jumps, target);
        assert_eq!(jump.made(THREE), None);
    }

    #[test]
    fn a_target_made_from_itself_is_not_known() {
        let mut jump = Jump::by(WORD);
        jump.below(jump.x, 3);
        let first = jump.build.op(jump.jumps, IntAdd, &[jump.x, jump.x], WORD);
        let second = jump.build.op(jump.jumps, IntAdd, &[first, jump.x], WORD);
        jump.jump_to(jump.jumps, second);
        let mut function = jump.done();
        let maker = function.maker(first).unwrap();
        function.set_operand(maker, 1, second);
        assert_eq!(made(&mut function, THREE), None);
    }
}

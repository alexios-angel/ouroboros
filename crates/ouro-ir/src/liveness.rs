//! What something with an effect depends on, and the taking away of the
//! rest: `runRegionDCE` of MLIR's mlir/lib/Transforms/Utils/RegionUtils.cpp.
//!
//! An operation is live when it ends a block, when it does something besides
//! making its results, or when something live reads one of them. What a
//! branch hands on to a block's argument is read only if that argument is
//! live. It is the same in every region an operation holds.

use smallvec::SmallVec;

use crate::Stop;
use crate::dominance::walk;
use crate::function::{BlockId, Def, Function, OpId, Operands, RegionId, ValueId};
use crate::kinds::Does;
use crate::nested::{is_trivially_dead, only_computes};
use crate::wanted::still_live;

/// The operations and block arguments that are live. By default all are.
#[derive(Default)]
pub(crate) struct Liveness {
    /// Whether an operation is live, by its number.
    ops: Vec<bool>,
    /// Whether a block's argument is live, by the number of the value.
    arguments: Vec<bool>,
    /// Whether a block may hold or hand on something that is not, by its number.
    /// There are none where all is live.
    blocks: Vec<bool>,
}

/// The blocks of a region that can be reached, each after those it leads to
/// but for a way back.
fn in_reach(function: &Function, region: RegionId) -> Vec<BlockId> {
    match function[region].first_block {
        Some(entry) if function[entry].next.is_none() => vec![entry],
        Some(entry) if region == RegionId::TOP => function.walk_from(entry).postorder.clone(),
        entry => entry.map_or_else(Vec::new, |entry| walk(function, entry).postorder),
    }
}

impl Liveness {
    /// Find what is live in a function as it stands.
    pub(crate) fn of(function: &Function) -> Result<Self, Stop> {
        let mut marking = Marking {
            function,
            reached: vec![false; function.blocks.len()],
            live: Self {
                ops: vec![false; function.ops.len()],
                arguments: vec![false; function.values.len()],
                blocks: vec![false; function.blocks.len()],
            },
            is_left: vec![false; function.ops.len()],
            work: Vec::new(),
            waiting: Vec::new(),
        };
        marking.walk()?;
        marking.live.note_handed_on(function);
        Ok(marking.live)
    }

    fn has_op(&self, op: OpId) -> bool {
        self.ops[op.index()]
    }

    fn has_argument(&self, argument: ValueId) -> bool {
        self.arguments[argument.index()]
    }

    /// Note the blocks that take or hand on something that is not live. What holds others
    /// is gone through as a whole.
    fn note_handed_on(&mut self, function: &Function) {
        if function.regions.len() > 1 {
            self.blocks.fill(true);
            return;
        }
        let arguments = &self.arguments;
        let some_go = |block: &BlockId| {
            let mut taken = function[*block].args.iter();
            taken.any(|argument| !arguments[argument.index()])
        };
        for block in function.blocks_of(RegionId::TOP).skip(1).filter(some_go) {
            let branches = function.branches_to(block);
            let sources = branches.filter_map(|branch| function[branch.op].block);
            for concerned in sources.chain([block]) {
                self.blocks[concerned.index()] = true;
            }
        }
    }

    /// What made `value` is not live, and that concerns these blocks.
    pub(crate) fn lose(&mut self, function: &Function, value: ValueId, blocks: &[BlockId]) {
        if self.blocks.is_empty() {
            self.ops = vec![true; function.ops.len()];
            self.arguments = vec![true; function.values.len()];
            self.blocks = vec![false; function.blocks.len()];
        }
        match function.maker(value) {
            Some(op) => self.ops[op.index()] = false,
            None => self.arguments[value.index()] = false,
        }
        for block in blocks {
            self.blocks[block.index()] = true;
        }
    }
}

/// The finding of what is live, while it is under way.
struct Marking<'a> {
    function: &'a Function,
    /// Whether a block can be reached, by its number.
    reached: Vec<bool>,
    live: Liveness,
    /// Whether the walk came to an operation that nothing live was known to read, by its
    /// number.
    is_left: Vec<bool>,
    /// What of that was found live since and has not yet passed the word on.
    work: Vec<OpId>,
    waiting: Vec<ValueId>,
}

impl Marking<'_> {
    /// Something live reads what an operation makes. The walk passes the word on when it
    /// comes to that, if it did not yet.
    fn mark(&mut self, op: OpId) {
        let is_known = std::mem::replace(&mut self.live.ops[op.index()], true);
        if !is_known && self.is_left[op.index()] {
            self.work.push(op);
        }
    }

    /// A block's argument is live.
    fn hand(&mut self, argument: ValueId) {
        if !std::mem::replace(&mut self.live.arguments[argument.index()], true) {
            self.waiting.push(argument);
        }
    }

    /// The blocks of a region that can be reached.
    fn reach(&mut self, region: RegionId) -> Vec<BlockId> {
        let blocks = in_reach(self.function, region);
        for block in &blocks {
            self.reached[block.index()] = true;
        }
        blocks
    }

    /// Go through every block that can be reached after those it leads to, and from its
    /// last operation to its first. So nearly all that reads a value is come to before
    /// what makes it, and each operation passes the word on at once.
    fn walk(&mut self) -> Result<(), Stop> {
        let mut blocks = self.reach(RegionId::TOP);
        let mut at = 0;
        while let Some(block) = blocks.get(at).copied() {
            self.block(block, &mut blocks)?;
            self.pass_on()?;
            at += 1;
        }
        Ok(())
    }

    /// Go over a block. The blocks in what its operations hold are added to `blocks`.
    fn block(&mut self, block: BlockId, blocks: &mut Vec<BlockId>) -> Result<(), Stop> {
        let function = self.function;
        let mut next = function[block].last_op;
        while let Some(op) = next {
            next = function[op].prev;
            for region in &function[op].regions {
                blocks.extend(self.reach(*region));
            }
            // One that ends a block or does something besides making its results is live
            // whatever reads it.
            if self.live.has_op(op) || !only_computes(function, op) {
                self.live.ops[op.index()] = true;
                self.operation(op)?;
            } else {
                self.is_left[op.index()] = true;
                self.live.blocks[block.index()] = true;
            }
        }
        Ok(())
    }

    /// Have all that was found live behind the walk pass the word on, each once. Marking
    /// only ever adds, so any order of work ends with the same set.
    fn pass_on(&mut self) -> Result<(), Stop> {
        loop {
            if let Some(op) = self.work.pop() {
                self.operation(op)?;
            } else if let Some(argument) = self.waiting.pop() {
                self.argument(argument)?;
            } else {
                return Ok(());
            }
        }
    }

    /// Something live reads `value`.
    fn read(&mut self, value: ValueId) -> Result<(), Stop> {
        if value == ValueId::ERASED {
            return Err(Stop::NotRepeated(
                "something live reads a value that was erased",
            ));
        }
        match self.function[value].def {
            // What a region's first block takes is handed over by nobody.
            Def::Argument { block, .. } => {
                let region = self.function[block].region;
                let first = region.and_then(|region| self.function[region].first_block);
                if self.reached[block.index()] && first != Some(block) {
                    self.hand(value);
                }
            }
            Def::Result { op, .. } => self.mark(op),
        }
        Ok(())
    }

    /// A live operation reads its operands, but for those a branch hands on.
    fn operation(&mut self, op: OpId) -> Result<(), Stop> {
        let held = &self.function[op];
        let mut read = &held.operands[..];
        if held.kind.does() == Does::Ends {
            read = &read[..self.read_by_ending(op)?];
        }
        read.iter().try_for_each(|value| self.read(*value))
    }

    /// How many of its operands an ending reads itself. Those it hands on are its last,
    /// and wait for the argument each goes to.
    fn read_by_ending(&mut self, op: OpId) -> Result<usize, Stop> {
        let function = self.function;
        let held = &function[op];
        let Some(spans) = function.handed(op) else {
            // What an ending the crate knows nothing more of hands on cannot
            // be told apart, so all it leads to is read.
            let next = held.successors.iter();
            for argument in next.flat_map(|block| &function[*block].args) {
                self.hand(*argument);
            }
            return Ok(held.operands.len());
        };
        let handed_on: usize = spans.iter().map(|(_, count)| count).sum();
        let own = held.operands.len().checked_sub(handed_on);
        own.ok_or(Stop::NotRepeated(
            "a branch that says it hands more than it reads",
        ))
    }

    /// A live argument reads what every branch into its block that can be reached hands it.
    fn argument(&mut self, argument: ValueId) -> Result<(), Stop> {
        let function = self.function;
        let Def::Argument { block, index } = function[argument].def else {
            return Err(Stop::NotRepeated("a result waits where only arguments do"));
        };
        for branch in function.branches_to(block) {
            let Some(spans) = function.handed(branch.op) else {
                continue;
            };
            let source = function[branch.op].block;
            if !source.is_some_and(|block| self.reached[block.index()]) {
                continue;
            }
            let too_few = Stop::NotRepeated("a branch hands on fewer values than its block takes");
            let (first, count) = *spans.get(branch.index as usize).ok_or(too_few.clone())?;
            if index as usize >= count {
                return Err(too_few);
            }
            let value = *function[branch.op]
                .operands
                .get(first + index as usize)
                .ok_or(too_few)?;
            self.read(value)?;
        }
        Ok(())
    }
}

/// What [`delete_dead`] took away.
#[derive(Default)]
pub(crate) struct Deleted {
    /// Whether an operation went.
    pub erased: bool,
    /// Whether a block's argument went.
    pub dropped: bool,
}

/// Take away what nothing with an effect depends on. The whole function is only
/// looked at the first time, or where that is quicker.
pub(crate) fn drop_unwanted(function: &mut Function) -> Result<Deleted, Stop> {
    let mut erased = false;
    let mut live = None;
    if function.maybe_dead.is_some() && function.regions.len() == 1 {
        erased = erase_unread(function)?;
        let changed = std::mem::take(&mut function.maybe_unwanted);
        live = still_live(function, changed);
    }
    let live = live.map_or_else(|| Liveness::of(function), Ok)?;
    // What is left is live, whatever it was read by: nothing of it is noted.
    function.wanted = 0;
    let mut deleted = delete_dead(function, &live)?;
    deleted.erased |= erased;
    function.maybe_dead.get_or_insert_default().clear();
    function.maybe_unwanted.clear();
    function.wanted = function.values.len();
    Ok(deleted)
}

/// Take away what only computes and has no readers, and then what only that
/// read. True if something went. What has readers again lost others before.
fn erase_unread(function: &mut Function) -> Result<bool, Stop> {
    let mut erased = false;
    while let Some(op) = function.maybe_dead.as_mut().and_then(Vec::pop) {
        if !function.is_in_a_block(op) {
            continue;
        }
        if is_trivially_dead(function, op) {
            function.erase_op(op, true)?;
            erased = true;
        } else if let Some(result) = function.results(op).next() {
            function.may_be_unwanted(result);
        }
    }
    Ok(erased)
}

/// Take away every operation and every block's argument that is not live.
pub(crate) fn delete_dead(function: &mut Function, live: &Liveness) -> Result<Deleted, Stop> {
    let mut deleted = Deleted::default();
    if live.blocks.is_empty() {
        return Ok(deleted);
    }
    let mut regions = vec![RegionId::TOP];
    while let Some(region) = regions.pop() {
        let several = function.only_block(region).is_err();
        let concerned = |block: &BlockId| live.blocks[block.index()];
        for block in in_reach(function, region).into_iter().filter(concerned) {
            if several {
                function.hand_on_what_is_taken(live, block)?;
            }
            deleted.erased |= delete_ops(function, live, block, &mut regions)?;
        }
        let rest = function.blocks_of(region).skip(1).filter(concerned);
        let taken = rest.flat_map(|block| function[block].args.iter().rev().copied());
        let unread: Vec<ValueId> = taken.filter(|value| !live.has_argument(*value)).collect();
        deleted.dropped |= !unread.is_empty();
        for argument in unread {
            function.erase_arg(argument, false)?;
        }
    }
    if function.erased_reads != 0 {
        return Err(Stop::NotRepeated("something live reads what is not"));
    }
    Ok(deleted)
}

/// Take away the operations of a block that are not live, the last first.
/// The regions the others hold are added to `held`. True if one went.
fn delete_ops(
    function: &mut Function,
    live: &Liveness,
    block: BlockId,
    held: &mut Vec<RegionId>,
) -> Result<bool, Stop> {
    let mut erased = false;
    let mut at = function[block].last_op;
    while let Some(op) = at {
        at = function[op].prev;
        if live.has_op(op) {
            held.extend(&function[op].regions);
        } else {
            erased = true;
            function.erase_op(op, false)?;
        }
    }
    Ok(erased)
}

impl Function {
    /// Have the branch that ends a block hand on only the values whose arguments are
    /// live. It gets its operands anew once, however many of its ways take less. Any
    /// other ending leads only to arguments that are live, and keeps what it has.
    fn hand_on_what_is_taken(&mut self, live: &Liveness, block: BlockId) -> Result<(), Stop> {
        let Some(branch) = self[block].last_op else {
            return Ok(());
        };
        if !self.hands_what_is_taken(branch) {
            return Err(Stop::NotRepeated(
                "an edge hands on other than its block takes",
            ));
        }
        let held = &self[branch];
        let is_live = |argument: &&ValueId| live.has_argument(**argument);
        let ways = held.successors.iter().map(|block| &self[*block].args);
        let counts = ways.clone().map(|way| way.iter().filter(is_live).count());
        let counts: SmallVec<[usize; 2]> = counts.collect();
        let taken: usize = ways.clone().map(Vec::len).sum();
        if counts.iter().sum::<usize>() < taken {
            // What a branch goes by comes before what it hands on.
            let (goes_by, handed) = held.operands.split_at(held.operands.len() - taken);
            let kept = handed.iter().zip(ways.flatten());
            let kept = kept.filter(|(_, argument)| is_live(argument));
            let kept = goes_by.iter().chain(kept.map(|(operand, _)| operand));
            let operands: Operands = kept.copied().collect();
            self.hand_on(branch, &operands, &counts);
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::NewOp;
    use crate::function::testing::{Build, readers, text};
    use crate::kinds::{Cf, Kind, Pcode};
    use crate::testing::made_up::{chances, made_up};
    use crate::testing::spaces;
    use ouro_core::Opcode::{Copy, IntAdd};
    use proptest::prelude::*;

    /// Has the branch that ends a block hand on only what is live in the Python's way:
    /// what it hands on each way by itself, the last way first.
    fn hand_on_way_after_way(function: &mut Function, live: &Liveness, block: BlockId) {
        if !function.is_branch(function[block].last_op) {
            return;
        }
        for edge in function.successor_edges(block).rev() {
            let arguments = &function[function.successor(edge).unwrap()].args;
            let handed = function.edge_operands(edge).unwrap();
            let taken = handed.iter().zip(arguments);
            let taken = taken.filter(|(_, argument)| live.has_argument(**argument));
            let kept: Operands = taken.map(|(operand, _)| *operand).collect();
            if kept.len() < handed.len() {
                function.assign(edge, &kept).unwrap();
            }
        }
    }

    /// Who reads each value, in their order.
    fn read_by(function: &Function) -> Vec<Vec<(u32, u32)>> {
        let values = (0..function.values.len()).map(ValueId::new);
        values.map(|value| readers(function, value)).collect()
    }

    /// What each operation is. That says how much a branch hands on each way.
    fn kinds(function: &Function) -> Vec<&Kind> {
        function.ops.iter().map(|op| &op.kind).collect()
    }

    proptest! {
        #[test]
        fn all_ways_at_once_get_what_one_after_the_other_gets(
            chances in chances(),
            is_live in prop::collection::vec(any::<bool>(), 97),
        ) {
            let mut function = made_up(&chances);
            let mut other = function.clone();
            let mut live = Liveness::of(&function).unwrap();
            for (at, live) in live.arguments.iter_mut().enumerate() {
                *live = is_live[at % is_live.len()];
            }
            for block in other.blocks_in_order().collect::<Vec<_>>() {
                function.hand_on_what_is_taken(&live, block).unwrap();
                hand_on_way_after_way(&mut other, &live, block);
            }
            prop_assert_eq!(kinds(&function), kinds(&other));
            prop_assert_eq!(read_by(&function), read_by(&other));
        }
    }

    #[test]
    fn what_nothing_with_an_effect_reads_goes() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let join = build.block(&[0, 0]);
        let (used, unused) = (build.argument(join, 0), build.argument(join, 1));
        let sum = build.op(entry, IntAdd, &[x, x], 0);
        let dead = build.op(entry, IntAdd, &[sum, x], 0);
        build.branch(entry, join, &[sum, dead]);
        build.op(join, IntAdd, &[unused, unused], 0);
        // A read of memory is kept whoever reads it: dropping it is not this step's.
        build.op(join, Pcode::Load, &[used], 0);
        build.other(join, &[], &[]);
        let mut function = build.done();

        let live = Liveness::of(&function).unwrap();
        let deleted = delete_dead(&mut function, &live).unwrap();
        assert!(deleted.erased && deleted.dropped);
        assert_eq!(
            text(&function),
            [
                "^0(v0): v3 = INT_ADD(v0, v0); br(v3) -> ^1",
                "^1(v1): v6 = load(v1); other0()",
            ]
        );
    }

    #[test]
    fn a_branch_that_hands_on_more_or_less_than_is_taken_is_refused() {
        for count in [0, 2] {
            let mut build = Build::new(&[32]);
            let entry = build.block(&[0]);
            let x = build.argument(entry, 0);
            let next = build.block(&[0]);
            build.branch(entry, next, &[x, x][..count]);
            build.other(next, &[], &[]);
            let mut function = build.done();
            // Nobody reads the argument, so only here does it matter how many there are.
            let live = Liveness::of(&function).unwrap();
            assert!(delete_dead(&mut function, &live).is_err());
        }
    }

    #[test]
    fn an_argument_alone_may_go_without_an_operation() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let join = build.block(&[0]);
        build.branch(entry, join, &[x]);
        build.other(join, &[], &[]);
        let mut function = build.done();

        let live = Liveness::of(&function).unwrap();
        let deleted = delete_dead(&mut function, &live).unwrap();
        assert!(!deleted.erased && deleted.dropped);
        assert_eq!(text(&function), ["^0(v0): br() -> ^1", "^1(): other0()"]);
    }

    #[test]
    fn what_a_branch_hands_on_may_be_unwanted_where_it_leads_now() {
        // A block hands what it takes to itself, or to the last, which reads it.
        let mut build = Build::new(&[32, 8]);
        let first = build.block(&[0, 1]);
        let [x, flag] = [0, 1].map(|index| build.argument(first, index));
        let [circle, last] = [(); 2].map(|()| build.block(&[0]));
        build.split(first, flag, (circle, &[x]), (last, &[x]));
        let [taken, left] = [circle, last].map(|block| build.argument(block, 0));
        build.split(circle, flag, (last, &[taken]), (circle, &[taken]));
        build.other(last, &[left], &[]);
        let mut function = build.done();
        assert!(!drop_unwanted(&mut function).unwrap().dropped);
        // Now it only goes round.
        let edge = function.successor_edges(circle).next().unwrap();
        function.redirect(edge, circle).unwrap();
        assert!(drop_unwanted(&mut function).unwrap().dropped);
    }

    #[test]
    fn what_is_read_again_may_still_be_unwanted() {
        // A block copies what it takes, and the last reads the copy.
        let mut build = Build::new(&[32, 8]);
        let first = build.block(&[0, 1]);
        let [x, flag] = [0, 1].map(|index| build.argument(first, index));
        let [circle, last] = [&[0][..], &[]].map(|types| build.block(types));
        build.branch(first, circle, &[x]);
        let copy = build.op(circle, Copy, &[build.argument(circle, 0)], 0);
        let round = build.split(circle, flag, (circle, &[x]), (last, &[]));
        let end = build.other(last, &[copy], &[]);
        let mut function = build.done();
        assert!(!drop_unwanted(&mut function).unwrap().erased);
        // First nothing reads the copy, and then only the block that makes it.
        function.set_operand(end, 0, x);
        function.set_operand(round, 1, copy);
        assert!(drop_unwanted(&mut function).unwrap().dropped);
    }

    #[test]
    fn a_new_argument_that_nothing_reads_goes() {
        let mut build = Build::new(&[32]);
        let first = build.block(&[0]);
        let next = build.block(&[]);
        build.branch(first, next, &[]);
        build.other(next, &[], &[]);
        let (x, mut function) = (build.argument(first, 0), build.done());
        assert!(!drop_unwanted(&mut function).unwrap().dropped);
        function.add_arg(next, function[x].ty);
        let edge = function.successor_edges(first).next().unwrap();
        function.append(edge, &[x]).unwrap();
        assert!(drop_unwanted(&mut function).unwrap().dropped);
    }

    #[test]
    fn what_a_switch_led_to_may_be_unwanted_once_it_goes() {
        // Nothing reads what the second block takes, but a switch is taken to read it.
        let mut build = Build::new(&[32]);
        let first = build.block(&[0]);
        let x = build.argument(first, 0);
        let next = build.block(&[0]);
        let ending = build.switch(first, x, (next, &[x]), &[]);
        build.other(next, &[], &[]);
        let mut function = build.done();
        assert!(!drop_unwanted(&mut function).unwrap().dropped);
        function.add_arg(next, function[x].ty);
        let edge = function.successor_edges(first).next().unwrap();
        function.append(edge, &[x]).unwrap();
        assert!(!drop_unwanted(&mut function).unwrap().dropped);
        let branch = function.create(NewOp::reading(Cf::Branch, &[x, x]).leading_to(&[next]));
        function.insert_before(branch, ending).unwrap();
        function.erase_op(ending, true).unwrap();
        assert!(drop_unwanted(&mut function).unwrap().dropped);
        assert!(function[next].args.is_empty());
    }

    #[test]
    fn what_an_unknown_ending_leads_to_keeps_its_arguments() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let next = build.block(&[0]);
        build.other(entry, &[x], &[next]);
        build.other(next, &[], &[]);
        let mut function = build.done();

        let live = Liveness::of(&function).unwrap();
        let deleted = delete_dead(&mut function, &live).unwrap();
        assert!(!deleted.erased && !deleted.dropped);
    }

    /// What is left of a function without what is not live.
    fn left(written: &str) -> Vec<String> {
        let mut function = crate::text::read(written, &spaces()).unwrap();
        let live = Liveness::of(&function).unwrap();
        delete_dead(&mut function, &live).unwrap();
        text(&function)
    }

    #[test]
    fn a_region_is_kept_for_what_is_done_in_it() {
        // Nobody reads what the first branch gives, and it only computes: it
        // goes whole. The second stores in one arm, so it stays, without the
        // sum that nothing in it reads.
        let written = r#"
            func.func @f() {
              %n = "pcode.const"() <{value = 7 : i32}> : () -> i32
              %flag = "pcode.bool"(%n) : (i32) -> i1
              %quiet = "scf.if"(%flag) ({
                %sum = "pcode.int_add"(%n, %n) : (i32, i32) -> i32
                "scf.yield"(%sum) : (i32) -> ()
              }, {
                "scf.yield"(%n) : (i32) -> ()
              }) : (i1) -> i32
              "scf.if"(%flag) ({
                %once = "pcode.int_add"(%n, %n) : (i32, i32) -> i32
                %twice = "pcode.int_add"(%once, %once) : (i32, i32) -> i32
                "pcode.store"(%n, %once) : (i32, i32) -> ()
                "scf.yield"() : () -> ()
              }, {
                "scf.yield"() : () -> ()
              }) : (i1) -> ()
              "pcode.return"() : () -> ()
            }"#;
        assert_eq!(
            left(written),
            ["^0(): v0 = const 7; v1 = bool(v0); \
              scf.if(v1) { ^3(): v4 = INT_ADD(v0, v0); store(v0, v4); scf.yield() } \
              { ^4(): scf.yield() }; return()"]
        );
    }

    #[test]
    fn a_block_is_handed_what_only_a_region_in_it_reads() {
        // Nobody reads the second of the two values the branch hands on.
        let written = r#"
            func.func @f() {
              %n = "pcode.const"() <{value = 7 : i32}> : () -> i32
              %flag = "pcode.bool"(%n) : (i32) -> i1
              cf.cond_br %flag, ^one(%n, %n : i32, i32), ^two
            ^one(%a: i32, %b: i32):
              "scf.if"(%flag) ({
                "pcode.store"(%n, %a) : (i32, i32) -> ()
                "scf.yield"() : () -> ()
              }, {
                "scf.yield"() : () -> ()
              }) : (i1) -> ()
              "pcode.return"() : () -> ()
            ^two:
              "pcode.return"() : () -> ()
            }"#;
        assert_eq!(
            left(written),
            [
                "^0(): v0 = const 7; v1 = bool(v0); cond_br(v1, v0) -> ^1 ^2",
                "^1(v2): scf.if(v1) { ^3(): store(v0, v2); scf.yield() } \
                 { ^4(): scf.yield() }; return()",
                "^2(): return()",
            ]
        );
    }

    #[test]
    fn a_region_of_two_blocks_is_walked_by_itself() {
        // The function has two blocks as well. Nobody reads the second of the
        // two values that the region's first block hands on.
        let written = r#"
            func.func @f() {
              %n = "pcode.const"() <{value = 7 : i32}> : () -> i32
              %flag = "pcode.bool"(%n) : (i32) -> i1
              cf.br ^next
            ^next:
              "scf.if"(%flag) ({
                cf.br ^last(%n, %n : i32, i32)
              ^last(%a: i32, %b: i32):
                "pcode.store"(%n, %a) : (i32, i32) -> ()
                "scf.yield"() : () -> ()
              }, {
                "scf.yield"() : () -> ()
              }) : (i1) -> ()
              "pcode.return"() : () -> ()
            }"#;
        assert_eq!(
            left(written),
            [
                "^0(): v0 = const 7; v1 = bool(v0); br() -> ^1",
                "^1(): scf.if(v1) { ^2(): br(v0) -> ^3 | ^3(v2): store(v0, v2); scf.yield() } \
                 { ^4(): scf.yield() }; return()",
            ]
        );
    }
}

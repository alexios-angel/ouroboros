//! The lifting of a function's blocks and branches to structured control
//! flow.
//!
//! A port of MLIR's `transformCFGToSCF`
//! (mlir/lib/Transforms/Utils/CFGToSCF.cpp) and its `cf` interface
//! (ControlFlowToSCF.cpp), after Bahmann, Reissmann, Jahre and Meyer,
//! "Perfect Reconstructability of Control Flow from Demand Dependence
//! Graphs". It came here by way of ctcompile (compile-time-browser).
//!
//! Every cycle becomes a loop with one way in and one way out, and then an
//! `scf.while`. Every branch whose arms meet again becomes an `scf.if` or an
//! `scf.index_switch`. A branch whose arms end in ways out of two kinds is
//! left, in the function's own region.
//!
//! The order of work is MLIR's: which edge is turned first, where a block is
//! put, when a tree of dominators is built anew. That order decides the
//! order of block arguments, of operations and of every value's readers in
//! what is left.
//!
//! | Module        | What it does                                         |
//! |---------------|------------------------------------------------------|
//! | `exits`       | gives every kind of way out one block                |
//! | `components`  | finds the cycles                                     |
//! | `loops`       | makes each cycle a loop                              |
//! | `multiplexer` | puts one block in front of several                   |
//! | here          | makes each branch an operation that holds its arms   |

mod components;
mod exits;
mod loops;
mod multiplexer;

use rustc_hash::{FxHashMap, FxHashSet};
use smallvec::SmallVec;

use crate::Stop;
use crate::dominance::Dominance;
use crate::function::{BlockId, Edge, Function, NewOp, OpId, RegionId, TypeId, ValueId};
use crate::kinds::{Cf, Kind, Scf, Upstream};
use ouro_core::number::Number;

/// What the lifting of a function keeps as it goes.
pub(crate) struct Lifting<'a> {
    function: &'a mut Function,
    /// The block the region was entered by when the lifting began. Both
    /// kinds of constant go to its start.
    entry: BlockId,
    /// The poison of each type made so far.
    undefined: FxHashMap<TypeId, ValueId>,
    /// The constant of each number made so far.
    switch_values: FxHashMap<u32, ValueId>,
    dominance: Dominance,
    /// For each kind of way out of the function, the first one seen and the
    /// block it ends now.
    exits: Vec<(OpId, BlockId)>,
}

/// The arms of a branch.
struct Arms {
    /// The block the branch ends.
    entry: BlockId,
    /// The blocks of each arm: none where the branch leads straight on to what
    /// comes after it.
    blocks: Vec<Vec<BlockId>>,
    /// All of those, and `entry`.
    within: FxHashSet<BlockId>,
}

/// The edges by which the arms of a branch go on to what comes after it.
struct Leaving {
    /// The edges, in the order of the arms.
    edges: Vec<Edge>,
    /// Whether every arm goes on: none of them ends the function.
    post_dominates: bool,
    /// Whether no edge goes on at all.
    none: bool,
}

/// A branch whose arms meet again, once each is in a region of its own.
struct Enclosed {
    /// The block the branch ends.
    entry: BlockId,
    /// The block the arms go on to, each by one edge.
    continuation: BlockId,
    /// The region of each arm.
    regions: Vec<RegionId>,
    /// The blocks that only hand values on, and the values each hands on.
    empty_blocks: Vec<(BlockId, Vec<ValueId>)>,
    /// The first block of each arm that has blocks: it is still to be lifted.
    to_lift: Vec<BlockId>,
}

/// Lift the control flow of a function. Every block of it can be reached,
/// and what leads to blocks is a branch of `cf`.
pub(crate) fn lift(function: &mut Function) -> Result<(), Stop> {
    let Some(entry) = function.entry() else {
        return Ok(());
    };
    if function[entry].next.is_none() {
        return Ok(());
    }
    let mut lifting = Lifting {
        function,
        entry,
        undefined: FxHashMap::default(),
        switch_values: FxHashMap::default(),
        dominance: Dominance::default(),
        exits: Vec::new(),
    };
    lifting.combine_exits()?;
    let mut work = vec![entry];
    while let Some(current) = work.pop() {
        work.extend(lifting.lift_from(current)?);
    }
    Ok(())
}

impl Function {
    /// Give `block` an argument more for each of `other`'s.
    fn add_arguments_from(&mut self, block: BlockId, other: BlockId) {
        for ty in self.types_of(&self[other].args) {
            self.add_arg(block, ty);
        }
    }

    /// Have what reads an argument of `block` read the value in its place instead.
    fn read_instead(&mut self, block: BlockId, values: &[ValueId]) {
        for (old, new) in self[block].args.clone().into_iter().zip(values) {
            self.replace_all_uses_with(old, *new);
        }
    }

    /// Move every operation of `emptied` to the end of `block`, and take
    /// `emptied` out of the function.
    fn splice(&mut self, block: BlockId, emptied: BlockId) -> Result<(), Stop> {
        let ops: Vec<OpId> = self.ops_of(emptied).collect();
        for op in ops {
            self.detach_op(op);
            self.add_last(block, op);
        }
        if self[emptied].region.is_none() {
            return Err(Stop::NotRepeated("a block in no region is emptied"));
        }
        self.detach_block(emptied);
        Ok(())
    }

    /// The edges out of these blocks that lead to one `wanted` says yes to.
    fn edges_to<'b>(
        &self,
        blocks: impl IntoIterator<Item = &'b BlockId>,
        wanted: impl Fn(BlockId) -> bool,
    ) -> Result<Vec<Edge>, Stop> {
        let edges = blocks.into_iter();
        let mut found = Vec::new();
        for edge in edges.flat_map(|block| self.successor_edges(*block)) {
            if wanted(self.successor(edge)?) {
                found.push(edge);
            }
        }
        Ok(found)
    }

    /// Move blocks of one region to the end of another.
    fn move_blocks<'b>(
        &mut self,
        blocks: impl IntoIterator<Item = &'b BlockId>,
        region: RegionId,
    ) -> Result<(), Stop> {
        let mut from = None;
        for block in blocks {
            let home = self[*block].region;
            if home.is_none() || *from.get_or_insert(home) != home {
                return Err(Stop::NotRepeated(
                    "a block of another region than those moved with it",
                ));
            }
            self.detach_block(*block);
            self.add_block(region, *block);
        }
        Ok(())
    }
}

impl Lifting<'_> {
    /// The last operation of a block, which has to have one.
    fn terminator(&self, block: BlockId) -> Result<OpId, Stop> {
        self.function[block]
            .last_op
            .ok_or(Stop::NotRepeated("a block with no operation ends nowhere"))
    }

    /// The region a block is in.
    fn region_of(&self, block: BlockId) -> Result<RegionId, Stop> {
        self.function[block]
            .region
            .ok_or(Stop::NotRepeated("a block in no region is worked on"))
    }

    /// The poison of a type, made when it is first asked for. It goes to the
    /// very start of the function, as the constants do, the newest first.
    fn undef_value(&mut self, ty: TypeId) -> ValueId {
        if let Some(found) = self.undefined.get(&ty) {
            return *found;
        }
        let made = self.function.make(Upstream::Poison, &[], ty);
        self.function.add_first(self.entry, made);
        let result = self.function.result(made);
        self.undefined.insert(ty, result);
        result
    }

    /// The poison to hand on for each of these arguments.
    fn undefined_for(&mut self, arguments: &[ValueId]) -> Vec<ValueId> {
        let types = self.function.types_of(arguments).into_iter();
        types.map(|ty| self.undef_value(ty)).collect()
    }

    /// The 32-bit constant of a number, made when it is first asked for.
    fn switch_value(&mut self, value: u32) -> ValueId {
        if let Some(found) = self.switch_values.get(&value) {
            return *found;
        }
        let ty = self.function.type_of_width(32);
        let number = Upstream::Constant {
            value: Number::from(value),
        };
        let made = self.function.make(number, &[], ty);
        self.function.add_first(self.entry, made);
        let result = self.function.result(made);
        self.switch_values.insert(value, result);
        result
    }

    /// Lift what can be reached from `current` in its region, but for what is
    /// held by the operations made of it: gives the blocks that start a region
    /// still to be lifted.
    fn lift_from(&mut self, current: BlockId) -> Result<Vec<BlockId>, Stop> {
        let mut to_lift = self.cycles_to_loops(current)?;
        if !to_lift.is_empty() {
            let holder = self.region_of(current)?;
            self.dominance.invalidate(holder);
        }
        to_lift.extend(self.branches_to_structured(current)?);
        Ok(to_lift)
    }

    /// Turn the branch that ends `entry` into an operation of structured
    /// control flow, when its arms meet again. Gives the blocks that start a
    /// region still to be lifted.
    fn branches_to_structured(&mut self, entry: BlockId) -> Result<Vec<BlockId>, Stop> {
        let following: SmallVec<[BlockId; 2]> = self.function.successors(entry).into();
        if following.is_empty() {
            return Ok(Vec::new());
        }
        if let [only] = following[..] {
            self.join_with(entry, only)?;
            return Ok(vec![entry]);
        }
        let arms = self.arms_of(entry, &following)?;
        let leaving = self.leaving(&arms)?;
        if leaving.none {
            return Ok(following.to_vec());
        }
        let continuation = self.continuation(&leaving)?;
        let region = self.region_of(entry)?;
        if !leaving.post_dominates {
            self.dominance.invalidate(region);
            return Ok(vec![entry]);
        }
        let mut enclosed = self.enclose_arms(&arms, continuation)?;
        self.structure_branch(&enclosed)?;
        enclosed.to_lift.push(entry);
        Ok(enclosed.to_lift)
    }

    /// Have the operations of the one block that `entry` leads to follow its
    /// own, and read what it handed over.
    fn join_with(&mut self, entry: BlockId, only: BlockId) -> Result<(), Stop> {
        let handed = self.function.edge_operands(Edge {
            source: entry,
            index: 0,
        })?;
        self.function.read_instead(only, &handed);
        let terminator = self.terminator(entry)?;
        self.function.erase_op(terminator, true)?;
        self.function.splice(entry, only)
    }

    // Where the arms of a branch are, and where they go on.

    /// The arms of the branch that ends `entry`, which leads to `following`.
    fn arms_of(&mut self, entry: BlockId, following: &[BlockId]) -> Result<Arms, Stop> {
        let mut arms = Arms {
            entry,
            blocks: Vec::with_capacity(following.len()),
            within: FxHashSet::from_iter([entry]),
        };
        for successor in following {
            let arm = self.arm_from(entry, *successor)?;
            arms.within.extend(&arm);
            arms.blocks.push(arm);
        }
        Ok(arms)
    }

    /// The blocks of one arm: all that `successor` dominates, when only
    /// `entry` leads to it, and none otherwise.
    fn arm_from(&mut self, entry: BlockId, successor: BlockId) -> Result<Vec<BlockId>, Stop> {
        let edges = self.function.predecessors(successor)?;
        if !matches!(edges[..], [only] if only.source == entry) {
            return Ok(Vec::new());
        }
        let region = self.region_of(successor)?;
        let tree = self.dominance.tree(self.function, region)?;
        tree.subtree(successor)
    }

    /// The edges by which the arms of a branch go on to what comes after it.
    fn leaving(&self, arms: &Arms) -> Result<Leaving, Stop> {
        let mut leaving = Leaving {
            edges: Vec::new(),
            post_dominates: true,
            none: true,
        };
        for (index, arm) in arms.blocks.iter().enumerate() {
            if arm.is_empty() {
                let source = arms.entry;
                leaving.edges.push(Edge { source, index });
                leaving.none = false;
            }
            for block in arm {
                let ends = self.function.successors(*block).is_empty();
                let ways = self.ways_out(arms, *block)?;
                leaving.post_dominates &= !ends;
                leaving.none &= ends || ways.is_empty();
                leaving.edges.extend(ways);
            }
        }
        Ok(leaving)
    }

    /// The edges by which a block of an arm goes on to what comes after the
    /// branch, or those into it, where it ends the function.
    fn ways_out(&self, arms: &Arms, block: BlockId) -> Result<Vec<Edge>, Stop> {
        if self.function.successors(block).is_empty() {
            return self.function.predecessors(block);
        }
        let is_outside = |target| !arms.within.contains(&target);
        self.function.edges_to(&[block], is_outside)
    }

    /// The block the arms go on to: the one block every edge leads to, when
    /// every arm goes on, and else a new block that all the edges are made to
    /// lead to.
    fn continuation(&mut self, leaving: &Leaving) -> Result<BlockId, Stop> {
        let mut targets = Vec::with_capacity(leaving.edges.len());
        for edge in &leaving.edges {
            targets.push(self.function.successor(*edge)?);
        }
        if let [first, rest @ ..] = &targets[..]
            && leaving.post_dominates
            && rest.iter().all(|target| target == first)
        {
            return Ok(*first);
        }
        self.terminator(leaving.edges[0].source)?;
        Ok(self.single_entry_block(&leaving.edges)?.block)
    }

    // The operation that holds the arms.

    /// Move each arm into a region of its own, with one edge left to
    /// `continuation`. An arm with no blocks gets one, which only hands on
    /// what the branch handed the continuation.
    fn enclose_arms(&mut self, arms: &Arms, continuation: BlockId) -> Result<Enclosed, Stop> {
        let source = arms.entry;
        let regions = arms.blocks.iter().map(|_| self.function.new_region());
        let mut enclosed = Enclosed {
            entry: source,
            continuation,
            regions: regions.collect(),
            empty_blocks: Vec::new(),
            to_lift: Vec::new(),
        };
        for (index, arm) in arms.blocks.iter().enumerate() {
            let region = enclosed.regions[index];
            let handed = self.function.edge_operands(Edge { source, index })?;
            let Some(first) = arm.first() else {
                let empty = self.function.new_block();
                self.function.add_block(region, empty);
                enclosed.empty_blocks.push((empty, handed.to_vec()));
                continue;
            };
            let exit = self.single_exit(arm, continuation)?;
            self.function.move_blocks(arm, region)?;
            if let Some(exit) = exit {
                self.function.add_block(region, exit);
                let handed = self.function[exit].args.clone();
                enclosed.empty_blocks.push((exit, handed));
            }
            self.take_nothing(*first, &handed)?;
            enclosed.to_lift.push(*first);
        }
        Ok(enclosed)
    }

    /// Have an arm go on to `continuation` by one edge. Where it does by
    /// several, those lead to a new block instead, which is given: all it is
    /// for is to hand on what it takes.
    fn single_exit(
        &mut self,
        arm: &[BlockId],
        continuation: BlockId,
    ) -> Result<Option<BlockId>, Stop> {
        let edges = self
            .function
            .edges_to(arm, |target| target == continuation)?;
        if edges.len() < 2 {
            return Ok(None);
        }
        let exit = self.function.new_block();
        self.function.add_arguments_from(exit, continuation);
        for edge in edges {
            self.function.redirect(edge, exit)?;
        }
        Ok(Some(exit))
    }

    /// Have the first block of an arm take nothing, and what read its
    /// arguments read what the branch handed it.
    fn take_nothing(&mut self, first: BlockId, handed: &[ValueId]) -> Result<(), Stop> {
        self.function.read_instead(first, handed);
        for argument in self.function[first].args.clone().into_iter().rev() {
            self.function.erase_arg(argument, true)?;
        }
        Ok(())
    }

    /// Put the operation of structured control flow where the branch is, have
    /// every arm hand its values back to it, and let what came after the
    /// branch follow it in the same block.
    fn structure_branch(&mut self, enclosed: &Enclosed) -> Result<(), Stop> {
        let structured = self.structured(enclosed)?;
        for (block, values) in &enclosed.empty_blocks {
            let handing = self.function.create(NewOp::reading(Scf::Yield, values));
            self.function.add_last(*block, handing);
        }
        // What led on to the continuation hands its values back instead.
        for edge in self.function.predecessors(enclosed.continuation)? {
            let branch = self.terminator(edge.source)?;
            let handed = self.function.edge_operands(edge)?;
            let handing = self.function.create(NewOp::reading(Scf::Yield, &handed));
            self.function.replace_op(branch, handing)?;
        }
        let results: Vec<ValueId> = self.function.results(structured).collect();
        self.function.read_instead(enclosed.continuation, &results);
        self.function.splice(enclosed.entry, enclosed.continuation)
    }

    /// Make the operation that holds the arms, in place of the branch.
    fn structured(&mut self, enclosed: &Enclosed) -> Result<OpId, Stop> {
        let branch = self.terminator(enclosed.entry)?;
        let function = &mut *self.function;
        let decides = function.operand_of(branch, 0)?;
        let (kind, reads) = match &function[branch].kind {
            Kind::Cf(Cf::CondBranch { .. }) => (Scf::If, decides),
            Kind::Cf(Cf::Switch { cases, .. }) => {
                let cases = cases.clone();
                let index_type = function.index_type();
                let index = function.make(Upstream::IndexCast, &[decides], index_type);
                function.insert_before(index, branch)?;
                (Scf::IndexSwitch { cases }, function.result(index))
            }
            _ => return Err(Stop::NotRepeated("not structurable: unknown-branch")),
        };
        let results = function.types_of(&function[enclosed.continuation].args);
        let made = function.create(
            NewOp::reading(kind, &[reads])
                .making(&results)
                .holding(&enclosed.regions),
        );
        function.insert_before(made, branch)?;
        function.erase_op(branch, true)?;
        Ok(made)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::{Build, text};
    use ouro_core::Opcode::IntAdd;

    /// A function of blocks that lead where `leads` says. The first takes a
    /// truth value, which decides every branch two ways. A block that leads
    /// nowhere is a way out.
    fn blocks(leads: &[&[usize]]) -> Function {
        let mut build = Build::new(&[1]);
        let made: Vec<BlockId> = (0..leads.len())
            .map(|index| build.block(if index == 0 { &[0] } else { &[] }))
            .collect();
        let flag = build.argument(made[0], 0);
        for (block, successors) in made.iter().zip(leads) {
            match successors[..] {
                [] => {
                    build.other(*block, &[], &[]);
                }
                [to] => {
                    build.branch(*block, made[to], &[]);
                }
                [then, other] => {
                    build.split(*block, flag, (made[then], &[]), (made[other], &[]));
                }
                _ => unreachable!("a block of these tests leads two ways at most"),
            }
        }
        build.done()
    }

    /// The function as the lifting leaves it.
    fn lifted(mut function: Function) -> Vec<String> {
        assert_eq!(lift(&mut function), Ok(()));
        text(&function)
    }

    #[test]
    fn arms_that_meet_become_an_if() {
        // 0 goes to 1 or 2, and both go to 3. The constant is what the one
        // way out was first led to by, a switch that is gone again.
        assert_eq!(
            lifted(blocks(&[&[1, 2], &[3], &[3], &[]])),
            ["^0(v0): v1 = arith.constant 0; \
                 scf.if(v0) { ^1(): scf.yield() } { ^2(): scf.yield() }; other0()"]
        );
    }

    #[test]
    fn a_cycle_becomes_a_while() {
        // 0 goes to 1; 1 goes to 2 or 3; 2 goes back to 1. The body says
        // whether it repeats: one when it came by 2, zero when it leaves.
        assert_eq!(
            lifted(blocks(&[&[1], &[2, 3], &[1], &[]])),
            ["^0(v0): v4 = arith.constant 1; v1 = arith.constant 0; \
                 scf.while() { \
                 ^1(): v6, v7 = scf.if(v0) { ^2(): scf.yield(v1, v4) } { ^9(): scf.yield(v4, v1) }; \
                 v5 = arith.trunci(v7); scf.condition(v5) \
                 } { ^8(): scf.yield() }; other0()"]
        );
    }

    #[test]
    fn a_cycle_nothing_leaves_ends_in_a_return() {
        assert_eq!(
            lifted(blocks(&[&[1], &[1]])),
            ["^0(v0): v3 = arith.constant 1; v1 = arith.constant 0; \
                 scf.while() { ^1(): v4 = arith.trunci(v3); scf.condition(v4) } \
                 { ^6(): scf.yield() }; func.return()"]
        );
    }

    #[test]
    fn two_ways_out_of_a_cycle_are_told_apart_after_it() {
        // 1 leaves for 3 and 2 leaves for 4, and both of those go to 5. The
        // loop hands out which way it was left, and a switch goes by that.
        assert_eq!(
            lifted(blocks(&[&[1], &[2, 3], &[1, 4], &[5], &[5], &[]])),
            [
                "^0(v0): v8 = ub.poison(); v5 = arith.constant 2; v4 = arith.constant 1; \
                 v1 = arith.constant 0; \
                 v11 = scf.while(v8) { \
                 ^1(v7): v16, v17 = scf.if(v0) { \
                 ^2(): v18, v19 = scf.if(v0) { ^13(): scf.yield(v1, v4) } { ^14(): scf.yield(v4, v1) }; \
                 scf.yield(v18, v19) \
                 } { ^12(): scf.yield(v5, v1) }; \
                 v12 = arith.trunci(v17); scf.condition(v12, v16) \
                 } { ^10(v10): scf.yield(v10) }; \
                 v13 = arith.index_castui(v11); \
                 scf.index_switch[1](v13) { ^3(): scf.yield() } { ^4(): scf.yield() }; other0()"
            ]
        );
    }

    #[test]
    fn two_ways_into_a_cycle_are_told_apart_in_it() {
        // 0 goes to 1 or 2, which lead to each other. The loop is entered by
        // a new block, which is told where to go on.
        assert_eq!(
            lifted(blocks(&[&[1, 2], &[2], &[1, 3], &[]])),
            [
                "^0(v0): v7 = ub.poison(); v3 = arith.constant 1; v1 = arith.constant 0; \
                 v13 = scf.if(v0) { ^10(): scf.yield(v3) } { ^11(): scf.yield(v1) }; \
                 v11 = scf.while(v13) { \
                 ^5(v2): v17 = arith.index_castui(v2); \
                 v18, v19, v20 = scf.index_switch[0](v17) { ^1(): scf.yield(v1, v1, v3) } { \
                 ^2(): v21, v22, v23 = scf.if(v0) { ^13(): scf.yield(v3, v1, v3) } \
                 { ^14(): scf.yield(v7, v3, v1) }; scf.yield(v21, v22, v23) \
                 }; \
                 v12 = arith.trunci(v20); scf.condition(v12, v18) \
                 } { ^9(v10): scf.yield(v10) }; other0()"
            ]
        );
    }

    #[test]
    fn ways_out_of_two_kinds_leave_a_branch() {
        // 1 goes round for ever, so it ends in a return made here, and 2 is
        // a way out of the function's own. Nothing joins the two.
        assert_eq!(
            lifted(blocks(&[&[1, 2], &[1], &[]])),
            [
                "^0(v0): v3 = arith.constant 1; v1 = arith.constant 0; cond_br(v0) -> ^7 ^2",
                "^7(): scf.while() { ^1(): v4 = arith.trunci(v3); scf.condition(v4) } \
                 { ^8(): scf.yield() }; func.return()",
                "^2(): other0()",
            ]
        );
        // Nor does anything join two that differ in what was not written of
        // them.
        let mut function = blocks(&[&[1, 2], &[], &[]]);
        function[OpId::new(2)].more = 1;
        assert_eq!(lift(&mut function), Ok(()));
        assert_eq!(
            text(&function),
            [
                "^0(v0): v1 = arith.constant 0; cond_br(v0) -> ^1 ^2",
                "^1(): other0()",
                "^2(): other0()",
            ]
        );
    }

    #[test]
    fn what_a_cycle_makes_is_handed_out_to_who_reads_it_after() {
        // The first block hands its number to the second, which doubles it and
        // goes round with the sum or leaves for the third, where the sum is
        // read. So the sum is a second value the loop carries: poison at
        // first, and the sum once the body has run.
        let mut build = Build::new(&[1, 32]);
        let entry = build.block(&[0, 1]);
        let (flag, number) = (build.argument(entry, 0), build.argument(entry, 1));
        let (again, after) = (build.block(&[1]), build.block(&[]));
        build.branch(entry, again, &[number]);
        let taken = build.argument(again, 0);
        let sum = build.op(again, IntAdd, &[taken, taken], 1);
        build.split(again, flag, (again, &[sum]), (after, &[]));
        build.other(after, &[sum], &[]);
        assert_eq!(
            lifted(build.done()),
            [
                "^0(v0, v1): v10 = ub.poison(); v9 = arith.constant 1; v5 = arith.constant 0; \
                 v18, v19 = scf.while(v1, v10) { \
                 ^1(v2, v13): v3 = INT_ADD(v2, v2); \
                 v21, v22, v23 = scf.if(v0) { ^8(): scf.yield(v3, v5, v9) } \
                 { ^9(): scf.yield(v10, v9, v5) }; \
                 v20 = arith.trunci(v23); scf.condition(v20, v21, v3) \
                 } { ^7(v16, v17): scf.yield(v16, v17) }; other0(v19)"
            ]
        );
    }

    #[test]
    fn a_function_of_one_block_has_nothing_to_lift() {
        let mut function = blocks(&[&[]]);
        assert_eq!(lift(&mut function), Ok(()));
        assert_eq!(text(&function), ["^0(v0): other0()"]);
    }
}

//! The lifting of a function's blocks and branches to structured control
//! flow: `lift` of `passes/graph/cfg_to_scf.py`, itself a port of MLIR's
//! `transformCFGToSCF`.
//!
//! Every cycle becomes a loop with one way in and one way out, and then an
//! `scf.while`. Every branch whose arms meet again becomes an `scf.if` or an
//! `scf.index_switch`. The order of work is the Python's to the operation:
//! which edge is turned first, where a block is put, when a tree of
//! dominators is built anew. That order decides the order of block arguments,
//! of operations and of every value's readers in what is left.
//!
//! | Module        | Repeats                                              |
//! |---------------|------------------------------------------------------|
//! | `multiplexer` | `_switch`, `_Multiplexer`, `_single_entry_block`     |
//! | `exits`       | `_ExitCombiner`                                      |
//! | `components`  | `_components`                                        |
//! | `loops`       | `_cycles_to_loops` and what it calls                 |
//! | here          | `lift`, `_branches_to_structured` and what it calls  |
//!
//! Where the Python refuses a region (`NotStructurable`) or would fail, this
//! stops, and the Python does so itself on the function it still has.

mod components;
mod exits;
mod loops;
mod multiplexer;

use rustc_hash::{FxHashMap, FxHashSet};
use smallvec::SmallVec;

use crate::Stop;
use crate::dominance::{Dominance, walk};
use crate::function::{BlockId, Edge, Function, NewOp, OpId, RegionId, Switch, TypeId, ValueId};
use crate::kinds::{
    ARITH_CONSTANT, BRANCH, IF, INDEX_CAST, INDEX_SWITCH, POISON, SPLIT, SWITCH, YIELD,
};
use crate::number::Number;

use exits::ExitCombiner;

/// Asks the Python which class of way out a written operation is: a number
/// that two share exactly when they have one name and carry the same. Zero is
/// what a `func.return` that carries nothing has.
pub(crate) type Exits<'a> = &'a mut dyn FnMut(u32) -> Result<u32, Stop>;

/// What the lifting of one region keeps as it goes: the variables of `lift`,
/// which its helpers reach as `switch_value`, `undef_value` and their
/// arguments.
pub(crate) struct Lifting<'a> {
    function: &'a mut Function,
    /// The block the region was entered by when the lifting began. Both
    /// kinds of constant go to its start.
    entry: BlockId,
    /// The poison of each type made so far: `undefined`.
    undefined: FxHashMap<TypeId, ValueId>,
    /// The constant of each number made so far: `switch_values`.
    switch_values: FxHashMap<u32, ValueId>,
    dominance: Dominance,
    combiner: ExitCombiner,
    exits: Exits<'a>,
}

/// The edges by which the arms of a branch go on to what comes after it.
struct Leaving {
    /// The edges, in the order `_branches_to_structured` finds them.
    edges: Vec<Edge>,
    /// Whether every arm goes on: none of them ends the function.
    post_dominates: bool,
    /// Whether no edge goes on at all.
    none: bool,
}

/// The arms of a branch, each moved into a region of its own.
struct ArmRegions {
    regions: Vec<RegionId>,
    /// The blocks that only hand values on, and the values each hands on.
    empty_blocks: Vec<(BlockId, Vec<ValueId>)>,
    /// The first block of each arm that has blocks: it is still to be lifted.
    to_lift: Vec<BlockId>,
}

/// `lift`, for the function's own region: false when it had no control flow
/// to lift.
pub(crate) fn lift(function: &mut Function, exits: Exits<'_>) -> Result<bool, Stop> {
    let region = RegionId::TOP;
    let Some(entry) = function[region].first_block else {
        return Ok(false);
    };
    if function[entry].next.is_none() {
        return Ok(false);
    }
    check_preconditions(function, region)?;

    let mut lifting = Lifting {
        function,
        entry,
        undefined: FxHashMap::default(),
        switch_values: FxHashMap::default(),
        dominance: Dominance::default(),
        combiner: ExitCombiner::new(region),
        exits,
    };
    // The blocks the combiner adds are met too.
    let mut block = Some(entry);
    while let Some(at) = block {
        if lifting.function.successors(at).is_empty() {
            let terminator = lifting.terminator(at)?;
            lifting.combine(terminator)?;
        }
        block = lifting.function[at].next;
    }
    lifting.dominance.invalidate(region);

    let mut work = vec![entry];
    while let Some(current) = work.pop() {
        let bodies = lifting.cycles_to_loops(current)?;
        let any = !bodies.is_empty();
        work.extend(bodies);
        if any {
            let holder = lifting.region_of(current)?;
            lifting.dominance.invalidate(holder);
        }
        work.extend(lifting.branches_to_structured(current)?);
    }
    Ok(true)
}

/// `_check_preconditions`. The Python says which of them does not hold; here
/// any of them is a stop.
fn check_preconditions(function: &Function, region: RegionId) -> Result<(), Stop> {
    let entry = function[region]
        .first_block
        .ok_or(Stop::NotRepeated("a region with no blocks is lifted"))?;
    let reached = walk(function, entry).reached;
    for block in function.blocks_of(region) {
        if !reached[block.index()] {
            return Err(Stop::NotRepeated("not structurable: unreachable-blocks"));
        }
        let mut last = None;
        for op in function.ops_of(block) {
            let held = &function[op];
            if !held.regions.is_empty() {
                return Err(Stop::NotRepeated(
                    "a function that holds structured control flow is lifted",
                ));
            }
            if !held.successors.is_empty() && !matches!(held.kind, BRANCH | SPLIT | SWITCH) {
                return Err(Stop::NotRepeated("not structurable: non-branch-terminator"));
            }
            last = Some(op);
        }
        if last.is_none() {
            return Err(Stop::NotRepeated("a block with no operation is lifted"));
        }
    }
    Ok(())
}

/// `_add_arguments_from`: give `block` an argument more for each of `other`'s.
fn add_arguments_from(function: &mut Function, block: BlockId, other: BlockId) {
    for argument in function[other].args.clone() {
        let ty = function[argument].ty;
        function.add_arg(block, ty);
    }
}

/// `_splice`: move every operation of `emptied` to the end of `block`, and
/// take `emptied` out of the function.
fn splice(function: &mut Function, block: BlockId, emptied: BlockId) -> Result<(), Stop> {
    let ops: Vec<OpId> = function.ops_of(emptied).collect();
    for op in ops {
        function.detach_op(op);
        function.add_last(block, op);
    }
    if function[emptied].region.is_none() {
        return Err(Stop::NotRepeated("a block in no region is emptied"));
    }
    function.detach_block(emptied);
    Ok(())
}

impl Lifting<'_> {
    /// `_terminator`: the last operation of a block, which has to have one.
    fn terminator(&self, block: BlockId) -> Result<OpId, Stop> {
        self.function[block]
            .last_op
            .ok_or(Stop::NotRepeated("a block with no operation ends nowhere"))
    }

    /// The region a block is in, where the Python takes it to be in one.
    fn region_of(&self, block: BlockId) -> Result<RegionId, Stop> {
        self.function[block]
            .region
            .ok_or(Stop::NotRepeated("a block in no region is worked on"))
    }

    /// `at_start`: both kinds of constant go to the very start of the region,
    /// the newest first.
    fn at_start(&mut self, op: OpId) -> Result<(), Stop> {
        if let Some(first) = self.function[self.entry].first_op {
            return self.function.insert_before(op, first);
        }
        self.function.add_last(self.entry, op);
        Ok(())
    }

    /// `undef_value`: the poison of a type, made when it is first asked for.
    fn undef_value(&mut self, ty: TypeId) -> Result<ValueId, Stop> {
        if let Some(found) = self.undefined.get(&ty) {
            return Ok(*found);
        }
        let made = self.function.make(POISON, &[], ty);
        self.at_start(made)?;
        let result = self.function.result(made);
        self.undefined.insert(ty, result);
        Ok(result)
    }

    /// `switch_value`: the 32-bit constant of a number, made when it is first
    /// asked for.
    fn switch_value(&mut self, value: u32) -> Result<ValueId, Stop> {
        if let Some(found) = self.switch_values.get(&value) {
            return Ok(*found);
        }
        let ty = self.function.type_of_width(32);
        let made = self.function.make(ARITH_CONSTANT, &[], ty);
        self.function[made].number = Number::from(value);
        self.at_start(made)?;
        let result = self.function.result(made);
        self.switch_values.insert(value, result);
        Ok(result)
    }

    /// `_branches_to_structured`: turn the branch that ends `entry` into an
    /// operation of structured control flow, when its arms meet again. Gives
    /// the blocks that start a region still to be lifted.
    fn branches_to_structured(&mut self, entry: BlockId) -> Result<Vec<BlockId>, Stop> {
        let following: SmallVec<[BlockId; 2]> = self.function.successors(entry).into();
        if following.is_empty() {
            return Ok(Vec::new());
        }
        if let [only] = following[..] {
            self.join_with(entry, only)?;
            return Ok(vec![entry]);
        }
        let (arms, not_continuation) = self.arms_of(entry, &following)?;
        let leaving = self.leaving(entry, &arms, &not_continuation)?;
        if leaving.none {
            return Ok(following.to_vec());
        }
        let continuation = self.continuation(&leaving)?;
        let region = self.region_of(entry)?;
        if !leaving.post_dominates {
            self.dominance.invalidate(region);
            return Ok(vec![entry]);
        }
        let mut arms = self.arms_into_regions(entry, &arms, continuation)?;
        self.structure_branch(entry, continuation, &arms)?;
        arms.to_lift.push(entry);
        Ok(arms.to_lift)
    }

    /// What `_branches_to_structured` does with a block that leads to one
    /// block only: that block's operations follow its own, and read what it
    /// handed over.
    fn join_with(&mut self, entry: BlockId, only: BlockId) -> Result<(), Stop> {
        let handed = self.function.edge_operands(Edge {
            source: entry,
            index: 0,
        })?;
        let taken = self.function[only].args.clone();
        for (old, new) in taken.iter().zip(&handed) {
            self.function.replace_all_uses_with(*old, *new);
        }
        let terminator = self.terminator(entry)?;
        self.function.erase_op(terminator, true)?;
        splice(self.function, entry, only)
    }

    /// The blocks of each arm of the branch that ends `entry`: all that a
    /// successor dominates, when only `entry` leads to it, and none
    /// otherwise. With them, every block that is `entry` or in an arm.
    fn arms_of(
        &mut self,
        entry: BlockId,
        following: &[BlockId],
    ) -> Result<(Vec<Vec<BlockId>>, FxHashSet<BlockId>), Stop> {
        let mut not_continuation: FxHashSet<BlockId> = FxHashSet::default();
        not_continuation.insert(entry);
        let mut arms: Vec<Vec<BlockId>> = vec![Vec::new(); following.len()];
        for (arm, successor) in arms.iter_mut().zip(following) {
            let edges = self.function.predecessors(*successor)?;
            if edges.len() != 1 || edges[0].source != entry {
                continue;
            }
            let region = self.region_of(*successor)?;
            let tree = self.dominance.tree(self.function, region)?;
            *arm = tree.subtree(*successor)?;
            not_continuation.extend(arm.iter().copied());
        }
        Ok((arms, not_continuation))
    }

    /// The edges by which the arms of the branch that ends `entry` go on to
    /// what comes after it.
    fn leaving(
        &self,
        entry: BlockId,
        arms: &[Vec<BlockId>],
        not_continuation: &FxHashSet<BlockId>,
    ) -> Result<Leaving, Stop> {
        let mut leaving = Leaving {
            edges: Vec::new(),
            post_dominates: true,
            none: true,
        };
        for (index, arm) in arms.iter().enumerate() {
            if arm.is_empty() {
                leaving.edges.push(Edge {
                    source: entry,
                    index,
                });
                leaving.none = false;
                continue;
            }
            for block in arm {
                if self.function.successors(*block).is_empty() {
                    leaving.post_dominates = false;
                    leaving.edges.extend(self.function.predecessors(*block)?);
                    continue;
                }
                for edge in self.function.successor_edges(*block) {
                    if !not_continuation.contains(&self.function.successor(edge)?) {
                        leaving.edges.push(edge);
                        leaving.none = false;
                    }
                }
            }
        }
        Ok(leaving)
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

    /// Move each arm into a region of its own, with one edge left to
    /// `continuation`. An arm with no blocks gets one, which only hands on
    /// what `entry` handed the continuation.
    fn arms_into_regions(
        &mut self,
        entry: BlockId,
        arms: &[Vec<BlockId>],
        continuation: BlockId,
    ) -> Result<ArmRegions, Stop> {
        let mut to_lift = Vec::new();
        let mut empty_blocks: Vec<(BlockId, Vec<ValueId>)> = Vec::new();
        let regions: Vec<RegionId> = arms.iter().map(|_| self.function.new_region()).collect();
        for (index, (arm, arm_region)) in arms.iter().zip(&regions).enumerate() {
            let entry_edge = Edge {
                source: entry,
                index,
            };
            if arm.is_empty() {
                let empty = self.function.new_block();
                let handed = self.function.edge_operands(entry_edge)?;
                empty_blocks.push((empty, handed.to_vec()));
                self.function.add_block(*arm_region, empty);
                continue;
            }
            self.single_exit_branch_region(arm, continuation, &mut empty_blocks, *arm_region)?;
            let first = self.function[*arm_region]
                .first_block
                .ok_or(Stop::NotRepeated("an arm with no blocks"))?;
            let arguments = self.function[first].args.clone();
            let handed = self.function.edge_operands(entry_edge)?;
            for (old, new) in arguments.iter().zip(&handed) {
                self.function.replace_all_uses_with(*old, *new);
            }
            for argument in arguments.iter().rev() {
                self.function.erase_arg(*argument, true)?;
            }
            to_lift.push(first);
        }
        Ok(ArmRegions {
            regions,
            empty_blocks,
            to_lift,
        })
    }

    /// Put the operation of structured control flow where the branch that
    /// ends `entry` is, have every arm hand its values back to it, and let
    /// what came after the branch follow it in `entry`.
    fn structure_branch(
        &mut self,
        entry: BlockId,
        continuation: BlockId,
        arms: &ArmRegions,
    ) -> Result<(), Stop> {
        let terminator = self.terminator(entry)?;
        let result_types: Vec<TypeId> = self.function[continuation]
            .args
            .iter()
            .map(|argument| self.function[*argument].ty)
            .collect();
        let made = self.branch_region_op(terminator, &result_types, &arms.regions)?;
        self.function.insert_all_before(&made, terminator)?;
        let structured = made[made.len() - 1];
        self.function.erase_op(terminator, true)?;

        for (block, values) in &arms.empty_blocks {
            let forward = self.function.create(NewOp::reading(YIELD, values));
            self.function.add_last(*block, forward);
        }
        // What led on to the continuation hands its values back instead.
        let leading: Vec<OpId> = self
            .function
            .branches_to(continuation)
            .map(|branch| branch.op)
            .collect();
        for user in leading {
            let source = self.function[user].block.ok_or(Stop::NotRepeated(
                "an operation in no block leads to a block",
            ))?;
            let handed = self.function.edge_operands(Edge { source, index: 0 })?;
            let forward = self.function.create(NewOp::reading(YIELD, &handed));
            self.function.insert_before(forward, user)?;
            self.function.erase_op(user, true)?;
        }
        let taken = self.function[continuation].args.clone();
        let results: Vec<ValueId> = self.function.results(structured).collect();
        for (old, new) in taken.iter().zip(&results) {
            self.function.replace_all_uses_with(*old, *new);
        }
        splice(self.function, entry, continuation)
    }

    /// `_branch_region_op`: the operation of structured control flow for a
    /// branch whose arms are `regions`, after anything it needs.
    fn branch_region_op(
        &mut self,
        terminator: OpId,
        result_types: &[TypeId],
        regions: &[RegionId],
    ) -> Result<SmallVec<[OpId; 2]>, Stop> {
        let function = &mut *self.function;
        let decides = function[terminator].operands.first().copied();
        match (function[terminator].kind, decides) {
            (SPLIT, Some(condition)) => {
                let reads = [condition];
                let made = NewOp::reading(IF, &reads)
                    .making(result_types)
                    .holding(regions);
                Ok(SmallVec::from_slice(&[function.create(made)]))
            }
            (SWITCH, Some(flag)) => {
                let index_type = function.index_type();
                let index = function.make(INDEX_CAST, &[flag], index_type);
                let cases = function
                    .switches
                    .get(&terminator)
                    .map(|switch| switch.cases.clone())
                    .unwrap_or_default();
                let reads = [function.result(index)];
                let made = function.create(
                    NewOp::reading(INDEX_SWITCH, &reads)
                        .making(result_types)
                        .holding(regions),
                );
                let handed = SmallVec::new();
                function.switches.insert(made, Switch { cases, handed });
                Ok(SmallVec::from_slice(&[index, made]))
            }
            _ => Err(Stop::NotRepeated("not structurable: unknown-branch")),
        }
    }

    /// `_single_exit_branch_region`: move one arm of a branch into `arm`, with
    /// one edge left to the continuation.
    fn single_exit_branch_region(
        &mut self,
        blocks: &[BlockId],
        continuation: BlockId,
        empty_blocks: &mut Vec<(BlockId, Vec<ValueId>)>,
        arm: RegionId,
    ) -> Result<(), Stop> {
        let function = &mut *self.function;
        let mut single_exit: Option<BlockId> = None;
        let mut first: Option<Edge> = None;
        let region = function[blocks[0]].region;
        for block in blocks {
            for edge in function.successor_edges(*block) {
                if function.successor(edge)? != continuation {
                    continue;
                }
                let Some(first_edge) = first else {
                    first = Some(edge);
                    continue;
                };
                let exit = if let Some(exit) = single_exit {
                    exit
                } else {
                    let exit = function.new_block();
                    add_arguments_from(function, exit, continuation);
                    function.redirect(first_edge, exit)?;
                    empty_blocks.push((exit, function[exit].args.clone()));
                    single_exit = Some(exit);
                    exit
                };
                function.redirect(edge, exit)?;
            }
            if region.is_none() || function[*block].region != region {
                return Err(Stop::NotRepeated("an arm with a block of another region"));
            }
            function.detach_block(*block);
            function.add_block(arm, *block);
        }
        if let Some(exit) = single_exit {
            function.add_block(arm, exit);
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::{Build, text};
    use crate::kinds::opcode::INT_ADD;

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

    /// The function as the lifting leaves it, every way out being of one
    /// class.
    fn lifted(mut function: Function) -> Vec<String> {
        assert_eq!(lift(&mut function, &mut |_| Ok(1)), Ok(true));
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
        // Nor does anything join two ways out that the Python tells apart.
        let mut function = blocks(&[&[1, 2], &[], &[]]);
        assert_eq!(lift(&mut function, &mut |op| Ok(op + 1)), Ok(true));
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
        let sum = build.op(again, INT_ADD, &[taken, taken], 1);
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
        assert_eq!(lift(&mut function, &mut |_| Ok(1)), Ok(false));
        assert_eq!(text(&function), ["^0(v0): other0()"]);
    }

    #[test]
    fn what_the_python_refuses_is_a_stop() {
        let refused = |function: &mut Function| lift(function, &mut |_| Ok(1)).unwrap_err();
        // 2 is reached by nothing.
        assert_eq!(
            refused(&mut blocks(&[&[1], &[], &[1]])),
            Stop::NotRepeated("not structurable: unreachable-blocks")
        );
        // An operation the crate knows only as one that ends a block leads on.
        let mut build = Build::new(&[1]);
        let (entry, after) = (build.block(&[]), build.block(&[]));
        build.other(entry, &[], &[after]);
        build.other(after, &[], &[]);
        assert_eq!(
            refused(&mut build.done()),
            Stop::NotRepeated("not structurable: non-branch-terminator")
        );
    }
}

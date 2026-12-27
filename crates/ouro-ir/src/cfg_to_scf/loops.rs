//! Every cycle of a region made an `scf.while`: `_cycles_to_loops` of
//! `passes/graph/cfg_to_scf.py`, and what it calls.

use indexmap::IndexSet;
use rustc_hash::{FxBuildHasher, FxHashSet};
use smallvec::SmallVec;

use super::components::Components;
use super::multiplexer::make_switch;
use super::{Lifting, add_arguments_from, splice};
use crate::Stop;
use crate::function::{BlockId, Edge, Function, NewOp, OpId, RegionId, Use, ValueId};
use crate::kinds::{CONDITION, FUNC_RETURN, TRUNCI, WHILE, YIELD};

/// The blocks of a cycle, in the order they were found and then added.
type Cycle = IndexSet<BlockId, FxBuildHasher>;

/// The edges of a cycle: into it, out of it, and back to where it is entered.
#[derive(Default)]
struct CycleEdges {
    entry: Vec<Edge>,
    exit: Vec<Edge>,
    back: Vec<Edge>,
}

/// `_cycle_edges`.
fn cycle_edges(function: &Function, cycle: &Cycle) -> Result<CycleEdges, Stop> {
    let mut edges = CycleEdges::default();
    let mut entered: FxHashSet<BlockId> = FxHashSet::default();
    for block in cycle {
        for edge in function.predecessors(*block)? {
            if !cycle.contains(&edge.source) {
                edges.entry.push(edge);
                entered.insert(*block);
            }
        }
        for edge in function.successor_edges(*block) {
            if !cycle.contains(&function.successor(edge)?) {
                edges.exit.push(edge);
            }
        }
    }
    for block in cycle {
        for edge in function.successor_edges(*block) {
            if entered.contains(&function.successor(edge)?) {
                edges.back.push(edge);
            }
        }
    }
    Ok(edges)
}

/// A loop with one way in and one way out, as `_single_exiting_latch` leaves
/// it.
struct Latched {
    /// The block every back edge and every way out goes through.
    latch: BlockId,
    /// The value that says whether the loop repeats.
    repeats: ValueId,
    /// The block the loop is left by.
    leave: BlockId,
}

/// The blocks of a loop that `_to_reduce_loop` makes its values carried
/// round by.
struct Reduced<'a> {
    header: BlockId,
    latch: BlockId,
    leave: BlockId,
    /// The region the loop is in.
    region: Option<RegionId>,
    cycle: &'a Cycle,
}

impl Lifting<'_> {
    /// `_cycles_to_loops`: turn every cycle that can be reached from `entry`
    /// into an `scf.while`. Gives the first block of each loop's body, which
    /// is still to be lifted itself.
    pub(super) fn cycles_to_loops(&mut self, entry: BlockId) -> Result<Vec<BlockId>, Stop> {
        let mut bodies = Vec::new();
        let mut components = Components::from(self.function, entry);
        let mut current = components.next(self.function);
        while let Some((blocks, has_cycle)) = current {
            // The next component is found before this one is rewritten, as
            // LLVM finds it.
            current = components.next(self.function);
            if has_cycle {
                bodies.push(self.cycle_to_loop(entry, blocks)?);
            }
        }
        Ok(bodies)
    }

    /// One turn of `_cycles_to_loops`: the cycle of `blocks` made a loop.
    /// Gives the first block of its body.
    fn cycle_to_loop(&mut self, entry: BlockId, blocks: Vec<BlockId>) -> Result<BlockId, Stop> {
        let mut cycle: Cycle = blocks.into_iter().collect();
        let edges = cycle_edges(self.function, &cycle)?;
        let first_entry = edges
            .entry
            .first()
            .ok_or(Stop::NotRepeated("a cycle that nothing leads into"))?;
        let mut header = self.function.successor(*first_entry)?;
        if edges.entry.len() > 1 {
            self.terminator(header)?;
            let into: Vec<Edge> = edges.entry.iter().chain(&edges.back).copied().collect();
            header = self.single_entry_block(&into)?.block;
        }
        cycle.insert(header);
        let first_back = edges
            .back
            .first()
            .ok_or(Stop::NotRepeated("a cycle with no edge back"))?;
        self.terminator(first_back.source)?;
        let Latched {
            latch,
            repeats,
            leave,
        } = self.single_exiting_latch(&edges.back, &edges.exit)?;
        cycle.insert(latch);
        let next_iteration = self.reduce_loop(header, leave, &cycle)?;

        let region = self.region_of(entry)?;
        let function = &mut *self.function;
        if function[header].region != Some(region) {
            return Err(Stop::NotRepeated(
                "a cycle outside the region it is found in",
            ));
        }
        let parent = function.new_block();
        function.insert_block_before(parent, header)?;
        add_arguments_from(function, parent, header);
        let body = function.new_region();
        let between = cycle
            .iter()
            .copied()
            .filter(|block| *block != latch && *block != header);
        let inside: Vec<BlockId> = std::iter::once(header)
            .chain(between)
            .chain(std::iter::once(latch))
            .collect();
        for block in inside {
            if function[block].region != Some(region) {
                return Err(Stop::NotRepeated("a cycle with a block of another region"));
            }
            function.detach_block(block);
            function.add_block(body, block);
        }
        let old_terminator = self.terminator(latch)?;
        let function = &mut *self.function;
        function.detach_op(old_terminator);
        let initial = function[parent].args.clone();
        let made = make_while(function, &initial, repeats, &next_iteration, body)?;
        function.add_last(parent, made);
        function.erase_op(old_terminator, true)?;

        let left_with = function[leave].args.clone();
        let results: Vec<ValueId> = function.results(made).collect();
        for (old, new) in left_with.iter().zip(&results) {
            function.replace_all_uses_with(*old, *new);
        }
        let into: Vec<Use> = function.branches_to(header).collect();
        for branch in into {
            function.set_successor(branch.op, branch.index as usize, parent);
        }
        splice(function, parent, leave)?;
        Ok(header)
    }

    /// `_single_exiting_latch`: route every back edge and every way out of a
    /// loop through one new block.
    fn single_exiting_latch(&mut self, back: &[Edge], leaving: &[Edge]) -> Result<Latched, Stop> {
        let targets = back
            .iter()
            .chain(leaving)
            .map(|edge| self.function.successor(*edge))
            .collect::<Result<Vec<_>, _>>()?;
        // After the arguments of its blocks, the latch is told whether the
        // loop repeats.
        let zero = self.switch_value(0)?;
        let flag_type = self.function[zero].ty;
        let multiplexer = self.multiplexer(&targets, &[flag_type])?;
        let latch = multiplexer.block;
        let leave = self.function.new_block();
        let region = self.region_of(latch)?;
        self.function.insert_block_after(leave, latch)?;
        let first_back = back
            .first()
            .ok_or(Stop::NotRepeated("a loop with no edge back"))?;
        let header = self.function.successor(*first_back)?;
        for edge in back {
            let one = self.switch_value(1)?;
            self.redirect_to(&multiplexer, *edge, &[one])?;
        }
        for edge in leaving {
            let zero = self.switch_value(0)?;
            self.redirect_to(&multiplexer, *edge, &[zero])?;
        }
        let arguments = &self.function[latch].args;
        let repeats = *arguments
            .last()
            .ok_or(Stop::NotRepeated("a latch that takes nothing"))?;
        // A slice of a Python list ends where the list does.
        let taken = self.function[header].args.len().min(arguments.len());
        let to_header = arguments[..taken].to_vec();
        let out = (0, leave, Vec::new());
        let switch = make_switch(self.function, repeats, &[out], (header, &to_header));
        self.function.add_last(latch, switch);
        let latched = Latched {
            latch,
            repeats,
            leave,
        };
        if leaving.is_empty() {
            // Nothing leaves the loop, so the block after it cannot be
            // reached. Only a function can be given an end for it: a return
            // of poison for each value it gives back, of which the functions
            // written for this crate have none.
            if region != RegionId::TOP {
                return Err(Stop::NotRepeated(
                    "not structurable: no-unreachable-terminator",
                ));
            }
            let returned = self.function.create(NewOp::reading(FUNC_RETURN, &[]));
            self.function.add_last(leave, returned);
            self.combine(returned)?;
            return Ok(latched);
        }
        let switch = self.switch_from(&multiplexer, Some(header))?;
        self.function.add_last(leave, switch);
        Ok(latched)
    }

    /// `_to_reduce_loop`: make every value the loop computes and the rest of
    /// the region reads a loop variable. Gives the values the latch passes to
    /// the next turn.
    fn reduce_loop(
        &mut self,
        header: BlockId,
        leave: BlockId,
        cycle: &Cycle,
    ) -> Result<Vec<ValueId>, Stop> {
        let function = &mut *self.function;
        let into_leave = function.predecessors(leave)?;
        let [latch_edge] = into_leave[..] else {
            return Err(Stop::NotRepeated("a loop left by other than one edge"));
        };
        let latch = latch_edge.source;
        let edge = |index| Edge {
            source: latch,
            index,
        };
        let (mut to_header, mut to_leave) = (edge(0), edge(1));
        if function.successor(to_header)? != header {
            std::mem::swap(&mut to_header, &mut to_leave);
        }
        let mut next_iteration = function.edge_operands(to_header)?.to_vec();
        for value in next_iteration.clone() {
            let outside = function.add_arg(leave, function[value].ty);
            function.append(to_leave, &[value])?;
            function.replace_uses_with_if(value, outside, |function, reader| {
                !function[reader.op]
                    .block
                    .is_some_and(|block| cycle.contains(&block))
            });
        }

        let latch_arguments = function[latch].args.clone();
        let header_arguments = function[header].args.clone();
        let reduced = Reduced {
            header,
            latch,
            leave,
            region: function[header].region,
            cycle,
        };
        for block in cycle {
            let arguments = if *block == latch {
                latch_arguments.clone()
            } else if *block == header {
                header_arguments.clone()
            } else {
                self.function[*block].args.clone()
            };
            for argument in arguments {
                self.carry(argument, *block, &reduced, &mut next_iteration)?;
            }
            // The next operation is asked for once this one is done with.
            let mut at = self.function[*block].first_op;
            while let Some(op) = at {
                for result in self.function.results(op) {
                    self.carry(result, *block, &reduced, &mut next_iteration)?;
                }
                at = self.function[op].next;
            }
        }

        for edge in self.function.predecessors(header)? {
            if edge.source != latch {
                let handed = self.function.edge_operands(edge)?.len();
                let arguments = &self.function[header].args;
                let missing = arguments.get(handed..).unwrap_or_default().to_vec();
                let mut undefined = Vec::with_capacity(missing.len());
                for argument in missing {
                    let ty = self.function[argument].ty;
                    undefined.push(self.undef_value(ty)?);
                }
                self.function.append(edge, &undefined)?;
            }
        }
        Ok(next_iteration)
    }

    /// `carry` of `_to_reduce_loop`: have what reads `value` outside the loop
    /// read a value the loop hands out instead. `block` is the block of the
    /// loop that makes the value.
    fn carry(
        &mut self,
        value: ValueId,
        block: BlockId,
        reduced: &Reduced<'_>,
        next_iteration: &mut Vec<ValueId>,
    ) -> Result<(), Stop> {
        let mut outside: Option<ValueId> = None;
        let readers: SmallVec<[Use; 8]> = self.function.readers(value).collect();
        for reader in readers {
            // The block of the loop's region that holds the reader.
            let mut user = self.function[reader.op].block;
            while let Some(at) = user {
                if self.function[at].region == reduced.region {
                    break;
                }
                user = self.function.block_around(at);
            }
            if user.is_some_and(|block| reduced.cycle.contains(&block)) {
                continue;
            }
            let handed_out = if let Some(known) = outside {
                known
            } else {
                let made = self.hand_out(value, block, reduced, next_iteration)?;
                outside = Some(made);
                made
            };
            self.function
                .set_operand(reader.op, reader.index as usize, handed_out);
        }
        Ok(())
    }

    /// What `carry` does when it first meets a reader outside the loop: the
    /// value goes round the loop from now on, and the block the loop is left
    /// by takes it. Gives the argument of that block.
    fn hand_out(
        &mut self,
        value: ValueId,
        block: BlockId,
        reduced: &Reduced<'_>,
        next_iteration: &mut Vec<ValueId>,
    ) -> Result<ValueId, Stop> {
        let Reduced {
            header,
            latch,
            leave,
            ..
        } = *reduced;
        let ty = self.function[value].ty;
        let outside = self.function.add_arg(leave, ty);
        self.function.add_arg(header, ty);
        let mut carried = value;
        let sources = self.function.predecessors(latch)?;
        if self.function.home(value) != Some(latch) {
            let mut on_every_path = true;
            for edge in &sources {
                if !self
                    .dominance
                    .dominates(self.function, block, edge.source)?
                {
                    on_every_path = false;
                    break;
                }
            }
            if !on_every_path {
                // Not every path to the latch computes the value.
                carried = self.function.add_arg(latch, ty);
                for edge in &sources {
                    let computed = self
                        .dominance
                        .dominates(self.function, block, edge.source)?;
                    let handed = if computed {
                        value
                    } else {
                        self.undef_value(ty)?
                    };
                    self.function.append(*edge, &[handed])?;
                }
            }
        }
        next_iteration.push(carried);
        for edge in self.function.successor_edges(latch) {
            self.function.append(edge, &[carried])?;
        }
        Ok(outside)
    }
}

/// `_while`: a do-while loop. The whole body is the region that says whether
/// to go on, and the other region does nothing.
fn make_while(
    function: &mut Function,
    initial: &[ValueId],
    condition: ValueId,
    next_iteration: &[ValueId],
    body: RegionId,
) -> Result<OpId, Stop> {
    let kinds: Vec<_> = initial.iter().map(|value| function[*value].ty).collect();
    let after = function.new_block();
    for kind in &kinds {
        function.add_arg(after, *kind);
    }
    let handed_on = function[after].args.clone();
    let forward = function.create(NewOp::reading(YIELD, &handed_on));
    function.add_last(after, forward);
    let does_nothing = function.new_region();
    function.add_block(does_nothing, after);
    let made = function.create(
        NewOp::reading(WHILE, initial)
            .making(&kinds)
            .holding(&[body, does_nothing]),
    );
    let latch = function[body]
        .last_block
        .ok_or(Stop::NotRepeated("a loop with no blocks"))?;
    let bit = function.type_of_width(1);
    let truncated = function.make(TRUNCI, &[condition], bit);
    let mut closes = vec![function.result(truncated)];
    closes.extend_from_slice(next_iteration);
    let closing = function.create(NewOp::reading(CONDITION, &closes));
    function.add_last(latch, truncated);
    function.add_last(latch, closing);
    Ok(made)
}

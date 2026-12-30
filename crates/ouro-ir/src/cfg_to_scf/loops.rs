//! Every cycle of a region made an `scf.while`.

use indexmap::IndexSet;
use rustc_hash::{FxBuildHasher, FxHashSet};
use smallvec::SmallVec;

use super::components::Components;
use super::multiplexer::Multiplexer;
use super::{Lifting, add_arguments_from, read_instead, splice};
use crate::Stop;
use crate::function::{BlockId, Edge, Function, NewOp, OpId, RegionId, Use, ValueId};
use crate::kinds::{Scf, Upstream};
use crate::make::switch;

/// The blocks of a cycle, in the order they were found and then added.
type Cycle = IndexSet<BlockId, FxBuildHasher>;

/// The edges of a cycle, in the order its blocks are in.
#[derive(Default)]
struct CycleEdges {
    /// Those into it.
    entry: Vec<Edge>,
    /// Those out of it.
    exit: Vec<Edge>,
    /// Those back to where it is entered.
    back: Vec<Edge>,
}

impl CycleEdges {
    fn of(function: &Function, cycle: &Cycle) -> Result<Self, Stop> {
        let mut edges = Self::default();
        for block in cycle {
            let into = function.predecessors(*block)?.into_iter();
            edges
                .entry
                .extend(into.filter(|edge| !cycle.contains(&edge.source)));
        }
        let entered = edges.entry.iter().map(|edge| function.successor(*edge));
        let entered = entered.collect::<Result<FxHashSet<_>, _>>()?;
        for edge in cycle
            .iter()
            .flat_map(|block| function.successor_edges(*block))
        {
            let target = function.successor(edge)?;
            if !cycle.contains(&target) {
                edges.exit.push(edge);
            } else if entered.contains(&target) {
                edges.back.push(edge);
            }
        }
        Ok(edges)
    }
}

/// A loop with one way in and one way out.
struct Latched {
    /// Its blocks.
    cycle: Cycle,
    /// The block it is entered by.
    header: BlockId,
    /// The block every back edge and every way out goes through.
    latch: BlockId,
    /// The block it is left by.
    leave: BlockId,
    /// What the latch hands to the next turn.
    next: Vec<ValueId>,
}

impl Latched {
    /// The edge out of the loop: what the latch does by default is go back.
    const fn way_out(&self) -> Edge {
        Edge {
            source: self.latch,
            index: 1,
        }
    }

    /// All that the blocks of the loop take and make.
    fn values(&self, function: &Function) -> Vec<ValueId> {
        let mut found = Vec::new();
        for block in &self.cycle {
            found.extend(&function[*block].args);
            let ops = function.ops_of(*block);
            found.extend(ops.flat_map(|op| function.results(op)));
        }
        found
    }

    /// Whether an operation is in the loop, or in a region that an operation
    /// there holds.
    fn holds(&self, function: &Function, op: OpId) -> bool {
        let region = function[self.header].region;
        let mut around = function[op].block;
        while let Some(block) = around.filter(|block| function[*block].region != region) {
            around = function.block_around(block);
        }
        around.is_some_and(|block| self.cycle.contains(&block))
    }
}

impl Lifting<'_> {
    /// Turn every cycle that can be reached from `entry` into an `scf.while`.
    /// Gives the first block of each loop's body, which is still to be lifted
    /// itself.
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

    /// Make the cycle of `blocks` a loop. Gives the first block of its body.
    fn cycle_to_loop(&mut self, entry: BlockId, blocks: Vec<BlockId>) -> Result<BlockId, Stop> {
        let mut latched = self.latched(blocks.into_iter().collect())?;
        self.reduce_loop(&mut latched)?;
        let header = latched.header;
        if self.region_of(header)? != self.region_of(entry)? {
            return Err(Stop::NotRepeated(
                "a cycle outside the region it is found in",
            ));
        }
        // The body begins with the header. The latch is the last already.
        latched.cycle.shift_insert(0, header);
        self.enclose(&latched)?;
        Ok(header)
    }

    // One way in and one way out.

    /// Give a cycle one block it is entered by and one it is left by.
    fn latched(&mut self, mut cycle: Cycle) -> Result<Latched, Stop> {
        let edges = CycleEdges::of(self.function, &cycle)?;
        let header = self.header_of(&edges)?;
        let multiplexer = self.latch_of(&edges)?;
        let latch = multiplexer.block;
        let leave = self.function.new_block();
        self.function.insert_block_after(leave, latch)?;
        cycle.extend([header, latch]);
        let mut latched = Latched {
            cycle,
            header,
            latch,
            leave,
            next: Vec::new(),
        };
        self.end_latch(&mut latched)?;
        if edges.exit.is_empty() {
            self.return_from(leave)?;
        } else {
            let switch = self.switch_from(&multiplexer, Some(header))?;
            self.function.add_last(leave, switch);
        }
        Ok(latched)
    }

    /// The block that every way into a cycle leads to: a new one, where they
    /// led to several.
    fn header_of(&mut self, edges: &CycleEdges) -> Result<BlockId, Stop> {
        match edges.entry[..] {
            [] => Err(Stop::NotRepeated("a cycle that nothing leads into")),
            [only] => self.function.successor(only),
            _ => {
                let into: Vec<Edge> = edges.entry.iter().chain(&edges.back).copied().collect();
                Ok(self.single_entry_block(&into)?.block)
            }
        }
    }

    /// Route every back edge and every way out of a loop through one new
    /// block. After what the blocks they led to take, that is told whether the
    /// loop repeats.
    fn latch_of(&mut self, edges: &CycleEdges) -> Result<Multiplexer, Stop> {
        let ways: Vec<Edge> = edges.back.iter().chain(&edges.exit).copied().collect();
        let targets = ways.iter().map(|edge| self.function.successor(*edge));
        let targets = targets.collect::<Result<Vec<_>, _>>()?;
        let zero = self.switch_value(0);
        let flag_type = self.function[zero].ty;
        let multiplexer = self.multiplexer(&targets, &[flag_type])?;
        for (at, edge) in ways.into_iter().enumerate() {
            let repeats = self.switch_value(u32::from(at < edges.back.len()));
            self.redirect_to(&multiplexer, edge, &[repeats])?;
        }
        Ok(multiplexer)
    }

    /// Have the latch go back to the header if it is told to, and leave the
    /// loop if not.
    fn end_latch(&mut self, latched: &mut Latched) -> Result<(), Stop> {
        let arguments = &self.function[latched.latch].args;
        let repeats = arguments.last().copied();
        let repeats = repeats.ok_or(Stop::NotRepeated("a latch that takes nothing"))?;
        // The header is the first block the latch fronts, so what it takes
        // comes first.
        let taken = self.function[latched.header].args.len();
        latched.next = arguments[..taken].to_vec();
        let back = (latched.header, &latched.next[..]);
        let out = (0, latched.leave, Vec::new());
        let switch = switch(self.function, repeats, &[out], back);
        self.function.add_last(latched.latch, switch);
        Ok(())
    }

    /// End the block after a loop that nothing leaves in a return. It cannot
    /// be reached, but it has to end, and so only the function's own region
    /// can have it. Inside another loop there is a way back, and so a way out.
    fn return_from(&mut self, leave: BlockId) -> Result<(), Stop> {
        if self.region_of(leave)? != RegionId::TOP {
            return Err(Stop::NotRepeated("a loop in another that nothing leaves"));
        }
        let returned = self.function.create(NewOp::reading(Upstream::Return, &[]));
        self.function.add_last(leave, returned);
        self.combine(returned)
    }

    // The values that go round.

    /// Make every value the loop computes and the rest of the region reads a
    /// loop variable.
    fn reduce_loop(&mut self, latched: &mut Latched) -> Result<(), Stop> {
        self.hand_out_next(latched)?;
        for value in latched.values(self.function) {
            self.carry(latched, value)?;
        }
        self.enter_with_nothing(latched)
    }

    /// Hand what the next turn is given to the block after the loop as well,
    /// for what reads it there.
    fn hand_out_next(&mut self, latched: &Latched) -> Result<(), Stop> {
        let function = &mut *self.function;
        for value in &latched.next {
            let outside = function.add_arg(latched.leave, function[*value].ty);
            function.append(latched.way_out(), &[*value])?;
            function.replace_uses_with_if(*value, outside, |function, reader| {
                let block = function[reader.op].block;
                !block.is_some_and(|block| latched.cycle.contains(&block))
            });
        }
        Ok(())
    }

    /// Have what reads `value` outside the loop read a value the loop hands
    /// out instead.
    fn carry(&mut self, latched: &mut Latched, value: ValueId) -> Result<(), Stop> {
        let readers = self.function.readers(value);
        let outside = readers.filter(|reader| !latched.holds(self.function, reader.op));
        let outside: SmallVec<[Use; 8]> = outside.collect();
        if !outside.is_empty() {
            let handed_out = self.hand_out(latched, value)?;
            for Use { op, index, .. } in outside {
                self.function.set_operand(op, index as usize, handed_out);
            }
        }
        Ok(())
    }

    /// Have a value go round the loop from now on, and the block the loop is
    /// left by take it. Gives the argument of that block.
    fn hand_out(&mut self, latched: &mut Latched, value: ValueId) -> Result<ValueId, Stop> {
        let ty = self.function[value].ty;
        let outside = self.function.add_arg(latched.leave, ty);
        self.function.add_arg(latched.header, ty);
        let carried = self.at_latch(latched.latch, value)?;
        latched.next.push(carried);
        for edge in self.function.successor_edges(latched.latch) {
            self.function.append(edge, &[carried])?;
        }
        Ok(outside)
    }

    /// A value of the loop as its latch has it: an argument of that, where not
    /// every path there computes the value.
    fn at_latch(&mut self, latch: BlockId, value: ValueId) -> Result<ValueId, Stop> {
        let home = self.function.home(value);
        let home = home.ok_or(Stop::NotRepeated("a value of a loop that is in no block"))?;
        if home == latch {
            return Ok(value);
        }
        let edges = self.function.predecessors(latch)?.into_iter();
        let mut paths = Vec::with_capacity(edges.len());
        for edge in edges {
            let computed = self.dominance.dominates(self.function, home, edge.source)?;
            paths.push((edge, computed));
        }
        if paths.iter().all(|(_, computed)| *computed) {
            return Ok(value);
        }
        let ty = self.function[value].ty;
        let argument = self.function.add_arg(latch, ty);
        for (edge, computed) in paths {
            let handed = if computed {
                value
            } else {
                self.undef_value(ty)
            };
            self.function.append(edge, &[handed])?;
        }
        Ok(argument)
    }

    /// Hand poison to the header, where the loop is entered, for what is only
    /// there from the first turn on.
    fn enter_with_nothing(&mut self, latched: &Latched) -> Result<(), Stop> {
        let edges = self.function.predecessors(latched.header)?.into_iter();
        for edge in edges.filter(|edge| edge.source != latched.latch) {
            let handed = self.function.edge_operands(edge)?.len();
            let arguments = &self.function[latched.header].args;
            let missing = arguments.get(handed..).unwrap_or_default().to_vec();
            let undefined = missing.into_iter().map(|argument| {
                let ty = self.function[argument].ty;
                self.undef_value(ty)
            });
            let undefined: Vec<ValueId> = undefined.collect();
            self.function.append(edge, &undefined)?;
        }
        Ok(())
    }

    // The operation that holds the loop.

    /// Put a loop into an `scf.while`, in a new block that goes on with what
    /// comes after the loop.
    fn enclose(&mut self, latched: &Latched) -> Result<(), Stop> {
        let parent = self.function.new_block();
        self.function.insert_block_before(parent, latched.header)?;
        add_arguments_from(self.function, parent, latched.header);
        let body = self.body_of(latched)?;
        let made = make_while(self.function, parent, body);
        self.end_body(latched)?;
        let results: Vec<ValueId> = self.function.results(made).collect();
        read_instead(self.function, latched.leave, &results);
        let into: Vec<Use> = self.function.branches_to(latched.header).collect();
        for Use { op, index, .. } in into {
            self.function.set_successor(op, index as usize, parent);
        }
        splice(self.function, parent, latched.leave)
    }

    /// Move the blocks of a loop into a region of their own.
    fn body_of(&mut self, latched: &Latched) -> Result<RegionId, Stop> {
        let region = self.region_of(latched.header)?;
        let body = self.function.new_region();
        for block in &latched.cycle {
            if self.region_of(*block)? != region {
                return Err(Stop::NotRepeated("a cycle with a block of another region"));
            }
            self.function.detach_block(*block);
            self.function.add_block(body, *block);
        }
        Ok(body)
    }

    /// Have the latch say whether the loop repeats, and with what, instead of
    /// leading there.
    fn end_body(&mut self, latched: &Latched) -> Result<(), Stop> {
        let branch = self.terminator(latched.latch)?;
        let function = &mut *self.function;
        let repeats = function[branch].operands[0];
        let bit = function.type_of_width(1);
        let truncated = function.make(Upstream::TruncI, &[repeats], bit);
        let mut closes = vec![function.result(truncated)];
        closes.extend_from_slice(&latched.next);
        let closing = function.create(NewOp::reading(Scf::Condition, &closes));
        function.erase_op(branch, true)?;
        function.add_last(latched.latch, truncated);
        function.add_last(latched.latch, closing);
        Ok(())
    }
}

/// Put a do-while loop into a block, which it takes all from that this takes.
/// The whole body is the region that says whether to go on, and the other
/// region does nothing.
fn make_while(function: &mut Function, block: BlockId, body: RegionId) -> OpId {
    let after = function.new_block();
    add_arguments_from(function, after, block);
    let handed_on = function[after].args.clone();
    let forward = function.create(NewOp::reading(Scf::Yield, &handed_on));
    function.add_last(after, forward);
    let does_nothing = function.new_region();
    function.add_block(does_nothing, after);
    let initial = function[block].args.clone();
    let kinds: Vec<_> = initial.iter().map(|value| function[*value].ty).collect();
    let regions = [body, does_nothing];
    let made = NewOp::reading(Scf::While, &initial).making(&kinds);
    let made = function.create(made.holding(&regions));
    function.add_last(block, made);
    made
}

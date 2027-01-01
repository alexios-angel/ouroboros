//! How control and values flow through a function, as its p-code says it.
//!
//! The function's blocks are its basic blocks, cut again wherever an
//! instruction branches inside its own p-code. What a block does is a list of
//! steps, each of which names the places it reads and the place it writes.
//! From this [`crate::lift`] makes the function as decoded, with an operation
//! for each read and write, and [`crate::direct`] one in SSA form.
//!
//! The order in which steps are added matters: a block's predecessors are in
//! the order in which it gained the branches that lead to it, and what the
//! passes after this one make follows that order.

use std::cmp::Ordering;
use std::ops::Range;
use std::slice;

use ouro_core::Opcode;
use ouro_sleigh::pcode::{self, CONST_SPACE, Op, Ops, Varnode};
use rustc_hash::{FxBuildHasher, FxHashMap};

use crate::Stop;
use crate::attribute::Name;
use crate::function::BlockId;
use crate::kinds::{Kind, NO_PCODE, Pcode};
use crate::place::Place;
use crate::program::{Callee, Machine, Program, Userop};

/// What a step reads, or where it puts what it makes.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Spot {
    /// A number of so many bytes.
    Number(u64, u32),
    /// So many bytes of memory at an address.
    Memory(u64, u32),
    /// A register or a temporary, by its number in [`Flow::places`].
    Place(u32),
}

/// What a step does.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Does {
    /// It works its output out of its inputs.
    Compute(Opcode),
    /// Its output is what memory holds at its input.
    Load,
    /// It puts its second input into memory at its first.
    Store,
    /// It calls the function at an address, or with none what its input is the
    /// address of.
    Call(Option<u64>),
    /// Something the processor does that p-code has no operation for. Its name
    /// has this place in [`Flow::names`].
    Other(u32),
    /// It goes to a block.
    Jump(BlockId),
    /// It goes to the first of two blocks when its input is set, or else to
    /// the second.
    Split([BlockId; 2]),
    /// It goes to one of some blocks, by their place in [`Flow::ways`].
    Through(u32),
    /// It leaves the function.
    Leave,
}

/// Where a computed jump leads: each block, and the address it stands at.
struct Ways {
    targets: Vec<u64>,
    blocks: Vec<BlockId>,
}

/// One thing a block does.
#[derive(Clone, PartialEq, Eq, Debug)]
pub(crate) struct Step {
    pub block: BlockId,
    pub does: Does,
    /// The address of the instruction it is of. None for what no instruction
    /// says itself, as that control runs on into the next block.
    pub at: Option<u64>,
    /// What it reads, by the places in [`Flow::inputs`].
    pub reads: Range<u32>,
    pub output: Option<Spot>,
}

impl Step {
    /// Whether it puts what it makes into memory.
    pub(crate) fn stores(&self) -> bool {
        matches!(self.output, Some(Spot::Memory(..)))
    }

    /// Whether it does something besides putting a value into a register or a
    /// temporary, so that it counts even if nobody reads that. A read of
    /// memory does not.
    pub(crate) fn acts(&self) -> bool {
        self.stores() || !matches!(self.does, Does::Compute(_) | Does::Load)
    }
}

/// What a function does, block by block.
#[derive(Default)]
pub(crate) struct Flow {
    /// How many bytes wide an address is.
    pub pointer_size: u32,
    /// The steps of all blocks, in the order they were added. Those of one
    /// block are in their order.
    pub steps: Vec<Step>,
    inputs: Vec<Spot>,
    /// What the processor does that p-code has no operation for.
    pub names: Vec<Name>,
    ways: Vec<Ways>,
    /// Each register and temporary that is read or written, once.
    pub places: Vec<Place>,
    /// The blocks in the order they stand in. The first leads to the one the
    /// function is entered at.
    pub order: Vec<BlockId>,
}

impl Flow {
    /// The blocks that a step may lead to.
    pub(crate) fn leads_to<'a>(&'a self, step: &'a Step) -> &'a [BlockId] {
        match &step.does {
            Does::Jump(block) => slice::from_ref(block),
            Does::Split(ways) => ways,
            Does::Through(ways) => &self.ways[*ways as usize].blocks,
            _ => &[],
        }
    }

    /// What the operation is that a step is decoded to.
    pub(crate) fn decoded(&self, step: &Step) -> Kind {
        match step.does {
            Does::Compute(opcode) => return opcode.into(),
            Does::Load => Pcode::Load,
            Does::Store => Pcode::Store,
            Does::Call(target) => target.map_or_else(Pcode::computed_call, Pcode::call),
            Does::Other(name) => Pcode::CallOther {
                userop: self.names[name as usize].clone(),
            },
            Does::Jump(_) => Pcode::Branch,
            Does::Split(_) => Pcode::CBranch,
            Does::Through(ways) => Pcode::BranchInd {
                targets: self.ways[ways as usize].targets.clone(),
            },
            Does::Leave => Pcode::RETURN,
        }
        .into()
    }

    /// What a step reads, in order.
    pub(crate) fn inputs(&self, step: &Step) -> &[Spot] {
        &self.inputs[step.reads.start as usize..step.reads.end as usize]
    }

    /// How many bytes are in a spot.
    pub(crate) fn size_of(&self, spot: Spot) -> u32 {
        match spot {
            Spot::Number(_, size) | Spot::Memory(_, size) => size,
            Spot::Place(place) => self.places[place as usize].size,
        }
    }

    /// The steps of each block.
    pub(crate) fn by_block(&self) -> ByBlock {
        let mut starts = vec![0; self.order.len() + 1];
        for step in &self.steps {
            starts[step.block.index() + 1] += 1;
        }
        for block in 1..starts.len() {
            starts[block] += starts[block - 1];
        }
        let mut next = starts.clone();
        let mut numbers = vec![0; self.steps.len()];
        for (number, step) in self.steps.iter().enumerate() {
            let place = &mut next[step.block.index()];
            numbers[*place] = number;
            *place += 1;
        }
        ByBlock { starts, numbers }
    }
}

/// Which steps are of which block, by their places in [`Flow::steps`].
pub(crate) struct ByBlock {
    /// Where among the numbers those of each block start, and where the last
    /// block's end.
    starts: Vec<usize>,
    numbers: Vec<usize>,
}

impl ByBlock {
    /// The steps of a block, in order. One the flow does not know has none.
    pub(crate) fn of(&self, block: BlockId) -> &[usize] {
        let bounds = self.starts.get(block.index()..block.index() + 2);
        bounds.map_or(&[], |bounds| &self.numbers[bounds[0]..bounds[1]])
    }
}

/// What a function does. `spans` are its blocks as the program has them, each
/// from its first address to one past its last, in the order of where they
/// start.
pub(crate) fn of(
    program: &mut dyn Program<'_>,
    machine: &Machine,
    (entry, spans): (u64, &[(u64, u64)]),
) -> Result<Flow, Stop> {
    let room = room(spans);
    let mut starts: Vec<u64> = spans.iter().map(|span| span.0).collect();
    debug_assert!(starts.is_sorted(), "a block is found by where it starts");
    starts.dedup();
    let mut reader = Reader {
        program,
        machine,
        flow: Flow {
            pointer_size: machine.pointer_size,
            steps: Vec::with_capacity(room),
            inputs: Vec::with_capacity(2 * room),
            ..Flow::default()
        },
        numbers: FxHashMap::with_capacity_and_hasher(PLACES, FxBuildHasher),
        near: Box::new([(NOWHERE, 0); NEAR]),
        filled: vec![false; starts.len()],
        starts,
        others: FxHashMap::default(),
        current: None,
        address: 0,
    };
    let mut ops = pcode::Pcode::default();
    for (number, span) in spans.iter().enumerate() {
        reader.span((number, *span), &mut ops)?;
    }
    reader.finish(entry)
}

/// How many registers and temporaries there is room for from the start. Most
/// functions use fewer.
const PLACES: usize = 100;

/// How many places the table of those met last holds: a power of two.
const NEAR: usize = 256;

/// What no varnode is: it is in no space.
const NOWHERE: Varnode = Varnode {
    space: u32::MAX,
    size: 0,
    offset: 0,
};

/// Where a varnode is in the table of those met last, if it is there.
fn near(varnode: &Varnode) -> usize {
    let told = varnode.offset ^ u64::from(varnode.size) << 32;
    // Only the top bits of a product depend on all bits of the number.
    (told.wrapping_mul(0x9E37_79B9_7F4A_7C15) >> (64 - NEAR.ilog2())) as usize
}

/// How many steps to make room for. Most instructions do no more than one thing
/// for each of their bytes. What is larger than most functions may grow.
fn room(spans: &[(u64, u64)]) -> usize {
    let lengths = spans.iter().map(|span| span.1.saturating_sub(span.0));
    lengths.fold(0, u64::saturating_add).min(1 << 16) as usize
}

/// A block's name while the function is read: an address, and how many
/// operations into the p-code of the instruction there.
///
/// The count is as wide as it is because a branch inside an instruction may
/// step by any number 64 bits hold, forwards or back.
type Label = (u64, i128);

/// One operation of an instruction, and what is around it.
#[derive(Clone, Copy)]
struct Here {
    /// Where the instruction is.
    address: u64,
    /// Which of its operations this is.
    index: i128,
    /// How many operations its p-code has.
    count: i128,
    /// The address of the instruction after it.
    following: u64,
    /// Whether its p-code calls.
    calls: bool,
}

impl Here {
    /// The block that an operation of the instruction starts, `steps` after
    /// this one. Past the last operation that is the block of the instruction
    /// after.
    fn ahead(self, steps: i128) -> Label {
        let index = self.index + steps;
        if index < self.count {
            (self.address, index)
        } else {
            (self.following, 0)
        }
    }
}

/// How many operations a branch inside an instruction moves by. The
/// offset of its target is a number with a sign, as wide as the target says.
fn moves(target: &Varnode) -> Result<i128, Stop> {
    let offset = i128::from(target.offset);
    match target.size {
        0 => Err(Stop::NotRepeated("a branch by a number of no bytes")),
        size @ 1..=8 => {
            let bits = 8 * size;
            let negative = target.offset >> (bits - 1) != 0;
            Ok(offset - if negative { 1 << bits } else { 0 })
        }
        // An offset is 64 bits, so the sign bit of a wider number is clear.
        _ => Ok(offset),
    }
}

/// Input `index` of an operation.
fn input(op: Op<'_>, index: usize) -> Result<&Varnode, Stop> {
    op.inputs.get(index).ok_or(Stop::NotRepeated(
        "p-code with fewer inputs than its operation takes",
    ))
}

/// Whether a load or a store is in the space of constants. What that has at an
/// address is the address itself, so nothing can be put there.
fn is_among_constants(op: Op<'_>) -> Result<bool, Stop> {
    Ok(input(op, 0)?.offset == u64::from(CONST_SPACE))
}

/// The output of an operation that has to have one.
fn output(op: Op<'_>) -> Result<&Varnode, Stop> {
    op.output.ok_or(Stop::NotRepeated(
        "p-code with no output where its operation makes a value",
    ))
}

/// The operations of an instruction that a branch inside it lands on, or that
/// follow one: they start blocks.
fn leaders(ops: Ops<'_>) -> Result<Vec<i128>, Stop> {
    let branches = |opcode| matches!(opcode, Opcode::Branch | Opcode::CBranch);
    let mut found = Vec::new();
    if !ops.opcodes().any(branches) {
        return Ok(found);
    }
    for (index, op) in ops.iter().enumerate() {
        if !branches(op.opcode) {
            continue;
        }
        let target = input(op, 0)?;
        if target.space == CONST_SPACE {
            found.push(index as i128 + moves(target)?);
        }
        if op.opcode == Opcode::CBranch {
            found.push(index as i128 + 1);
        }
    }
    Ok(found)
}

/// Reads a function's p-code, an instruction after the other.
struct Reader<'a, 'held> {
    program: &'a mut dyn Program<'held>,
    machine: &'a Machine,
    flow: Flow,
    /// The number of each place met so far.
    numbers: FxHashMap<Varnode, u32>,
    /// Some of these again, those met last, each where [`near`] says. Most places are met
    /// again soon, and here one look finds them.
    near: Box<[(Varnode, u32); NEAR]>,
    /// Where the blocks start that the program has, in order. The place of each is its
    /// number.
    starts: Vec<u64>,
    /// The blocks that start elsewhere, which only some instructions ask for.
    others: FxHashMap<Label, BlockId>,
    /// Whether a block has a step yet, by its number.
    filled: Vec<bool>,
    /// The block steps are added to. None where control does not get.
    current: Option<BlockId>,
    /// The address of the instruction being read, or of the last one that was.
    address: u64,
}

/// Blocks and steps.
impl Reader<'_, '_> {
    /// The block of a label, made when it is first asked for.
    fn block(&mut self, label: Label) -> BlockId {
        self.known(label).unwrap_or_else(|| {
            let made = BlockId::new(self.filled.len());
            self.filled.push(false);
            self.others.insert(label, made);
            made
        })
    }

    /// The block of a label, when there is one.
    fn known(&self, label: Label) -> Option<BlockId> {
        let starts = || self.starts.binary_search(&label.0).ok().map(BlockId::new);
        let start = if label.1 == 0 { starts() } else { None };
        start.or_else(|| self.others.get(&label).copied())
    }

    /// The block that starts at an address, when there is one.
    fn block_at(&self, address: u64) -> Option<BlockId> {
        self.known((address, 0))
    }

    /// Add a step to the block control is in. It reads what was taken since
    /// the last one, and leaves the function until its maker says what it does.
    // That is written into the step and not handed on to here. The processor
    // waits for each value that is written in parts and then copied as a whole,
    // and a function has more steps than anything else.
    fn step(&mut self) -> Result<&mut Step, Stop> {
        let block = self.current.ok_or(Stop::NotRepeated(
            "an operation is added where control does not get",
        ))?;
        self.filled[block.index()] = true;
        let steps = &mut self.flow.steps;
        let from = steps.last().map_or(0, |last| last.reads.end);
        let number = steps.len();
        steps.push(Step {
            block,
            does: Does::Leave,
            at: Some(self.address),
            reads: from..self.flow.inputs.len() as u32,
            output: None,
        });
        Ok(&mut steps[number])
    }

    /// The same for a step that puts what it makes into `output`.
    fn step_to(&mut self, output: &Varnode) -> Result<&mut Step, Stop> {
        let output = self.put(output)?;
        let step = self.step()?;
        step.output = Some(output);
        Ok(step)
    }

    /// Add the step that ends the block. What follows in the instruction is
    /// not reached.
    fn end(&mut self, does: Does) -> Result<(), Stop> {
        self.step()?.does = does;
        self.current = None;
        Ok(())
    }

    /// Carry on in the block for `label`, falling into it if control
    /// gets here.
    fn enter(&mut self, label: Label) -> Result<(), Stop> {
        let block = self.block(label);
        if self.current == Some(block) {
            return Ok(());
        }
        if self.current.is_some() {
            let step = self.step()?;
            step.does = Does::Jump(block);
            step.at = None;
        }
        self.current = (!self.filled[block.index()]).then_some(block);
        Ok(())
    }

    /// The place a varnode names, in a space the language has.
    fn place(&mut self, varnode: &Varnode) -> Result<u32, Stop> {
        if varnode.space >= self.machine.spaces {
            return Err(Stop::NotRepeated(
                "a varnode in a space the language has not",
            ));
        }
        let near = near(varnode);
        let (met, number) = self.near[near];
        if met == *varnode {
            return Ok(number);
        }
        let number = self.number_of(*varnode);
        self.near[near] = (*varnode, number);
        Ok(number)
    }

    /// The number of a place, by the table of all.
    #[inline(never)]
    fn number_of(&mut self, varnode: Varnode) -> u32 {
        let places = &mut self.flow.places;
        *self.numbers.entry(varnode).or_insert_with(|| {
            places.push(Place {
                space: varnode.space,
                offset: varnode.offset,
                size: varnode.size,
            });
            places.len() as u32 - 1
        })
    }

    /// Where a step puts what it makes.
    #[inline]
    fn put(&mut self, varnode: &Varnode) -> Result<Spot, Stop> {
        if varnode.space == self.machine.ram {
            return Ok(Spot::Memory(varnode.offset, varnode.size));
        }
        self.place(varnode).map(Spot::Place)
    }

    /// Have the next step read a varnode.
    fn take(&mut self, varnode: &Varnode) -> Result<(), Stop> {
        let spot = if varnode.space == CONST_SPACE {
            Spot::Number(varnode.offset, varnode.size)
        } else {
            self.put(varnode)?
        };
        self.flow.inputs.push(spot);
        Ok(())
    }

    /// Have the next step read several varnodes, in their order.
    fn take_all(&mut self, varnodes: &[Varnode]) -> Result<(), Stop> {
        varnodes.iter().try_for_each(|varnode| self.take(varnode))
    }
}

/// Operations that branch.
impl Reader<'_, '_> {
    /// What calls the function at `target`, or what it passes control on to.
    fn call(&mut self, target: u64) -> Result<Does, Stop> {
        Ok(match self.program.callee(target)? {
            Callee::Function(target) => Does::Call(Some(target)),
            // The stub jumps to whatever the caller left in this register.
            Callee::Held(register) => {
                self.take(&register)?;
                Does::Call(None)
            }
        })
    }

    /// End a block that jumps to `target`: with a jump, or with a call that
    /// comes back to leave.
    fn leave_to(&mut self, target: u64) -> Result<(), Stop> {
        let last = if let Some(block) = self.block_at(target) {
            Does::Jump(block)
        } else {
            let call = self.call(target)?;
            self.step()?.does = call;
            Does::Leave
        };
        self.end(last)
    }

    /// `BRANCH`: to another operation of the instruction, or to an address.
    fn branch(&mut self, here: Here, op: Op<'_>) -> Result<(), Stop> {
        let target = input(op, 0)?;
        if target.space != CONST_SPACE {
            return self.leave_to(target.offset);
        }
        let to = self.block(here.ahead(moves(target)?));
        self.end(Does::Jump(to))
    }

    /// `CBRANCH`: one way where its condition holds, and on to the next
    /// operation where it does not.
    fn branch_if(&mut self, here: Here, op: Op<'_>) -> Result<(), Stop> {
        let target = input(op, 0)?;
        let taken = if target.space == CONST_SPACE {
            self.block(here.ahead(moves(target)?))
        } else if let Some(block) = self.block_at(target.offset) {
            block
        } else {
            self.out_of_the_function(here, target.offset)?
        };
        let otherwise = self.block(here.ahead(1));
        self.take(input(op, 1)?)?;
        self.end(Does::Split([taken, otherwise]))
    }

    /// A conditional jump out of the function: a call in a block of its own,
    /// which is given. An instruction that two blocks of the function share is
    /// read for each, and what leaves the function there is the same.
    fn out_of_the_function(&mut self, here: Here, target: u64) -> Result<BlockId, Stop> {
        let label = (here.address, here.count + 1 + here.index);
        if let Some(made) = self.known(label) {
            return Ok(made);
        }
        let taken = self.block(label);
        let before = self.current.replace(taken);
        self.leave_to(target)?;
        self.current = before;
        Ok(taken)
    }

    /// `BRANCHIND`: a jump to one of the blocks the program knows it leads to.
    fn branch_through(&mut self, op: Op<'_>) -> Result<(), Stop> {
        let mut targets = self.program.jumps(self.address)?;
        targets.sort_unstable();
        targets.retain(|target| self.block_at(*target).is_some());
        let blocks = targets.iter().filter_map(|target| self.block_at(*target));
        let blocks = blocks.collect();
        self.take(input(op, 0)?)?;
        if targets.is_empty() {
            // A jump through a pointer nobody resolved leaves the function.
            self.step()?.does = Does::Call(None);
            return self.end(Does::Leave);
        }
        let ways = self.flow.ways.len() as u32;
        self.flow.ways.push(Ways { targets, blocks });
        self.end(Does::Through(ways))
    }

    /// `CALL` and `CALLIND`: the call, and the way out after one that never
    /// comes back.
    fn call_from(&mut self, op: Op<'_>) -> Result<(), Stop> {
        let target = input(op, 0)?;
        let direct = (op.opcode == Opcode::Call).then_some(target.offset);
        let does = if let Some(target) = direct {
            self.call(target)?
        } else {
            self.take(target)?;
            Does::Call(None)
        };
        self.step()?.does = does;
        if self.program.no_return(self.address, direct)? {
            self.end(Does::Leave)?;
        }
        Ok(())
    }
}

/// Every other operation.
impl Reader<'_, '_> {
    /// `CALLOTHER`: what the language declares, or the system call it is.
    /// Gives whether the kernel was entered, when it is a system call.
    fn call_other(&mut self, op: Op<'_>) -> Result<Option<bool>, Stop> {
        let index = input(op, 0)?.offset;
        let has_output = op.output.is_some();
        match self.program.userop(self.address, index, has_output)? {
            Userop::Named(name) => {
                self.take_all(&op.inputs[1..])?;
                self.other(name, op.output)?;
                Ok(None)
            }
            // A raw system call, as a call of the service by name with its
            // arguments.
            Userop::Service {
                label,
                taken,
                result,
            } => {
                self.take_all(&taken)?;
                self.other(label, Some(&result))?;
                Ok(Some(has_output))
            }
        }
    }

    /// Something else the processor does, with its result put where `output`
    /// says.
    fn other(&mut self, name: Name, output: Option<&Varnode>) -> Result<(), Stop> {
        let output = output.map(|output| self.put(output)).transpose()?;
        let number = self.flow.names.len() as u32;
        self.flow.names.push(name);
        let step = self.step()?;
        step.does = Does::Other(number);
        step.output = output;
        Ok(())
    }

    /// `LOAD`: what memory holds at an address, put where the output says.
    fn load(&mut self, op: Op<'_>) -> Result<(), Stop> {
        let (address, output) = (input(op, 1)?, output(op)?);
        if is_among_constants(op)? {
            return self.number(address, output);
        }
        self.take(address)?;
        self.step_to(output)?.does = Does::Load;
        Ok(())
    }

    /// A number put where `output` says, cut or widened to what fits there.
    fn number(&mut self, number: &Varnode, output: &Varnode) -> Result<(), Stop> {
        self.take(number)?;
        let opcode = match number.size.cmp(&output.size) {
            Ordering::Less => Opcode::IntZExt,
            Ordering::Equal => Opcode::Copy,
            Ordering::Greater => {
                self.flow.inputs.push(Spot::Number(0, 4));
                Opcode::SubPiece
            }
        };
        self.step_to(output)?.does = Does::Compute(opcode);
        Ok(())
    }

    /// `STORE`: a value put into memory at an address.
    fn store(&mut self, here: Here, op: Op<'_>) -> Result<(), Stop> {
        let (address, value) = (input(op, 1)?, input(op, 2)?);
        if here.calls && value.space == CONST_SPACE && value.offset == here.following {
            // The return address a call pushes is the machine's business.
            return Ok(());
        }
        if is_among_constants(op)? {
            return Ok(());
        }
        self.take(address)?;
        self.take(value)?;
        self.step()?.does = Does::Store;
        Ok(())
    }

    /// Any other operation: a computation, put where the output says.
    fn computation(&mut self, op: Op<'_>) -> Result<(), Stop> {
        let output = output(op)?;
        if !op.opcode.is_computation() {
            return Err(Stop::NotRepeated(
                "p-code the dialect has no computation for",
            ));
        }
        self.take_all(op.inputs)?;
        self.step_to(output)?.does = Does::Compute(op.opcode);
        Ok(())
    }

    /// One operation that is no `CALLOTHER`.
    fn operation(&mut self, here: Here, op: Op<'_>) -> Result<(), Stop> {
        match op.opcode {
            Opcode::Branch => self.branch(here, op),
            Opcode::CBranch => self.branch_if(here, op),
            Opcode::BranchInd => self.branch_through(op),
            Opcode::Call | Opcode::CallInd => self.call_from(op),
            Opcode::Return => self.end(Does::Leave),
            Opcode::Unimplemented => self.other(NO_PCODE.into(), None),
            Opcode::Load => self.load(op),
            Opcode::Store => self.store(here, op),
            _ => self.computation(op),
        }
    }
}

/// Instructions, and what is around them.
impl Reader<'_, '_> {
    /// Read the p-code of one instruction, where control gets.
    fn instruction(&mut self, first: Here, ops: Ops<'_>) -> Result<(), Stop> {
        let leaders = leaders(ops)?;
        // An interrupt that is a system call is one operation, not a lookup
        // of a handler and a call of it.
        let mut entered_kernel = false;
        for (index, op) in ops.iter().enumerate() {
            let here = Here {
                index: index as i128,
                ..first
            };
            if index != 0 && leaders.contains(&here.index) {
                self.enter(here.ahead(0))?;
            }
            if self.current.is_none() || (entered_kernel && op.opcode == Opcode::CallInd) {
                continue;
            }
            if op.opcode == Opcode::CallOther {
                entered_kernel = self.call_other(op)?.unwrap_or(entered_kernel);
            } else {
                self.operation(here, op)?;
            }
        }
        if leaders.contains(&first.count) {
            self.enter((first.following, 0))?;
        }
        Ok(())
    }

    /// Read one of the function's blocks as the program has them.
    fn span(
        &mut self,
        (number, (start, stop)): (usize, (u64, u64)),
        ops: &mut pcode::Pcode,
    ) -> Result<(), Stop> {
        self.current = None;
        self.enter((start, 0))?;
        let next = self.starts.partition_point(|other| *other <= start);
        let next = self.starts.get(next).copied().unwrap_or(u64::MAX);
        let mut address = start;
        while address < stop {
            let (length, held) = self.program.pcode(number, address, ops)?;
            let following = address
                .checked_add(u64::from(length))
                .filter(|following| *following > address)
                .ok_or(Stop::NotRepeated("an instruction that ends nowhere"))?;
            let may_start = address >= next || address != start && !self.others.is_empty();
            if may_start && self.block_at(address).is_some() {
                // Another block of the program starts here too, or an
                // instruction further back branched here from inside itself.
                self.enter((address, 0))?;
            }
            if self.current.is_some() {
                self.address = address;
                let ops = held.unwrap_or_else(|| ops.all());
                let calls = |opcode| matches!(opcode, Opcode::Call | Opcode::CallInd);
                let first = Here {
                    address,
                    index: 0,
                    count: ops.count() as i128,
                    following,
                    calls: ops.opcodes().any(calls),
                };
                self.instruction(first, ops)?;
            }
            address = following;
        }
        self.run_off(stop)
    }

    /// Where control runs off the end of one of the function's blocks, it
    /// goes into the block that starts there, or leaves the function.
    fn run_off(&mut self, stop: u64) -> Result<(), Stop> {
        let next = self.block_at(stop);
        if self.current.is_none() || self.current == next {
            return Ok(());
        }
        self.end(next.map_or(Does::Leave, Does::Jump))
    }

    /// Put the blocks in order, after one that leads to the block the function
    /// is entered at.
    fn finish(mut self, entry: u64) -> Result<Flow, Stop> {
        let starts = self.starts.iter().enumerate();
        let starts = starts.map(|(number, start)| ((*start, 0), BlockId::new(number)));
        let others = self.others.iter().map(|(label, block)| (*label, *block));
        let mut made: Vec<(Label, BlockId)> = starts.chain(others).collect();
        made.sort_unstable_by_key(|(label, _)| *label);
        // Blocks nothing filled were jumped to from inside an instruction
        // that ended the function.
        for (_, block) in &made {
            if !self.filled[block.index()] {
                self.current = Some(*block);
                self.step()?.at = None;
            }
        }
        let entry = self.block_at(entry).ok_or(Stop::NotRepeated(
            "no code was found at the function's entry",
        ))?;
        let first = BlockId::new(self.filled.len());
        self.filled.push(false);
        self.current = Some(first);
        let step = self.step()?;
        step.does = Does::Jump(entry);
        step.at = None;
        self.flow.order.push(first);
        self.flow.order.extend(made.iter().map(|(_, block)| block));
        Ok(self.flow)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::lift::testing::{copy, machine, program, register};

    #[test]
    fn places_that_share_an_entry_keep_their_numbers() {
        let first = register(0, 8);
        let mut others = (1..).map(|offset| register(offset, 8));
        let other = others.find(|other| near(other) == near(&first)).unwrap();
        let mut program = program(&[(0x1000, vec![copy(first, other), copy(other, first)])]);
        let flow = of(&mut program, &machine(), (0x1000, &[(0x1000, 0x1004)])).unwrap();
        let moved = flow.steps[..2].iter();
        let moved: Vec<_> = moved.map(|it| (flow.inputs(it)[0], it.output)).collect();
        let place = |number| (Spot::Place(number), Some(Spot::Place(1 - number)));
        assert_eq!((moved, flow.places.len()), (vec![place(0), place(1)], 2));
    }
}

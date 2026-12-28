//! One function of a program as decoded: `passes/pcode/lift.py`.
//!
//! The function's blocks are its basic blocks, cut again wherever an
//! instruction branches inside its own p-code. Nothing is simplified here:
//! every input is a `pcode.read` and every output a `pcode.write`.
//!
//! | Python, in `_Lifter`    | Here                                           |
//! |-------------------------|------------------------------------------------|
//! | `run`                   | [`Lifter::run`]                                |
//! | `instruction`           | [`Lifter::instruction`], and a method for each kind of operation |
//! | `block`, `enter`, `end` | the methods of those names                     |
//! | `value`, `assign`       | the methods of those names                     |
//! | `call`, `leave_to`      | the methods of those names                     |
//! | `facts`, and decoding   | a [`Program`], which is asked                  |
//!
//! Each operation is made when the Python makes it, because the order in
//! which a block gains the branches that lead to it is part of the answer.
//!
//! Two kinds of number meet here and share names. `opcode::CALL` is the
//! p-code operation as an instruction's specification wrote it, and
//! `kinds::CALL` is the `pcode.call` it is lifted to.

use std::collections::BTreeMap;

use ouro_sleigh::pcode::{CONST_SPACE, PcodeOp, Varnode};
use rustc_hash::FxHashSet;

use crate::Stop;
use crate::carried::{Carried, CarriedId, More, Place};
use crate::dialect::{compute, constant_of, int_type, read_of, write_of};
use crate::function::{BlockId, Function, NewOp, OpId, Operands, RegionId, ValueId};
use crate::kinds::{self, opcode};
use crate::number::Number;

/// What lifting is told of the language and of the program's settings.
#[derive(Clone, Debug)]
pub struct Machine {
    /// The space memory is in: the language's default space.
    pub ram: u32,
    /// How many address spaces the language has.
    pub spaces: u32,
    /// How many bytes wide an address is.
    pub pointer_size: u32,
    /// The p-code numbers the dialect has a computation for: `COMPUTE` of
    /// `dialects/pcode.py`.
    pub computations: FxHashSet<u32>,
    /// The number `flat.py` writes the name `unimplemented` as.
    pub unimplemented: u32,
}

/// Where a call of an address really goes: what `Facts.callee` answers.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Callee {
    /// To the function at this address.
    Function(u64),
    /// To whatever this register holds: the address called is a stub that
    /// jumps there.
    Held(Varnode),
}

/// What a `CALLOTHER` stands for: what `Facts.userop` answers.
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Userop {
    /// What the language declares under a name: the number `flat.py` writes
    /// the name as.
    Named(u32),
    /// A raw system call, lifted as a call of the service by name.
    Service {
        /// The number `flat.py` writes the service's name as.
        label: u32,
        /// The registers its arguments are in.
        taken: Vec<Varnode>,
        /// The register its result comes back in.
        result: Varnode,
    },
}

/// What lifting asks of the program: `Analysis.pcode`, and `Facts` of
/// `passes/pcode/lift.py`.
pub trait Program {
    /// Put the p-code of the instruction at `address` into `ops`, in place of
    /// what is there, and give the instruction's length: `Analysis.pcode`.
    /// `span` says which of the function's blocks the address is in.
    ///
    /// # Errors
    ///
    /// When the instruction is one the Python has to decode, or none at all.
    fn pcode(&mut self, span: usize, address: u64, ops: &mut Vec<PcodeOp>) -> Result<u32, Stop>;

    /// Where a call of `target` really goes.
    ///
    /// # Errors
    ///
    /// When the Python fails, or answers what this crate does not hold.
    fn callee(&mut self, target: u64) -> Result<Callee, Stop>;

    /// Whether the call at `address` never comes back. `direct` is where the
    /// call goes, when the instruction says so itself.
    ///
    /// # Errors
    ///
    /// As [`Program::callee`].
    fn no_return(&mut self, address: u64, direct: Option<u64>) -> Result<bool, Stop>;

    /// Where the computed jump at `address` is known to lead, in any order.
    ///
    /// # Errors
    ///
    /// As [`Program::callee`].
    fn jumps(&mut self, address: u64) -> Result<Vec<u64>, Stop>;

    /// What the `CALLOTHER` at `address` stands for. It names what the
    /// language declares at `index`, and has an output or has none.
    ///
    /// # Errors
    ///
    /// As [`Program::callee`].
    fn userop(&mut self, address: u64, index: u64, has_output: bool) -> Result<Userop, Stop>;
}

/// A block's name while the function is lifted: an address, and how many
/// operations into the p-code of the instruction there. `Label` of `lift.py`.
///
/// The count is as wide as it is because a branch inside an instruction may
/// step by any number 64 bits hold, and the Python adds without going round.
type Label = (u64, i128);

/// One instruction as it is lifted.
#[derive(Clone, Copy)]
struct Instruction {
    address: u64,
    /// How many operations its p-code has.
    count: i128,
    /// The address of the instruction after it.
    following: u64,
    /// Whether its p-code calls.
    calls: bool,
}

impl Instruction {
    /// `label`: the block that operation `index` of the instruction starts.
    /// Past the last operation that is the block of the instruction after.
    fn label(self, index: i128) -> Label {
        if index < self.count {
            (self.address, index)
        } else {
            (self.following, 0)
        }
    }
}

/// `_step`: how many operations a branch inside an instruction moves by. The
/// offset of its target is a number with a sign, as wide as the target says.
fn step(target: Varnode) -> Result<i128, Stop> {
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

/// Input `index` of an operation. The Python fails where there is none.
fn input(op: &PcodeOp, index: usize) -> Result<Varnode, Stop> {
    op.inputs.get(index).copied().ok_or(Stop::NotRepeated(
        "p-code with fewer inputs than its operation takes",
    ))
}

/// The output of an operation that has to have one.
fn output(op: &PcodeOp) -> Result<Varnode, Stop> {
    op.output.ok_or(Stop::NotRepeated(
        "p-code with no output where its operation makes a value",
    ))
}

struct Lifter<'a> {
    program: &'a mut dyn Program,
    machine: &'a Machine,
    function: Function,
    /// The blocks made so far. The Python puts them in the order of their
    /// labels when it is done, which is the order this keeps them in.
    blocks: BTreeMap<Label, BlockId>,
    /// The block operations are added to. None where control does not get.
    current: Option<BlockId>,
    /// The address of the instruction being lifted, or of the last one that
    /// was.
    address: u64,
}

impl Lifter<'_> {
    /// `block`: the block of a label, made when it is first asked for.
    fn block(&mut self, label: Label) -> BlockId {
        *self
            .blocks
            .entry(label)
            .or_insert_with(|| self.function.new_block())
    }

    /// The block that starts at an address, when there is one.
    fn block_at(&self, address: u64) -> Option<BlockId> {
        self.blocks.get(&(address, 0)).copied()
    }

    /// `add`: put an operation last in the block control is in.
    fn add(&mut self, op: OpId) -> Result<(), Stop> {
        let block = self.current.ok_or(Stop::NotRepeated(
            "an operation is added where control does not get",
        ))?;
        self.function.add_last(block, op);
        Ok(())
    }

    /// `end`: add a terminator. What follows in the instruction is not reached.
    fn end(&mut self, op: OpId) -> Result<(), Stop> {
        self.add(op)?;
        self.current = None;
        Ok(())
    }

    /// `enter`: carry on in the block for `label`, falling into it if control
    /// gets here.
    fn enter(&mut self, label: Label) -> Result<(), Stop> {
        let block = self.block(label);
        if self.current == Some(block) {
            return Ok(());
        }
        if self.current.is_some() {
            let fall = self.jump(block, CarriedId::NOTHING);
            self.add(fall)?;
        }
        let empty = self.function[block].last_op.is_none();
        self.current = empty.then_some(block);
        Ok(())
    }

    /// What an operation carries that is noted with the address of the
    /// instruction being lifted: `note=True` of `add`, as every `end` has it.
    fn noted(&mut self, more: More) -> CarriedId {
        self.function.records.id_of(Carried {
            at: Some(self.address),
            more,
        })
    }

    /// `branch`: a jump to a block. In no block yet, like every operation the
    /// methods below give back.
    fn jump(&mut self, to: BlockId, carried: CarriedId) -> OpId {
        self.function.create(
            NewOp::reading(kinds::JUMP, &[])
                .leading_to(&[to])
                .carrying(carried),
        )
    }

    /// A `pcode.return` as decoded, which hands nothing back yet.
    fn leave(&mut self, carried: CarriedId) -> OpId {
        self.function
            .create(NewOp::reading(kinds::RETURN, &[]).carrying(carried))
    }

    /// A `pcode.return` that ends the block control is in.
    fn leave_here(&mut self) -> Result<(), Stop> {
        let noted = self.noted(More::Nothing);
        let made = self.leave(noted);
        self.end(made)
    }

    /// The place a varnode names. The Python fails for a space the language
    /// has not.
    fn place(&self, varnode: Varnode) -> Result<Place, Stop> {
        if varnode.space >= self.machine.spaces {
            return Err(Stop::NotRepeated(
                "a varnode in a space the language has not",
            ));
        }
        Ok(Place {
            space: varnode.space,
            offset: varnode.offset,
            size: varnode.size,
        })
    }

    /// The address of a varnode in memory, as a constant put where control is.
    fn address_of(&mut self, varnode: Varnode) -> Result<ValueId, Stop> {
        let size = self.machine.pointer_size;
        let address = constant_of(&mut self.function, Number::from(varnode.offset), size)?;
        self.add(address)?;
        Ok(self.function.result(address))
    }

    /// `value`: what a varnode holds, read where control is.
    fn value(&mut self, varnode: Varnode) -> Result<ValueId, Stop> {
        let made = if varnode.space == CONST_SPACE {
            let number = Number::from(varnode.offset);
            constant_of(&mut self.function, number, varnode.size)?
        } else if varnode.space == self.machine.ram {
            let address = self.address_of(varnode)?;
            let ty = int_type(&mut self.function, u64::from(varnode.size))?;
            self.function.make(kinds::LOAD, &[address], ty)
        } else {
            let place = self.place(varnode)?;
            read_of(&mut self.function, place)?
        };
        self.add(made)?;
        Ok(self.function.result(made))
    }

    /// The values of several varnodes, read in their order.
    fn values(&mut self, varnodes: &[Varnode]) -> Result<Operands, Stop> {
        varnodes
            .iter()
            .map(|varnode| self.value(*varnode))
            .collect()
    }

    /// `assign`: put a value where a varnode says.
    fn assign(&mut self, varnode: Varnode, value: ValueId) -> Result<(), Stop> {
        let made = if varnode.space == self.machine.ram {
            let address = self.address_of(varnode)?;
            self.store(address, value)
        } else {
            let place = self.place(varnode)?;
            write_of(&mut self.function, place, value)
        };
        self.add(made)
    }

    /// A `pcode.store` of a value at an address.
    fn store(&mut self, address: ValueId, value: ValueId) -> OpId {
        let noted = self.noted(More::Nothing);
        self.function
            .create(NewOp::reading(kinds::STORE, &[address, value]).carrying(noted))
    }

    /// A call of the address a value is.
    fn call_of(&mut self, held: ValueId) -> OpId {
        let noted = self.noted(More::Nothing);
        self.function
            .create(NewOp::reading(kinds::CALLIND, &[held]).carrying(noted))
    }

    /// `call`: a call of the function at `target`, or of what it passes
    /// control on to.
    fn call(&mut self, target: u64) -> Result<OpId, Stop> {
        Ok(match self.program.callee(target)? {
            Callee::Function(target) => {
                let noted = self.noted(More::Target(target));
                self.function
                    .create(NewOp::reading(kinds::CALL, &[]).carrying(noted))
            }
            // The stub jumps to whatever the caller left in this register.
            Callee::Held(register) => {
                let held = self.value(register)?;
                self.call_of(held)
            }
        })
    }

    /// `leave_to`: what ends a block that jumps to `target`: a branch, or a
    /// call and a return.
    fn leave_to(&mut self, target: u64) -> Result<OpId, Stop> {
        if let Some(block) = self.block_at(target) {
            let noted = self.noted(More::Nothing);
            return Ok(self.jump(block, noted));
        }
        let call = self.call(target)?;
        self.add(call)?;
        let noted = self.noted(More::Nothing);
        Ok(self.leave(noted))
    }

    /// `BRANCH`: to another operation of the instruction, or to an address.
    fn branch(&mut self, here: Instruction, index: i128, op: &PcodeOp) -> Result<(), Stop> {
        let target = input(op, 0)?;
        let made = if target.space == CONST_SPACE {
            let to = self.block(here.label(index + step(target)?));
            let noted = self.noted(More::Nothing);
            self.jump(to, noted)
        } else {
            self.leave_to(target.offset)?
        };
        self.end(made)
    }

    /// `CBRANCH`: one way where its condition holds, and on to the next
    /// operation where it does not.
    fn branch_if(&mut self, here: Instruction, index: i128, op: &PcodeOp) -> Result<(), Stop> {
        let condition = self.value(input(op, 1)?)?;
        let target = input(op, 0)?;
        let taken = if target.space == CONST_SPACE {
            self.block(here.label(index + step(target)?))
        } else if let Some(block) = self.block_at(target.offset) {
            block
        } else {
            self.out_of_the_function(here, index, target.offset)?
        };
        let otherwise = self.block(here.label(index + 1));
        let noted = self.noted(More::Nothing);
        let ways = [taken, otherwise];
        let made = self.function.create(
            NewOp::reading(kinds::CJUMP, &[condition])
                .leading_to(&ways)
                .carrying(noted),
        );
        self.end(made)
    }

    /// A conditional jump out of the function: a call in a block of its own,
    /// which is given.
    fn out_of_the_function(
        &mut self,
        here: Instruction,
        index: i128,
        target: u64,
    ) -> Result<BlockId, Stop> {
        let taken = self.function.new_block();
        let label = (here.address, here.count + 1 + index);
        if self.blocks.insert(label, taken).is_some() {
            // The Python would lose the block it made the first time.
            return Err(Stop::NotRepeated("an instruction is lifted twice"));
        }
        let before = self.current.replace(taken);
        let made = self.leave_to(target)?;
        self.end(made)?;
        self.current = before;
        Ok(taken)
    }

    /// `BRANCHIND`: a jump to one of the blocks the program knows it leads to.
    fn branch_through(&mut self, op: &PcodeOp) -> Result<(), Stop> {
        let mut known = self.program.jumps(self.address)?;
        known.sort_unstable();
        let (targets, dests): (Vec<u64>, Vec<BlockId>) = known
            .into_iter()
            .filter_map(|target| Some((target, self.block_at(target)?)))
            .unzip();
        let held = self.value(input(op, 0)?)?;
        if targets.is_empty() {
            // A jump through a pointer nobody resolved leaves the function.
            let call = self.call_of(held);
            self.add(call)?;
            return self.leave_here();
        }
        let noted = self.noted(More::Targets(targets));
        let made = self.function.create(
            NewOp::reading(kinds::JUMPIND, &[held])
                .leading_to(&dests)
                .carrying(noted),
        );
        self.end(made)
    }

    /// `CALL` and `CALLIND`: the call, and a return after one that never
    /// comes back.
    fn call_from(&mut self, op: &PcodeOp) -> Result<(), Stop> {
        let target = input(op, 0)?;
        let (direct, made) = if op.opcode.number() == opcode::CALL {
            (Some(target.offset), self.call(target.offset)?)
        } else {
            let held = self.value(target)?;
            (None, self.call_of(held))
        };
        self.add(made)?;
        if self.program.no_return(self.address, direct)? {
            self.leave_here()?;
        }
        Ok(())
    }

    /// `CALLOTHER`: what the language declares, or the system call it is.
    /// Gives whether the kernel was entered, when it is a system call.
    fn call_other(&mut self, op: &PcodeOp) -> Result<Option<bool>, Stop> {
        let index = input(op, 0)?.offset;
        let has_output = op.output.is_some();
        Ok(
            match self.program.userop(self.address, index, has_output)? {
                Userop::Named(name) => {
                    self.other(name, &op.inputs[1..], op.output)?;
                    None
                }
                // A raw system call, as a call of the service by name with its
                // arguments.
                Userop::Service {
                    label,
                    taken,
                    result,
                } => {
                    self.other(label, &taken, Some(result))?;
                    Some(has_output)
                }
            },
        )
    }

    /// A `pcode.callother` of what `inputs` hold, with its result put where
    /// `output` says.
    fn other(
        &mut self,
        userop: u32,
        inputs: &[Varnode],
        output: Option<Varnode>,
    ) -> Result<(), Stop> {
        let values = self.values(inputs)?;
        let result_type = match output {
            Some(output) => Some(int_type(&mut self.function, u64::from(output.size))?),
            None => None,
        };
        let noted = self.noted(More::Userop(userop));
        let new = NewOp::reading(kinds::CALLOTHER, &values).making(result_type.as_slice());
        let made = self.function.create(new.carrying(noted));
        self.add(made)?;
        match output {
            Some(output) => self.assign(output, self.function.result(made)),
            None => Ok(()),
        }
    }

    /// `LOAD`: what memory holds at an address, put where the output says.
    fn load(&mut self, op: &PcodeOp) -> Result<(), Stop> {
        let output = output(op)?;
        let address = self.value(input(op, 1)?)?;
        let ty = int_type(&mut self.function, u64::from(output.size))?;
        let loaded = self.function.make(kinds::LOAD, &[address], ty);
        self.add(loaded)?;
        self.assign(output, self.function.result(loaded))
    }

    /// `STORE`: a value put into memory at an address.
    fn store_from(&mut self, here: Instruction, op: &PcodeOp) -> Result<(), Stop> {
        if here.calls {
            let pushed = input(op, 2)?;
            if pushed.space == CONST_SPACE && pushed.offset == here.following {
                // The return address a call pushes is the machine's business.
                return Ok(());
            }
        }
        let address = self.value(input(op, 1)?)?;
        let value = self.value(input(op, 2)?)?;
        let made = self.store(address, value);
        self.add(made)
    }

    /// Any other operation: a computation, put where the output says.
    fn computation(&mut self, op: &PcodeOp) -> Result<(), Stop> {
        let output = output(op)?;
        let number = op.opcode.number();
        if !op.opcode.is_computation() || !self.machine.computations.contains(&number) {
            return Err(Stop::NotRepeated(
                "p-code the dialect has no computation for",
            ));
        }
        let inputs = self.values(&op.inputs)?;
        let size = u64::from(output.size);
        let made = compute(&mut self.function, number, &inputs, size)?;
        self.add(made)?;
        self.assign(output, self.function.result(made))
    }

    /// `instruction`: the p-code of one instruction, where control gets.
    fn instruction(&mut self, address: u64, ops: &[PcodeOp], following: u64) -> Result<(), Stop> {
        self.address = address;
        let here = Instruction {
            address,
            count: ops.len() as i128,
            following,
            calls: ops
                .iter()
                .any(|op| matches!(op.opcode.number(), opcode::CALL | opcode::CALLIND)),
        };
        // Operations that an inside branch lands on, or that follow one,
        // start blocks.
        let mut leaders: Vec<i128> = Vec::new();
        for (index, op) in ops.iter().enumerate() {
            if !matches!(op.opcode.number(), opcode::BRANCH | opcode::CBRANCH) {
                continue;
            }
            let target = input(op, 0)?;
            if target.space == CONST_SPACE {
                leaders.push(index as i128 + step(target)?);
            }
            if op.opcode.number() == opcode::CBRANCH {
                leaders.push(index as i128 + 1);
            }
        }

        // An interrupt that is a system call is one operation, not a lookup
        // of a handler and a call of it.
        let mut entered_kernel = false;
        for (index, op) in ops.iter().enumerate() {
            let index = index as i128;
            if index != 0 && leaders.contains(&index) {
                self.enter(here.label(index))?;
            }
            if self.current.is_none() {
                continue;
            }
            match op.opcode.number() {
                opcode::CALLIND if entered_kernel => {}
                opcode::BRANCH => self.branch(here, index, op)?,
                opcode::CBRANCH => self.branch_if(here, index, op)?,
                opcode::BRANCHIND => self.branch_through(op)?,
                opcode::CALL | opcode::CALLIND => self.call_from(op)?,
                opcode::RETURN => self.leave_here()?,
                opcode::CALLOTHER => {
                    if let Some(entered) = self.call_other(op)? {
                        entered_kernel = entered;
                    }
                }
                opcode::UNIMPLEMENTED => self.other(self.machine.unimplemented, &[], None)?,
                opcode::LOAD => self.load(op)?,
                opcode::STORE => self.store_from(here, op)?,
                _ => self.computation(op)?,
            }
        }
        if leaders.contains(&here.count) {
            self.enter((following, 0))?;
        }
        Ok(())
    }

    /// Where control runs off the end of one of the function's blocks, it
    /// goes into the block that starts there, or leaves the function.
    fn run_off(&mut self, stop: u64) -> Result<(), Stop> {
        let next = self.block_at(stop);
        if self.current.is_none() || self.current == next {
            return Ok(());
        }
        let noted = self.noted(More::Nothing);
        let made = match next {
            Some(block) => self.jump(block, noted),
            None => self.leave(noted),
        };
        self.end(made)
    }

    /// `run`: lift the function's blocks, and put the blocks made in order.
    fn run(mut self, entry: u64, spans: &[(u64, u64)]) -> Result<Function, Stop> {
        for (start, _) in spans {
            self.block((*start, 0));
        }
        let mut ops = Vec::new();
        for (span, (start, stop)) in spans.iter().copied().enumerate() {
            self.current = None;
            self.enter((start, 0))?;
            let mut address = start;
            while address < stop {
                let length = self.program.pcode(span, address, &mut ops)?;
                let following = address
                    .checked_add(u64::from(length))
                    .filter(|following| *following > address)
                    .ok_or(Stop::NotRepeated("an instruction that ends nowhere"))?;
                if address != start && self.block_at(address).is_some() {
                    // An instruction further back branched here from inside
                    // itself.
                    self.enter((address, 0))?;
                }
                if self.current.is_some() {
                    self.instruction(address, &ops, following)?;
                }
                address = following;
            }
            self.run_off(stop)?;
        }

        // Blocks nothing filled were jumped to from inside an instruction
        // that ended the function. A return reads nothing and leads nowhere,
        // so it does not show in what order these are made.
        let made: Vec<BlockId> = self.blocks.values().copied().collect();
        for block in &made {
            if self.function[*block].last_op.is_none() {
                let leave = self.leave(CarriedId::NOTHING);
                self.function.add_last(*block, leave);
            }
        }
        let entry = self.block_at(entry).ok_or(Stop::NotRepeated(
            "no code was found at the function's entry",
        ))?;
        let first = self.function.new_block();
        let begin = self.jump(entry, CarriedId::NOTHING);
        self.function.add_last(first, begin);
        self.function.add_block(RegionId::TOP, first);
        for block in made {
            self.function.add_block(RegionId::TOP, block);
        }
        Ok(self.function)
    }
}

/// `lift_function`: the function at `entry` as decoded.
///
/// `spans` are the function's blocks as the program has them, each from its
/// first address to one past its last, in the order of where they start.
pub(crate) fn lift(
    program: &mut dyn Program,
    machine: &Machine,
    entry: u64,
    spans: &[(u64, u64)],
) -> Result<Function, Stop> {
    let lifter = Lifter {
        program,
        machine,
        function: Function::new(Vec::new(), Vec::new()),
        blocks: BTreeMap::new(),
        current: None,
        address: 0,
    };
    lifter.run(entry, spans)
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode;
    use rustc_hash::FxHashMap;

    use super::*;
    use crate::function::testing::text;
    use crate::wire;

    const RAM: u32 = 1;
    const REGISTER: u32 = 2;
    /// The last of the four spaces the language of these tests has.
    const UNIQUE: u32 = 3;
    /// The number the userop at index 0 is written as, and so on upward.
    const NAMED: u32 = 40;
    /// A number the Python's table of computations might hold that is no
    /// computation here.
    const NO_COMPUTATION: u32 = Opcode::MultiEqual.number();

    fn machine() -> Machine {
        Machine {
            ram: RAM,
            spaces: 4,
            pointer_size: 8,
            computations: [opcode::COPY, opcode::INT_ADD, NO_COMPUTATION]
                .into_iter()
                .collect(),
            unimplemented: 7,
        }
    }

    const fn register(offset: u64, size: u32) -> Varnode {
        Varnode {
            space: REGISTER,
            size,
            offset,
        }
    }

    const fn memory(offset: u64, size: u32) -> Varnode {
        Varnode {
            space: RAM,
            size,
            offset,
        }
    }

    const fn number(value: u64, size: u32) -> Varnode {
        Varnode::constant(value, size)
    }

    /// The flag every conditional branch of these tests goes by.
    const FLAG: Varnode = register(0x20, 1);

    fn op(opcode: u32, output: Option<Varnode>, inputs: &[Varnode]) -> PcodeOp {
        PcodeOp {
            opcode: Opcode::from_number(opcode).unwrap(),
            output,
            inputs: inputs.iter().copied().collect(),
        }
    }

    /// `to = from`, the plainest thing an instruction does.
    fn copy(to: Varnode, from: Varnode) -> PcodeOp {
        op(opcode::COPY, Some(to), &[from])
    }

    /// A branch by `step` operations inside its instruction, when the flag is
    /// set.
    fn skip_if(step: i32) -> PcodeOp {
        op(
            opcode::CBRANCH,
            None,
            &[number(u64::from(step as u32), 4), FLAG],
        )
    }

    /// A program of hand-written p-code. An instruction is four bytes long,
    /// but where `lengths` says otherwise.
    #[derive(Default)]
    struct Scripted {
        instructions: FxHashMap<u64, Vec<PcodeOp>>,
        lengths: FxHashMap<u64, u32>,
        callees: FxHashMap<u64, Callee>,
        /// The calls that never come back: where each is, and where it says
        /// itself that it goes.
        never_back: Vec<(u64, Option<u64>)>,
        jumps: FxHashMap<u64, Vec<u64>>,
        /// The system calls: where each is, the index it names and whether
        /// it has an output.
        services: FxHashMap<(u64, u64, bool), Userop>,
        /// Every instruction asked for, with the block it was said to be in.
        decoded: Vec<(usize, u64)>,
    }

    impl Program for Scripted {
        fn pcode(
            &mut self,
            span: usize,
            address: u64,
            ops: &mut Vec<PcodeOp>,
        ) -> Result<u32, Stop> {
            self.decoded.push((span, address));
            let found = self
                .instructions
                .get(&address)
                .ok_or(Stop::NotRepeated("no instruction in this test"))?;
            ops.clone_from(found);
            Ok(self.lengths.get(&address).copied().unwrap_or(4))
        }

        fn callee(&mut self, target: u64) -> Result<Callee, Stop> {
            let stub = self.callees.get(&target).copied();
            Ok(stub.unwrap_or(Callee::Function(target)))
        }

        fn no_return(&mut self, address: u64, direct: Option<u64>) -> Result<bool, Stop> {
            Ok(self.never_back.contains(&(address, direct)))
        }

        fn jumps(&mut self, address: u64) -> Result<Vec<u64>, Stop> {
            Ok(self.jumps.get(&address).cloned().unwrap_or_default())
        }

        fn userop(&mut self, address: u64, index: u64, has_output: bool) -> Result<Userop, Stop> {
            let service = self.services.get(&(address, index, has_output)).cloned();
            Ok(service.unwrap_or(Userop::Named(NAMED + index as u32)))
        }
    }

    fn program(instructions: &[(u64, Vec<PcodeOp>)]) -> Scripted {
        Scripted {
            instructions: instructions.iter().cloned().collect(),
            ..Scripted::default()
        }
    }

    /// The function lifted from a program, read back from how it is written.
    /// Its blocks and values are then numbered in the order they stand in,
    /// whatever order they were made in.
    fn lifted(program: &mut Scripted, entry: u64, spans: &[(u64, u64)]) -> Function {
        let function = lift(program, &machine(), entry, spans).unwrap();
        wire::read(&wire::write_whole(&function).unwrap()).unwrap()
    }

    /// Why a program is not lifted.
    fn refused(program: &mut Scripted, entry: u64, spans: &[(u64, u64)]) -> Stop {
        match lift(program, &machine(), entry, spans) {
            Err(stop) => stop,
            Ok(_) => panic!("the function was lifted"),
        }
    }

    /// Why a program of one instruction at 0x1000 is not lifted.
    fn stopped(ops: Vec<PcodeOp>) -> Stop {
        let mut program = program(&[(0x1000, ops)]);
        refused(&mut program, 0x1000, &[(0x1000, 0x1004)])
    }

    /// How many bits wide each value is, in the order the values stand in.
    fn widths(function: &Function) -> Vec<i32> {
        function
            .blocks_in_order()
            .flat_map(|block| function.ops_of(block))
            .flat_map(|op| function.results(op))
            .map(|value| function.widths[function[value].ty.index()])
            .collect()
    }

    /// The branches that lead to the block at a place, newest first: each as
    /// the place of its operation in the function, and which of its ways.
    fn branches(function: &Function, block: usize) -> Vec<(usize, u32)> {
        let ops: Vec<OpId> = function
            .blocks_in_order()
            .flat_map(|block| function.ops_of(block))
            .collect();
        let place = |op: OpId| ops.iter().position(|other| *other == op).unwrap();
        let block = function.blocks_in_order().nth(block).unwrap();
        function
            .branches_to(block)
            .map(|branch| (place(branch.op), branch.index))
            .collect()
    }

    #[test]
    fn an_instruction_reads_its_inputs_and_writes_its_output() {
        let sum = Varnode {
            space: UNIQUE,
            size: 8,
            offset: 0x80,
        };
        let add = op(opcode::INT_ADD, Some(sum), &[register(8, 8), number(5, 8)]);
        // A constant is cut to the bytes it is said to have.
        let cut = copy(register(0, 4), number(0x1_0000_0007, 4));
        let mut program = program(&[(0x1000, vec![add, cut])]);
        let function = lifted(&mut program, 0x1000, &[(0x1000, 0x1004)]);
        assert_eq!(
            text(&function),
            [
                "^0(): branch() -> ^1",
                "^1(): v0 = read[2:8:8](); v1 = const 5; v2 = INT_ADD(v0, v1); \
                 write[3:80:8](v2); v3 = const 7; v4 = COPY(v3); write[2:0:4](v4); \
                 return[@1000]()",
            ]
        );
        assert_eq!(widths(&function), [64, 64, 64, 32, 32]);
    }

    #[test]
    fn memory_is_read_and_written_through_its_address() {
        let through = register(8, 8);
        let space = number(u64::from(RAM), 4);
        let mut program = program(&[
            (0x1000, vec![copy(memory(0x2000, 4), memory(0x3000, 4))]),
            (
                0x1004,
                vec![
                    op(opcode::LOAD, Some(register(0, 4)), &[space, through]),
                    op(opcode::STORE, None, &[space, through, register(0, 4)]),
                ],
            ),
        ]);
        let function = lifted(&mut program, 0x1000, &[(0x1000, 0x1008)]);
        assert_eq!(
            text(&function),
            [
                "^0(): branch() -> ^1",
                "^1(): v0 = const 12288; v1 = load(v0); v2 = COPY(v1); v3 = const 8192; \
                 store[@1000](v3, v2); v4 = read[2:8:8](); v5 = load(v4); write[2:0:4](v5); \
                 v6 = read[2:8:8](); v7 = read[2:0:4](); store[@1004](v6, v7); \
                 return[@1004]()",
            ]
        );
        // An address is as wide as the machine's pointers, whatever is there.
        assert_eq!(widths(&function), [64, 32, 32, 64, 64, 32, 64, 32]);
    }

    #[test]
    fn an_address_is_cut_to_the_width_of_a_pointer() {
        let narrow = Machine {
            pointer_size: 4,
            ..machine()
        };
        let far = copy(register(0, 1), memory(0x1_0000_2000, 1));
        let mut program = program(&[(0x1000, vec![far])]);
        let function = lift(&mut program, &narrow, 0x1000, &[(0x1000, 0x1004)]).unwrap();
        let function = wire::read(&wire::write_whole(&function).unwrap()).unwrap();
        assert_eq!(
            text(&function)[1],
            "^1(): v0 = const 8192; v1 = load(v0); v2 = COPY(v1); write[2:0:1](v2); \
             return[@1000]()"
        );
        assert_eq!(widths(&function), [32, 8, 8]);
    }

    #[test]
    fn a_jump_goes_to_a_block_of_the_function_or_calls_and_returns() {
        let jump = |to: u64| vec![op(opcode::BRANCH, None, &[memory(to, 8)])];
        let leave = vec![op(opcode::RETURN, None, &[register(0, 8)])];
        let spans = [(0x1000, 0x1004), (0x1004, 0x1008)];

        let mut inside = program(&[(0x1000, jump(0x1004)), (0x1004, leave.clone())]);
        assert_eq!(
            text(&lifted(&mut inside, 0x1000, &spans)),
            [
                "^0(): branch() -> ^1",
                "^1(): branch[@1000]() -> ^2",
                "^2(): return[@1004]()",
            ]
        );

        // Out of the function it is a call, and of where a stub goes on to.
        let mut outside = program(&[(0x1000, jump(0x5000)), (0x1004, leave.clone())]);
        assert_eq!(
            text(&lifted(&mut outside, 0x1000, &spans))[1],
            "^1(): call[->5000 @1000](); return[@1000]()"
        );
        outside.callees.insert(0x5000, Callee::Function(0x6000));
        assert_eq!(
            text(&lifted(&mut outside, 0x1000, &spans))[1],
            "^1(): call[->6000 @1000](); return[@1000]()"
        );
        // A stub that jumps to what a register holds is a call of that.
        let held = Callee::Held(register(0x10, 8));
        outside.callees.insert(0x5000, held);
        assert_eq!(
            text(&lifted(&mut outside, 0x1000, &spans))[1],
            "^1(): v0 = read[2:10:8](); callind[@1000](v0); return[@1000]()"
        );
    }

    #[test]
    fn control_that_runs_off_a_block_goes_into_the_next_or_leaves() {
        let step = |to: u64| vec![copy(register(to, 8), register(0, 8))];
        let mut program = program(&[(0x1000, step(8)), (0x1004, step(16))]);
        let spans = [(0x1000, 0x1004), (0x1004, 0x1008)];
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &spans)),
            [
                "^0(): branch() -> ^1",
                "^1(): v0 = read[2:0:8](); v1 = COPY(v0); write[2:8:8](v1); \
                 branch[@1000]() -> ^2",
                "^2(): v2 = read[2:0:8](); v3 = COPY(v2); write[2:10:8](v3); \
                 return[@1004]()",
            ]
        );
    }

    #[test]
    fn a_branch_inside_an_instruction_cuts_it_into_blocks() {
        // The middle operation goes back to the first while the flag is set,
        // as an instruction that repeats itself does.
        let again = vec![
            copy(register(0, 8), register(8, 8)),
            skip_if(-1),
            copy(register(8, 8), register(0, 8)),
        ];
        let mut program = program(&[(0x1000, again)]);
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &[(0x1000, 0x1004)])),
            [
                "^0(): branch() -> ^1",
                "^1(): v0 = read[2:8:8](); v1 = COPY(v0); write[2:0:8](v1); \
                 v2 = read[2:20:1](); cbranch[@1000](v2) -> ^1 ^2",
                "^2(): v3 = read[2:0:8](); v4 = COPY(v3); write[2:8:8](v4); \
                 return[@1000]()",
            ]
        );
    }

    #[test]
    fn a_branch_to_the_first_operation_starts_no_block_there() {
        // The second instruction of the block goes back to its own first
        // operation while the flag is set. The block control is in goes on
        // through that operation, so no block starts there: the branch leads
        // to a block of that name, which nothing fills.
        let plain = vec![copy(register(0, 8), register(8, 8))];
        let again = vec![
            copy(register(0, 8), register(8, 8)),
            skip_if(-1),
            copy(register(8, 8), register(0, 8)),
        ];
        let mut program = program(&[(0x1000, plain), (0x1004, again)]);
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &[(0x1000, 0x1008)])),
            [
                "^0(): branch() -> ^1",
                "^1(): v0 = read[2:8:8](); v1 = COPY(v0); write[2:0:8](v1); \
                 v2 = read[2:8:8](); v3 = COPY(v2); write[2:0:8](v3); \
                 v4 = read[2:20:1](); cbranch[@1004](v4) -> ^2 ^3",
                "^2(): return()",
                "^3(): v5 = read[2:0:8](); v6 = COPY(v5); write[2:8:8](v6); \
                 return[@1004]()",
            ]
        );
    }

    #[test]
    fn a_branch_past_the_last_operation_goes_to_the_next_instruction() {
        let over = vec![skip_if(2), copy(register(0, 8), register(8, 8))];
        let leave = vec![op(opcode::RETURN, None, &[register(0, 8)])];
        let mut program = program(&[(0x1000, over), (0x1004, leave)]);
        let function = lifted(&mut program, 0x1000, &[(0x1000, 0x1008)]);
        assert_eq!(
            text(&function),
            [
                "^0(): branch() -> ^1",
                "^1(): v0 = read[2:20:1](); cbranch[@1000](v0) -> ^3 ^2",
                "^2(): v1 = read[2:8:8](); v2 = COPY(v1); write[2:0:8](v2); branch() -> ^3",
                "^3(): return[@1004]()",
            ]
        );
        // The branch that was made last comes first: the one that falls in.
        assert_eq!(branches(&function, 3), [(6, 0), (2, 0)]);
        assert_eq!(branches(&function, 2), [(2, 1)]);
    }

    #[test]
    fn a_block_nothing_fills_returns() {
        // A branch to before the instruction's first operation names a block
        // of its own, which stands before the instruction's and stays empty.
        let before = vec![copy(register(0, 8), register(8, 8)), skip_if(-2)];
        let mut program = program(&[(0x1000, before)]);
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &[(0x1000, 0x1004)])),
            [
                "^0(): branch() -> ^2",
                "^1(): return()",
                "^2(): v0 = read[2:8:8](); v1 = COPY(v0); write[2:0:8](v1); \
                 v2 = read[2:20:1](); cbranch[@1000](v2) -> ^1 ^3",
                "^3(): return()",
            ]
        );
    }

    #[test]
    fn a_conditional_jump_goes_to_a_block_or_to_a_call_in_a_block_of_its_own() {
        let jump_if = |to: u64| vec![op(opcode::CBRANCH, None, &[memory(to, 8), FLAG])];
        let leave = vec![op(opcode::RETURN, None, &[register(0, 8)])];

        let mut inside = program(&[
            (0x1000, jump_if(0x1008)),
            (0x1004, leave.clone()),
            (0x1008, leave.clone()),
        ]);
        let spans = [(0x1000, 0x1008), (0x1008, 0x100c)];
        assert_eq!(
            text(&lifted(&mut inside, 0x1000, &spans)),
            [
                "^0(): branch() -> ^1",
                "^1(): v0 = read[2:20:1](); cbranch[@1000](v0) -> ^3 ^2",
                "^2(): return[@1004]()",
                "^3(): return[@1008]()",
            ]
        );

        let mut outside = program(&[(0x1000, jump_if(0x5000)), (0x1004, leave)]);
        assert_eq!(
            text(&lifted(&mut outside, 0x1000, &[(0x1000, 0x1008)])),
            [
                "^0(): branch() -> ^1",
                "^1(): v0 = read[2:20:1](); cbranch[@1000](v0) -> ^2 ^3",
                "^2(): call[->5000 @1000](); return[@1000]()",
                "^3(): return[@1004]()",
            ]
        );
    }

    #[test]
    fn a_computed_jump_goes_to_the_blocks_it_is_known_to_reach() {
        let through = vec![op(opcode::BRANCHIND, None, &[register(0, 8)])];
        let leave = vec![op(opcode::RETURN, None, &[register(0, 8)])];
        let mut program = program(&[(0x1000, through), (0x1004, leave.clone()), (0x1008, leave)]);
        let spans = [(0x1000, 0x1004), (0x1004, 0x1008), (0x1008, 0x100c)];

        // Where nobody knows, it leaves the function.
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &spans))[1],
            "^1(): v0 = read[2:0:8](); callind[@1000](v0); return[@1000]()"
        );
        // The known ways are taken in the order of their addresses, and one
        // that is no block of the function is not taken at all.
        program.jumps.insert(0x1000, vec![0x1008, 0x9000, 0x1004]);
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &spans))[1],
            "^1(): v0 = read[2:0:8](); branchind[->1004,1008 @1000](v0) -> ^2 ^3"
        );
        program.jumps.insert(0x1000, vec![0x9000]);
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &spans))[1],
            "^1(): v0 = read[2:0:8](); callind[@1000](v0); return[@1000]()"
        );
    }

    #[test]
    fn a_call_is_of_an_address_or_of_what_a_register_holds() {
        let stack = register(0x28, 8);
        let space = number(u64::from(RAM), 4);
        let push = |pushed: u64| op(opcode::STORE, None, &[space, stack, number(pushed, 8)]);
        let call = op(opcode::CALL, None, &[memory(0x5000, 8)]);
        let spans = [(0x1000, 0x1004)];

        // The return address a call pushes is not stored, and any other
        // number is.
        let mut program = program(&[(0x1000, vec![push(0x1004), call.clone()])]);
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &spans))[1],
            "^1(): call[->5000 @1000](); return[@1000]()"
        );
        program
            .instructions
            .insert(0x1000, vec![push(0x1008), call]);
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &spans))[1],
            "^1(): v0 = read[2:28:8](); v1 = const 4104; store[@1000](v0, v1); \
             call[->5000 @1000](); return[@1000]()"
        );
        // An instruction that calls nothing stores what it stores.
        program.instructions.insert(0x1000, vec![push(0x1004)]);
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &spans))[1],
            "^1(): v0 = read[2:28:8](); v1 = const 4100; store[@1000](v0, v1); \
             return[@1000]()"
        );

        let through = op(opcode::CALLIND, None, &[register(0, 8)]);
        program
            .instructions
            .insert(0x1000, vec![push(0x1004), through]);
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &spans))[1],
            "^1(): v0 = read[2:0:8](); callind[@1000](v0); return[@1000]()"
        );
    }

    #[test]
    fn nothing_follows_a_call_that_never_comes_back() {
        let call = op(opcode::CALL, None, &[memory(0x5000, 8)]);
        let through = op(opcode::CALLIND, None, &[register(0, 8)]);
        let after = copy(register(8, 8), register(0, 8));
        let direct = vec![call, after.clone()];
        let computed = vec![through, after.clone()];
        let spans = [(0x1000, 0x1008)];
        let returns = "^1(): call[->5000 @1000](); v0 = read[2:0:8](); v1 = COPY(v0); \
                       write[2:8:8](v1); v2 = read[2:0:8](); v3 = COPY(v2); write[2:8:8](v3); \
                       return[@1004]()";

        let mut program = program(&[(0x1000, direct), (0x1004, vec![after])]);
        assert_eq!(text(&lifted(&mut program, 0x1000, &spans))[1], returns);
        // A call that says where it goes is asked about with that address.
        program.never_back = vec![(0x1000, None), (0x1004, Some(0x5000))];
        assert_eq!(text(&lifted(&mut program, 0x1000, &spans))[1], returns);
        program.never_back = vec![(0x1000, Some(0x5000))];
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &spans))[1],
            "^1(): call[->5000 @1000](); return[@1000]()"
        );
        // The instruction after it is still asked for, and not lifted.
        assert_eq!(
            program.decoded[program.decoded.len() - 2..],
            [(0, 0x1000), (0, 0x1004)]
        );

        program.instructions.insert(0x1000, computed);
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &spans))[1]
                .matches("COPY")
                .count(),
            2,
            "a computed call is asked about with no address"
        );
        program.never_back = vec![(0x1000, None)];
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &spans))[1],
            "^1(): v0 = read[2:0:8](); callind[@1000](v0); return[@1000]()"
        );
    }

    #[test]
    fn what_the_processor_does_besides_is_named() {
        let inputs = [number(3, 4), register(8, 8), number(9, 1)];
        let spans = [(0x1000, 0x1004)];
        let mut program = program(&[(
            0x1000,
            vec![
                op(opcode::CALLOTHER, Some(register(0, 4)), &inputs),
                op(opcode::CALLOTHER, None, &inputs),
                op(opcode::UNIMPLEMENTED, None, &[]),
            ],
        )]);
        let function = lifted(&mut program, 0x1000, &spans);
        assert_eq!(
            text(&function)[1],
            "^1(): v0 = read[2:8:8](); v1 = const 9; v2 = callother[#43 @1000](v0, v1); \
             write[2:0:4](v2); v3 = read[2:8:8](); v4 = const 9; \
             callother[#43 @1000](v3, v4); callother[#7 @1000](); return[@1000]()"
        );
        assert_eq!(widths(&function), [64, 8, 32, 64, 8]);
    }

    #[test]
    fn a_system_call_is_a_call_of_the_service_with_its_arguments() {
        let handler = register(0x100, 8);
        let service = Userop::Service {
            label: 77,
            taken: vec![register(0x38, 8), register(0x30, 4)],
            result: register(0, 2),
        };
        let enter = |output: Option<Varnode>| {
            vec![
                op(opcode::CALLOTHER, output, &[number(3, 4), register(8, 8)]),
                op(opcode::CALLIND, None, &[handler]),
                copy(register(8, 8), register(0, 8)),
            ]
        };
        let spans = [(0x1000, 0x1004)];
        let after = "v3 = read[2:0:8](); v4 = COPY(v3); write[2:8:8](v4); return[@1000]()";

        // With an output, the kernel was entered: the call of the handler
        // that follows is the same thing said again.
        let mut program = program(&[(0x1000, enter(Some(handler)))]);
        program.services.insert((0x1000, 3, true), service.clone());
        let function = lifted(&mut program, 0x1000, &spans);
        assert_eq!(
            text(&function)[1],
            format!(
                "^1(): v0 = read[2:38:8](); v1 = read[2:30:4](); \
                 v2 = callother[#77 @1000](v0, v1); write[2:0:2](v2); {after}"
            )
        );
        assert_eq!(widths(&function), [64, 32, 16, 64, 64]);

        // With none, what follows is lifted as it stands.
        program.instructions.insert(0x1000, enter(None));
        program.services.insert((0x1000, 3, false), service);
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &spans))[1],
            "^1(): v0 = read[2:38:8](); v1 = read[2:30:4](); \
             v2 = callother[#77 @1000](v0, v1); write[2:0:2](v2); v3 = read[2:100:8](); \
             callind[@1000](v3); v4 = read[2:0:8](); v5 = COPY(v4); write[2:8:8](v5); \
             return[@1000]()"
        );
    }

    #[test]
    fn the_blocks_stand_in_the_order_of_their_addresses_after_one_that_enters() {
        let back = vec![op(opcode::BRANCH, None, &[memory(0x2000, 8)])];
        let leave = vec![op(opcode::RETURN, None, &[register(0, 8)])];
        let mut program = program(&[(0x1000, leave), (0x2000, back)]);
        program.lengths.insert(0x2000, 2);
        let spans = [(0x1000, 0x1004), (0x2000, 0x2002)];
        let function = lifted(&mut program, 0x2000, &spans);
        assert_eq!(
            text(&function),
            [
                "^0(): branch() -> ^2",
                "^1(): return[@1000]()",
                "^2(): branch[@2000]() -> ^2",
            ]
        );
        // The branch that enters the function is made last of all.
        assert_eq!(branches(&function, 2), [(0, 0), (2, 0)]);
        assert_eq!(program.decoded, [(0, 0x1000), (1, 0x2000)]);
    }

    #[test]
    fn what_the_python_would_fail_on_is_left_to_it() {
        let out = Some(register(0, 8));
        let space = number(u64::from(RAM), 4);
        let nowhere = Varnode {
            space: UNIQUE + 1,
            size: 8,
            offset: 0,
        };
        let few = "p-code with fewer inputs than its operation takes";
        let cases = [
            (
                "a branch by a number of no bytes",
                op(opcode::BRANCH, None, &[number(1, 0)]),
            ),
            (few, op(opcode::BRANCH, None, &[])),
            (few, op(opcode::CBRANCH, None, &[number(1, 4)])),
            (few, op(opcode::LOAD, out, &[space])),
            (few, op(opcode::STORE, None, &[space, register(8, 8)])),
            (
                "p-code with no output where its operation makes a value",
                op(opcode::LOAD, None, &[space, register(8, 8)]),
            ),
            (
                "p-code with no output where its operation makes a value",
                op(opcode::COPY, None, &[register(8, 8)]),
            ),
            (
                "a varnode in a space the language has not",
                copy(register(0, 8), nowhere),
            ),
            (
                "a varnode in a space the language has not",
                copy(nowhere, register(0, 8)),
            ),
            (
                "p-code the dialect has no computation for",
                op(opcode::INT_SUB, out, &[register(8, 8), register(8, 8)]),
            ),
            (
                "p-code the dialect has no computation for",
                op(NO_COMPUTATION, out, &[register(8, 8)]),
            ),
            (
                "a value of no bytes, or of too many",
                copy(register(0, 8), register(8, 0)),
            ),
            (
                "a constant wider than a number holds",
                copy(register(0, 8), number(1, 65)),
            ),
        ];
        for (why, one) in cases {
            assert_eq!(
                stopped(vec![one.clone()]),
                Stop::NotRepeated(why),
                "{one:?}"
            );
        }
    }

    #[test]
    fn a_function_that_is_not_laid_out_as_one_is_left_to_the_python() {
        let leave = vec![op(opcode::RETURN, None, &[register(0, 8)])];

        let mut plain = program(&[(0x1000, leave.clone())]);
        assert_eq!(
            refused(&mut plain, 0x3000, &[(0x1000, 0x1004)]),
            Stop::NotRepeated("no code was found at the function's entry")
        );
        assert_eq!(
            refused(&mut plain, 0x1000, &[]),
            Stop::NotRepeated("no code was found at the function's entry")
        );
        // What the program cannot give stops the lifting as it is.
        assert_eq!(
            refused(&mut plain, 0x1000, &[(0x1000, 0x1008)]),
            Stop::NotRepeated("no instruction in this test")
        );

        let ends_nowhere = Stop::NotRepeated("an instruction that ends nowhere");
        plain.lengths.insert(0x1000, 0);
        assert_eq!(
            refused(&mut plain, 0x1000, &[(0x1000, 0x1004)]),
            ends_nowhere
        );
        let top = u64::MAX - 1;
        let mut last = program(&[(top, leave.clone())]);
        assert_eq!(refused(&mut last, top, &[(top, u64::MAX)]), ends_nowhere);

        // Two blocks that overlap have an instruction lifted twice, and the
        // block of its call out of the function would be made twice.
        let out = vec![op(opcode::CBRANCH, None, &[memory(0x5000, 8), FLAG])];
        let step = vec![copy(register(0, 8), register(8, 8))];
        let mut overlap = program(&[(0x1000, step.clone()), (0x1002, step), (0x1004, out)]);
        overlap.lengths.insert(0x1002, 2);
        assert_eq!(
            refused(&mut overlap, 0x1000, &[(0x1000, 0x1008), (0x1002, 0x1008)]),
            Stop::NotRepeated("an instruction is lifted twice")
        );
    }
}

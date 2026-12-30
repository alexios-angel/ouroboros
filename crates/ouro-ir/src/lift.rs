//! One function of a program as decoded.
//!
//! What the function does is read from its p-code first: [`crate::flow`].
//! Nothing is simplified here: every input is a `pcode.read` and every output
//! a `pcode.write`.
//!
//! Two kinds of operation meet here and share names. `Opcode::Call` is the
//! p-code operation as an instruction's specification wrote it, and
//! `Pcode::Call` is the `pcode.call` it is lifted to.

use ouro_sleigh::pcode::{PcodeOp, Varnode};

use crate::Stop;
use crate::attribute::Name;
use crate::flow::{Flow, Spot, Step};
use crate::function::{BlockId, Function, NewOp, OpId, Operands, RegionId, TypeId, ValueId};
use crate::kinds::{Does, Pcode};
use crate::make::{constant_of, int_type, read_of, write_of};
use crate::place::Place;
use ouro_core::number::Number;

/// What lifting is told of the language and of the program's settings.
#[derive(Clone, Debug)]
pub struct Machine {
    /// The space memory is in: the language's default space.
    pub ram: u32,
    /// How many address spaces the language has.
    pub spaces: u32,
    /// How many bytes wide an address is.
    pub pointer_size: u32,
}

/// Where a call of an address really goes.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Callee {
    /// To the function at this address.
    Function(u64),
    /// To whatever this register holds: the address called is a stub that
    /// jumps there.
    Held(Varnode),
}

/// What a `CALLOTHER` stands for.
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Userop {
    /// What the language declares under this name.
    Named(Name),
    /// A raw system call, lifted as a call of the service by name.
    Service {
        /// The service's name.
        label: Name,
        /// The registers its arguments are in.
        taken: Vec<Varnode>,
        /// The register its result comes back in.
        result: Varnode,
    },
}

/// What lifting asks of the program.
pub trait Program {
    /// Put the p-code of the instruction at `address` into `ops`, in place of
    /// what is there, and give the instruction's length. `span` says which of
    /// the function's blocks the address is in.
    ///
    /// # Errors
    ///
    /// When there is no instruction at the address.
    fn pcode(&mut self, span: usize, address: u64, ops: &mut Vec<PcodeOp>) -> Result<u32, Stop>;

    /// Where a call of `target` really goes.
    ///
    /// # Errors
    ///
    /// When whoever is asked fails, or answers what this crate does not hold.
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

/// The function of a flow as decoded.
pub(crate) fn decoded(flow: &Flow) -> Result<Function, Stop> {
    let mut making = Making {
        flow,
        function: Function::new(Vec::new()),
        registers: ByName(&flow.places),
    };
    for _ in &flow.order {
        making.function.new_block();
    }
    for step in &flow.steps {
        making.step(step, true)?;
    }
    for block in &flow.order {
        making.function.add_block(RegionId::TOP, *block);
    }
    Ok(making.function)
}

/// Where in a function a place is read or written: last in a block, and the
/// place by its number in [`Flow::places`].
#[derive(Clone, Copy)]
pub(crate) struct At {
    pub block: BlockId,
    pub place: u32,
}

/// How a function that is being made gets at registers, temporaries and
/// numbers.
pub(crate) trait Registers {
    /// What a place holds.
    fn read(&mut self, function: &mut Function, at: At) -> Result<ValueId, Stop>;

    /// Have a place hold a value from now on.
    fn write(&mut self, function: &mut Function, at: At, value: ValueId) -> Result<(), Stop>;

    /// A number of so many bytes, for what comes last in a block.
    fn number(
        &mut self,
        function: &mut Function,
        block: BlockId,
        number: (u64, u32),
    ) -> Result<ValueId, Stop>;
}

/// As decoded, each read and write of a place is an operation that names it.
struct ByName<'a>(&'a [Place]);

impl Registers for ByName<'_> {
    fn read(&mut self, function: &mut Function, at: At) -> Result<ValueId, Stop> {
        let read = read_of(function, self.0[at.place as usize])?;
        function.add_last(at.block, read);
        Ok(function.result(read))
    }

    fn write(&mut self, function: &mut Function, at: At, value: ValueId) -> Result<(), Stop> {
        let write = write_of(function, self.0[at.place as usize], value);
        function.add_last(at.block, write);
        Ok(())
    }

    fn number(
        &mut self,
        function: &mut Function,
        block: BlockId,
        (number, size): (u64, u32),
    ) -> Result<ValueId, Stop> {
        let made = constant_of(function, Number::from(number), size)?;
        function.add_last(block, made);
        Ok(function.result(made))
    }
}

/// A function while it is made from what its p-code says, a step after the
/// other. What a step comes to is put last in its block.
pub(crate) struct Making<'a, R> {
    pub flow: &'a Flow,
    pub function: Function,
    pub registers: R,
}

impl<R: Registers> Making<'_, R> {
    /// Add what a step comes to: what it reads, its operation, and with
    /// `keep` what puts its output where it goes.
    pub(crate) fn step(&mut self, step: &Step, keep: bool) -> Result<(), Stop> {
        let inputs = self.inputs(step)?;
        let made = self.operation(step, &inputs)?;
        self.function.add_last(step.block, made);
        match step.output.filter(|_| keep) {
            Some(output) => self.assign(step, output, self.function.result(made)),
            None => Ok(()),
        }
    }

    /// What a place holds.
    pub(crate) fn read(&mut self, at: At) -> Result<ValueId, Stop> {
        self.registers.read(&mut self.function, at)
    }

    /// Have a place hold a value from now on.
    pub(crate) fn write(&mut self, at: At, value: ValueId) -> Result<(), Stop> {
        self.registers.write(&mut self.function, at, value)
    }

    /// The values a step's inputs are.
    pub(crate) fn inputs(&mut self, step: &Step) -> Result<Operands, Stop> {
        let inputs = self.flow.inputs(step).iter();
        inputs.map(|spot| self.value(step.block, *spot)).collect()
    }

    /// The operation of a step that reads `inputs`, in no block yet.
    fn operation(&mut self, step: &Step, inputs: &[ValueId]) -> Result<OpId, Stop> {
        let ty = step.output.map(|output| self.type_of(output)).transpose()?;
        let kind = step.does.decoded();
        // Where a computation or a load came from is not kept.
        let at = step
            .at
            .filter(|_| kind.does() != Does::Computes && kind != Pcode::Load);
        Ok(self.function.create(
            NewOp::reading(kind, inputs)
                .making(ty.as_slice())
                .leading_to(step.does.leads_to())
                .from(at),
        ))
    }

    /// The type of what is put somewhere.
    fn type_of(&mut self, spot: Spot) -> Result<TypeId, Stop> {
        int_type(&mut self.function, u64::from(self.flow.size_of(spot)))
    }

    /// A number of so many bytes, for what comes last in a block.
    fn number(&mut self, block: BlockId, number: (u64, u32)) -> Result<ValueId, Stop> {
        self.registers.number(&mut self.function, block, number)
    }

    /// What is in a spot.
    fn value(&mut self, block: BlockId, spot: Spot) -> Result<ValueId, Stop> {
        match spot {
            Spot::Number(number, size) => self.number(block, (number, size)),
            Spot::Memory(address, _) => {
                let address = self.number(block, (address, self.flow.pointer_size))?;
                let ty = self.type_of(spot)?;
                let load = self.function.make(Pcode::Load, &[address], ty);
                self.function.add_last(block, load);
                Ok(self.function.result(load))
            }
            Spot::Place(place) => self.read(At { block, place }),
        }
    }

    /// Put what a step made into its output.
    fn assign(&mut self, step: &Step, output: Spot, value: ValueId) -> Result<(), Stop> {
        let block = step.block;
        match output {
            Spot::Memory(address, _) => {
                let address = self.number(block, (address, self.flow.pointer_size))?;
                let reads = [address, value];
                let store = NewOp::reading(Pcode::Store, &reads).from(step.at);
                let store = self.function.create(store);
                self.function.add_last(block, store);
                Ok(())
            }
            Spot::Place(place) => self.write(At { block, place }, value),
            Spot::Number(..) => Err(Stop::NotRepeated("a number is written to")),
        }
    }
}

/// Programs of hand-written p-code, for tests.
#[cfg(test)]
pub(crate) mod testing {
    use ouro_core::Opcode;
    use rustc_hash::FxHashMap;

    use super::*;

    pub(crate) const RAM: u32 = 1;
    pub(crate) const REGISTER: u32 = 2;
    /// The last of the four spaces the language of these tests has.
    pub(crate) const UNIQUE: u32 = 3;
    pub(crate) fn machine() -> Machine {
        Machine {
            ram: RAM,
            spaces: 4,
            pointer_size: 8,
        }
    }

    pub(crate) const fn register(offset: u64, size: u32) -> Varnode {
        Varnode {
            space: REGISTER,
            size,
            offset,
        }
    }

    pub(crate) const fn memory(offset: u64, size: u32) -> Varnode {
        Varnode {
            space: RAM,
            size,
            offset,
        }
    }

    pub(crate) const fn number(value: u64, size: u32) -> Varnode {
        Varnode::constant(value, size)
    }

    /// The flag every conditional branch of these tests goes by.
    pub(crate) const FLAG: Varnode = register(0x20, 1);

    pub(crate) fn op(opcode: Opcode, output: Option<Varnode>, inputs: &[Varnode]) -> PcodeOp {
        PcodeOp {
            opcode,
            output,
            inputs: inputs.iter().copied().collect(),
        }
    }

    /// `to = from`, the plainest thing an instruction does.
    pub(crate) fn copy(to: Varnode, from: Varnode) -> PcodeOp {
        op(Opcode::Copy, Some(to), &[from])
    }

    /// A branch by `step` operations inside its instruction, when the flag is
    /// set.
    pub(crate) fn skip_if(step: i32) -> PcodeOp {
        op(
            Opcode::CBranch,
            None,
            &[number(u64::from(step as u32), 4), FLAG],
        )
    }

    /// A program of hand-written p-code. An instruction is four bytes long,
    /// but where `lengths` says otherwise.
    #[derive(Default)]
    pub(crate) struct Scripted {
        pub instructions: FxHashMap<u64, Vec<PcodeOp>>,
        pub lengths: FxHashMap<u64, u32>,
        pub callees: FxHashMap<u64, Callee>,
        /// The calls that never come back: where each is, and where it says
        /// itself that it goes.
        pub never_back: Vec<(u64, Option<u64>)>,
        pub jumps: FxHashMap<u64, Vec<u64>>,
        /// The system calls: where each is, the index it names and whether
        /// it has an output.
        pub services: FxHashMap<(u64, u64, bool), Userop>,
        /// Every instruction asked for, with the block it was said to be in.
        pub decoded: Vec<(usize, u64)>,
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
            let named = || Userop::Named(format!("userop{index}").into());
            Ok(service.unwrap_or_else(named))
        }
    }

    pub(crate) fn program(instructions: &[(u64, Vec<PcodeOp>)]) -> Scripted {
        Scripted {
            instructions: instructions.iter().cloned().collect(),
            ..Scripted::default()
        }
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode;

    use super::testing::*;
    use super::*;
    use crate::function::testing::text;
    use crate::{flow, wire};

    /// The function at an address of a program as decoded.
    fn lift(program: &mut Scripted, entry: u64, spans: &[(u64, u64)]) -> Result<Function, Stop> {
        let flow = flow::of(program, &machine(), (entry, spans))?;
        decoded(&flow)
    }

    /// The function lifted from a program, read back from how it is written.
    /// Its blocks and values are then numbered in the order they stand in,
    /// whatever order they were made in.
    fn lifted(program: &mut Scripted, entry: u64, spans: &[(u64, u64)]) -> Function {
        let function = lift(program, entry, spans).unwrap();
        wire::read(&wire::write_whole(&function).unwrap()).unwrap()
    }

    /// Why a program is not lifted.
    fn refused(program: &mut Scripted, entry: u64, spans: &[(u64, u64)]) -> Stop {
        match lift(program, entry, spans) {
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
        let add = op(Opcode::IntAdd, Some(sum), &[register(8, 8), number(5, 8)]);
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
                    op(Opcode::Load, Some(register(0, 4)), &[space, through]),
                    op(Opcode::Store, None, &[space, through, register(0, 4)]),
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
        let flow = flow::of(&mut program, &narrow, (0x1000, &[(0x1000, 0x1004)])).unwrap();
        let function = decoded(&flow).unwrap();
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
        let jump = |to: u64| vec![op(Opcode::Branch, None, &[memory(to, 8)])];
        let leave = vec![op(Opcode::Return, None, &[register(0, 8)])];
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
        let leave = vec![op(Opcode::Return, None, &[register(0, 8)])];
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
        let jump_if = |to: u64| vec![op(Opcode::CBranch, None, &[memory(to, 8), FLAG])];
        let leave = vec![op(Opcode::Return, None, &[register(0, 8)])];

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
        let through = vec![op(Opcode::BranchInd, None, &[register(0, 8)])];
        let leave = vec![op(Opcode::Return, None, &[register(0, 8)])];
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
        let push = |pushed: u64| op(Opcode::Store, None, &[space, stack, number(pushed, 8)]);
        let call = op(Opcode::Call, None, &[memory(0x5000, 8)]);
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

        let through = op(Opcode::CallInd, None, &[register(0, 8)]);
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
        let call = op(Opcode::Call, None, &[memory(0x5000, 8)]);
        let through = op(Opcode::CallInd, None, &[register(0, 8)]);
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
                op(Opcode::CallOther, Some(register(0, 4)), &inputs),
                op(Opcode::CallOther, None, &inputs),
                op(Opcode::Unimplemented, None, &[]),
            ],
        )]);
        let function = lifted(&mut program, 0x1000, &spans);
        assert_eq!(
            text(&function)[1],
            "^1(): v0 = read[2:8:8](); v1 = const 9; v2 = callother[#userop3 @1000](v0, v1); \
             write[2:0:4](v2); v3 = read[2:8:8](); v4 = const 9; \
             callother[#userop3 @1000](v3, v4); callother[#unimplemented @1000](); return[@1000]()"
        );
        assert_eq!(widths(&function), [64, 8, 32, 64, 8]);
    }

    #[test]
    fn a_system_call_is_a_call_of_the_service_with_its_arguments() {
        let handler = register(0x100, 8);
        let service = Userop::Service {
            label: "write".into(),
            taken: vec![register(0x38, 8), register(0x30, 4)],
            result: register(0, 2),
        };
        let enter = |output: Option<Varnode>| {
            vec![
                op(Opcode::CallOther, output, &[number(3, 4), register(8, 8)]),
                op(Opcode::CallInd, None, &[handler]),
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
                 v2 = callother[#write @1000](v0, v1); write[2:0:2](v2); {after}"
            )
        );
        assert_eq!(widths(&function), [64, 32, 16, 64, 64]);

        // With none, what follows is lifted as it stands.
        program.instructions.insert(0x1000, enter(None));
        program.services.insert((0x1000, 3, false), service);
        assert_eq!(
            text(&lifted(&mut program, 0x1000, &spans))[1],
            "^1(): v0 = read[2:38:8](); v1 = read[2:30:4](); \
             v2 = callother[#write @1000](v0, v1); write[2:0:2](v2); v3 = read[2:100:8](); \
             callind[@1000](v3); v4 = read[2:0:8](); v5 = COPY(v4); write[2:8:8](v5); \
             return[@1000]()"
        );
    }

    #[test]
    fn the_blocks_stand_in_the_order_of_their_addresses_after_one_that_enters() {
        let back = vec![op(Opcode::Branch, None, &[memory(0x2000, 8)])];
        let leave = vec![op(Opcode::Return, None, &[register(0, 8)])];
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
    fn a_constant_may_be_wider_than_the_longest_number() {
        let mut program = program(&[(
            0x1000,
            vec![
                copy(register(0, 65), number(u64::MAX, 65)),
                op(Opcode::Return, None, &[number(0, 8)]),
            ],
        )]);
        let function = lifted(&mut program, 0x1000, &[(0x1000, 0x1004)]);
        assert_eq!(
            text(&function),
            [
                "^0(): branch() -> ^1",
                "^1(): v0 = const 18446744073709551615; v1 = COPY(v0); \
                 write[2:0:65](v1); return[@1000]()",
            ]
        );
        assert_eq!(widths(&function), [520, 520]);
    }

    /// Hold that an instruction with this one operation is refused, and why.
    fn refuses(cases: &[(&'static str, PcodeOp)]) {
        for (why, one) in cases {
            let stop = stopped(vec![one.clone()]);
            assert_eq!(stop, Stop::NotRepeated(why), "{one:?}");
        }
    }

    #[test]
    fn an_operation_without_all_its_parts_is_refused() {
        let out = Some(register(0, 8));
        let space = number(u64::from(RAM), 4);
        let few = "p-code with fewer inputs than its operation takes";
        refuses(&[
            (
                "a branch by a number of no bytes",
                op(Opcode::Branch, None, &[number(1, 0)]),
            ),
            (few, op(Opcode::Branch, None, &[])),
            (few, op(Opcode::CBranch, None, &[number(1, 4)])),
            (few, op(Opcode::Load, out, &[space])),
            (few, op(Opcode::Store, None, &[space, register(8, 8)])),
            (
                "p-code with no output where its operation makes a value",
                op(Opcode::Load, None, &[space, register(8, 8)]),
            ),
            (
                "p-code with no output where its operation makes a value",
                op(Opcode::Copy, None, &[register(8, 8)]),
            ),
        ]);
    }

    #[test]
    fn an_operation_on_what_the_language_has_not_is_refused() {
        let out = Some(register(0, 8));
        let nowhere = Varnode {
            space: UNIQUE + 1,
            size: 8,
            offset: 0,
        };
        refuses(&[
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
                op(Opcode::MultiEqual, out, &[register(8, 8), register(8, 8)]),
            ),
            (
                "p-code the dialect has no computation for",
                op(Opcode::Indirect, out, &[register(8, 8)]),
            ),
            (
                "a value of no bytes, or of too many",
                copy(register(0, 8), register(8, 0)),
            ),
        ]);
    }

    #[test]
    fn a_function_that_is_not_laid_out_as_one_is_refused() {
        let leave = vec![op(Opcode::Return, None, &[register(0, 8)])];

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
    }

    #[test]
    fn blocks_that_overlap_share_the_jump_out_of_the_function() {
        let out = vec![op(Opcode::CBranch, None, &[memory(0x5000, 8), FLAG])];
        let step = vec![copy(register(0, 8), register(8, 8))];
        let mut overlap = program(&[(0x1000, step.clone()), (0x1002, step), (0x1004, out)]);
        overlap.lengths.insert(0x1002, 2);
        let spans = [(0x1000, 0x1008), (0x1002, 0x1008)];
        let lifted = lift(&mut overlap, 0x1000, &spans).unwrap();
        let ops = lifted.ops_in_order();
        let calls = ops.iter().filter(|op| lifted[**op].kind.is_call());
        assert_eq!(calls.count(), 1);
        let split = ops.iter().filter(|op| lifted[**op].successors.len() == 2);
        let taken: Vec<BlockId> = split.map(|op| lifted[*op].successors[0]).collect();
        assert_eq!(taken.len(), 2);
        assert_eq!(taken[0], taken[1]);
    }
}

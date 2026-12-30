//! The instructions of one function, found by following where control can go.

use ouro_core::Opcode;
use ouro_core::number::{Number, signed};
use ouro_ir::Place;
use ouro_sleigh::decoder::decode;
use ouro_sleigh::pcode::{CONST_SPACE, Inputs, PcodeOp, Varnode};
use rustc_hash::FxHashMap;

use crate::flow::Flow;
use crate::ground::{Ground, Job};

/// How many bytes the decoder is shown: more than the longest instruction of
/// any processor has.
const WINDOW: usize = 32;

/// One instruction of a function.
#[derive(Clone, Copy, Debug)]
pub(crate) struct Row {
    pub address: u64,
    pub length: u32,
    /// Where its p-code starts and ends among that of the function.
    from: u32,
    to: u32,
    /// Whether the instruction after it can run next.
    pub falls: bool,
    /// Whether it jumps, so that a block ends with it.
    pub jumps: bool,
}

impl Row {
    /// The address after it.
    pub const fn end(&self) -> u64 {
        self.address + self.length as u64
    }
}

/// The instructions of one function and how they follow one another.
#[derive(Default)]
pub(crate) struct Body {
    /// Its instructions, the lowest address first.
    pub rows: Vec<Row>,
    /// Its blocks, each from its first address to the one after its last.
    pub spans: Vec<(u64, u64)>,
    /// The functions it calls or jumps to, in the order they were met.
    pub calls: Vec<u64>,
    /// Its jumps to an address that is worked out.
    pub computed: Vec<u64>,
    /// Those of them of which nobody knows where they go.
    pub open: Vec<u64>,
    /// The places in memory that such jumps, and calls of the same kind, take
    /// their address from.
    pub slots: Vec<u64>,
    /// Whether an instruction of it goes back to who called it.
    returns: bool,
    /// The p-code of all instructions.
    ops: Vec<PcodeOp>,
    /// Where each instruction is among `rows`, by its address.
    at: FxHashMap<u64, u32>,
    leaders: Vec<u64>,
    work: Vec<u64>,
    /// The p-code of the instruction at hand.
    fresh: Vec<PcodeOp>,
}

impl Body {
    /// Follow a function from its first instruction. What was here before is
    /// forgotten.
    pub fn follow(&mut self, job: Job<'_>) {
        self.clear();
        self.leaders.push(job.entry);
        self.work.push(job.entry);
        self.walk(job);
    }

    /// Follow it on, now that `job` tells more of where its jumps go.
    pub fn go_on(&mut self, job: Job<'_>) {
        self.open.retain(|jump| !job.jumps.contains_key(jump));
        for target in job.jumps.values().flatten() {
            Walk { job }.jump(*target, self);
        }
        self.walk(job);
    }

    fn walk(&mut self, job: Job<'_>) {
        while let Some(address) = self.work.pop() {
            Walk { job }.run_from(address, self);
        }
        self.settle();
    }

    /// Whether it can come back to who called it. Nobody knows what is where a
    /// jump goes that is not understood, so it can come back from there.
    pub fn comes_back(&self) -> bool {
        self.returns || !self.open.is_empty()
    }

    fn clear(&mut self) {
        self.rows.clear();
        self.spans.clear();
        self.calls.clear();
        self.computed.clear();
        self.open.clear();
        self.slots.clear();
        self.ops.clear();
        self.at.clear();
        self.leaders.clear();
        self.returns = false;
    }

    /// Put the instructions in order and cut them into blocks.
    fn settle(&mut self) {
        self.spans.clear();
        self.rows.sort_unstable_by_key(|row| row.address);
        // Where a jump goes into the middle of an instruction, that one and the
        // next in order overlap. It goes on to an instruction further down.
        let pairs = self.rows.windows(2);
        let over = pairs.filter(|pair| pair[0].falls && pair[0].end() > pair[1].address);
        self.leaders.extend(over.map(|pair| pair[0].end()));
        for (index, row) in self.rows.iter().enumerate() {
            self.at.insert(row.address, index as u32);
        }
        self.leaders.sort_unstable();
        self.leaders.dedup();
        let mut start = 0;
        for index in 1..=self.rows.len() {
            if self.is_cut(index) {
                let last = &self.rows[index - 1];
                self.spans.push((self.rows[start].address, last.end()));
                start = index;
            }
        }
    }

    /// Whether a block ends before the instruction of this index.
    fn is_cut(&self, index: usize) -> bool {
        let before = &self.rows[index - 1];
        let Some(row) = self.rows.get(index) else {
            return true;
        };
        let is_led_to = || self.leaders.binary_search(&row.address).is_ok();
        before.jumps || !before.falls || before.end() != row.address || is_led_to()
    }

    /// The p-code of an instruction.
    pub fn ops_of(&self, row: &Row) -> &[PcodeOp] {
        &self.ops[row.from as usize..row.to as usize]
    }

    /// Where the instruction at an address is among the rows.
    pub fn index_of(&self, address: u64) -> Option<usize> {
        self.at.get(&address).map(|index| *index as usize)
    }

    /// The addresses in the program that its instructions name, each once.
    pub fn names(&self, ground: &Ground<'_>) -> Vec<u64> {
        let ram = ground.target.machine.ram;
        let is_address = |held: &&Varnode| {
            // A number of one or two bytes is no address.
            held.space == ram || held.space == CONST_SPACE && held.size > 2
        };
        let held = self.ops.iter().flat_map(|op| &op.inputs);
        let named = held.filter(is_address).map(|held| held.offset);
        let named = named.filter(|address| ground.program.segment_at(*address).is_some());
        let mut names: Vec<u64> = named.collect();
        names.sort_unstable();
        names.dedup();
        names
    }

    /// How far below where it was on entry the first block puts the stack
    /// pointer: a number below zero.
    pub fn depth(&self, pointer: Place) -> i64 {
        let Some((_, stop)) = self.spans.first() else {
            return 0;
        };
        let first = self.rows.iter().take_while(|row| row.address < *stop);
        let ops = first.flat_map(|row| self.ops_of(row));
        ops.filter_map(|op| moved(op, pointer)).sum()
    }
}

/// How far an operation moves the stack pointer, if it moves it by a constant.
fn moved(op: &PcodeOp, pointer: Place) -> Option<i64> {
    let is_pointer = |held: &Varnode| {
        (held.space, held.offset, held.size) == (pointer.space, pointer.offset, pointer.size)
    };
    let [from, by] = op.inputs[..] else {
        return None;
    };
    if by.space != CONST_SPACE || !is_pointer(&from) || !op.output.as_ref().is_some_and(is_pointer)
    {
        return None;
    }
    let by = signed(Number::from(by.offset), by.size)?;
    match op.opcode {
        Opcode::IntAdd => Some(by),
        Opcode::IntSub => Some(-by),
        _ => None,
    }
}

/// The walk over one function.
struct Walk<'a> {
    job: Job<'a>,
}

impl Walk<'_> {
    /// Follow a straight run of instructions as far as it goes.
    fn run_from(&self, mut address: u64, body: &mut Body) {
        while !body.at.contains_key(&address) {
            let Some(row) = self.take(address, body) else {
                // There is no instruction. The function may do anything there.
                body.returns = true;
                break;
            };
            address = row.end();
            if !row.falls {
                break;
            }
            if self.is_other_function(address) {
                self.run_into(address, body);
                break;
            }
            if row.jumps {
                body.leaders.push(address);
            }
        }
    }

    /// The instruction taken last goes on into another function, which is a
    /// jump there. But a call that stands there never comes back: nobody would
    /// write one before the end of a function that does.
    fn run_into(&self, next: u64, body: &mut Body) {
        let Some(last) = body.rows.last_mut() else {
            return;
        };
        last.falls = false;
        let ops = &body.ops[last.from as usize..];
        if ops
            .iter()
            .any(|op| matches!(op.opcode, Opcode::Call | Opcode::CallInd))
        {
            return;
        }
        let machine = &self.job.ground.target.machine;
        let mut there = PcodeOp {
            opcode: Opcode::Branch,
            output: None,
            inputs: Inputs::new(),
        };
        there.inputs.push(Varnode {
            space: machine.ram,
            size: machine.pointer_size,
            offset: next,
        });
        last.jumps = true;
        last.to += 1;
        body.ops.push(there);
        self.jump(next, body);
    }

    fn is_other_function(&self, address: u64) -> bool {
        address != self.job.entry && self.job.ground.functions.is_start(address)
    }

    /// Decode the instruction at an address: give how long it is, and its
    /// p-code in `ops`.
    fn decode(&self, address: u64, ops: &mut Vec<PcodeOp>) -> Option<u32> {
        let target = self.job.ground.target;
        #[cfg(test)]
        if let Some((length, told)) = target.code.get().and_then(|code| code.get(&address)) {
            ops.clone_from(told);
            return Some(*length);
        }
        let bytes = self.job.ground.program.bytes_at(address);
        let bytes = &bytes[..bytes.len().min(WINDOW)];
        let found = decode(&target.image, bytes, address, target.context).ok()?;
        found.pcode(&target.image, bytes, address, ops).ok()?;
        Some(found.length())
    }

    /// Take the instruction at an address, and note where it goes.
    fn take(&self, address: u64, body: &mut Body) -> Option<Row> {
        let length = self.decode(address, &mut body.fresh)?;
        let flow = Flow::of(&body.fresh, self.job.ground.target.machine.ram);
        let from = body.ops.len() as u32;
        body.ops.append(&mut body.fresh);
        let row = Row {
            address,
            length,
            from,
            to: body.ops.len() as u32,
            falls: flow.falls && self.comes_back(&flow),
            jumps: !flow.jumps.is_empty(),
        };
        body.at.insert(address, body.rows.len() as u32);
        body.rows.push(row);
        self.note(address, &flow, body);
        Some(row)
    }

    /// Whether control comes back from everything an instruction calls.
    fn comes_back(&self, flow: &Flow) -> bool {
        let functions = &self.job.ground.functions;
        flow.calls
            .iter()
            .all(|callee| functions.comes_back(*callee))
            && (flow.computes_jump
                || flow
                    .slots
                    .iter()
                    .all(|slot| self.job.ground.returns_from(*slot)))
    }

    /// Note where an instruction goes.
    fn note(&self, address: u64, flow: &Flow, body: &mut Body) {
        body.returns |= flow.returns;
        body.calls.extend(&flow.calls);
        body.slots.extend(&flow.slots);
        for target in &flow.jumps {
            self.jump(*target, body);
        }
        if flow.computes_jump {
            self.computed_jump(address, body);
        }
    }

    /// A jump. One to where another function starts is a call at the end.
    fn jump(&self, target: u64, body: &mut Body) {
        if self.is_other_function(target) {
            body.calls.push(target);
            body.returns |= self.job.ground.functions.comes_back(target);
        } else {
            body.leaders.push(target);
            body.work.push(target);
        }
    }

    fn computed_jump(&self, address: u64, body: &mut Body) {
        body.computed.push(address);
        let Some(targets) = self.job.jumps.get(&address) else {
            body.open.push(address);
            return;
        };
        for target in targets {
            self.jump(*target, body);
        }
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{Branch, CBranch, Call, Copy, Return};

    use super::*;
    use crate::ground::Jumps;
    use crate::testing::{CODE, CONSTANTS, LENGTH, body, ground, op, put};

    /// The address where the other function of the program starts.
    const NEXT: u64 = CODE + 0x800;

    /// A function of one instruction, right before the other one.
    fn before_next(instruction: PcodeOp) -> Body {
        let (ground, jumps) = (ground(b""), Jumps::default());
        let entry = NEXT - u64::from(LENGTH);
        put(&ground, &[(entry, &[[instruction]])]);
        let mut body = Body::default();
        body.follow(ground.job(entry, &jumps));
        body
    }

    #[test]
    fn a_function_can_run_on_into_the_next() {
        let body = before_next(op(Copy, "r0:8", "#1:8"));
        assert_eq!(body.rows.len(), 1);
        let row = body.rows[0];
        assert!(!row.falls && row.jumps);
        assert_eq!(body.ops_of(&row)[1], op(Branch, "", "@1800:8"));
        assert_eq!(body.calls, [NEXT]);
        assert!(body.comes_back(), "as the other one does");
    }

    #[test]
    fn a_call_before_the_next_function_never_comes_back() {
        let body = before_next(op(Call, "", "@1900:8"));
        assert!(!body.rows[0].falls && !body.rows[0].jumps);
        assert_eq!(body.calls, [0x1900]);
        assert!(!body.comes_back());
    }

    #[test]
    fn a_jump_can_go_into_the_middle_of_an_instruction() {
        let (ground, jumps) = (ground(b""), Jumps::default());
        let skip = op(CBranch, "", "@1005:8 r38:1");
        let nothing = || op(Copy, "u0:1", "#0:1");
        let lengths = [
            (CODE, 4, skip),
            (CODE + 4, 4, nothing()),
            (CODE + 5, 3, nothing()),
            (CODE + 8, 4, op(Return, "", "r0:8")),
        ];
        let code = lengths.map(|(address, length, op)| (address, (length, vec![op])));
        ground.target.code.set(code.into_iter().collect()).unwrap();
        let mut body = Body::default();
        body.follow(ground.job(CODE, &jumps));
        let spans = [
            (CODE, CODE + 4),
            (CODE + 4, CODE + 8),
            (CODE + 5, CODE + 8),
            (CODE + 8, CODE + 12),
        ];
        assert_eq!(body.spans, spans);
    }

    #[test]
    fn it_names_the_addresses_in_the_program() {
        let (ground, jumps) = (ground(&[0; 64]), Jumps::default());
        let code = [
            op(Copy, "r0:8", "#2010:8"),
            op(Copy, "r0:4", "@2020:4"),
            op(Copy, "r0:2", "#2000:2"),
            op(Copy, "r0:8", "#9000:8"),
            op(Return, "", "r0:8"),
        ];
        let body = body(&ground, &jumps, &[&code]);
        assert_eq!(body.names(&ground), [CONSTANTS + 0x10, CONSTANTS + 0x20]);
    }
}

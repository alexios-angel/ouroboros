//! The instructions of one function, found by following where control can go.
//!
//! | Module   | What it does                                        |
//! |----------|-----------------------------------------------------|
//! | `walk`   | takes the instructions, one after the other         |
//! | here     | puts them in order and cuts them into blocks        |
//! | `refers` | finds the addresses that they name                  |

use std::ops::Range;

use ouro_core::Opcode;
use ouro_core::number::{Number, signed};
use ouro_ir::Place;
use ouro_program::Program;
use ouro_sleigh::pcode::{CONST_SPACE, Op, Ops, Pcode, Varnode};
use rustc_hash::FxHashMap;

use crate::flow::Flow;
use crate::ground::{Ground, Job};

mod refers;
mod walk;

pub(crate) use refers::{Refers, join_same};
use walk::Walk;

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
    /// The functions it calls or jumps to, the lowest address first.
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
    ops: Pcode,
    /// Where each instruction is among `rows`, by its address.
    at: FxHashMap<u64, u32>,
    leaders: Vec<u64>,
    work: Vec<u64>,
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
        self.calls.sort_unstable();
        self.calls.dedup();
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

    /// The instructions of each block, in the order of `spans`.
    pub fn blocks(&self) -> impl Iterator<Item = &[Row]> {
        let starts = self.spans.iter().filter_map(|span| self.index_of(span.0));
        let ends = starts.clone().skip(1).chain([self.rows.len()]);
        starts.zip(ends).map(|(start, end)| &self.rows[start..end])
    }

    /// From its first instruction to the end of its last. What is between
    /// them may be of others.
    pub fn range(&self) -> Range<u64> {
        let start = self.rows.first().map_or(0, |row| row.address);
        start..self.rows.last().map_or(0, Row::end)
    }

    /// The p-code of an instruction.
    pub fn ops_of(&self, row: &Row) -> Ops<'_> {
        self.ops.ops(row.from as usize..row.to as usize)
    }

    /// Whether the instruction at an address is a jump, and what it jumps to
    /// comes back, as far as anybody knows.
    pub fn jumps_out(&self, ground: &Ground<'_>, address: u64) -> bool {
        let Some(index) = self.index_of(address) else {
            return false;
        };
        let ops = self.ops_of(&self.rows[index]);
        let flow = Flow::of(ops, ground.target.machine.ram);
        let mut functions = flow.jumps.iter();
        let mut slots = flow.slots.iter();
        (flow.computes_jump || !flow.jumps.is_empty())
            && functions.all(|entry| ground.functions.comes_back(*entry))
            && slots.all(|slot| ground.returns_from(*slot))
    }

    /// Where the instruction at an address is among the rows.
    pub fn index_of(&self, address: u64) -> Option<usize> {
        self.at.get(&address).map(|index| *index as usize)
    }

    /// The places it takes an address from which a function of the program
    /// chooses, each with that function.
    pub fn chosen(&self, program: &Program<'_>) -> Vec<(u64, u64)> {
        let chosen = |slot: &u64| Some((*slot, program.chosen_by(*slot)?));
        self.slots.iter().filter_map(chosen).collect()
    }

    /// How far below where it was on entry the first block puts the stack
    /// pointer: a number below zero.
    pub fn depth(&self, pointer: Place) -> i64 {
        let Some((_, stop)) = self.spans.first() else {
            return 0;
        };
        let first = self.rows.iter().take_while(|row| row.address < *stop);
        let ops = first.flat_map(|row| self.ops_of(row).iter());
        ops.filter_map(|op| moved(op, pointer)).sum()
    }
}

/// How far an operation moves the stack pointer, if it moves it by a constant.
fn moved(op: Op<'_>, pointer: Place) -> Option<i64> {
    let is_pointer = |held: &Varnode| {
        (held.space, held.offset, held.size) == (pointer.space, pointer.offset, pointer.size)
    };
    let [from, by] = op.inputs[..] else {
        return None;
    };
    if by.space != CONST_SPACE || !is_pointer(&from) || !op.output.is_some_and(is_pointer) {
        return None;
    }
    let by = signed(Number::from(by.offset), by.size)?;
    match op.opcode {
        Opcode::IntAdd => Some(by),
        Opcode::IntSub => Some(-by),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{Branch, CBranch, Call, Copy, Return};
    use ouro_sleigh::pcode::PcodeOp;

    use super::*;
    use crate::ground::Jumps;
    use crate::testing::{CODE, LENGTH, body, ground, op, put};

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
        let last = body.ops_of(&row).iter().last().map(PcodeOp::from);
        assert_eq!(last, Some(op(Branch, "", "@1800:8")));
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
    fn a_jump_out_of_a_function_is_no_call() {
        let (mut ground, jumps) = (ground(b""), Jumps::default());
        let code = [
            op(CBranch, "", "@1800:8 r38:1"),
            op(Call, "", "@1800:8"),
            op(CBranch, "", "@1900:8 r38:1"),
            op(Opcode::BranchInd, "", "r0:8"),
        ];
        let ends = [0x1900].into_iter().collect();
        ground.functions.end_with(&ends);
        let body = body(&ground, &jumps, &code.map(|op| [op]));
        let each = body.rows.iter().map(|row| row.address);
        let out: Vec<_> = each.map(|at| body.jumps_out(&ground, at)).collect();
        assert_eq!(out, [true, false, false, true]);
        assert!(!body.jumps_out(&ground, CODE - 1));
    }

    /// What is left of a function that has these instructions after a call,
    /// and then another function: how many instructions, and whether it comes
    /// back.
    fn with_filler(filler: &[PcodeOp]) -> (usize, bool) {
        let (ground, jumps) = (ground(b""), Jumps::default());
        let call = op(Call, "", "@1900:8");
        let code: Vec<_> = std::iter::once(&call)
            .chain(filler)
            .map(|op| [op.clone()])
            .collect();
        let entry = NEXT - u64::from(LENGTH) * code.len() as u64;
        put(&ground, &[(entry, &code)]);
        let mut body = Body::default();
        body.follow(ground.job(entry, &jumps));
        (body.rows.len(), body.comes_back())
    }

    #[test]
    fn what_fills_the_place_before_the_next_function_is_no_code() {
        let nothing = op(Copy, "u0:8", "r8:8");
        assert_eq!(with_filler(&[nothing.clone(), nothing.clone()]), (1, false));
        let something = op(Copy, "r8:8", "r8:8");
        assert_eq!(with_filler(&[something, nothing]), (3, true));
        // Who knows what the processor does there.
        let unknown = op(Opcode::CallOther, "u0:8", "#0:4");
        assert_eq!(with_filler(&[unknown]), (2, true));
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
}

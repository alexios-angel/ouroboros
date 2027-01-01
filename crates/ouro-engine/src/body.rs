//! The instructions of one function, found by following where control can go.
//!
//! | Module   | What it does                                        |
//! |----------|-----------------------------------------------------|
//! | `walk`   | takes the instructions, one after the other         |
//! | `marks`  | keeps which were taken, and where blocks start      |
//! | here     | puts them in order and cuts them into blocks        |
//! | `refers` | finds the addresses that they name                  |

use std::ops::Range;

use ouro_core::Opcode;
use ouro_core::number::{Number, signed};
use ouro_ir::Place;
use ouro_program::Program;
use ouro_sleigh::decoder::FormId;
use ouro_sleigh::pcode::{CONST_SPACE, Op, Ops, Pcode, Varnode};

use crate::flow::Flow;
use crate::ground::{Ground, Job};

mod marks;
mod refers;
mod walk;

use marks::{LED_TO, Marks};
pub(crate) use refers::{Refers, add_names, join_same};
use walk::Walk;

/// One instruction of a function.
#[derive(Clone, Copy, Debug)]
pub(crate) struct Row {
    pub address: u64,
    pub length: u16,
    /// How many operations its p-code has, and where that starts among the p-code of the
    /// function.
    count: u16,
    from: u32,
    /// Its form, if it has one. While it has no operations, they may still have to be made.
    form: Option<FormId>,
    /// Whether the instruction after it can run next.
    pub falls: bool,
    /// Whether it jumps, so that a block ends with it.
    jumps: bool,
    /// Whether a block ends with it, for this reason or another.
    is_last: bool,
}

impl Row {
    /// The address after it.
    pub const fn end(&self) -> u64 {
        self.address + self.length as u64
    }

    /// Where its p-code is among that of the function.
    const fn ops(&self) -> Range<usize> {
        let from = self.from as usize;
        from..from + self.count as usize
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
    /// The instructions after its calls that never come back, as far as nothing
    /// else leads there. They are no part of it.
    beyond: Vec<Row>,
    /// Where what stands after such calls starts.
    behind: Vec<u64>,
    /// Whether an instruction of it goes back to who called it.
    returns: bool,
    /// The p-code of all instructions.
    ops: Pcode,
    marks: Marks,
    /// Where instructions start that have yet to be taken.
    work: Vec<u64>,
}

impl Body {
    /// Follow a function from its first instruction. What was here before is
    /// forgotten.
    pub fn follow(&mut self, job: Job<'_>) {
        let walk = Walk::new(job);
        self.clear();
        self.marks.clear(&walk.own);
        self.lead_to(job.entry);
        self.walk(&walk);
    }

    /// Follow it on, now that `job` tells more of where its jumps go.
    pub fn go_on(&mut self, job: Job<'_>) {
        let walk = Walk::new(job);
        self.open.retain(|jump| !job.jumps.contains_key(jump));
        for target in job.jumps.values().flatten() {
            walk.jump(*target, self);
        }
        self.walk(&walk);
    }

    fn walk(&mut self, walk: &Walk<'_>) {
        while let Some(address) = self.work.pop() {
            walk.run_from(address, self);
        }
        self.settle();
        walk.fill(&mut self.rows, &mut self.ops);
    }

    /// Read what stands after its calls that never come back, once all of its
    /// own code is known. Most of it runs when something is thrown, and it
    /// names addresses as well as any other code.
    pub fn look_beyond(&mut self, job: Job<'_>) {
        if self.behind.is_empty() {
            return;
        }
        let walk = Walk::new(job);
        self.work.append(&mut self.behind);
        while let Some(address) = self.work.pop() {
            walk.run_beyond(address, self);
        }
        walk.fill(&mut self.beyond, &mut self.ops);
    }

    /// Take the instruction at an address, with which a block starts.
    fn lead_to(&mut self, address: u64) {
        *self.marks.on(address) |= LED_TO;
        self.work.push(address);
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
        self.beyond.clear();
        self.behind.clear();
        self.ops.clear();
        self.returns = false;
    }

    /// Put the instructions in order and cut them into blocks.
    fn settle(&mut self) {
        self.calls.sort_unstable();
        self.calls.dedup();
        // They come in a few runs that are in order already.
        self.rows.sort_by_key(|row| row.address);
        // Where a jump goes into the middle of an instruction, that one and the
        // next in order overlap. It goes on to an instruction further down.
        let pairs = self.rows.windows(2);
        for pair in pairs.filter(|pair| pair[0].falls && pair[0].end() > pair[1].address) {
            *self.marks.on(pair[0].end()) |= LED_TO;
        }
        for index in 0..self.rows.len() {
            self.rows[index].is_last = self.is_last(index);
        }
        let blocks = self.rows.chunk_by(|row, _| !row.is_last);
        self.spans.clear();
        self.spans.extend(blocks.map(|rows| {
            let last = &rows[rows.len() - 1];
            (rows[0].address, last.end())
        }));
    }

    /// Whether a block ends with the instruction of this index.
    fn is_last(&mut self, index: usize) -> bool {
        let row = &self.rows[index];
        let next = self.rows.get(index + 1).map(|next| next.address);
        let next = next.filter(|next| row.end() == *next && row.falls && !row.jumps);
        next.is_none_or(|next| *self.marks.on(next) & LED_TO != 0)
    }

    /// The instructions of each block, in the order of `spans`.
    pub fn blocks(&self) -> impl Iterator<Item = &[Row]> {
        self.rows.chunk_by(|row, _| !row.is_last)
    }

    /// Where its code is, each time from a first instruction to the end of a
    /// last: first of all that is together, and of each part that a compiler
    /// moved away from there. What is between the two may be of others.
    pub fn pieces(&self, program: &Program<'_>) -> Vec<Range<u64>> {
        let part = |span: &(u64, u64)| program.part_at(span.0).map(|part| part.address);
        let pieces = self.spans.chunk_by(|one, next| part(one) == part(next));
        pieces
            .map(|spans| spans[0].0..spans[spans.len() - 1].1)
            .collect()
    }

    /// The p-code of an instruction.
    pub fn ops_of(&self, row: &Row) -> Ops<'_> {
        self.ops.ops(row.ops())
    }

    /// Whether the instruction at an address is a jump, and what it jumps to
    /// comes back, as far as anybody knows.
    pub fn jumps_out(&self, ground: &Ground<'_>, address: u64) -> bool {
        let row = self.index_of(address).map(|index| &self.rows[index]);
        let flow = row.and_then(|row| Flow::of(self.ops_of(row), ground.target.machine.ram));
        let Some(flow) = flow else {
            return false;
        };
        let mut functions = flow.jumps.iter();
        let mut slots = flow.slots.iter();
        (flow.computes_jump || !flow.jumps.is_empty())
            && functions.all(|entry| ground.functions.comes_back(*entry))
            && slots.all(|slot| ground.returns_from(*slot))
    }

    /// Where the instruction at an address is among the rows.
    pub fn index_of(&self, address: u64) -> Option<usize> {
        self.rows
            .binary_search_by_key(&address, |row| row.address)
            .ok()
    }

    /// The places it takes an address from which a function of the program
    /// chooses, each with that function.
    pub fn chosen(&self, program: &Program<'_>) -> Vec<(u64, u64)> {
        let chosen = |slot: &u64| Some((*slot, program.chosen_by(*slot)?));
        self.slots.iter().filter_map(chosen).collect()
    }

    /// How far below where it was on entry the first block puts the stack
    /// pointer: a number below zero. `entry` is where the function starts, and
    /// other blocks can stand before that.
    pub fn depth(&self, entry: u64, pointer: Place) -> i64 {
        let Ok(first) = self.spans.binary_search_by_key(&entry, |span| span.0) else {
            return 0;
        };
        let rows = self.blocks().nth(first).into_iter().flatten();
        let ops = rows.flat_map(|row| self.ops_of(row).iter());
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
    use crate::testing::{
        CODE, DECODER, LENGTH, body, ground, ground_in_parts, op, put, target_with,
    };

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

    /// A program whose processor takes any four bytes for an instruction that puts this
    /// number into register 0.
    fn putting(number: i64) -> Ground<'static> {
        let (constructor, template) = (DECODER + 8, DECODER + 18);
        let leaf = [2, 1, constructor, 0, 0, 0, 0, 0];
        let constructor = [4, -1, -1, 0, constructor, 0, 0, 0, 0, template];
        let copy = Copy as i64;
        let effect = [copy, 1, 1, 0, 7, 4, 0, 0, 0, 8, 7, 0, 0, number, 0, 8];
        let words = [&leaf[..], &constructor, &[0, 0, 1], &effect].concat();
        Ground {
            target: Box::leak(Box::new(target_with(&words))),
            ..ground(&[0; 64])
        }
    }

    #[test]
    fn what_the_last_instruction_does_comes_before_the_jump_into_the_next_function() {
        let mut body = Body::default();
        body.follow(putting(1).job(NEXT - 4, &Jumps::default()));
        let made = body.ops_of(&body.rows[0]).iter().map(PcodeOp::from);
        let wanted = [op(Copy, "r0:8", "#1:8"), op(Branch, "", "@1800:8")];
        assert_eq!(made.collect::<Vec<_>>(), wanted);
    }

    #[test]
    fn what_stands_after_a_call_that_never_comes_back_gets_its_p_code_too() {
        let (mut ground, jumps) = (putting(0x2010), Jumps::default());
        ground.functions.end_with(&[0x1900].into_iter().collect());
        let mut body = body(&ground, &jumps, &[[op(Call, "", "@1900:8")]]);
        body.look_beyond(ground.job(CODE, &jumps));
        let names = body.names_beyond(&ground);
        let named: Vec<u64> = names.iter().map(|named| named.address).collect();
        assert_eq!(named, [0x2010]);
    }

    #[test]
    fn a_call_before_the_next_function_never_comes_back() {
        let body = before_next(op(Call, "", "@1900:8"));
        assert!(!body.rows[0].falls && !body.rows[0].jumps);
        assert_eq!(body.calls, [0x1900]);
        assert!(!body.comes_back());
    }

    /// Where the code of a function is that has this instruction right before a
    /// part that was moved away from some function.
    fn before_part(instruction: PcodeOp) -> Vec<Range<u64>> {
        let jumps = Jumps::default();
        let ground = ground_in_parts(b"", &[(0x1900, 0x1908)]);
        let entry = 0x1900 - u64::from(LENGTH);
        let nothing = || op(Copy, "u0:1", "#0:1");
        let back = op(Return, "", "r0:8");
        put(&ground, &[(entry, &[[instruction], [nothing()], [back]])]);
        let mut body = Body::default();
        body.follow(ground.job(entry, &jumps));
        assert_eq!(body.calls.len(), 1);
        body.pieces(ground.program)
    }

    #[test]
    fn a_function_goes_on_in_a_part_but_not_after_a_call() {
        let (start, part) = (0x18fc..0x1900, 0x1900..0x1908);
        // It jumps to the other function or goes on.
        let jump = op(CBranch, "", "@1800:8 r38:1");
        assert_eq!(before_part(jump), [start.clone(), part]);
        assert_eq!(before_part(op(Call, "", "@1800:8")), [start]);
    }

    #[test]
    fn a_function_need_not_start_with_its_lowest_block() {
        let (ground, jumps) = (ground(b""), Jumps::default());
        let moves = |by: &str| [op(Opcode::IntAdd, "r20:8", &format!("r20:8 {by}"))];
        let low = [moves("#10:8"), [op(Return, "", "r0:8")]];
        let first = [moves("#fffffffffffffff0:8"), [op(Branch, "", "@1020:8")]];
        put(&ground, &[(0x1020, &low), (0x1040, &first)]);
        let mut body = Body::default();
        body.follow(ground.job(0x1040, &jumps));
        let pointer = ground.target.conventions.pointer;
        assert_eq!(body.depth(0x1040, pointer), -16);
        assert_eq!(body.depth(0x1020, pointer), 16);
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

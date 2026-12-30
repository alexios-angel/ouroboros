//! The instructions of one function, found by following where control can go.

use std::ops::Range;

use ouro_core::Opcode;
use ouro_core::number::{Number, signed};
use ouro_ir::Place;
use ouro_ir::objects::Reference;
use ouro_program::Program;
use ouro_sleigh::pcode::{CONST_SPACE, Inputs, PcodeOp, Varnode};
use rustc_hash::FxHashMap;

use crate::flow::Flow;
use crate::ground::{Ground, Job};

/// How many bytes the decoder is shown: more than the longest instruction of
/// any processor has.
const WINDOW: usize = 32;

/// No number up to this is taken for an address: nothing is ever put there.
const SMALL: u64 = 0xFFF;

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
    ops: Vec<PcodeOp>,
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
    pub fn ops_of(&self, row: &Row) -> &[PcodeOp] {
        &self.ops[row.from as usize..row.to as usize]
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

    /// The addresses in the program that its instructions name, each once, and
    /// what they do with it.
    pub fn names(&self, ground: &Ground<'_>) -> Vec<Reference> {
        let rows = self.rows.iter();
        let mut names: Vec<_> = rows.flat_map(|row| self.named_in(row, ground)).collect();
        names.sort_unstable_by_key(|named| named.address);
        join_same(&mut names);
        names
    }

    /// The addresses in the program that an instruction names. Where the program
    /// can be put anywhere, what the instruction has written in itself is only
    /// a number: an address would be another with each place.
    fn named_in(&self, row: &Row, ground: &Ground<'_>) -> impl Iterator<Item = Reference> {
        let named = self.ops_of(row).iter().flat_map(|op| named_by(op, ground));
        let (address, length, moves) = (row.address, row.length as usize, ground.moves());
        named.filter(move |named| {
            let bytes = || ground.program.bytes_at(address).get(..length);
            !moves || !bytes().is_some_and(|bytes| is_written(bytes, named.address))
        })
    }

    /// The addresses of data that its instructions name, and the pages they
    /// make the address of. The former lists are forgotten.
    pub fn refer(&self, ground: &Ground<'_>, refers: &mut Refers) {
        refers.data.clear();
        refers.pages.clear();
        let has_pages = ground.has_pages();
        for row in &self.rows {
            let mut named = self.named_in(row, ground).filter(is_data).peekable();
            if named.peek().is_none() {
                continue;
            }
            let bytes = ground.program.bytes_at(row.address);
            let bytes = bytes.get(..row.length as usize).unwrap_or_default();
            let named = named.map(|named| named.address);
            if has_pages && makes_page(bytes) {
                refers.pages.extend(named);
            } else {
                refers
                    .data
                    .extend(named.map(|address| (address, is_written(bytes, address))));
            }
        }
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

/// What the instructions of a function refer to.
#[derive(Default, Debug)]
pub(crate) struct Refers {
    /// The addresses of data, each with whether the instruction has it written
    /// in itself, as it has any other number.
    pub data: Vec<(u64, bool)>,
    /// The pages that an instruction makes the address of, for another to add
    /// to.
    pub pages: Vec<u64>,
}

/// Whether a number an operation works with is never an address: it says
/// which bits are left, how far they move or how often something is taken.
const fn only_counts(opcode: Opcode) -> bool {
    use Opcode::{IntAnd, IntDiv, IntLeft, IntMult, IntOr, IntRem, IntRight, IntXor};
    use Opcode::{IntSDiv, IntSRem, IntSRight};
    matches!(
        opcode,
        IntAnd
            | IntOr
            | IntXor
            | IntLeft
            | IntRight
            | IntSRight
            | IntMult
            | IntDiv
            | IntSDiv
            | IntRem
            | IntSRem
    )
}

/// The addresses in the program that an operation names.
fn named_by(op: &PcodeOp, ground: &Ground<'_>) -> impl Iterator<Item = Reference> {
    let (ram, word) = (
        ground.target.machine.ram,
        ground.target.machine.pointer_size,
    );
    let goes = matches!(op.opcode, Opcode::Branch | Opcode::CBranch | Opcode::Call);
    // A number of one or two bytes is no address.
    let may_be_one = !only_counts(op.opcode);
    let held = op.inputs.iter().chain(&op.output);
    let held = held.filter(move |held| {
        held.space == ram || may_be_one && held.space == CONST_SPACE && held.size > 2
    });
    let held = held.filter(|held| ground.program.segment_at(held.offset).is_some());
    held.map(move |held| {
        let is_reached = held.space == ram;
        let is_taken = !is_reached && held.size == word && held.offset > SMALL;
        Reference {
            address: held.offset,
            is_taken: is_taken && !goes,
            is_reached: is_reached && !goes,
        }
    })
}

/// Whether an instruction with these bytes has an address written in itself,
/// as it has any other number.
fn is_written(bytes: &[u8], address: u64) -> bool {
    let low = (address as u32).to_le_bytes();
    bytes.windows(low.len()).any(|held| held == low)
}

/// Whether an address is one of data, and not only of where control goes.
const fn is_data(named: &Reference) -> bool {
    named.is_taken || named.is_reached
}

/// Make those of a list that name the same address one. They are next to each
/// other.
pub(crate) fn join_same(names: &mut Vec<Reference>) {
    names.dedup_by(|later, first| {
        let is_same = later.address == first.address;
        if is_same {
            first.is_taken |= later.is_taken;
            first.is_reached |= later.is_reached;
        }
        is_same
    });
}

/// Whether an operation only makes a temporary, which is in the space
/// `unique`. No other instruction sees that.
fn is_forgotten(op: &PcodeOp, unique: Option<u32>) -> bool {
    let made = op.output.map(|made| made.space);
    made.is_some() && made == unique && op.opcode != Opcode::CallOther
}

/// Whether an instruction of `AArch64` is `adrp`, which makes the address of a
/// page.
fn makes_page(bytes: &[u8]) -> bool {
    let word = bytes.first_chunk().map(|word| u32::from_le_bytes(*word));
    word.is_some_and(|word| word & 0x9F00_0000 == 0x9000_0000)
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
            if self.job.is_other_function(address) {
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
        if self.ends_in_call(next, body) {
            return;
        }
        let Some(last) = body.rows.last_mut() else {
            return;
        };
        last.falls = false;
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

    /// Whether nothing stands between a call and the next function but
    /// instructions that do nothing. Those are taken out: they only fill the
    /// place.
    fn ends_in_call(&self, next: u64, body: &mut Body) -> bool {
        let unique = self.job.ground.target.conventions.unique;
        let mut start = next;
        let filler = body.rows.iter().rev().take_while(|row| {
            let mut ops = body.ops_of(row).iter();
            let is_filler = row.end() == start && ops.all(|op| is_forgotten(op, unique));
            start = if is_filler { row.address } else { start };
            is_filler
        });
        let before = body.rows.len() - filler.count();
        let Some(call) = body.rows[..before].last() else {
            return false;
        };
        let calls = |op: &PcodeOp| matches!(op.opcode, Opcode::Call | Opcode::CallInd);
        if call.end() != start || !body.ops_of(call).iter().any(calls) {
            return false;
        }
        for row in body.rows.drain(before..) {
            body.at.remove(&row.address);
        }
        body.rows[before - 1].falls = false;
        true
    }

    /// Decode the instruction at an address: give how long it is, and add its
    /// p-code to `ops`.
    fn decode(&self, address: u64, ops: &mut Vec<PcodeOp>) -> Option<u32> {
        let target = self.job.ground.target;
        #[cfg(test)]
        if let Some((length, told)) = target.code.get().and_then(|code| code.get(&address)) {
            ops.extend_from_slice(told);
            return Some(*length);
        }
        let bytes = self.job.ground.program.bytes_at(address);
        let bytes = &bytes[..bytes.len().min(WINDOW)];
        target.forms.pcode(bytes, address, ops).ok()
    }

    /// Take the instruction at an address, and note where it goes.
    fn take(&self, address: u64, body: &mut Body) -> Option<Row> {
        let from = body.ops.len();
        let length = self.decode(address, &mut body.ops)?;
        let flow = Flow::of(&body.ops[from..], self.job.ground.target.machine.ram);
        let row = Row {
            address,
            length,
            from: from as u32,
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
        if self.job.is_other_function(target) {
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
    use ouro_core::Opcode::{Branch, CBranch, Call, Copy, IntAdd, IntAnd, Return};

    use super::*;
    use crate::ground::Jumps;
    use crate::testing::{CODE, CONSTANTS, LENGTH, body, ground, ground_with, op, put};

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

    #[test]
    fn it_names_the_addresses_in_the_program() {
        let (ground, jumps) = (ground(&[0; 64]), Jumps::default());
        let code = [
            op(Copy, "r0:8", "#2010:8"),
            op(Copy, "r0:4", "@2020:4"),
            op(Copy, "@2020:4", "#2030:4"),
            op(Copy, "r0:2", "#2000:2"),
            op(Copy, "r0:8", "#9000:8"),
            op(Copy, "@2010:8", "r0:8"),
            op(Call, "", "@1900:8"),
            op(Return, "", "r0:8"),
        ];
        let body = body(&ground, &jumps, &[&code]);
        let named = |address, is_taken, is_reached| Reference {
            address,
            is_taken,
            is_reached,
        };
        let names = [
            named(0x1900, false, false),
            named(CONSTANTS + 0x10, true, true),
            named(CONSTANTS + 0x20, false, true),
            // It is no whole address, but where a table may end.
            named(CONSTANTS + 0x30, false, false),
        ];
        assert_eq!(body.names(&ground), names);
    }

    #[test]
    fn a_mask_is_no_address() {
        let (ground, jumps) = (ground(&[0; 64]), Jumps::default());
        let code = [
            op(IntAnd, "r0:8", "r0:8 #2010:8"),
            op(IntAnd, "r0:8", "r0:8 @2020:8"),
            op(IntAdd, "r0:8", "r0:8 #2030:8"),
            op(Return, "", "r0:8"),
        ];
        let names = body(&ground, &jumps, &[&code]).names(&ground);
        let named: Vec<_> = names.iter().map(|one| one.address).collect();
        // It may be read from one.
        assert_eq!(named, [CONSTANTS + 0x20, CONSTANTS + 0x30]);
    }

    #[test]
    fn where_a_program_can_be_put_anywhere_no_address_is_written_in_the_code() {
        // Both numbers are addresses in it. The first instruction is that number.
        let names = |movable| {
            let base = if movable { 0x10_0000 } else { 0 };
            let (one, other) = (base + CONSTANTS + 0x10, base + CONSTANTS + 0x20);
            let ground = ground_with(&(one as u32).to_le_bytes(), &[0; 64], movable);
            let take = |address| [op(Copy, "r0:8", &format!("#{address:x}:8"))];
            let code = [take(one), take(other), [op(Return, "", "r0:8")]];
            put(&ground, &[(base + CODE, &code)]);
            let (mut body, jumps) = (Body::default(), Jumps::default());
            body.follow(ground.job(base + CODE, &jumps));
            let names = body.names(&ground);
            let names: Vec<u64> = names.iter().map(|named| named.address - base).collect();
            let mut refers = Refers::default();
            body.refer(&ground, &mut refers);
            assert_eq!(refers.data.len(), names.len());
            names
        };
        assert_eq!(names(false), [CONSTANTS + 0x10, CONSTANTS + 0x20]);
        assert_eq!(names(true), [CONSTANTS + 0x20]);
    }

    #[test]
    fn it_refers_to_data_and_not_to_code() {
        let (ground, jumps) = (ground(&[0; 0x40]), Jumps::default());
        let code = [
            op(Copy, "r0:8", "#2010:8"),
            op(Copy, "r0:4", "@2020:4"),
            op(Call, "", "@1900:8"),
            op(Return, "", "r0:8"),
        ];
        let body = body(&ground, &jumps, &[&code]);
        let mut refers = Refers::default();
        refers.data.push((0, true));
        body.refer(&ground, &mut refers);
        // The instruction, which is all zeros, has none of them in itself.
        let data = [(CONSTANTS + 0x10, false), (CONSTANTS + 0x20, false)];
        assert_eq!(refers.data, data);
        assert!(refers.pages.is_empty());
    }

    #[test]
    fn the_first_of_two_steps_names_a_page() {
        // `adrp x0, 0x1000`, `adr x0, 0x4` and what is no instruction.
        assert!(makes_page(&0xb000_0000_u32.to_le_bytes()));
        assert!(!makes_page(&0x1000_0020_u32.to_le_bytes()));
        assert!(!makes_page(&[0, 0, 0x90]));
    }
}

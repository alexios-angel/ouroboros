//! The walk over the instructions of a function.

use std::ops::Range;
use std::slice;

use ouro_core::Opcode;
use ouro_sleigh::decoder::{ALL_FLAGS, Flags, Found};
use ouro_sleigh::pcode::{Op, Pcode, Varnode};

use super::marks::TAKEN;
use super::{Body, Row};
use crate::flow::Flow;
use crate::ground::Job;
use crate::way::address_of;

/// How many bytes the decoder is shown: more than the longest instruction of
/// any processor has.
const WINDOW: usize = 32;

/// The walk over one function.
pub(super) struct Walk<'a> {
    job: Job<'a>,
    /// The addresses from the start of the function up to the next one, or to
    /// the first part of any.
    pub own: Range<u64>,
    /// The bytes from the start of the function on, as far as they go.
    code: &'a [u8],
}

impl<'a> Walk<'a> {
    pub fn new(job: Job<'a>) -> Self {
        let parts = job.ground.program.parts();
        let after = parts.partition_point(|part| part.address <= job.entry);
        let part = parts.get(after).map(|part| part.address);
        let function = job.ground.functions.next_start(job.entry);
        let next = function.into_iter().chain(part).min();
        Self {
            job,
            own: job.entry..next.unwrap_or(u64::MAX),
            code: job.ground.program.bytes_at(job.entry),
        }
    }

    /// Whether another function starts at an address. None does at one of its
    /// own, and to look among all functions takes far longer.
    fn is_other_function(&self, address: u64) -> bool {
        !self.own.contains(&address) && self.job.is_other_function(address)
    }

    /// The same for a part of any function.
    fn is_part(&self, address: u64) -> bool {
        let part = || self.job.ground.program.part_at(address);
        !self.own.contains(&address) && part().is_some_and(|part| part.address == address)
    }

    /// Follow a straight run of instructions as far as it goes.
    pub fn run_from(&self, mut address: u64, body: &mut Body) {
        while *body.marks.on(address) & TAKEN == 0 {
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
            if self.is_part(address) && self.ends_in_call(address, body) {
                break;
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
        self.fill(slice::from_mut(last), &mut body.ops);
        last.falls = false;
        last.jumps = true;
        last.count += 1;
        let machine = &self.job.ground.target.machine;
        let there = Varnode {
            space: machine.ram,
            size: machine.pointer_size,
            offset: next,
        };
        body.ops.push(Op {
            opcode: Opcode::Branch,
            output: None,
            inputs: &[there],
        });
        self.jump(next, body);
    }

    /// Whether nothing stands between a call and the next function but
    /// instructions that do nothing. Those are taken out: they only fill the
    /// place.
    fn ends_in_call(&self, next: u64, body: &mut Body) -> bool {
        let mut start = next;
        let filler = body.rows.iter().rev().take_while(|row| {
            let is_filler = row.end() == start && self.does_nothing(row, body);
            start = if is_filler { row.address } else { start };
            is_filler
        });
        let before = body.rows.len() - filler.count();
        let Some(call) = body.rows[..before].last() else {
            return false;
        };
        let calls = |opcode| matches!(opcode, Opcode::Call | Opcode::CallInd);
        if call.end() != start || !body.ops_of(call).opcodes().any(calls) {
            return false;
        }
        for row in body.rows.drain(before..) {
            *body.marks.on(row.address) &= !TAKEN;
        }
        body.rows[before - 1].falls = false;
        true
    }

    /// Whether an instruction only makes temporaries.
    fn does_nothing(&self, row: &Row, body: &Body) -> bool {
        let target = self.job.ground.target;
        let unique = target.conventions.unique;
        let waits = row.form.map(|form| target.forms.outline(form));
        let ops = waits.as_ref().map_or_else(|| body.ops_of(row), Pcode::all);
        ops.iter().all(|op| is_forgotten(op, unique))
    }

    /// Decode the instruction at an address. Its p-code is added to `ops`, unless it
    /// can wait.
    fn decode(&self, address: u64, ops: &mut Pcode) -> Option<Found> {
        let target = self.job.ground.target;
        #[cfg(test)]
        if let Some((length, told)) = target.code.get().and_then(|code| code.get(&address)) {
            ops.extend(told);
            let (length, form) = (*length, None);
            return Some(Found { length, form });
        }
        target.forms.read(self.window(address), address, ops).ok()
    }

    /// What the decoder is shown of the program from an address on.
    fn window(&self, address: u64) -> &'a [u8] {
        let away = address.checked_sub(self.own.start);
        let own = away.and_then(|away| self.code.get(away as usize..));
        let own = own.filter(|bytes| !bytes.is_empty());
        let bytes = own.unwrap_or_else(|| self.job.ground.program.bytes_at(address));
        &bytes[..bytes.len().min(WINDOW)]
    }

    /// Read the instruction at an address, as one that goes on to the next.
    fn read(&self, address: u64, body: &mut Body) -> Option<Row> {
        let from = body.ops.count();
        let found = self.decode(address, &mut body.ops)?;
        *body.marks.on(address) |= TAKEN;
        Some(Row {
            address,
            length: found.length as u16,
            count: (body.ops.count() - from) as u16,
            from: from as u32,
            form: found.form,
            falls: true,
            jumps: false,
            is_last: false,
        })
    }

    /// Make the p-code that waits, now that it is known what follows each instruction.
    /// Most of them set all flags, and others set these again before anybody has read them.
    /// Of such flags nothing is made.
    pub fn fill(&self, rows: &mut [Row], ops: &mut Pcode) {
        let forms = &self.job.ground.target.forms;
        // The flags that are wanted before each instruction.
        let mut before = vec![ALL_FLAGS; rows.len()];
        for index in (0..rows.len()).rev() {
            let row = rows[index];
            let Some(form) = row.form else {
                continue;
            };
            let wanted = wanted_after(&rows[index..], &before[index..], ops);
            before[index] = forms.wanted_before(form, wanted);
            if row.count == 0 {
                let from = ops.count();
                forms.fill((form, wanted), (self.window(row.address), row.address), ops);
                rows[index].from = from as u32;
                rows[index].count = (ops.count() - from) as u16;
            }
        }
    }

    /// Where else control can go from an instruction, if it says so. One that
    /// calls a stub of the program for a function of its own calls that.
    fn flow(&self, row: &Row, body: &mut Body) -> Option<Flow> {
        let ground = self.job.ground;
        let flow = Flow::of(body.ops_of(row), ground.target.machine.ram)?;
        let behind = |address: u64| ground.program.behind(address);
        let mut targets = flow.calls.iter().chain(&flow.jumps);
        if !targets.any(|target| behind(*target).is_some()) {
            return Some(flow);
        }
        body.ops.redirect(row.ops(), behind);
        Flow::of(body.ops_of(row), ground.target.machine.ram)
    }

    /// Take the instruction at an address, and note where it goes.
    fn take(&self, address: u64, body: &mut Body) -> Option<Row> {
        let mut row = self.read(address, body)?;
        if let Some(flow) = self.flow(&row, body) {
            row.jumps = !flow.jumps.is_empty();
            row.falls = flow.falls && self.comes_back(&flow);
            if flow.falls && !row.falls {
                body.behind.push(row.end());
            }
            self.note(address, &flow, body);
        }
        body.rows.push(row);
        Some(row)
    }

    /// Follow what stands after a call that never comes back as far as it goes.
    /// More of these calls stand there, one after the other.
    pub fn run_beyond(&self, mut address: u64, body: &mut Body) {
        let is_start = |address| self.is_other_function(address) || self.is_part(address);
        while *body.marks.on(address) & TAKEN == 0 && !is_start(address) {
            let Some(row) = self.read(address, body) else {
                return;
            };
            body.beyond.push(row);
            let flow = self.flow(&row, body);
            body.work.extend(flow.iter().flat_map(|flow| &flow.jumps));
            if flow.is_some_and(|flow| !flow.falls) {
                return;
            }
            address = row.end();
        }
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
    pub fn jump(&self, target: u64, body: &mut Body) {
        if self.is_other_function(target) {
            body.calls.push(target);
            body.returns |= self.job.ground.functions.comes_back(target);
        } else {
            body.lead_to(target);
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

/// The flags that are wanted after the first of some instructions, by those that are
/// wanted `before` each. Where it jumps to none of these, as one that jumps back does,
/// nobody has looked yet, and all may be wanted.
fn wanted_after(rows: &[Row], before: &[Flags], ops: &Pcode) -> Flags {
    let Some((row, further)) = rows.split_first() else {
        return ALL_FLAGS;
    };
    let next = further.first().filter(|next| next.address == row.end());
    let next = next.map_or(ALL_FLAGS, |_| before[1]);
    let jumps = ops.ops(row.ops()).iter().filter_map(address_of);
    let there = jumps.map(|target| {
        let found = rows.binary_search_by_key(&target, |row| row.address);
        found.map_or(ALL_FLAGS, |found| before[found])
    });
    there.fold(if row.falls { next } else { 0 }, |all, wanted| all | wanted)
}

/// Whether an operation only makes a temporary, which is in the space
/// `unique`. No other instruction sees that.
fn is_forgotten(op: Op<'_>, unique: Option<u32>) -> bool {
    let made = op.output.map(|made| made.space);
    made.is_some() && made == unique && op.opcode != Opcode::CallOther
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{Branch, CBranch};

    use super::*;
    use crate::testing::{CODE, op};

    /// An instruction with one operation: the one of this index.
    const fn row(address: u64, from: u32, falls: bool) -> Row {
        Row {
            address,
            length: 4,
            count: 1,
            from,
            form: None,
            falls,
            jumps: true,
            is_last: true,
        }
    }

    #[test]
    fn after_a_jump_the_flags_are_wanted_that_either_way_reads() {
        let ops = [
            op(CBranch, "", "@100c:8 r38:1"),
            op(Branch, "", "@100c:8"),
            op(Branch, "", "@1000:8"),
        ];
        let ops: Pcode = ops.iter().collect();
        let rows = [(0, 0, true), (4, 1, false), (8, 2, false), (12, 2, false)];
        let rows = rows.map(|(away, from, falls)| row(CODE + away, from, falls));
        let before = [0, 0b001, 0b010, 0b100];
        let after = |index: usize| wanted_after(&rows[index..], &before[index..], &ops);
        assert_eq!((after(0), after(1)), (0b101, 0b100));
        // Nobody has looked yet at what is further up.
        assert_eq!(after(2), ALL_FLAGS);
        // What is next in the list is not what comes next.
        let apart = [rows[0], rows[3]];
        assert_eq!(wanted_after(&apart, &[0, 0], &ops), ALL_FLAGS);
    }
}

//! The walk over the instructions of a function.

use ouro_core::Opcode;
use ouro_sleigh::pcode::{Inputs, PcodeOp, Varnode};

use super::{Body, Row};
use crate::flow::Flow;
use crate::ground::Job;

/// How many bytes the decoder is shown: more than the longest instruction of
/// any processor has.
const WINDOW: usize = 32;

/// The walk over one function.
pub(super) struct Walk<'a> {
    pub job: Job<'a>,
}

impl Walk<'_> {
    /// Follow a straight run of instructions as far as it goes.
    pub fn run_from(&self, mut address: u64, body: &mut Body) {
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
    pub fn jump(&self, target: u64, body: &mut Body) {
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

/// Whether an operation only makes a temporary, which is in the space
/// `unique`. No other instruction sees that.
fn is_forgotten(op: &PcodeOp, unique: Option<u32>) -> bool {
    let made = op.output.map(|made| made.space);
    made.is_some() && made == unique && op.opcode != Opcode::CallOther
}

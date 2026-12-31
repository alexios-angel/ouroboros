//! Whether a jump to an address that was worked out can be one through a
//! table.
//!
//! Most of them are none: they are calls of a method at the end of a function.
//! A table is at an address that the code names, so one has to be found among
//! what the jump's address is made from. Asking that first is far cheaper than
//! finding where the jump goes.

use ouro_core::Opcode;
use ouro_sleigh::pcode::{CONST_SPACE, Ops, Varnode};
use smallvec::SmallVec;

use crate::body::Body;
use crate::ground::Ground;

/// Looks back from a jump, at what its address is made from.
pub(crate) struct Search<'a> {
    pub body: &'a Body,
    pub ground: &'a Ground<'a>,
}

/// What the address of a jump is made from, as far as the last value of it is
/// still to be found.
#[derive(Default)]
struct Wanted {
    /// Registers and temporaries.
    held: SmallVec<[Varnode; 8]>,
    /// Places in memory.
    slots: SmallVec<[Slot; 2]>,
}

/// A place in memory by what its address is: a register, and a number more.
type Slot = (Varnode, u64);

/// The place that an operation reads or writes, if its address is such a one.
fn slot_of(ops: Ops<'_>, index: usize) -> Option<Slot> {
    let address = ops.get(index)?.inputs.get(1)?;
    let mut before = ops.before(index).iter().rev();
    let Some(maker) = before.find(|op| op.output == Some(address)) else {
        return Some((*address, 0));
    };
    match *maker.inputs {
        [from, more] | [more, from]
            if maker.opcode == Opcode::IntAdd && more.space == CONST_SPACE =>
        {
            Some((from, more.offset))
        }
        _ => None,
    }
}

impl Wanted {
    /// Whether this is wanted. It is no more, as what makes it is found.
    fn takes(&mut self, made: &Varnode) -> bool {
        let before = self.held.len();
        self.held.retain(|held| !held.overlaps(made));
        self.held.len() < before
    }

    /// The same of what the store of this index writes.
    fn takes_slot(&mut self, ops: Ops<'_>, index: usize) -> bool {
        let before = self.slots.len();
        if before > 0 {
            let written = slot_of(ops, index);
            self.slots.retain(|slot| Some(*slot) != written);
        }
        self.slots.len() < before
    }
}

impl Search<'_> {
    /// Whether the jump at an address may go through a table.
    pub fn may_be_table(&self, jump: u64) -> bool {
        let Some(index) = self.body.index_of(jump) else {
            return false;
        };
        let ops = self.body.ops_of(&self.body.rows[index]);
        let Some(op) = ops.iter().find(|op| op.opcode == Opcode::BranchInd) else {
            return false;
        };
        let Some(address) = op.inputs.first() else {
            return false;
        };
        // What leads to the jump may stand right above it even where control
        // does not come from there.
        let asks = |jumps_too| {
            let mut wanted = Wanted::default();
            wanted.held.push(*address);
            self.found_before(index, jumps_too, &mut wanted) || self.found_anywhere(&wanted.held)
        };
        self.is_address(address) || asks(false) || asks(true)
    }

    /// Whether the instructions that stand right before the jump name an address
    /// that goes into what is wanted. With `jumps_too`, one that does not go on
    /// to the next is no end of them.
    fn found_before(&self, jump: usize, jumps_too: bool, wanted: &mut Wanted) -> bool {
        let rows = &self.body.rows[..=jump];
        let mut next = rows[jump].end();
        for (away, row) in rows.iter().rev().enumerate() {
            let goes_on = row.end() == next && (row.falls || jumps_too || away == 0);
            if !goes_on || wanted.held.is_empty() && wanted.slots.is_empty() {
                break;
            }
            next = row.address;
            let ops = self.body.ops_of(row);
            let mut indices = (0..ops.count()).rev();
            if indices.any(|index| self.goes_into(ops, index, wanted)) {
                return true;
            }
        }
        false
    }

    /// Take an operation that makes something wanted: from here on, what it
    /// reads is wanted in its place. True where one of that is an address.
    fn goes_into(&self, ops: Ops<'_>, index: usize, wanted: &mut Wanted) -> bool {
        let Some(op) = ops.get(index) else {
            return false;
        };
        let read = match op.output {
            Some(made) if wanted.takes(made) => op.inputs,
            None if op.opcode == Opcode::Store && wanted.takes_slot(ops, index) => &op.inputs[2..],
            _ => return false,
        };
        if op.opcode == Opcode::Load {
            wanted.slots.extend(slot_of(ops, index));
        }
        let held = read.iter().filter(|held| held.space != CONST_SPACE);
        wanted.held.extend(held.copied());
        read.iter().any(|held| self.is_address(held))
    }

    /// Whether any instruction puts an address into a register that is still
    /// wanted, as one before a loop does for the jump in it.
    fn found_anywhere(&self, wanted: &[Varnode]) -> bool {
        let rows = self.body.rows.iter();
        let mut ops = rows.flat_map(|row| self.body.ops_of(row).iter());
        // Few operations make something wanted, but many name an address.
        ops.any(|op| {
            let is_it = |made: &Varnode| wanted.iter().any(|held| held.overlaps(made));
            op.output.is_some_and(is_it) && op.inputs.iter().any(|held| self.is_address(held))
        })
    }

    /// Whether it is an address of the program's memory: a constant that is
    /// one, or a place there.
    fn is_address(&self, held: &Varnode) -> bool {
        let target = self.ground.target;
        let is_constant = held.space == CONST_SPACE && held.size == target.machine.pointer_size;
        (is_constant || held.space == target.machine.ram)
            && self.ground.program.segment_at(held.offset).is_some()
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{Branch, BranchInd, CBranch, Copy, IntAdd, IntMult, Load, Store};
    use ouro_sleigh::pcode::PcodeOp;

    use super::*;
    use crate::ground::Jumps;
    use crate::testing::{CODE, ground, op, put};

    /// Whether the jump at 0x1040 may go through a table.
    fn may_be(code: &[(u64, &[Vec<PcodeOp>])]) -> bool {
        let (ground, jumps) = (ground(&[0; 64]), Jumps::default());
        put(&ground, code);
        let mut body = Body::default();
        body.follow(ground.job(CODE, &jumps));
        let (body, ground) = (&body, &ground);
        Search { body, ground }.may_be_table(0x1040)
    }

    fn go(to: u64) -> Vec<PcodeOp> {
        vec![op(Branch, "", &format!("@{to:x}:8"))]
    }

    /// Jump to the address at some place in memory.
    fn through(place: PcodeOp) -> Vec<PcodeOp> {
        let load = op(Load, "u8:8", "#3:4 u0:8");
        vec![place, load, op(BranchInd, "", "u8:8")]
    }

    #[test]
    fn what_a_table_is_read_from_is_named_near_the_jump() {
        let named = through(op(IntAdd, "u0:8", "r38:8 #2000:8"));
        assert!(may_be(&[(CODE, &[go(0x1040)]), (0x1040, &[named])]));
        // A method of an object, and a number that is no address.
        for place in ["r38:8 #10:8", "r38:8 #9000:8", "r38:8 #2000:4"] {
            let method = through(op(IntAdd, "u0:8", place));
            assert!(
                !may_be(&[(CODE, &[go(0x1040)]), (0x1040, &[method])]),
                "{place}"
            );
        }
        let own = through(op(Copy, "u0:8", "@2000:8"));
        assert!(may_be(&[(CODE, &[go(0x1040)]), (0x1040, &[own])]));
    }

    #[test]
    fn it_can_be_named_far_from_the_jump() {
        let place = op(IntAdd, "u0:8", "r30:8 r38:8");
        let named = |register| [vec![op(Copy, register, "#2000:8")], go(0x1040)];
        let jump = [through(place)];
        let far = |register| may_be(&[(CODE, &named(register)), (0x1040, &jump)]);
        assert!(far("r30:8"));
        assert!(!far("r18:8"), "the jump is not made from that");
    }

    #[test]
    fn the_address_can_be_kept_on_the_stack() {
        let set = |register| vec![op(Copy, register, "#1050:8")];
        let below = |down: u64| {
            let down = down.wrapping_neg();
            op(IntAdd, "u0:8", &format!("r20:8 #{down:x}:8"))
        };
        let put = |place| vec![below(place), op(Store, "", "#3:4 u0:8 r8:8")];
        let take = vec![below(16), op(Load, "r8:8", "#3:4 u0:8")];
        let found = |set: Vec<PcodeOp>, put: Vec<PcodeOp>, take: Vec<PcodeOp>| {
            let code = [set, put, take, vec![op(BranchInd, "", "r8:8")]];
            may_be(&[(CODE, &[go(0x1034)]), (0x1034, &code)])
        };
        assert!(found(set("r8:8"), put(16), take.clone()));
        assert!(!found(set("r8:8"), put(24), take.clone()), "elsewhere");
        assert!(!found(set("r18:8"), put(16), take), "another register");
        // Right where a register points.
        let put = vec![op(Store, "", "#3:4 r20:8 r8:8")];
        let take = vec![op(Load, "r8:8", "#3:4 r20:8")];
        assert!(found(set("r8:8"), put, take));
        // What an index picks may be another place each time.
        for (opcode, index) in [(IntAdd, "r20:8 r30:8"), (IntMult, "r20:8 #8:8")] {
            let picked = op(opcode, "u0:8", index);
            let put = vec![picked.clone(), op(Store, "", "#3:4 u0:8 r8:8")];
            let take = vec![picked, op(Load, "r8:8", "#3:4 u0:8")];
            assert!(!found(set("r8:8"), put, take), "{index}");
        }
    }

    #[test]
    fn what_goes_elsewhere_does_not_lead_to_the_jump() {
        let named = vec![op(Copy, "r30:8", "#2000:8")];
        let ask = vec![op(CBranch, "", "@1038:8 r38:1")];
        let over = vec![op(Copy, "r30:8", "r18:8")];
        let jump = through(op(IntAdd, "u0:8", "r30:8 r38:8"));
        assert!(may_be(&[
            (CODE, &[named, ask, go(0x1040)]),
            (0x1038, &[over, go(CODE)]),
            (0x1040, &[jump]),
        ]));
    }

    #[test]
    fn what_stands_right_above_the_jump_can_lead_to_it_all_the_same() {
        let found = |start: u64| {
            let named = vec![op(Copy, "r30:8", "#2000:8")];
            let made = vec![op(IntAdd, "r10:8", "r30:8 r38:8")];
            let jump = vec![op(BranchInd, "", "r10:8")];
            may_be(&[
                (CODE, &[named, go(start)]),
                (start, &[made, go(0x1040)]),
                (0x1040, &[jump]),
            ])
        };
        assert!(found(0x1038));
        assert!(!found(0x1030), "there is a gap");
    }

    #[test]
    fn what_was_written_over_does_not_count() {
        let place = op(IntAdd, "u0:8", "r30:8 r38:8");
        let named = vec![op(Copy, "r30:8", "#2000:8")];
        let over = |register| vec![op(Copy, register, "r18:8")];
        for (register, is_left) in [("r30:8", false), ("r10:8", true)] {
            let code = [named.clone(), over(register), through(place.clone())];
            let found = may_be(&[(CODE, &[go(0x1038)]), (0x1038, &code)]);
            assert_eq!(found, is_left, "{register}");
        }
    }
}

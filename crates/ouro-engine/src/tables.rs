//! Whether a jump to an address that was worked out can be one through a
//! table.
//!
//! Most of them are none: they are calls of a method at the end of a function.
//! A table is at an address that the code names, so one has to be found among
//! what the jump's address is made from. Asking that first is far cheaper than
//! finding where the jump goes.

use ouro_core::Opcode;
use ouro_sleigh::pcode::{CONST_SPACE, PcodeOp, Varnode};
use smallvec::{SmallVec, smallvec};

use crate::body::Body;
use crate::ground::Ground;

/// Looks back from a jump, at what its address is made from.
pub(crate) struct Search<'a> {
    pub body: &'a Body,
    pub ground: &'a Ground<'a>,
}

/// The registers and temporaries whose last value is still to be found.
type Wanted = SmallVec<[Varnode; 8]>;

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
        let mut wanted: Wanted = smallvec![];
        wanted.extend(op.inputs.first().copied());
        if wanted.iter().any(|held| self.is_address(held)) {
            return true;
        }
        self.found_before(index, &mut wanted) || self.found_anywhere(&wanted)
    }

    /// Whether the straight run of instructions up to the jump names an
    /// address that goes into what is wanted.
    fn found_before(&self, jump: usize, wanted: &mut Wanted) -> bool {
        let rows = &self.body.rows[..=jump];
        let mut next = rows[jump].end();
        for row in rows.iter().rev() {
            if row.end() != next || wanted.is_empty() {
                break;
            }
            next = row.address;
            let ops = self.body.ops_of(row).iter().rev();
            if ops.into_iter().any(|op| self.goes_into(op, wanted)) {
                return true;
            }
        }
        false
    }

    /// Take an operation that makes something wanted: from here on, what it
    /// reads is wanted in its place. True where one of that is an address.
    fn goes_into(&self, op: &PcodeOp, wanted: &mut Wanted) -> bool {
        let Some(made) = &op.output else {
            return false;
        };
        let before = wanted.len();
        wanted.retain(|held| !held.overlaps(made));
        if wanted.len() == before {
            return false;
        }
        let read = op.inputs.iter().filter(|held| held.space != CONST_SPACE);
        wanted.extend(read.copied());
        op.inputs.iter().any(|held| self.is_address(held))
    }

    /// Whether any instruction puts an address into a register that is still
    /// wanted, as one before a loop does for the jump in it.
    fn found_anywhere(&self, wanted: &Wanted) -> bool {
        let ops = self.body.rows.iter().flat_map(|row| self.body.ops_of(row));
        let mut named = ops.filter(|op| op.inputs.iter().any(|held| self.is_address(held)));
        named.any(|op| {
            let made = op.output.as_ref();
            made.is_some_and(|made| wanted.iter().any(|held| held.overlaps(made)))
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
    use ouro_core::Opcode::{Branch, BranchInd, Copy, IntAdd, Load};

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

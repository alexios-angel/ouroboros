//! Whose results are read.
//!
//! The code of a function does not say whether it gives something: it leaves
//! the registers for results as they happen to be, and so does one that gives
//! nothing. Its callers tell. One reads the register after the call, or hands
//! on what is in it as its own result. So each function is asked what becomes
//! of what its calls leave there, and what is handed on is followed up to
//! somebody who reads it.

use ouro_core::Opcode::{
    Branch, BranchInd, CBranch, Call, CallInd, IntEqual, IntLess, IntNotEqual, IntSBorrow,
    IntSLess, IntSub, IntXor, Return,
};
use ouro_sleigh::pcode::{PcodeOp, Varnode};
use rustc_hash::FxHashMap;

use crate::body::{Body, Row};
use crate::ground::{Ground, Job};
use crate::maker::Look;
use crate::order::Lists;
use crate::way::{address_of, ops_away};

/// How many instructions after a call are gone through at most.
// ponytail: a result counts as read where more would be needed.
const LONGEST: usize = 4096;

/// Some of the bytes of the two registers for results, one bit for each: the
/// lower eight are those of the first.
type Bytes = u16;

/// The register that a result comes in.
pub(crate) const FIRST: Bytes = 0x00FF;
/// The one for its upper half, where it is as wide as two.
pub(crate) const SECOND: Bytes = 0xFF00;
/// The lowest byte of each. No result is without it.
const LOWEST: Bytes = 0x0101;

/// What a function does with what it finds in the registers for results after
/// a call.
#[derive(Clone, Copy, Default, PartialEq, Eq, Debug)]
pub(crate) struct Use {
    /// The bytes that it reads.
    read: Bytes,
    /// Those that it gives back to who called it, of the lowest.
    handed_on: Bytes,
}

impl Use {
    /// What a function does with the results of one that it jumps to.
    const HANDED_ON: Self = Self {
        read: 0,
        handed_on: LOWEST,
    };

    /// What it may do with those of one that it goes to through memory.
    const ANYTHING: Self = Self {
        read: FIRST,
        handed_on: LOWEST,
    };

    fn and(&mut self, other: Self) {
        self.read |= other.read;
        self.handed_on |= other.handed_on;
    }
}

/// The bytes of the two registers that a place in memory or a register has a
/// part in.
fn bytes_of(place: &Varnode, job: Job<'_>) -> Bytes {
    let results = &job.ground.target.conventions.results;
    // Between the two is the one for numbers with a fraction.
    let of = |index: usize| {
        let result = results.get(index)?;
        let from = place.offset.max(result.offset);
        let end = |place: u64, size: u32| place + u64::from(size);
        let to = end(place.offset, place.size).min(end(result.offset, result.size));
        let is_part = place.space == result.space && from < to;
        is_part.then(|| (0xFF_u16 >> (8 - (to - from))) << (from - result.offset))
    };
    of(0).unwrap_or(0) | of(2).unwrap_or(0) << 8
}

/// The bytes that an operation reads.
fn read_by(op: &PcodeOp, job: Job<'_>) -> Bytes {
    // What is taken from itself or compared with itself says nothing of it.
    let is_with_itself = matches!(
        op.opcode,
        IntXor | IntSub | IntEqual | IntNotEqual | IntLess | IntSLess | IntSBorrow
    );
    if is_with_itself && op.inputs[0] == op.inputs[1] {
        return 0;
    }
    let read = op.inputs.iter().map(|held| bytes_of(held, job));
    read.fold(0, |all, one| all | one)
}

/// Those of the bytes that are read which are still as a call left them. In the
/// register for the upper half that is nothing without its lowest byte: who
/// sets a flag there and reads all of it wants nothing but the flag.
const fn seen_in(read: Bytes, left: Bytes) -> Bytes {
    if left & LOWEST & SECOND == 0 {
        read & left & FIRST
    } else {
        read & left
    }
}

/// Follows what a call leaves in the registers for results.
struct After<'a> {
    job: Job<'a>,
    body: &'a Body,
    /// The instructions to go on from, each with the bytes that are still as
    /// the call left them.
    work: Vec<(usize, Bytes)>,
    /// The bytes that some way came with to an instruction that is jumped to.
    seen: FxHashMap<usize, Bytes>,
    found: Use,
}

impl<'a> After<'a> {
    /// What becomes of the results of the call that is operation `at` of an
    /// instruction.
    fn call(job: Job<'a>, body: &'a Body, row: usize, at: usize) -> Use {
        let mut after = Self {
            job,
            body,
            work: Vec::new(),
            seen: FxHashMap::default(),
            found: Use::default(),
        };
        let rest = &body.ops_of(&body.rows[row])[at + 1..];
        let left = after.through(rest, FIRST | SECOND);
        after.leave(row, left);
        after.follow();
        after.found
    }

    fn follow(&mut self) {
        let mut gone = 0;
        while let Some((row, left)) = self.work.pop() {
            gone += 1;
            if gone > LONGEST {
                self.found.read |= left & FIRST;
                return;
            }
            let left = self.through(self.body.ops_of(&self.body.rows[row]), left);
            self.leave(row, left);
        }
    }

    /// Go through operations, and give the bytes that are left as they were.
    fn through(&mut self, ops: &[PcodeOp], mut left: Bytes) -> Bytes {
        // What a jump within the instruction may go over does not count.
        let mut jumped_over = 0;
        for (at, op) in ops.iter().enumerate() {
            self.found.read |= seen_in(read_by(op, self.job), left);
            let written = match op.opcode {
                Return => {
                    self.found.handed_on |= left & LOWEST;
                    FIRST | SECOND
                }
                Call | CallInd => FIRST | SECOND,
                _ => {
                    let made = self.job.ground.target.made_by(op);
                    made.map_or(0, |made| bytes_of(&made, self.job))
                }
            };
            if at >= jumped_over {
                left &= !written;
            }
            if matches!(op.opcode, Branch | CBranch | BranchInd) {
                let to = ops_away(op).and_then(|away| at.checked_add_signed(away as isize));
                jumped_over = jumped_over.max(to.unwrap_or(ops.len()));
            }
        }
        left
    }

    /// Go on to wherever control goes from an instruction.
    fn leave(&mut self, index: usize, left: Bytes) {
        let row = &self.body.rows[index];
        if left == 0 {
            return;
        }
        if row.falls {
            self.go_to(row.end(), left);
        }
        for op in self.body.ops_of(row) {
            if let Some(target) = address_of(op) {
                self.go_to(target, left);
            } else if op.opcode == BranchInd {
                self.go_anywhere(row, left);
            }
        }
    }

    /// Follow a jump to an address that is worked out.
    fn go_anywhere(&mut self, row: &Row, left: Bytes) {
        match self.job.jumps.get(&row.address) {
            Some(targets) => targets.iter().for_each(|to| self.go_to(*to, left)),
            None => self.found.read |= left & FIRST,
        }
    }

    fn go_to(&mut self, address: u64, left: Bytes) {
        if self.job.is_other_function(address) {
            self.found.handed_on |= left & LOWEST;
            return;
        }
        let Some(row) = self.body.index_of(address) else {
            // Nobody can read what is there.
            self.found.read |= left & FIRST;
            return;
        };
        let seen = self.seen.entry(row).or_default();
        let new = left & !*seen;
        *seen |= left;
        if new != 0 {
            self.work.push((row, new));
        }
    }
}

/// The functions that one calls, with what it does with the result of each call.
fn results_in(body: &Body, job: Job<'_>) -> impl Iterator<Item = (u64, Use)> {
    let rows = body.rows.iter().enumerate();
    rows.flat_map(move |(row, instruction)| {
        let ops = body.ops_of(instruction).iter().enumerate();
        let calls = ops.filter(|(_, op)| op.opcode == Call);
        calls.map(move |(at, op)| (op.inputs[0].offset, After::call(job, body, row, at)))
    })
}

/// The functions that one calls or jumps to, each once and the lowest address
/// first, with what it does with what they give.
pub(crate) fn called_by(body: &Body, job: Job<'_>) -> Vec<(u64, Use)> {
    let mut called: Vec<_> = body.calls.iter().map(|to| (*to, Use::default())).collect();
    called.extend(results_in(body, job));
    let known = job.jumps.values().flatten().copied();
    let jumps = body.rows.iter().flat_map(|row| body.ops_of(row));
    let jumps = jumps.filter_map(address_of).chain(known);
    let away = jumps.filter(|to| job.is_other_function(*to));
    called.extend(away.map(|to| (to, Use::HANDED_ON)));
    called.sort_unstable_by_key(|one| one.0);
    called.dedup_by(|later, first| {
        let is_same = later.0 == first.0;
        if is_same {
            first.1.and(later.1);
        }
        is_same
    });
    called
}

/// Whom each function calls, and what becomes of what those give.
pub(crate) struct Calls {
    /// The functions that each calls, by their numbers.
    pub lists: Lists,
    /// For each call of the lists, one after the other.
    uses: Vec<Use>,
    /// Whether all functions were looked at.
    is_whole: bool,
}

impl Calls {
    pub fn of(ground: &Ground<'_>, looks: &[Option<Look>]) -> Self {
        let mut calls = Self {
            lists: Lists::new(),
            uses: Vec::new(),
            is_whole: looks.iter().all(Option::is_some),
        };
        for look in looks.iter().map(Option::as_ref) {
            let called = look.into_iter().flat_map(|look| look.calls.iter().copied());
            let chosen = look.into_iter().flat_map(|look| &look.chosen);
            let chosen = chosen.filter_map(|(slot, _)| ground.choices.get(slot));
            let called = called.chain(chosen.flatten().map(|to| (*to, Use::ANYTHING)));
            let known = |(to, made)| Some((ground.functions.index_of(to)?, made));
            let uses = &mut calls.uses;
            calls
                .lists
                .push(called.filter_map(known).map(|(index, made)| {
                    uses.push(made);
                    index as u32
                }));
        }
        calls
    }

    /// Whether all functions were looked at, so that no caller is unseen.
    pub const fn is_whole(&self) -> bool {
        self.is_whole
    }

    /// For each function, whether somebody reads what it leaves in a register
    /// for results. `is_called_unseen` says of whom not all callers are seen.
    pub fn read(&self, register: Bytes, is_called_unseen: impl Fn(usize) -> bool) -> Vec<bool> {
        let mut read = vec![false; self.lists.len()];
        let mut work = Vec::new();
        for index in 0..self.lists.len() {
            let calls = self.lists.of(index).iter().zip(self.uses_of(index));
            let read_here = calls.filter(|(_, made)| made.read & register != 0);
            work.extend(read_here.map(|(callee, _)| *callee));
            if is_called_unseen(index) {
                work.push(index as u32);
            }
        }
        while let Some(index) = work.pop() {
            let index = index as usize;
            if std::mem::replace(&mut read[index], true) {
                continue;
            }
            let calls = self.lists.of(index).iter().zip(self.uses_of(index));
            let handed_on = calls.filter(|(_, made)| made.handed_on & register != 0);
            work.extend(handed_on.map(|(callee, _)| *callee));
        }
        read
    }

    fn uses_of(&self, index: usize) -> &[Use] {
        &self.uses[self.lists.range_of(index)]
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{Copy, IntAdd};

    use super::*;
    use crate::ground::{Functions, Jumps};
    use crate::testing::{CODE, body, ground, op};

    /// Another function of the program, one that is none, and one further on.
    const OTHER: u64 = CODE + 0x800;
    const THIRD: u64 = 0x1900;

    const NOTHING: Use = Use {
        read: 0,
        handed_on: 0,
    };

    fn call(address: u64) -> PcodeOp {
        op(Call, "", &format!("@{address:x}:8"))
    }

    fn back() -> PcodeOp {
        op(Return, "", "u0:8")
    }

    /// What a function does with the result of its first call, after which it
    /// goes on with these instructions.
    fn after(code: &[&[PcodeOp]]) -> Use {
        let (ground, jumps) = (ground(b""), Jumps::default());
        let first: &[PcodeOp] = &[call(THIRD)];
        let code = [&[first], code].concat();
        let body = body(&ground, &jumps, &code);
        let called = called_by(&body, ground.job(CODE, &jumps));
        let to: Vec<u64> = called.iter().map(|called| called.0).collect();
        let mut wanted = body.calls;
        wanted.sort_unstable();
        wanted.dedup();
        assert_eq!(to, wanted);
        called.iter().find(|called| called.0 == THIRD).unwrap().1
    }

    #[test]
    fn a_result_is_read_or_forgotten() {
        let read = |bytes| Use {
            read: bytes,
            handed_on: 0,
        };
        let new = [op(Copy, "r0:8", "#1:8"), op(Copy, "r10:8", "#1:8")];
        let read_it = [op(IntAdd, "r8:8", "r0:8 #1:8")];
        assert_eq!(after(&[&read_it, &new, &[back()]]), read(FIRST));
        assert_eq!(after(&[&new, &read_it, &[back()]]), NOTHING);
        // Bytes one and two are read, and then four and five of the other.
        let parts = [op(Copy, "r8:2", "r1:2"), op(Copy, "r8:2", "r14:2")];
        assert_eq!(after(&[&parts, &new, &[back()]]), read(0x3006));
        // Its low half is new, and only that is read.
        let low = [op(Copy, "r0:4", "#1:4"), op(IntAdd, "r8:4", "r0:4 #1:4")];
        assert_eq!(after(&[&low, &new, &[back()]]), read(0));
        // Of the upper half nothing is read without its lowest byte.
        let flag = [op(Copy, "r10:1", "#1:1"), op(IntAdd, "r8:4", "r10:4 #1:4")];
        assert_eq!(after(&[&flag, &new, &[back()]]), read(0));
        let nought = [op(IntXor, "r0:8", "r0:8 r0:8")];
        assert_eq!(after(&[&nought, &[back()]]), NOTHING.handing_on(SECOND));
        // Nor is it asked for where it is taken from itself with the carry.
        let borrow = [
            op(IntLess, "r300:1", "r10:4 r10:4"),
            op(IntSub, "u0:4", "r10:4 r10:4"),
            op(IntSub, "r10:4", "u0:4 u8:4"),
            op(ouro_core::Opcode::IntZExt, "r10:8", "r10:4"),
        ];
        assert_eq!(after(&[&borrow, &[back()]]), NOTHING.handing_on(FIRST));
        // The kernel leaves its answer there.
        let entered = [op(ouro_core::Opcode::CallOther, "", "#1:4")];
        assert_eq!(after(&[&entered, &[back()]]), NOTHING.handing_on(SECOND));
    }

    impl Use {
        fn handing_on(self, registers: Bytes) -> Self {
            Self {
                handed_on: registers & LOWEST,
                ..self
            }
        }
    }

    #[test]
    fn a_result_is_handed_on() {
        let both = NOTHING.handing_on(FIRST | SECOND);
        assert_eq!(after(&[&[back()]]), both);
        assert_eq!(after(&[&[op(Branch, "", "@1800:8")]]), both);
        // It is that of the second call.
        assert_eq!(after(&[&[call(OTHER)], &[back()]]), NOTHING);
        // What stands behind a jump may not happen, but what it goes to does.
        let over = op(CBranch, "", "#2:8 r8:1");
        let new = || op(Copy, "r0:8", "#1:8");
        assert_eq!(after(&[&[over.clone(), new()], &[back()]]), both);
        let away = op(CBranch, "", "@1008:8 r8:1");
        assert_eq!(after(&[&[away, new()], &[back()]]), both);
        let joined = [over, op(Copy, "r8:8", "#1:8"), new()];
        assert_eq!(after(&[&joined, &[back()]]), NOTHING.handing_on(SECOND));
    }

    #[test]
    fn every_way_from_a_call_counts() {
        let test = [
            op(IntNotEqual, "u0:1", "r8:8 #0:8"),
            op(CBranch, "", "@1010:8 u0:1"),
        ];
        let new = [op(Copy, "r0:8", "#1:8")];
        let read = [op(Copy, "r8:8", "r0:8")];
        let found = after(&[&test, &new, &[back()], &read, &[back()]]);
        let on = NOTHING.handing_on(FIRST | SECOND);
        assert_eq!(found, Use { read: FIRST, ..on });
        // It goes round and round.
        assert_eq!(after(&[&[op(Branch, "", "@1004:8")]]), NOTHING);
        // Nobody knows where it goes.
        let lost = after(&[&[op(BranchInd, "", "r8:8")]]);
        assert_eq!(lost.read, FIRST);
    }

    /// The functions whose result is read, where each has these calls. The
    /// first two are called by somebody who is not seen. The last can also be
    /// chosen for the place 8 in memory when the program starts.
    fn read(calls: &[&[(usize, Use)]], through: Option<usize>) -> Vec<usize> {
        let last = calls.len() as u64 - 1;
        let mut ground = ground(b"");
        ground.functions = Functions::new((0..=last).collect());
        ground.choices.insert(8, vec![last]);
        let look = |(index, calls): (usize, &&[(usize, Use)])| Look {
            calls: calls.iter().map(|one| (one.0 as u64, one.1)).collect(),
            chosen: vec![(8, 0); usize::from(through == Some(index))],
            ..Look::default()
        };
        let looks: Vec<_> = calls
            .iter()
            .enumerate()
            .map(|one| Some(look(one)))
            .collect();
        let calls = Calls::of(&ground, &looks);
        let read = calls.read(FIRST, |index| index < 2);
        (0..read.len()).filter(|index| read[*index]).collect()
    }

    #[test]
    fn what_is_handed_on_is_followed() {
        let on = Use::HANDED_ON;
        let seen = Use {
            read: FIRST,
            handed_on: 0,
        };
        let upper = Use {
            read: SECOND,
            handed_on: SECOND,
        };
        let calls: [&[_]; 9] = [
            &[(2, on), (3, NOTHING)],
            &[(4, upper)],
            &[(5, on)],
            &[(6, seen)],
            &[(4, on), (7, on)],
            &[],
            &[(8, on)],
            &[],
            &[],
        ];
        assert_eq!(read(&calls, None), [0, 1, 2, 5, 6, 8]);
        let calls: [&[_]; 4] = [&[], &[], &[], &[]];
        assert_eq!(read(&calls, None), [0, 1]);
        assert_eq!(read(&calls, Some(2)), [0, 1, 3]);
    }

    #[test]
    fn not_all_callers_are_seen_where_somebody_was_not_looked_at() {
        let seen = || Some(Look::default());
        let is_whole = |last| Calls::of(&ground(b""), &[seen(), last]).is_whole();
        assert!(is_whole(seen()) && !is_whole(None));
    }
}

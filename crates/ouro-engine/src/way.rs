//! How control gets from one instruction of a function to another.

use ouro_core::Opcode;
use ouro_core::number::{Number, signed};
use ouro_sleigh::pcode::{CONST_SPACE, Op, Varnode};
use rustc_hash::{FxHashMap, FxHashSet};
use smallvec::SmallVec;

use crate::body::Body;
use crate::ground::Job;
use crate::target::Target;

/// How many instructions back a way is followed.
const LONGEST: usize = 64;

/// An instruction that control comes from.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Passed {
    /// Its index in the function.
    pub row: usize,
    /// Whether control goes on from there by its jump.
    pub jumps: bool,
}

/// How the instructions of a function lead to one another.
pub(crate) struct Ways<'a> {
    body: &'a Body,
    target: &'a Target,
    entry: u64,
    /// The indices of those that jump to an address.
    from: FxHashMap<u64, SmallVec<[usize; 2]>>,
}

impl<'a> Ways<'a> {
    pub fn of(job: Job<'a>, body: &'a Body) -> Self {
        let mut from: FxHashMap<u64, SmallVec<[usize; 2]>> = FxHashMap::default();
        for (index, row) in body.rows.iter().enumerate() {
            // One that jumps over the rest of itself goes on as any other.
            let named = body.ops_of(row).iter().filter_map(address_of);
            let named = named.filter(|target| *target != row.end());
            let known = job.jumps.get(&row.address).into_iter().flatten();
            for target in named.chain(known.copied()) {
                from.entry(target).or_default().push(index);
            }
        }
        Self {
            body,
            target: job.ground.target,
            entry: job.entry,
            from,
        }
    }

    /// The instructions that control must come through to get to the one of
    /// index `to`, the nearest first.
    ///
    /// The way ends where there are two, at a call, and where it gets long.
    pub fn to(&self, to: usize) -> Vec<Passed> {
        let mut way: Vec<Passed> = Vec::new();
        while way.len() < LONGEST {
            let at = way.last().map_or(to, |last| last.row);
            match self.before(at)[..] {
                [before] if is_simple(self.ops(before.row)) => way.push(before),
                _ => break,
            }
        }
        way
    }

    /// The instructions that may have been the last to write a register when
    /// control gets to the one of index `to`. None where the register can also
    /// be as it was on entry, or as a call left it.
    pub fn writers(&self, to: usize, register: &Varnode) -> Option<Vec<usize>> {
        let (mut writers, mut work) = (Vec::new(), vec![to]);
        let mut seen = FxHashSet::default();
        while let Some(at) = work.pop() {
            let before = self.before(at);
            let new = before.iter().map(|before| before.row);
            let new = new.filter(|row| seen.insert(*row));
            let (written, others): (Vec<_>, Vec<_>) =
                new.partition(|row| self.writes(*row, register));
            if before.is_empty() || others.iter().any(|row| self.may_change(*row, register)) {
                return None;
            }
            writers.extend(written);
            work.extend(others);
        }
        Some(writers)
    }

    /// The instructions that control can come from to the one of index `at`.
    /// There is none for the first of the function: who calls it is not known.
    fn before(&self, at: usize) -> SmallVec<[Passed; 2]> {
        let rows = &self.body.rows;
        let address = rows[at].address;
        let mut before = SmallVec::new();
        if address == self.entry {
            return before;
        }
        let goes_on = |above: &usize| rows[*above].falls && rows[*above].end() == address;
        let above = at.checked_sub(1).filter(goes_on);
        before.extend(above.map(|row| Passed { row, jumps: false }));
        let from = self.from.get(&address).into_iter().flatten();
        before.extend(from.map(|row| Passed {
            row: *row,
            jumps: true,
        }));
        before
    }

    fn ops(&self, row: usize) -> impl Iterator<Item = Op<'a>> {
        self.body.ops_of(&self.body.rows[row]).iter()
    }

    fn writes(&self, row: usize, register: &Varnode) -> bool {
        let mut made = self.ops(row).filter_map(|op| self.target.made_by(op));
        made.any(|made| made.overlaps(register))
    }

    /// Whether an instruction calls a function that may change a register.
    fn may_change(&self, row: usize, register: &Varnode) -> bool {
        let mut ops = self.ops(row);
        ops.any(|op| matches!(op.opcode, Opcode::Call | Opcode::CallInd))
            && !self.target.is_kept(register)
    }
}

/// Whether an instruction with these operations calls nothing, goes to no
/// address that is worked out, and does nothing twice.
pub(crate) fn is_simple<'a>(mut ops: impl Iterator<Item = Op<'a>>) -> bool {
    use Opcode::{Branch, BranchInd, CBranch, Call, CallInd, Return};
    ops.all(|op| match op.opcode {
        BranchInd | Call | CallInd | Return => false,
        Branch => op.inputs[0].space != CONST_SPACE,
        CBranch => ops_away(op).is_none_or(|away| away > 0),
        _ => true,
    })
}

/// The address that an operation jumps to, on a condition or in any case.
pub(crate) fn address_of(op: Op<'_>) -> Option<u64> {
    let is_jump = matches!(op.opcode, Opcode::Branch | Opcode::CBranch);
    let target = op.inputs.first().filter(|_| is_jump)?;
    (target.space != CONST_SPACE).then_some(target.offset)
}

/// How many operations away a jump goes that stays within its instruction.
pub(crate) fn ops_away(op: Op<'_>) -> Option<i64> {
    let target = op.inputs.first()?;
    let is_within = target.space == CONST_SPACE;
    let away = is_within.then(|| signed(Number::from(target.offset), target.size));
    away.flatten()
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{Branch, CBranch, Call, Copy, Return};
    use ouro_sleigh::pcode::PcodeOp;

    use super::*;
    use crate::ground::Jumps;
    use crate::testing::{CODE, body, ground, op, varnode};

    /// Eight instructions: the second and the third jump to the sixth or go on,
    /// and the sixth jumps to the last or goes on. The first and the third write
    /// register 8.
    fn ways(ask: impl Fn(&Ways<'_>)) {
        let (ground, jumps) = (ground(b""), Jumps::default());
        let back = [op(Return, "", "r0:8")];
        let code: [&[PcodeOp]; 8] = [
            &[op(Copy, "r8:8", "#1:8")],
            &[op(CBranch, "", "@1014:8 r38:1")],
            &[op(Copy, "r8:8", "#2:8"), op(CBranch, "", "@1014:8 r30:1")],
            &[op(Call, "", "@1800:8")],
            &[op(Copy, "u0:1", "#0:1")],
            &[op(CBranch, "", "@101c:8 r38:1")],
            &back,
            &back,
        ];
        let body = body(&ground, &jumps, &code);
        ask(&Ways::of(ground.job(CODE, &jumps), &body));
    }

    #[test]
    fn a_way_ends_where_two_meet_and_at_a_call() {
        ways(|ways| {
            let rows = |to| {
                let way = ways.to(to).into_iter();
                way.map(|passed| (passed.row, passed.jumps))
                    .collect::<Vec<_>>()
            };
            assert_eq!(rows(2), [(1, false), (0, false)], "up to the start");
            assert_eq!(rows(6), [(5, false)], "the sixth has three before it");
            assert_eq!(rows(7), [(5, true)], "nothing goes on after a return");
            assert_eq!(rows(5), []);
            assert_eq!(rows(4), [], "a call is before the fifth");
        });
    }

    #[test]
    fn those_that_wrote_a_register_last_are_found() {
        ways(|ways| {
            let register = varnode("r8:8");
            assert_eq!(ways.writers(2, &register), Some(vec![0]));
            assert_eq!(ways.writers(5, &register), None, "the call may change it");
            assert_eq!(ways.writers(1, &varnode("r9:1")), Some(vec![0]));
            assert_eq!(ways.writers(1, &varnode("r10:8")), None, "nobody wrote it");
        });
    }

    #[test]
    fn a_jump_within_an_instruction_is_simple_if_it_goes_on() {
        let is_simple = |op: PcodeOp| is_simple(std::iter::once(Op::from(&op)));
        let jump = |away: &str| op(CBranch, "", &format!("#{away}:4 r38:1"));
        assert!(is_simple(jump("2")));
        assert!(!is_simple(jump("fffffffe")), "it does something twice");
        assert!(!is_simple(jump("0")), "it never ends");
        assert!(!is_simple(op(Branch, "", "#2:4")));
        assert!(is_simple(op(Branch, "", "@1000:8")));
        assert!(!is_simple(op(Call, "", "@1800:8")));
    }
}

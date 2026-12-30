//! What a register holds at a place in a function.

use ouro_core::number::Number;
use ouro_sleigh::pcode::Varnode;

use crate::body::Body;
use crate::ground::Job;
use crate::slice::{Piece, Ran, Slice};
use crate::way::{Passed, Ways, is_simple};

/// A place in a function: the index of an instruction, and that of the
/// operation in it that comes next.
pub(crate) type At = (usize, usize);

/// The code of a function, to ask what its registers hold.
pub(crate) struct Code<'a> {
    job: Job<'a>,
    body: &'a Body,
    ways: Ways<'a>,
}

impl<'a> Code<'a> {
    pub fn new(job: Job<'a>, body: &'a Body) -> Self {
        let ways = Ways::of(job, body);
        Self { job, body, ways }
    }

    /// What a register depends on at a place.
    pub fn slice(&self, at: At, asked: Varnode) -> Slice<'a> {
        let way = self.ways.to(at.0);
        let start = way.last().map_or(at.0, |first| first.row);
        let mut slice = self.along(&way, at, asked);
        slice.settle(|register| self.always(start, register));
        slice
    }

    /// The number that a register holds at a place, if that is known.
    pub fn number(&self, at: At, register: Varnode) -> Option<Number> {
        self.slice(at, register).run().held
    }

    /// The number that a register holds before the instruction of index `to`,
    /// if it is the same wherever control comes from.
    fn always(&self, to: usize, register: &Varnode) -> Option<Number> {
        let writers = self.ways.writers(to, register)?;
        let mut numbers = writers.iter().map(|row| self.written(*row, *register));
        let first = numbers.next()??;
        numbers.all(|number| number == Some(first)).then_some(first)
    }

    /// The number that a register holds after the instruction that wrote it.
    fn written(&self, row: usize, register: Varnode) -> Option<Number> {
        let ops = self.body.ops_of(&self.body.rows[row]);
        if !is_simple(ops) {
            return None;
        }
        let way = self.ways.to(row);
        let ran: Ran = self.along(&way, (row, ops.len()), register).run();
        ran.held.filter(|_| !ran.is_turned_away)
    }

    fn along(&self, way: &[Passed], (row, next): At, asked: Varnode) -> Slice<'a> {
        let last = Passed { row, jumps: false };
        let passed = std::iter::once(&last).chain(way);
        let pieces = passed.enumerate().map(|(away, passed)| {
            let row = &self.body.rows[passed.row];
            let ops = self.body.ops_of(row);
            Piece {
                ops: if away == 0 { &ops[..next] } else { ops },
                end: row.end(),
                jumps: passed.jumps,
            }
        });
        Slice::new(self.job.ground, pieces, asked)
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{
        Branch, CBranch, Call, Copy, IntAdd, IntMult, IntZExt, Load, Return, Store,
    };
    use ouro_sleigh::pcode::PcodeOp;

    use super::*;
    use crate::ground::Jumps;
    use crate::testing::{body, ground, op, varnode};

    /// The number in a register before the last of these instructions.
    fn number(code: &[&[PcodeOp]], register: &str) -> Option<u64> {
        let (ground, jumps) = (ground(b""), Jumps::default());
        let body = body(&ground, &jumps, code);
        let job = ground.job(crate::testing::CODE, &jumps);
        let code = Code::new(job, &body);
        let number = code.number((body.rows.len() - 1, 0), varnode(register))?;
        u64::try_from(number).ok()
    }

    fn end() -> [PcodeOp; 1] {
        [op(Return, "", "r0:8")]
    }

    #[test]
    fn a_number_is_followed_through_what_is_made_of_it() {
        let set = [op(Copy, "r8:8", "#5:8")];
        let made = [
            op(IntMult, "u0:8", "r8:8 #4:8"),
            op(IntAdd, "r8:8", "u0:8 #2:8"),
        ];
        assert_eq!(number(&[&set, &made, &end()], "r8:8"), Some(22));
        assert_eq!(number(&[&made, &end()], "r8:8"), None, "of what it is made");
    }

    #[test]
    fn a_register_can_be_written_in_parts() {
        let whole = [op(Copy, "r8:8", "#1122334455667788:8")];
        let part = [op(Copy, "r9:1", "#ff:1")];
        let code: [&[PcodeOp]; 3] = [&whole, &part, &end()];
        assert_eq!(number(&code, "r8:8"), Some(0x1122_3344_5566_ff88));
        assert_eq!(number(&code, "r8:2"), Some(0xff88));
        assert_eq!(number(&code, "r9:1"), Some(0xff));
        assert_eq!(number(&code, "ra:2"), Some(0x5566));
    }

    #[test]
    fn a_widened_number_has_nought_above() {
        // Nobody knows what is in register 0.
        let wide = [op(IntZExt, "r8:8", "r0:4")];
        let low = [op(Copy, "r8:4", "#7:4")];
        let code: [&[PcodeOp]; 3] = [&wide, &low, &end()];
        assert_eq!(number(&code, "r8:8"), Some(7));
        assert_eq!(number(&[&wide, &end()], "r8:8"), None);
        assert_eq!(number(&[&wide, &end()], "rc:4"), Some(0));
    }

    #[test]
    fn what_is_kept_on_the_stack_is_found_there() {
        let put = [
            op(IntAdd, "u0:8", "r20:8 #fffffffffffffff8:8"),
            op(Store, "", "#3:4 u0:8 #2a:8"),
        ];
        let take = [
            op(IntAdd, "u0:8", "r20:8 #fffffffffffffff8:8"),
            op(Load, "r8:8", "#3:4 u0:8"),
        ];
        assert_eq!(number(&[&put, &take, &end()], "r8:8"), Some(42));
        // A store to nobody knows where may have changed it.
        let anywhere = [
            op(Load, "u8:8", "#3:4 r38:8"),
            op(Copy, "u8:4", "r0:4"),
            op(Store, "", "#3:4 u8:8 #0:8"),
        ];
        let code: [&[PcodeOp]; 4] = [&put, &anywhere, &take, &end()];
        assert_eq!(number(&code, "r8:8"), None);
    }

    #[test]
    fn it_has_to_be_the_same_on_every_way() {
        let code = |other: &str, between: PcodeOp| {
            let branch = [op(CBranch, "", "@100c:8 r38:1")];
            let one = [op(Copy, "r18:8", "#1:8"), op(Branch, "", "@1010:8")];
            let (set, between, end) = ([op(Copy, "r18:8", other)], [between], end());
            number(&[&branch, &one, &end, &set, &between, &end], "r18:8")
        };
        let nothing = || op(Copy, "u0:1", "#0:1");
        assert_eq!(code("#1:8", nothing()), Some(1));
        assert_eq!(code("#2:8", nothing()), None);
        assert_eq!(code("r38:8", nothing()), None);
        // Whoever is called keeps register 18.
        assert_eq!(code("#1:8", op(Call, "", "@1800:8")), Some(1));
    }

    #[test]
    fn a_call_may_change_a_register_that_nobody_keeps() {
        let set = [op(Copy, "r8:8", "#1:8")];
        let call = [op(Call, "", "@1800:8")];
        assert_eq!(number(&[&set, &call, &end()], "r8:8"), None);
        let kept = [op(Copy, "r18:8", "#1:8")];
        assert_eq!(number(&[&kept, &call, &end()], "r18:8"), Some(1));
    }

    #[test]
    fn an_instruction_may_skip_what_it_writes() {
        let code = |condition: &str| {
            let set = [op(Copy, "r8:8", "#1:8")];
            let skip = [
                op(CBranch, "", &format!("#2:4 {condition}")),
                op(Copy, "r8:8", "#2:8"),
            ];
            number(&[&set, &skip, &end()], "r8:8")
        };
        assert_eq!(code("#1:1"), Some(1));
        assert_eq!(code("#0:1"), Some(2));
        assert_eq!(code("r38:1"), None, "nobody knows");
    }
}

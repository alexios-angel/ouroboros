//! What a register holds at a place in a function.

use ouro_core::number::Number;
use ouro_sleigh::pcode::Varnode;

use crate::body::Body;
use crate::ground::Job;
use crate::slice::{Few, Piece, Slice};
use crate::way::{Passed, Ways, is_simple};

/// A place in a function: the index of an instruction, and that of the
/// operation in it that comes next.
pub(crate) type At = (usize, usize);

/// The most numbers that are few.
const FEW: usize = 8;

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
        slice.settle(|register| self.before(start, register));
        slice
    }

    /// The number that a register holds at a place, if that is known.
    pub fn number(&self, at: At, register: Varnode) -> Option<Number> {
        self.slice(at, register).run().held
    }

    /// The few numbers that a register may hold before the instruction of index
    /// `to`: one is not known where control comes from.
    fn before(&self, to: usize, register: &Varnode) -> Option<Few> {
        let mut few = Few::new();
        for row in self.ways.writers(to, register)? {
            few.extend(self.written(row, *register)?);
            few.sort_unstable();
            few.dedup();
            if few.len() > FEW {
                return None;
            }
        }
        (!few.is_empty()).then_some(few)
    }

    /// The few numbers that a register may hold after the instruction that wrote
    /// it.
    fn written(&self, row: usize, register: Varnode) -> Option<Few> {
        let ops = self.body.ops_of(&self.body.rows[row]);
        if !is_simple(ops.iter()) {
            return None;
        }
        let way = self.ways.to(row);
        self.along(&way, (row, ops.count()), register).numbers()
    }

    fn along(&self, way: &[Passed], (row, next): At, asked: Varnode) -> Slice<'a> {
        let last = Passed { row, jumps: false };
        let passed = std::iter::once(&last).chain(way);
        let pieces = passed.enumerate().map(|(away, passed)| {
            let row = &self.body.rows[passed.row];
            let ops = self.body.ops_of(row);
            Piece {
                ops: if away == 0 { ops.before(next) } else { ops },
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
    use crate::testing::{CODE, body, ground, op, varnode};

    /// The few numbers that a register may hold before the last of these
    /// instructions.
    fn few(code: &[&[PcodeOp]], register: &str) -> Option<Vec<u64>> {
        let (ground, jumps) = (ground(b""), Jumps::default());
        let body = body(&ground, &jumps, code);
        let code = Code::new(ground.job(CODE, &jumps), &body);
        let (at, register) = ((body.rows.len() - 1, 0), varnode(register));
        let numbers = code.slice(at, register).numbers()?;
        let only = numbers.first().filter(|_| numbers.len() == 1);
        assert_eq!(code.number(at, register), only.copied());
        numbers.into_iter().map(|one| one.try_into().ok()).collect()
    }

    /// The number that it holds, if there is only one.
    fn number(code: &[&[PcodeOp]], register: &str) -> Option<u64> {
        few(code, register).filter(|few| few.len() == 1)?.pop()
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

    /// What a register may hold after an instruction to which control comes
    /// from each of those that put these numbers into register 18.
    fn few_after(numbers: &[&str], last: PcodeOp, register: &str) -> Option<Vec<u64>> {
        let after = format!("@{:x}:8 r38:1", CODE + 8 * numbers.len() as u64);
        let set = |number: &&str| [op(Copy, "r18:8", number), op(CBranch, "", &after)];
        let mut code: Vec<PcodeOp> = numbers.iter().flat_map(set).collect();
        code.extend([last, op(Return, "", "r0:8")]);
        let code: Vec<&[PcodeOp]> = code.iter().map(std::slice::from_ref).collect();
        few(&code, register)
    }

    #[test]
    fn a_register_may_hold_one_of_a_few_numbers() {
        let nothing = || op(Copy, "u0:1", "#0:1");
        let after = |numbers: &[&str]| few_after(numbers, nothing(), "r18:8");
        assert_eq!(after(&["#7:8", "#5:8", "#7:8"]), Some(vec![5, 7]));
        assert_eq!(after(&["#5:8", "#5:8"]), Some(vec![5]));
        assert_eq!(after(&["#5:8", "r38:8"]), None, "one is not known");
        let many = [
            "#1:8", "#2:8", "#3:8", "#4:8", "#5:8", "#6:8", "#7:8", "#8:8", "#9:8",
        ];
        assert_eq!(after(&many[1..]), Some((2..=9).collect()));
        assert_eq!(after(&many), None, "too many");
    }

    #[test]
    fn what_is_made_of_one_of_a_few_numbers_is_so_too() {
        let after = |made: &str| few_after(&["#7:8", "#5:8"], op(IntMult, "r8:8", made), "r8:8");
        assert_eq!(after("r18:8 #4:8"), Some(vec![20, 28]));
        assert_eq!(after("r18:8 r38:8"), None, "of one more that is not known");
    }

    #[test]
    fn an_instruction_may_write_one_of_two_numbers() {
        let set = [op(Copy, "r8:8", "#1:8")];
        let pick = |condition: &str| {
            let skip = op(CBranch, "", &format!("#2:4 {condition}"));
            [skip, op(Copy, "r8:8", "#2:8")]
        };
        let (one, other, always) = (pick("r38:1"), pick("r30:1"), pick("#1:1"));
        let code: [&[PcodeOp]; 3] = [&set, &one, &end()];
        assert_eq!(few(&code, "r8:8"), Some(vec![2, 1]));
        assert_eq!(few(&code[1..], "r8:8"), None, "one is not known");
        // Two conditions that nobody knows are too much to ask.
        assert_eq!(few(&[&set, &one, &other, &end()], "r8:8"), None);
        let sure = few(&[&set, &one, &always, &end()], "r8:8");
        assert_eq!(sure, Some(vec![2, 1]));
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

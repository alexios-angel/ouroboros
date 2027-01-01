//! Where the jump of a `switch` goes.
//!
//! A `switch` becomes a test of its number and a jump through a table. How the
//! table looks is up to the compiler, so nobody asks. The code before the jump
//! is run for one number after another: the tests on the way say which numbers
//! there are, and the table says where each of them leads.
//!
//! There is no test where the compiler knows that every number has a case. The
//! table then goes on as long as what it holds can lead into the function.
//!
//! A jump can do without a table, where a test picks its address from a few
//! that the code names. The code before it is run for each of them then.

use std::cell::{Cell, OnceCell};
use std::ops::Range;

use ouro_core::Opcode;
use ouro_ir::objects::Reference;
use rustc_hash::FxHashSet;

use crate::body::{Body, Row};
use crate::code::Code;
use crate::ground::{Ground, Job, Jumps, next_named};
use crate::slice::{Given, Halted, Ran, Slice};
use crate::tables::Search;

/// The most numbers that are tried. A jump that goes by more of them was not
/// understood.
const MOST: u64 = 1024;

/// How many numbers in a row may be turned away between two that are not: code
/// can test for some numbers before it looks into the table.
const HOLE: usize = 8;

/// What following a function finds.
#[derive(Default)]
pub(crate) struct Followed {
    /// Where its jumps through tables go.
    pub jumps: Jumps,
    /// The tables that no test guards, each from its first entry up to where the
    /// last one starts.
    pub unguarded: Vec<Range<u64>>,
}

/// Where one jump goes.
#[derive(Default)]
struct Cases {
    /// The addresses, each once.
    ways: Vec<u64>,
    /// Where its table is, if no test guards it.
    unguarded: Option<Range<u64>>,
}

/// Jumps of a function of which no code that is yet to be found can change where
/// they go, each with the sum of what its address depends on.
type Settled = FxHashSet<(u64, u64)>;

/// Follow a function, also to where its jumps through tables go.
pub(crate) fn follow(entry: u64, ground: &Ground<'_>, body: &mut Body) -> Followed {
    let (mut followed, mut settled) = (Followed::default(), Settled::default());
    body.follow(ground.job(entry, &followed.jumps));
    loop {
        // A table may lead to code that has another one, or that comes back to
        // the same one with another number.
        let found = find(ground.job(entry, &followed.jumps), body, &mut settled);
        if !followed.add(found) {
            return followed;
        }
        body.go_on(ground.job(entry, &followed.jumps));
    }
}

impl Followed {
    /// Add where jumps go to what is known of that. True if any of it is new.
    fn add(&mut self, found: Vec<(u64, Cases)>) -> bool {
        let mut is_new = false;
        for (jump, cases) in found {
            let known = self.jumps.entry(jump).or_default();
            let new = cases.ways.into_iter().filter(|way| !known.contains(way));
            let new: Vec<u64> = new.collect();
            if !new.is_empty() {
                is_new = true;
                known.extend(new);
                self.unguarded.extend(cases.unguarded);
            }
        }
        is_new
    }
}

/// Find where the jumps of a function go that go to an address which is worked
/// out, as far as `body` shows its code. Those that are settled are left out.
fn find(job: Job<'_>, body: &Body, settled: &mut Settled) -> Vec<(u64, Cases)> {
    let ground = job.ground;
    let search = Search { body, ground };
    let jumps = body.computed.iter().copied();
    let jumps: Vec<u64> = jumps.filter(|jump| search.may_be_table(*jump)).collect();
    if jumps.is_empty() {
        return Vec::new();
    }
    let around = Around {
        ground,
        body,
        extent: ground.extent(job.entry),
        named: OnceCell::new(),
        is_asked: Cell::new(false),
    };
    let code = Code::new(job, body);
    let cases = |jump: u64| {
        let switch = Switch::at(jump, &around, &code)?;
        let this = (jump, switch.slice.sum());
        if settled.contains(&this) {
            return None;
        }
        around.is_asked.set(false);
        let cases = switch.cases();
        if !around.is_asked.get() {
            settled.insert(this);
        }
        Some((jump, cases?))
    };
    jumps.into_iter().filter_map(cases).collect()
}

impl From<Vec<u64>> for Cases {
    fn from(ways: Vec<u64>) -> Self {
        Self {
            ways,
            unguarded: None,
        }
    }
}

/// What is around a jump.
struct Around<'a> {
    ground: &'a Ground<'a>,
    body: &'a Body,
    /// From where to where the function goes.
    extent: Range<u64>,
    /// The addresses that the function names, the lowest first.
    named: OnceCell<Vec<Reference>>,
    /// Whether anything was asked that could have another answer with more of the
    /// function's code.
    is_asked: Cell<bool>,
}

impl Around<'_> {
    /// Whether an address may be one of the function's code. Nobody knows
    /// whose a part is that stands elsewhere, so it may be of this one.
    fn is_inside(&self, address: u64) -> bool {
        if self.extent.contains(&address) || self.ground.program.part_at(address).is_some() {
            return true;
        }
        self.is_asked.set(true);
        self.body.index_of(address).is_some()
    }

    /// Whether an instruction of the function may start at an address: it is
    /// inside, and not in the middle of one that is known.
    fn may_start(&self, address: u64) -> bool {
        self.is_asked.set(true);
        let rows = &self.body.rows;
        let before = rows.partition_point(|row| row.address < address);
        let is_over = |row: &Row| row.end() > address;
        let is_within = before.checked_sub(1).is_some_and(|row| is_over(&rows[row]));
        self.ground.is_code(address)
            && self.is_inside(address)
            && (!is_within || self.body.index_of(address).is_some())
    }

    /// Where something else begins after a table that starts at an address, as
    /// far as this function and those that were looked at before name it.
    fn border(&self, start: u64) -> u64 {
        self.is_asked.set(true);
        let own = self.named.get_or_init(|| self.body.names(self.ground));
        let next = [own, &self.ground.named].map(|named| next_named(named, start));
        next.into_iter().flatten().min().unwrap_or(u64::MAX)
    }
}

/// A jump to an address that is worked out.
struct Switch<'a> {
    around: &'a Around<'a>,
    /// What the address depends on.
    slice: Slice<'a>,
}

impl<'a> Switch<'a> {
    fn at(jump: u64, around: &'a Around<'a>, code: &Code<'a>) -> Option<Self> {
        let body = around.body;
        let row = body.index_of(jump)?;
        let mut ops = body.ops_of(&body.rows[row]).iter().enumerate();
        let (index, op) = ops.find(|(_, op)| op.opcode == Opcode::BranchInd)?;
        let slice = code.slice((row, index), *op.inputs.first()?);
        Some(Self { around, slice })
    }

    /// Where it goes.
    fn cases(&self) -> Option<Cases> {
        if let Way::To(only) = self.way(self.slice.run()) {
            return Some(Cases::from(vec![only]));
        }
        let mut cases = self.choices()?;
        cases.ways.sort_unstable();
        cases.ways.dedup();
        Some(cases)
    }

    /// Where it goes, if there is more than one way.
    fn choices(&self) -> Option<Cases> {
        let few = self.slice.few_runs().unwrap_or_default();
        let is_table = few.iter().any(|ran| ran.entry.is_some());
        let few = self.one_of(&few);
        // A table says more than the numbers that are known to be looked up in
        // it: there may be code yet that looks up another.
        if few.is_some() && !is_table {
            return few;
        }
        let places = self.slice.places();
        // Where no test comes after a place, none turns its numbers away.
        let tested = places.iter().filter(|place| self.slice.is_tested(**place));
        let cases = self.first_of(tested, Trial::up_to_test);
        let cases = cases.or_else(|| self.first_of(&places, Trial::along_table));
        let cases = cases.or_else(|| self.first_of(&places, Trial::round));
        cases.or(few)
    }

    /// Where these few runs lead, as where a test picks one of two addresses.
    /// No table speaks for them, so each has to be where the function may have
    /// an instruction.
    fn one_of(&self, few: &[Ran]) -> Option<Cases> {
        let ways = few.iter().map(|ran| match self.way(*ran) {
            Way::To(way) if self.around.may_start(way) => Some(way),
            _ => None,
        });
        let ways: Vec<u64> = ways.collect::<Option<_>>()?;
        (!ways.is_empty()).then(|| ways.into())
    }

    /// What the first of these places gives that holds more than one number.
    fn first_of<'s, 'p>(
        &'s self,
        places: impl IntoIterator<Item = &'p Given>,
        cases: impl Fn(&Trial<'s>) -> Option<Cases>,
    ) -> Option<Cases> {
        let trials = places.into_iter().map(|place| Trial {
            switch: self,
            halted: self.slice.up_to(*place),
        });
        let mut found = trials.filter_map(|trial| cases(&trial));
        found.find(|cases| cases.ways.len() > 1)
    }

    /// Where a run says that the jump goes.
    fn way(&self, ran: Ran) -> Way {
        let target = ran.held.and_then(|held| u64::try_from(held).ok());
        let target = target.filter(|target| self.around.ground.is_code(*target));
        if ran.is_turned_away {
            return Way::Away(target);
        }
        target.map_or(Way::Lost, Way::To)
    }
}

/// Where a jump goes for a number.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Way {
    /// To this address.
    To(u64),
    /// A test turns the number away before the jump. If the table has an entry
    /// for it all the same, this is where it leads.
    Away(Option<u64>),
    /// Nobody knows, or not to code.
    Lost,
}

/// A place that may hold the number of the `switch`.
struct Trial<'a> {
    switch: &'a Switch<'a>,
    halted: Halted<'a>,
}

impl Trial<'_> {
    fn way(&self, number: u64) -> Way {
        self.switch.way(self.halted.go_on(number))
    }

    /// Where the jump goes for each number that the tests let by. None where no
    /// test turns a large number away.
    fn up_to_test(&self) -> Option<Cases> {
        // The second is all ones, for code that takes only some bits of it.
        if ![MOST, MOST - 1]
            .iter()
            .any(|far| matches!(self.way(*far), Way::Away(_)))
        {
            return None;
        }
        let first = self.first()?;
        let mut ways = self.walk((first..).take(MOST as usize))?;
        // Where the number is still to be made one from nought up, as by the
        // `x + 3` of a `switch` whose first case is -3, there are cases below
        // nought as well.
        let below = (1..=MOST).map(|away| first.wrapping_sub(away));
        ways.extend(self.walk(below).into_iter().flatten());
        ways.extend(self.unused(first));
        Some(ways.into())
    }

    /// The least number that is not turned away. It is nought, or one that the
    /// tests name.
    fn first(&self) -> Option<u64> {
        let named = self.switch.slice.constants(MOST).into_iter();
        let numbers = std::iter::once(0).chain(named.flat_map(|named| [named, named + 1]));
        let mut ways = numbers.map(|number| (number, self.way(number)));
        let (first, way) = ways.find(|(_, way)| !matches!(way, Way::Away(_)))?;
        (way != Way::Lost).then_some(first)
    }

    /// Where it goes for these numbers, up to the last that is not turned away,
    /// or to where the same entry of the table comes again. Without a table, it
    /// is the same way that comes again.
    fn walk(&self, numbers: impl Iterator<Item = u64>) -> Option<Vec<u64>> {
        let (mut ways, mut hole) = (Vec::new(), Vec::new());
        let mut seen = FxHashSet::default();
        for number in numbers {
            let ran = self.halted.go_on(number);
            match self.switch.way(ran) {
                Way::To(target) if !seen.insert(ran.entry.unwrap_or(target)) => return Some(ways),
                Way::To(target) => {
                    // The table has entries for the numbers in a hole as well.
                    ways.extend(hole.drain(..).flatten());
                    ways.push(target);
                }
                Way::Away(_) if hole.len() == HOLE => return Some(ways),
                Way::Away(entry) => hole.push(entry),
                Way::Lost => return None,
            }
        }
        None
    }

    /// Where the table leads for the numbers from nought up to the first that is
    /// not turned away. Such an entry is never used, but it is there.
    fn unused(&self, first: u64) -> impl Iterator<Item = u64> {
        let numbers = 0..first.min(HOLE as u64);
        let entries = numbers.filter_map(|number| match self.way(number) {
            Way::Away(entry) => entry,
            _ => None,
        });
        entries.filter(|entry| self.switch.around.is_inside(*entry))
    }

    /// Where the entries of the table lead, from the first up to where something
    /// else begins, or where one cannot be of this table.
    fn along_table(&self) -> Option<Cases> {
        let around = self.switch.around;
        let start = self.halted.go_on(0).entry?;
        let border = around.border(start);
        let (mut ways, mut table) = (Vec::new(), start..start);
        for number in 0..MOST {
            let ran = self.halted.go_on(number);
            let entry = ran
                .entry
                .filter(|entry| (table.end..border).contains(entry));
            let (Some(entry), Way::To(target) | Way::Away(Some(target))) =
                (entry, self.switch.way(ran))
            else {
                break;
            };
            if !around.is_inside(target) {
                break;
            }
            table.end = entry + 1;
            ways.push(target);
        }
        let unguarded = Some(table);
        Some(Cases { ways, unguarded })
    }

    /// Where the jump goes for every number there is, where the code makes a
    /// small one of each. The same ways then come again and again.
    fn round(&self) -> Option<Cases> {
        let far = self.way(MOST);
        if ![MOST - 1, MOST / 2]
            .iter()
            .any(|near| self.way(*near) == far)
        {
            return None;
        }
        let ways = (0..MOST).map(|number| match self.way(number) {
            Way::To(target) | Way::Away(Some(target)) => Some(target),
            _ => None,
        });
        let mut ways: Vec<u64> = ways.collect::<Option<_>>()?;
        let again = ways.split_off(ways.len() / 2);
        let is_inside = ways.iter().all(|way| self.switch.around.is_inside(*way));
        let is_round = again.iter().all(|way| ways.contains(way));
        ways.sort_unstable();
        ways.dedup();
        (is_inside && is_round).then(|| ways.into())
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{
        Branch, BranchInd, CBranch, CallOther, Copy, IntAdd, IntAnd, IntEqual, IntLess, IntMult,
        IntZExt, Load, Return,
    };
    use ouro_sleigh::pcode::PcodeOp;

    use super::*;
    use crate::testing::{
        CODE, CONSTANTS, body, ground, ground_in_parts, jump, op, put, table, varnode,
    };

    /// Where the entry of a table leads that has this number.
    const fn way(number: u64) -> u64 {
        CODE + 0x40 + 0x10 * number
    }

    /// The constants of the program: entries that lead to these ways.
    fn entries(numbers: &[u64]) -> Vec<u8> {
        let ways: Vec<u64> = numbers.iter().map(|number| way(*number)).collect();
        table(&ways, CONSTANTS)
    }

    /// Go away if register 0 holds more than `most`.
    fn test(most: &str) -> Vec<PcodeOp> {
        vec![
            op(IntLess, "r200:1", &format!("#{most}:4 r0:4")),
            op(CBranch, "", "@1f00:8 r200:1"),
        ]
    }

    fn back() -> Vec<PcodeOp> {
        vec![op(Return, "", "r0:8")]
    }

    /// Where the last jump of this code goes, by the numbers of the ways, and
    /// whether its table has no test.
    fn found(constants: &[u8], named: &[u64], code: &[Vec<PcodeOp>]) -> Option<(Vec<u64>, bool)> {
        found_in(ground(constants), named, code)
    }

    fn found_in(
        mut ground: Ground<'_>,
        named: &[u64],
        code: &[Vec<PcodeOp>],
    ) -> Option<(Vec<u64>, bool)> {
        ground.named = named.iter().copied().map(crate::testing::named).collect();
        let jumps = Jumps::default();
        let code: Vec<&[PcodeOp]> = code.iter().map(Vec::as_slice).collect();
        let body = body(&ground, &jumps, &code);
        let mut found = find(ground.job(CODE, &jumps), &body, &mut Settled::default());
        let (_, cases) = found.pop()?;
        let ways = cases.ways.iter().map(|way| (way - CODE - 0x40) / 0x10);
        Some((ways.collect(), cases.unguarded.is_some()))
    }

    #[test]
    fn a_jump_is_looked_at_again_only_if_more_code_can_change_where_it_goes() {
        let constants = entries(&[3, 1, 2, 5, 6]);
        let looks = |code: &[Vec<PcodeOp>]| {
            let (ground, jumps) = (ground(&constants), Jumps::default());
            let (body, mut settled) = (body(&ground, &jumps, code), Settled::default());
            let found = [(); 2].map(|()| find(ground.job(CODE, &jumps), &body, &mut settled).len());
            (found, settled.len())
        };
        assert_eq!(looks(&[test("2"), jump(CONSTANTS)]), ([1, 0], 1));
        // Where this table ends is told by all that the function names.
        assert_eq!(looks(&[jump(CONSTANTS)]), ([1, 1], 0));
        // No instruction starts in the middle of one that is known.
        assert_eq!(looks(&pick(way(3), way(1))), ([1, 1], 0));
        // The last of these places are of another function, as far as is known.
        let row = jump_in_row(op(IntAnd, "r8:8", "r38:8 #7f:8"));
        assert_eq!(looks(&[row]), ([0, 0], 0));
    }

    #[test]
    fn a_place_is_tested_by_what_comes_after_it() {
        let (ground, jumps) = (ground(&entries(&[1, 2])), Jumps::default());
        let body = body(&ground, &jumps, &[test("1"), jump(CONSTANTS)]);
        let code = Code::new(ground.job(CODE, &jumps), &body);
        let slice = code.slice((1, 6), varnode("r8:8"));
        let places = slice.places();
        let tested = places.iter().filter(|place| slice.is_tested(**place));
        assert!(tested.eq(&[Given::Before(varnode("r0:4"))]), "{places:?}");
        assert!(places.len() > 1);
    }

    #[test]
    fn a_test_says_how_many_cases_there_are() {
        let constants = entries(&[3, 1, 2, 5, 6]);
        let found = found(&constants, &[], &[test("2"), jump(CONSTANTS)]);
        assert_eq!(found, Some((vec![1, 2, 3], false)));
    }

    #[test]
    fn without_a_test_the_table_goes_up_to_what_comes_next() {
        let constants = entries(&[3, 1, 2, 5, 6]);
        let all = found(&constants, &[], &[jump(CONSTANTS)]);
        assert_eq!(all, Some((vec![1, 2, 3, 5, 6], true)));
        // Another function names the address of the fourth entry.
        let some = found(&constants, &[CONSTANTS, CONSTANTS + 12], &[jump(CONSTANTS)]);
        assert_eq!(some, Some((vec![1, 2, 3], true)));
        // This one does it itself.
        let naming = vec![op(IntAdd, "r30:8", "r38:8 #2008:8")];
        let own = found(&constants, &[], &[naming, jump(CONSTANTS)]);
        assert_eq!(own, Some((vec![1, 3], true)));
    }

    #[test]
    fn a_table_ends_where_an_entry_leads_out_of_the_function() {
        // One leads to no code at all, the other to that of another function.
        for out in [0x100, 0x8C] {
            let constants = entries(&[3, 1, out, 5]);
            let found = found(&constants, &[], &[jump(CONSTANTS)]);
            assert_eq!(found, Some((vec![1, 3], true)), "{out:x}");
        }
        // That can be a part of this one which a compiler moved away.
        let constants = entries(&[3, 1, 0x8C, 5]);
        let ground = ground_in_parts(&constants, &[(way(0x8C), way(0x8D))]);
        let found = found_in(ground, &[], &[jump(CONSTANTS)]);
        assert_eq!(found, Some((vec![1, 3, 5, 0x8C], true)));
    }

    #[test]
    fn the_number_can_come_from_what_nobody_can_run() {
        let constants = entries(&[3, 1, 2, 5, 6]);
        let ask = vec![op(CallOther, "r0:8", "#0:4")];
        let found = found(&constants, &[], &[ask, test("2"), jump(CONSTANTS)]);
        assert_eq!(found, Some((vec![1, 2, 3], false)));
    }

    /// Jump to one of two addresses. A condition that nobody knows picks it.
    fn pick(one: u64, other: u64) -> [Vec<PcodeOp>; 3] {
        let set = |address: u64| op(Copy, "r8:8", &format!("#{address:x}:8"));
        let other = vec![op(CBranch, "", "#2:4 r38:1"), set(other)];
        [vec![set(one)], other, vec![op(BranchInd, "", "r8:8")]]
    }

    /// Where such a jump goes.
    fn between(one: u64, other: u64) -> Option<Vec<u64>> {
        let (ground, jumps) = (ground(&[0; 16]), Jumps::default());
        let body = body(&ground, &jumps, &pick(one, other));
        let mut found = find(ground.job(CODE, &jumps), &body, &mut Settled::default());
        let (jump, cases) = found.pop()?;
        assert_eq!((jump, cases.unguarded), (CODE + 8, None));
        Some(cases.ways)
    }

    #[test]
    fn a_condition_can_pick_one_of_two_places() {
        assert_eq!(between(way(3), way(1)), Some(vec![way(1), way(3)]));
        assert_eq!(between(way(3), way(3)), Some(vec![way(3)]));
        // At one that is known, and right behind the last of these.
        for place in [CODE + 4, CODE + 12] {
            assert_eq!(between(way(3), place), Some(vec![place, way(3)]));
        }
        // In the middle of an instruction, in another function, no code at all.
        for wrong in [CODE + 5, CODE + 0x900, CONSTANTS + 8] {
            assert_eq!(between(way(3), wrong), None, "{wrong:x}");
            assert_eq!(between(wrong, way(3)), None, "{wrong:x}");
        }
    }

    #[test]
    fn a_table_says_more_than_the_numbers_that_are_known() {
        let constants = entries(&[3, 1, 2]);
        let set = |number| vec![op(Copy, "r0:8", number)];
        let ask = vec![op(CBranch, "", "@100c:8 r38:1")];
        let code = [set("#0:8"), ask, set("#1:8"), jump(CONSTANTS)];
        let whole = found(&constants, &[], &code);
        assert_eq!(whole, Some((vec![1, 2, 3], true)));
        // Of this one nobody knows more than that.
        let cut = found(&constants, &[CONSTANTS + 2], &code);
        assert_eq!(cut, Some((vec![1, 3], false)));
    }

    #[test]
    fn a_number_can_be_tested_for_before_the_table() {
        let constants = entries(&[1, 2, 3, 4]);
        let peeled = vec![
            op(IntEqual, "r200:1", "r0:4 #1:4"),
            op(CBranch, "", "@1f00:8 r200:1"),
        ];
        let found = found(&constants, &[], &[test("3"), peeled, jump(CONSTANTS)]);
        assert_eq!(found, Some((vec![1, 2, 3, 4], false)), "with its entry");
    }

    #[test]
    fn a_number_below_nought_can_have_a_case() {
        // The first case is -2, so two is added before the test.
        let constants = entries(&[1, 2, 3, 4]);
        let raise = vec![op(IntAdd, "r0:4", "r0:4 #2:4"), op(IntZExt, "r0:8", "r0:4")];
        let found = found(&constants, &[], &[raise, test("3"), jump(CONSTANTS)]);
        assert_eq!(found, Some((vec![1, 2, 3, 4], false)));
    }

    #[test]
    fn code_can_take_only_some_bits_of_a_number() {
        let constants = entries(&[4, 3, 2, 1, 9]);
        let mask = vec![
            op(IntAnd, "r0:4", "r38:4 #3:4"),
            op(IntZExt, "r0:8", "r0:4"),
        ];
        let named = [CONSTANTS, CONSTANTS + 16];
        let found = found(&constants, &named, &[mask, jump(CONSTANTS)]);
        assert_eq!(found, Some((vec![1, 2, 3, 4], true)));
    }

    #[test]
    fn a_table_of_classes_can_stand_before_the_other() {
        // Six numbers have three classes, which stand 16 bytes further on.
        let mut constants = entries(&[7, 8, 9, 1]);
        constants.extend([0, 1, 0, 2, 1, 1]);
        let class = vec![
            op(IntAdd, "u20:8", "r0:8 #2010:8"),
            op(Load, "r0:1", "#3:4 u20:8"),
            op(IntZExt, "r0:8", "r0:1"),
        ];
        let found = found(&constants, &[], &[test("5"), class, jump(CONSTANTS)]);
        assert_eq!(found, Some((vec![7, 8, 9], false)));
    }

    #[test]
    fn all_entries_can_lead_to_one_place() {
        let constants = entries(&[4, 4, 4]);
        let found = found(&constants, &[], &[test("2"), jump(CONSTANTS)]);
        assert_eq!(found, Some((vec![4], false)));
    }

    #[test]
    fn a_jump_to_a_place_that_is_known_has_one_way() {
        let address = [op(Copy, "r8:8", "#1080:8"), op(BranchInd, "", "r8:8")];
        // It is asked for only if the program names an address there.
        let found = found(b"", &[], &[address.to_vec()]);
        assert_eq!(found, Some((vec![4], false)));
    }

    #[test]
    fn a_call_of_a_method_at_the_end_is_no_table() {
        let call = vec![
            op(Load, "u0:8", "#3:4 r38:8"),
            op(Load, "u8:8", "#3:4 u0:8"),
            op(BranchInd, "", "u8:8"),
        ];
        assert_eq!(found(&entries(&[1, 2]), &[], &[call]), None);
    }

    #[test]
    fn the_first_number_can_be_a_large_one() {
        // The numbers from 20 to 22 have cases, and the address that the code
        // counts from is that far before the table.
        let mut constants = entries(&[1, 2, 3, 4]);
        constants.extend(entries(&[5]));
        let least = vec![
            op(IntLess, "r200:1", "r0:4 #14:4"),
            op(CBranch, "", "@1f00:8 r200:1"),
        ];
        let mut far = jump(CONSTANTS);
        far[2] = op(IntAdd, "u8:8", "u0:8 #1fb0:8");
        let found = found(&constants, &[], &[least, test("16"), far]);
        assert_eq!(found, Some((vec![1, 2, 3], false)));
    }

    #[test]
    fn the_test_can_be_in_the_instruction_that_jumps() {
        let constants = entries(&[3, 1, 2, 5, 6]);
        let mut whole = test("2");
        // It goes over all that comes after it.
        whole[1] = op(CBranch, "", "#8:4 r200:1");
        whole.extend(jump(CONSTANTS));
        let found = found(&constants, &[], &[whole, back()]);
        assert_eq!(found, Some((vec![1, 2, 3], false)));
    }

    /// Jump to one of a row of places that are 16 bytes from each other, by the
    /// number in register 38 after `made` from it.
    fn jump_in_row(made: PcodeOp) -> Vec<PcodeOp> {
        vec![
            made,
            op(IntMult, "u0:8", "r8:8 #10:8"),
            op(IntAdd, "r8:8", "u0:8 #1040:8"),
            op(BranchInd, "", "r8:8"),
        ]
    }

    #[test]
    fn a_jump_can_go_round_without_a_table() {
        let four = jump_in_row(op(IntAnd, "r8:8", "r38:8 #3:8"));
        assert_eq!(found(b"", &[], &[four]), Some((vec![0, 1, 2, 3], false)));
        // With every number it goes to somewhere else.
        let any = jump_in_row(op(Copy, "r8:8", "r38:8"));
        assert_eq!(found(b"", &[], &[any]), None);
        // The last places are those of another function.
        let far = jump_in_row(op(IntAnd, "r8:8", "r38:8 #7f:8"));
        assert_eq!(found(b"", &[], &[far]), None);
    }

    /// Where all jumps of a program go that has this code.
    fn all(constants: &[u8], code: &[(u64, &[Vec<PcodeOp>])]) -> Vec<(u64, Vec<u64>)> {
        let ground = ground(constants);
        put(&ground, code);
        let followed = follow(CODE, &ground, &mut Body::default());
        let mut jumps: Vec<_> = followed.jumps.into_iter().collect();
        jumps.sort();
        jumps
    }

    #[test]
    fn a_table_can_lead_to_another() {
        let constants = entries(&[1, 2, 5, 6]);
        let code: [(u64, &[_]); 5] = [
            (CODE, &[test("1"), jump(CONSTANTS)]),
            (way(1), &[test("1"), jump(CONSTANTS + 8)]),
            (way(2), &[back()]),
            (way(5), &[back()]),
            (way(6), &[back()]),
        ];
        let mut second = jump(CONSTANTS + 8);
        second[5] = op(IntAdd, "r8:8", "r8:8 #2000:8");
        let mut code = code.map(|(start, run)| (start, run.to_vec()));
        code[1].1[1] = second;
        let code = code.each_ref().map(|(start, run)| (*start, &run[..]));
        let jumps = all(&constants, &code);
        let wanted = [
            (CODE + 4, vec![way(1), way(2)]),
            (way(1) + 4, vec![way(5), way(6)]),
        ];
        assert_eq!(jumps, wanted);
    }

    #[test]
    fn a_jump_can_come_again_with_another_number() {
        // The code of the first case goes back to the jump with a one.
        let constants = entries(&[1, 2]);
        let set = |number: &str| vec![op(Copy, "r0:8", number)];
        let again = vec![op(Copy, "r0:8", "#1:8"), op(Branch, "", "@1004:8")];
        let code: [(u64, &[_]); 3] = [
            (CODE, &[set("#0:8"), jump(CONSTANTS)]),
            (way(1), &[again]),
            (way(2), &[back()]),
        ];
        assert_eq!(all(&constants, &code), [(CODE + 4, vec![way(1), way(2)])]);
    }
}

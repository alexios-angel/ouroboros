//! The first look at a program: whom each function calls, and where its jumps
//! through tables go.
//!
//! A table that no test guards goes on up to the next thing in memory. Where
//! that begins is only known once all code was looked at, as code names it. So
//! a function is looked at again if there turns out to be something else in
//! such a table.
//!
//! So it is too if one that it calls turns out never to come back: what stands
//! after the call is then no code of it, or is reached in another way. The
//! same goes for one in whose code another turns out to start.
//!
//! A compiler moves code that hardly ever runs away from its function. The file
//! tells such parts from functions, but not whose they are. So that is asked at
//! the end: one that a single function goes to is code of that, and any other
//! is taken for a function.

use std::ops::Range;

use ouro_program::Program;
use rayon::prelude::*;
use rustc_hash::{FxHashMap, FxHashSet};

use crate::ground::{Functions, Ground};
use crate::library::Library;
use crate::maker::{Look, Maker};
use crate::names::Renamed;
use crate::target::Target;
use notes::Notes;

mod notes;

/// What the looks found, for each function of the program. None for one that
/// nobody wants.
pub(crate) type Looks = Vec<Option<Look>>;

/// How many bytes the functions have at most that are looked at first, those that are
/// looked at next, and so on.
const LONGEST: [u64; 4] = [1 << 6, 1 << 8, 1 << 10, u64::MAX];

/// In how many rounds all functions are gone through to find whom something new
/// concerns. The largest programs that we know take about 20.
const FEW: u32 = 100;

/// The first look at a program.
struct Survey<'a> {
    ground: Ground<'a>,
    looks: FxHashMap<u64, Look>,
    /// The functions that are looked at after the shorter ones, the lowest
    /// address first.
    longer: Vec<u64>,
    /// The functions with a table that no test guards. Whom they call is not
    /// asked before all others are known.
    aside: FxHashSet<u64>,
    /// Those that never come back and were found since anybody asked.
    ends: FxHashSet<u64>,
    /// The parts of functions without a name, the lowest first, but for those
    /// that turned out to be functions.
    parts: Vec<u64>,
    /// How many rounds are still to come without notes.
    few: u32,
    notes: Option<Notes>,
}

/// Look at the functions `only`, and at what those call, or at all functions if
/// none is named. What is called and was not known to be a function is one too.
pub(crate) fn survey<'a>(
    program: &'a Program<'a>,
    target: &'a Target,
    only: &[u64],
) -> (Ground<'a>, Looks) {
    let known = program.functions().iter().map(|start| start.address);
    let functions = Functions::new(known.chain(only.iter().copied()).collect());
    let wanted = if only.is_empty() {
        functions.starts().to_vec()
    } else {
        only.to_vec()
    };
    let mut survey = Survey::of(Ground {
        program,
        target,
        library: Library::of(program),
        names: Renamed::of(program),
        functions,
        named: Vec::new(),
        choices: FxHashMap::default(),
        varying: FxHashMap::default(),
    });
    if only.is_empty() {
        survey.parts = nameless_parts(program);
    }
    survey.look_at_all(wanted);
    let Survey {
        mut ground,
        mut looks,
        ..
    } = survey;
    ground.learn_choices(&looks);
    ground.learn_varying(&looks);
    let starts = ground.functions.starts().iter();
    let looks = starts.map(|entry| looks.remove(entry)).collect();
    (ground, looks)
}

/// The parts of functions that may be functions after all. One with a name is
/// none, as its name says whose it is.
fn nameless_parts(program: &Program<'_>) -> Vec<u64> {
    let parts = program.parts().iter().map(|part| part.address);
    let nameless = parts.filter(|part| program.name_at(*part).is_none());
    nameless.collect()
}

impl<'a> Survey<'a> {
    /// Nobody looked at anything yet.
    fn of(ground: Ground<'a>) -> Self {
        Self {
            ground,
            looks: FxHashMap::default(),
            longer: Vec::new(),
            aside: FxHashSet::default(),
            ends: FxHashSet::default(),
            parts: Vec::new(),
            few: FEW,
            notes: None,
        }
    }

    /// Look at functions, the short ones first. Nearly all that never come back
    /// are short: they say what went wrong, and end the program. Once that is
    /// known, whoever calls them is looked at only once.
    fn look_at_all(&mut self, mut wanted: Vec<u64>) {
        wanted.sort_unstable();
        self.looks.reserve(wanted.len());
        self.longer = wanted;
        for longest in LONGEST {
            let wanted = self.no_longer_than(longest);
            self.look_as_far_as_known(wanted);
        }
        loop {
            let mut wanted = self.settle();
            if wanted.is_empty() {
                wanted = self.lone_parts();
            }
            if wanted.is_empty() {
                return;
            }
            self.look_as_far_as_known(wanted);
        }
    }

    /// Take the functions out of those to come that have at most so many bytes.
    fn no_longer_than(&mut self, longest: u64) -> Vec<u64> {
        let is_short = |entry: &u64| {
            let own = self.ground.extent(*entry);
            own.end - own.start <= longest
        };
        let longer = self.longer.par_iter().copied();
        let (short, longer) = longer.partition(is_short);
        self.longer = longer;
        short
    }

    /// Look at functions, and at all that are wanted because of what is found.
    fn look_as_far_as_known(&mut self, mut wanted: Vec<u64>) {
        while !wanted.is_empty() {
            self.begin_round();
            wanted.extend(self.split_by(&wanted));
            wanted.sort_unstable();
            wanted.dedup();
            self.ground.functions.add(&wanted);
            let found = self.look_at(wanted);
            self.ground.learn_names(&found);
            wanted = self.keep(found);
            wanted.extend(self.misled());
        }
    }

    /// Begin to note whom something new concerns, if there were many rounds.
    fn begin_round(&mut self) {
        if self.few > 0 {
            self.few -= 1;
        } else if self.notes.is_none() {
            let mut notes = Notes::default();
            let looks = self.looks.iter();
            looks.for_each(|(entry, look)| notes.add(*entry, look));
            self.notes = Some(notes);
        }
    }

    /// Keep what was found, and give the functions that are wanted next.
    fn keep(&mut self, found: Vec<(u64, Look)>) -> Vec<u64> {
        let mut called = Vec::new();
        for (entry, look) in found {
            if look.ends && self.ground.functions.comes_back(entry) {
                self.ends.insert(entry);
            }
            if look.unguarded.is_empty() {
                called.extend(self.new_in(&look));
            } else {
                self.aside.insert(entry);
            }
            if let Some(notes) = &mut self.notes {
                notes.add(entry, &look);
            }
            self.looks.insert(entry, look);
        }
        called.retain(|entry| !self.looks.contains_key(entry));
        called
    }

    fn look_at(&self, entries: Vec<u64>) -> Vec<(u64, Look)> {
        let look = |maker: &mut Maker, entry: u64| (entry, maker.look(entry, &self.ground));
        let entries = entries.into_par_iter();
        entries.map_init(Maker::default, look).collect()
    }

    /// Tell of the functions that never come back, as far as that is new. Give
    /// those that call them: they are wanted again.
    fn misled(&mut self) -> Vec<u64> {
        let new = std::mem::take(&mut self.ends);
        if new.is_empty() {
            return Vec::new();
        }
        self.ground.functions.end_with(&new);
        let may_be = self.notes.as_ref().map(|notes| notes.callers(&new));
        let is_told = |look: &Look| look.passed.calls.iter().any(|call| new.contains(&call.0));
        self.forget(may_be, is_told)
    }

    /// Give the functions in whose code one of these starts, as far as that is
    /// new. They are wanted again: that code is not theirs.
    fn split_by(&mut self, wanted: &[u64]) -> Vec<u64> {
        let functions = &self.ground.functions;
        let new = wanted.iter().filter(|start| !functions.is_start(**start));
        let mut new: Vec<u64> = new.copied().collect();
        if new.is_empty() {
            return new;
        }
        new.sort_unstable();
        let is_cut = |piece: &Range<u64>| {
            let first = new.partition_point(|start| *start < piece.start);
            new.get(first).is_some_and(|start| *start < piece.end)
        };
        let may_be = self.notes.as_ref().map(|notes| notes.around(&new));
        self.forget(may_be, |look| look.pieces.iter().any(is_cut))
    }

    /// Forget what was found of some functions, and give them. All of them are
    /// among those that `may_be` such, where somebody can tell.
    fn forget(
        &mut self,
        may_be: Option<Vec<u64>>,
        is_wrong: impl Fn(&Look) -> bool + Sync,
    ) -> Vec<u64> {
        let wrong: Vec<u64> = if let Some(mut wrong) = may_be {
            wrong.retain(|entry| self.looks.get(entry).is_some_and(&is_wrong));
            wrong
        } else {
            let looks = self.looks.par_iter().filter(|(_, look)| is_wrong(look));
            looks.map(|(entry, _)| *entry).collect()
        };
        for entry in &wrong {
            self.looks.remove(entry);
            self.aside.remove(entry);
        }
        wrong
    }

    /// Go through the functions that were put aside. Those with something else
    /// in a table are wanted again, and those that the others call are wanted
    /// too. A name that is found later can still end a table of the others.
    fn settle(&mut self) -> Vec<u64> {
        let mut wanted = Vec::new();
        for entry in std::mem::take(&mut self.aside) {
            let look = &self.looks[&entry];
            let mut tables = look.unguarded.iter();
            if tables.any(|table| self.ground.is_cut(table)) {
                self.looks.remove(&entry);
                wanted.push(entry);
            } else {
                wanted.extend(self.new_in(look));
                self.aside.insert(entry);
            }
        }
        wanted
    }

    /// The parts that no function goes to, or more than one. They are taken
    /// for functions: only an exception leads to the first kind, and nobody
    /// writes code of two functions into one place.
    fn lone_parts(&mut self) -> Vec<u64> {
        let mut owners = vec![0; self.parts.len()];
        for piece in self.looks.values().flat_map(|look| &look.pieces) {
            if let Ok(part) = self.parts.binary_search(&piece.start) {
                owners[part] += 1;
            }
        }
        let owned = self.parts.iter().zip(owners);
        let (owned, lone): (Vec<_>, Vec<_>) = owned.partition(|(_, owners)| *owners == 1);
        let lone = lone.into_iter().map(|(part, _)| *part).collect();
        self.parts = owned.into_iter().map(|(part, _)| *part).collect();
        lone
    }

    /// The functions that one calls and nobody looked at or is going to.
    fn new_in(&self, look: &Look) -> impl Iterator<Item = u64> {
        let called = look.passed.calls.iter().map(|call| call.0);
        called.filter(|entry| {
            !self.looks.contains_key(entry)
                && self.longer.binary_search(entry).is_err()
                && self.ground.is_code(*entry)
        })
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{Branch, CBranch, Call, Copy, Return};
    use ouro_sleigh::pcode::PcodeOp;
    use proptest::collection::vec;
    use proptest::prelude::*;

    use super::*;
    use crate::testing::{CODE, CONSTANTS, corpus, ground, ground_in_parts, jump, op, put, table};

    /// Where two more functions are.
    const SECOND: u64 = CODE + 0x800;
    const THIRD: u64 = CODE + 0x900;

    fn back() -> Vec<PcodeOp> {
        vec![op(Return, "", "r0:8")]
    }

    fn call(address: u64) -> Vec<PcodeOp> {
        vec![op(Call, "", &format!("@{address:x}:8"))]
    }

    /// Look at a program with this code: give where its functions start, and
    /// what was found of each.
    fn surveyed(
        constants: &[u8],
        only: &[u64],
        code: &[(u64, &[Vec<PcodeOp>])],
    ) -> (Vec<u64>, Looks) {
        surveyed_in(&ground(constants), only, code)
    }

    fn surveyed_in(
        program: &Ground<'static>,
        only: &[u64],
        code: &[(u64, &[Vec<PcodeOp>])],
    ) -> (Vec<u64>, Looks) {
        put(program, code);
        let (ground, looks) = survey(program.program, program.target, only);
        (ground.functions.starts().to_vec(), looks)
    }

    /// Go somewhere or not.
    fn test(address: u64) -> Vec<PcodeOp> {
        vec![op(CBranch, "", &format!("@{address:x}:8 r38:1"))]
    }

    /// Whom a function calls that was looked at.
    fn calls(look: Option<&Look>) -> Vec<u64> {
        let calls = look.unwrap().passed.calls.iter();
        calls.map(|call| call.0).collect()
    }

    #[test]
    fn what_is_called_is_a_function() {
        let first = [call(SECOND), call(CONSTANTS), back()];
        let code: [(u64, &[_]); 3] = [
            (CODE, &first),
            (SECOND, &[call(THIRD), back()]),
            (THIRD, &[back()]),
        ];
        let (starts, looks) = surveyed(&[0; 8], &[], &code);
        assert_eq!(starts, [CODE, SECOND, THIRD], "constants are no code");
        let calls: Vec<_> = looks.iter().map(|look| calls(look.as_ref())).collect();
        assert_eq!(calls, [vec![SECOND, CONSTANTS], vec![THIRD], vec![]]);
    }

    #[test]
    fn a_function_ends_where_another_turns_out_to_start() {
        // The first goes on where the third starts. Only the call of the
        // second tells that something starts there.
        let code: [(u64, &[_]); 3] = [
            (CODE, &[vec![op(Branch, "", "@1900:8")]]),
            (SECOND, &[call(THIRD), back()]),
            (THIRD, &[call(CONSTANTS), back()]),
        ];
        let (starts, looks) = surveyed(&[0; 8], &[CODE, SECOND], &code);
        assert_eq!(starts, [CODE, SECOND, THIRD]);
        let calls: Vec<_> = looks.iter().map(|look| calls(look.as_ref())).collect();
        assert_eq!(calls, [[THIRD], [THIRD], [CONSTANTS]]);
    }

    #[test]
    fn nothing_is_read_after_a_call_that_never_comes_back() {
        // The second calls the third, and that goes round and round.
        let code: [(u64, &[_]); 3] = [
            (CODE, &[call(SECOND), call(0x1300), back()]),
            (SECOND, &[call(THIRD), call(0x1400), back()]),
            (THIRD, &[vec![op(Branch, "", "@1900:8")]]),
        ];
        let (starts, looks) = surveyed(b"", &[], &code);
        for (entry, callee) in [(CODE, SECOND), (SECOND, THIRD)] {
            let index = starts.binary_search(&entry).unwrap();
            let look = looks[index].as_ref();
            assert_eq!(calls(look), [callee]);
            assert!(look.unwrap().ends);
        }
    }

    #[test]
    fn short_functions_come_before_longer_ones() {
        let mut survey = Survey::of(ground(b""));
        put(&survey.ground, &[(SECOND, &[call(CODE), back()])]);
        survey.ground.functions.add(&[THIRD]);
        survey.longer = vec![CODE, SECOND, THIRD];
        assert_eq!(survey.no_longer_than(THIRD - SECOND), [SECOND]);
        assert_eq!(survey.longer, [CODE, THIRD]);
        let look = survey.look_at(vec![SECOND]).remove(0).1;
        assert_eq!(calls(Some(&look)), [CODE]);
        assert!(survey.new_in(&look).next().is_none(), "its turn comes");
        assert_eq!(survey.no_longer_than(u64::MAX), [CODE, THIRD]);
        assert!(survey.new_in(&look).eq([CODE]));
    }

    #[test]
    fn a_part_is_code_of_the_only_function_that_goes_there() {
        let program = ground_in_parts(b"", &[(0x1a00, 0x1a10)]);
        let back_again = vec![op(Branch, "", "@1004:8")];
        let code: [(u64, &[_]); 3] = [
            (CODE, &[test(0x1a00), call(SECOND), back()]),
            (SECOND, &[back()]),
            (0x1a00, &[call(THIRD), back_again]),
        ];
        let (starts, looks) = surveyed_in(&program, &[], &code);
        assert_eq!(starts, [CODE, SECOND, THIRD]);
        let look = looks[0].as_ref();
        assert_eq!(calls(look), [SECOND, THIRD]);
        assert_eq!(look.unwrap().pieces, [CODE..CODE + 12, 0x1a00..0x1a08]);
    }

    #[test]
    fn a_part_with_a_name_is_no_function_whoever_goes_there() {
        let bytes = corpus("basic.static");
        let program = Program::read(&bytes).unwrap();
        assert!(nameless_parts(&program).is_empty() && !program.parts().is_empty());
        let without = ground_in_parts(b"", &[(0x1a00, 0x1a10)]);
        assert_eq!(nameless_parts(without.program), [0x1a00]);
    }

    #[test]
    fn a_part_is_a_function_where_none_goes_there_or_two_do() {
        // The first two go to one of them, and nobody does to the other.
        let program = ground_in_parts(b"", &[(0x1a00, 0x1a10), (0x1a10, 0x1a20)]);
        let code: [(u64, &[_]); 4] = [
            (CODE, &[test(0x1a00), call(SECOND), back()]),
            (SECOND, &[test(0x1a00), back()]),
            (0x1a00, &[back()]),
            (0x1a10, &[back()]),
        ];
        let (starts, looks) = surveyed_in(&program, &[], &code);
        assert_eq!(starts, [CODE, SECOND, 0x1a00, 0x1a10]);
        let of_each = looks.iter().map(|look| calls(look.as_ref()));
        let of_each: Vec<_> = of_each.collect();
        assert_eq!(
            of_each,
            [vec![SECOND, 0x1a00], vec![0x1a00], vec![], vec![]]
        );
        let pieces = looks.iter().map(|look| look.as_ref().unwrap().pieces.len());
        assert_eq!(pieces.collect::<Vec<_>>(), [1; 4]);
    }

    #[test]
    fn only_what_is_wanted_is_looked_at() {
        let code: [(u64, &[_]); 2] = [(CODE, &[back()]), (SECOND, &[back()])];
        let (starts, looks) = surveyed(b"", &[SECOND], &code);
        assert_eq!(starts, [CODE, SECOND]);
        assert!(looks[0].is_none() && looks[1].is_some());
    }

    /// The first function has a table with three entries. The third of them is
    /// followed by the constant of another function, which looks like one more
    /// and leads to a call of nothing.
    #[test]
    fn a_table_ends_where_code_names_something_else() {
        let ways = [0x1040, 0x1050, 0x1060, 0x1070];
        let constants = table(&ways, CONSTANTS);
        let naming = vec![op(Copy, "r0:8", "#200c:8")];
        let code: [(u64, &[_]); 7] = [
            (CODE, &[call(SECOND), jump(CONSTANTS)]),
            (0x1040, &[back()]),
            (0x1050, &[back()]),
            (0x1060, &[back()]),
            (0x1070, &[call(0x1300), back()]),
            (SECOND, &[call(THIRD), back()]),
            (THIRD, &[naming, back()]),
        ];
        // Whoever names it is only found by way of the first function.
        let (_, looks) = surveyed(&constants, &[], &code);
        let look = looks[0].as_ref().unwrap();
        assert_eq!(look.jumps[&(CODE + 4)], ways[..3]);
        let three_entries = CONSTANTS..CONSTANTS + 9;
        assert_eq!(look.unguarded, [three_entries]);
        // Here it is known before anybody asks what the first one calls.
        let (starts, looks) = surveyed(&constants, &[CODE, THIRD], &code);
        let look = looks[0].as_ref().unwrap();
        assert_eq!(look.jumps[&(CODE + 4)], ways[..3]);
        assert_eq!(starts, [CODE, SECOND, THIRD], "nothing calls 0x1300");
    }

    /// What was found of each function of a program that begins with this code:
    /// whom it calls, where its code is and whether it never comes back. `few`
    /// rounds are without notes.
    type Found = (u64, Vec<u64>, Vec<Range<u64>>, bool);

    fn found(code: &[Vec<PcodeOp>], few: u32) -> (Vec<Found>, bool) {
        let mut survey = Survey::of(ground(b""));
        put(&survey.ground, &[(CODE, code), (SECOND, &[back()])]);
        survey.few = few;
        survey.look_at_all(vec![CODE, SECOND]);
        let of = |entry: &u64| {
            let look = &survey.looks[entry];
            (*entry, calls(Some(look)), look.pieces.clone(), look.ends)
        };
        let found = survey.ground.functions.starts().iter().map(of);
        (found.collect(), survey.notes.is_some())
    }

    /// An instruction that goes on or leads somewhere into the first 128.
    fn any() -> impl Strategy<Value = Vec<PcodeOp>> {
        (0..8, 0..128_u64).prop_map(|(kind, to)| match (kind, CODE + 4 * to) {
            (0..3, to) => call(to),
            (3, to) => test(to),
            (4, to) => vec![op(Branch, "", &format!("@{to:x}:8"))],
            (5, _) => back(),
            _ => vec![op(Copy, "r0:8", "r8:8")],
        })
    }

    proptest! {
        #[test]
        fn notes_change_nothing_of_what_is_found(code in vec(any(), 128)) {
            let (with, without) = (found(&code, 0), found(&code, u32::MAX));
            prop_assert_eq!(with.0, without.0);
            prop_assert!(with.1 && !without.1);
        }
    }

    #[test]
    fn many_rounds_are_noted() {
        // Each calls the next, which nobody else does.
        let chain = (1..=u64::from(FEW) + 9).flat_map(|next| [call(CODE + 8 * next), back()]);
        let chain: Vec<_> = chain.chain([back()]).collect();
        let (chain, is_noted) = found(&chain, FEW);
        assert!(is_noted && chain.len() == FEW as usize + 11);
        assert!(!found(&[back()], FEW).1);
    }
}

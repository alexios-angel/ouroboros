//! The first look at a program: whom each function calls, and where its jumps
//! through tables go.
//!
//! A table that no test guards goes on up to the next thing in memory. Where
//! that begins is only known once all code was looked at, as code names it. So
//! a function is looked at again if there turns out to be something else in
//! such a table.
//!
//! So it is too if one that it calls turns out never to come back: what stands
//! after the call is then no code of it, or is reached in another way.

use ouro_program::Program;
use rayon::prelude::*;
use rustc_hash::{FxHashMap, FxHashSet};

use crate::ground::{Functions, Ground};
use crate::library::Library;
use crate::maker::{Look, Maker};
use crate::names::Renamed;
use crate::target::Target;

/// What the looks found, for each function of the program. None for one that
/// nobody wants.
pub(crate) type Looks = Vec<Option<Look>>;

/// The first look at a program.
struct Survey<'a> {
    ground: Ground<'a>,
    looks: FxHashMap<u64, Look>,
    /// The functions with a table that no test guards. Whom they call is not
    /// asked before all others are known.
    aside: Vec<u64>,
    /// Those that never come back and were found since anybody asked.
    ends: FxHashSet<u64>,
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
    let mut survey = Survey {
        ground: Ground {
            program,
            target,
            library: Library::of(program),
            names: Renamed::of(program),
            functions,
            named: Vec::new(),
            choices: FxHashMap::default(),
            varying: FxHashMap::default(),
        },
        looks: FxHashMap::default(),
        aside: Vec::new(),
        ends: FxHashSet::default(),
    };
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

impl Survey<'_> {
    fn look_at_all(&mut self, mut wanted: Vec<u64>) {
        while !wanted.is_empty() {
            wanted.sort_unstable();
            wanted.dedup();
            self.ground.functions.add(&wanted);
            let found = self.look_at(wanted);
            self.ground.learn_names(&found);
            wanted = self.keep(found);
            wanted.extend(self.misled());
            if wanted.is_empty() {
                wanted = self.settle();
            }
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
                self.aside.push(entry);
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
        let looks = self.looks.par_iter();
        let misled =
            looks.filter(|(_, look)| look.passed.calls.iter().any(|call| new.contains(&call.0)));
        let misled: Vec<u64> = misled.map(|(entry, _)| *entry).collect();
        for entry in &misled {
            self.looks.remove(entry);
        }
        self.aside.retain(|entry| self.looks.contains_key(entry));
        misled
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
                self.aside.push(entry);
            }
        }
        wanted
    }

    /// The functions that one calls and nobody looked at.
    fn new_in(&self, look: &Look) -> impl Iterator<Item = u64> {
        let called = look.passed.calls.iter().map(|call| call.0);
        called.filter(|entry| !self.looks.contains_key(entry) && self.ground.is_code(*entry))
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{Branch, Call, Copy, Return};
    use ouro_sleigh::pcode::PcodeOp;

    use super::*;
    use crate::testing::{CODE, CONSTANTS, ground, jump, op, put, table};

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
        let program = ground(constants);
        put(&program, code);
        let (ground, looks) = survey(program.program, program.target, only);
        (ground.functions.starts().to_vec(), looks)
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
        let calls = |index: usize| {
            let calls = looks[index].as_ref()?.passed.calls.iter();
            Some(calls.map(|call| call.0).collect())
        };
        assert_eq!(calls(0), Some(vec![SECOND, CONSTANTS]));
        assert_eq!(calls(1), Some(vec![THIRD]));
        assert_eq!(calls(2), Some(vec![]));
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
            let look = looks[index].as_ref().unwrap();
            let calls: Vec<u64> = look.passed.calls.iter().map(|call| call.0).collect();
            assert_eq!(calls, [callee]);
            assert!(look.ends);
        }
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
}

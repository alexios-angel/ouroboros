//! What the steps of decompiling ask of the program around a function.

use std::fmt::Write;

use ouro_core::Opcode;
use ouro_core::number::Number;
use ouro_ir::{Called, Callee, Calls, Count, Gives, Name, Place, Program, REAL, Reached, Runs};
use ouro_ir::{Second, Signature, Stop, Userop};
use ouro_library::printf::{self, Reads};
use ouro_library::{Type, scanf};
use ouro_print::Names;
use ouro_program::Format;
use ouro_sleigh::pcode::{Op, Ops, Pcode, Varnode};
use ouro_tree::{Around, Prototype, Widths};

use crate::body::Body;
use crate::code::Code;
use crate::ground::{Found, Ground, Job};
use crate::known::Surveyed;
use crate::library::Header;

/// The instructions of a function, as the lifter asks for them.
pub(crate) struct Decoded<'a> {
    pub job: Job<'a>,
    pub body: &'a Body,
    /// The place of the instruction that is asked for next, most likely.
    pub next: usize,
}

impl<'a> Program<'a> for Decoded<'a> {
    fn pcode(
        &mut self,
        _span: usize,
        address: u64,
        _ops: &mut Pcode,
    ) -> Result<(u32, Option<Ops<'a>>), Stop> {
        let body = self.body;
        let next = body.rows.get(self.next);
        if next.is_none_or(|row| row.address != address) {
            let missing = Stop::NotRepeated("an address has no instruction");
            self.next = body.index_of(address).ok_or(missing)?;
        }
        let row = &body.rows[self.next];
        self.next += 1;
        Ok((row.length.into(), Some(body.ops_of(row))))
    }

    fn callee(&mut self, target: u64) -> Result<Callee, Stop> {
        Ok(Callee::Function(target))
    }

    fn no_return(&mut self, address: u64, _direct: Option<u64>) -> Result<bool, Stop> {
        // The walk over the function found that out and stopped there.
        let index = self.body.index_of(address);
        Ok(index.is_some_and(|index| !self.body.rows[index].falls))
    }

    fn jumps(&mut self, address: u64) -> Result<Vec<u64>, Stop> {
        Ok(self.job.jumps.get(&address).cloned().unwrap_or_default())
    }

    fn userop(&mut self, address: u64, index: u64, _has_output: bool) -> Result<Userop, Stop> {
        let kernel = self.job.ground.target.kernel.as_ref();
        if let Some(kernel) = kernel.filter(|kernel| kernel.is_entered_by(index)) {
            return Ok(kernel.service(self.number_at(address, index, kernel.number())));
        }
        let unknown = Stop::NotRepeated("an operation has a number the language has no name for");
        let name = self.job.ground.target.userops.get(index as usize);
        Ok(Userop::Named(name.ok_or(unknown)?.clone()))
    }
}

impl Decoded<'_> {
    /// The number that a register holds, if that is known, before the
    /// operation of a number that only the language knows.
    fn number_at(&self, address: u64, operation: u64, register: Varnode) -> Option<Number> {
        let row = self.body.index_of(address)?;
        let mut ops = self.body.ops_of(&self.body.rows[row]).iter();
        let is_it = |op: Op<'_>| {
            op.opcode == Opcode::CallOther
                && op.inputs.first().is_some_and(|by| by.offset == operation)
        };
        let index = ops.position(is_it)?;
        Code::new(self.job, self.body).number((row, index), register)
    }
}

/// What a function may know of the others while all of them are worked on.
#[derive(Clone, Copy)]
pub(crate) struct Here<'a> {
    pub ground: &'a Ground<'a>,
    /// Where the function at hand begins.
    pub entry: u64,
    /// The functions that it calls, the lowest address first.
    pub calls: &'a [u64],
}

impl<'a> Here<'a> {
    /// What was found of a function that is called here. It was worked on
    /// before, or comes later for sure where the two call each other in a
    /// circle. Whether any other is done by now is a matter of luck. Of the
    /// function itself something is known where it is made a second time.
    pub fn found(&self, address: u64) -> Option<&'a Found> {
        let functions = &self.ground.functions;
        if address == self.entry {
            return functions.found(address);
        }
        functions.found_of(self.calls, address)
    }
}

/// What the steps after lifting ask about the other functions.
pub(crate) struct Others<'a> {
    /// The function that asks.
    pub job: Job<'a>,
    pub body: &'a Body,
    pub known: &'a Surveyed<'a>,
}

impl Others<'_> {
    fn found(&self, address: u64) -> Option<&Found> {
        let functions = &self.job.ground.functions;
        functions.found_of(&self.body.calls, address)
    }

    /// What was found of the function that comes to a place in memory when the
    /// program starts. All that may be chosen do the same, so what most of them
    /// take counts.
    fn chosen(&self, slot: u64) -> Option<&Signature> {
        self.body.slots.contains(&slot).then_some(())?;
        let (functions, choices) = (&self.job.ground.functions, &self.job.ground.choices);
        let found = |entry: &u64| functions.found(*entry)?.signature.as_ref();
        let found: Vec<_> = choices.get(&slot)?.iter().filter_map(found).collect();
        let alike = |one: &&&Signature| found.iter().filter(|two| two.params == one.params).count();
        found.iter().max_by_key(alike).copied()
    }

    /// What is known of one of the program's own functions that was not made
    /// yet. Its name may be that of a function of a library.
    fn by_its_name(&self, address: u64) -> Called {
        let called = self.job.ground.program.name_at(address);
        let called = called.map_or(UNKNOWN, |name| Header::of(name).called);
        let looked = self.known.arguments(address);
        let looked = looked.filter(|_| called.count == Count::AsSet);
        Called {
            name: None,
            count: looked.unwrap_or(called.count),
            ..called
        }
    }
}

/// What a call of a function takes and gives of which this was found.
fn called_as(signature: &Signature) -> Called {
    let gives = match signature.second {
        Second::Unsaid if !signature.returns => Gives::Nothing,
        Second::Unsaid => Gives::Unknown,
        Second::Pair => Gives::Pair,
        Second::Kept => Gives::Kept,
    };
    Called {
        name: None,
        count: Count::Exactly(signature.params),
        reals: signature.reals.clone(),
        real_result: signature.real_result,
        gives,
        idle: signature.idle.clone(),
    }
}

/// How many arguments a call passes to a function that takes any number of them
/// after so many. The last of these is a text, if there is one, that asks for
/// the others.
// ponytail: a text that asks for nothing is taken for the end of them, which
// is wrong for lists of names and values such as those of GObject.
const fn any_after(named: u32) -> Count {
    match named.checked_sub(1) {
        Some(format) => Count::Formatted {
            fixed: named,
            format,
        },
        None => Count::AtLeast(0),
    }
}

/// A callee nothing is known of.
const UNKNOWN: Called = Called {
    name: None,
    count: Count::AsSet,
    reals: Vec::new(),
    real_result: None,
    gives: Gives::Unknown,
    idle: 0..0,
};

impl Calls for Others<'_> {
    fn at(&mut self, target: u64) -> Result<Called, Stop> {
        if let Some(header) = self.job.ground.header(target) {
            return Ok(header.called.clone());
        }
        let found = self.found(target);
        let found = found
            .and_then(|found| found.signature.as_ref())
            .map(called_as);
        let called = found.unwrap_or_else(|| self.by_its_name(target));
        let named = self.job.ground.varying.get(&target);
        Ok(Called {
            count: named.map_or(called.count, |named| any_after(*named)),
            ..called
        })
    }

    fn through(&mut self, slot: u64) -> Result<Called, Stop> {
        let header = self.job.ground.imported(slot);
        let imported = header.map(|header| header.called.clone());
        let called = imported.or_else(|| self.chosen(slot).map(called_as));
        Ok(called.unwrap_or(UNKNOWN))
    }

    fn nobody(&mut self) -> Result<Called, Stop> {
        Ok(UNKNOWN)
    }

    fn reports_the_guard(&self, target: u64) -> bool {
        let ground = self.job.ground;
        let name = ground.program.name_at(target).unwrap_or_default();
        let mut reports = ground.target.conventions.guards.iter();
        reports.any(|report| **report == *name)
    }

    fn reaches(&self, target: u64, index: u32) -> Option<Reached> {
        let reaches = self.found(target)?.reaches.as_ref()?;
        Some(reaches.get(index as usize).copied().unwrap_or_default())
    }

    fn overwrites(&mut self, target: u64) -> Result<Option<Runs>, Stop> {
        Ok(self
            .found(target)
            .and_then(|found| found.overwrites.clone()))
    }

    fn conversions(&mut self, address: u64) -> Result<Option<u32>, Stop> {
        let Some(text) = self.job.ground.format_at(address) else {
            return Ok(None);
        };
        let Widths { address, long } = self.job.ground.widths();
        let widths = printf::Widths { address, long };
        let written = printf::arguments(text, widths).map(|asked| asked.len());
        let read = scanf::kept(text);
        // A `*` asks for one more value to write, and for none to read. Whose
        // format this is nobody says here.
        let is_told = written.is_none() || read.is_none() || written == read;
        let count = written.or(read).filter(|_| is_told);
        Ok(count.map(|count| count as u32))
    }

    fn takes(
        &mut self,
        name: &Name,
        address: u64,
        word: u32,
        windows: bool,
    ) -> Result<Option<Vec<u32>>, Stop> {
        let Some(text) = self.job.ground.format_at(address) else {
            return Ok(None);
        };
        let address = 8 * word;
        if name.ends_with("scanf") {
            return Ok(scanf::kept(text).map(|count| vec![address; count]));
        }
        let long = if windows { 32 } else { address };
        let asked = printf::arguments(text, printf::Widths { address, long });
        Ok(asked.map(|asked| asked.into_iter().map(bits_of).collect()))
    }

    fn depth(&mut self) -> Result<i64, Stop> {
        let pointer = self.job.ground.target.conventions.pointer;
        Ok(self.body.depth(self.job.entry, pointer))
    }

    fn gives_pair(&mut self) -> Result<bool, Stop> {
        Ok(self.known.is_pair_read(self.job.entry))
    }

    // ponytail: the code of the function alone decides. A caller that reads
    // what is there on some ways out only then reads nothing known.
    fn is_result_read(&self) -> bool {
        false
    }

    /// Numbers with a fraction have registers of their own, of which the
    /// callers say nothing.
    fn handed(&mut self) -> Result<Option<(usize, usize)>, Stop> {
        let most = self.known.most_arguments(self.job.entry);
        let reals = self.job.ground.target.conventions.reals.len();
        Ok(most.map(|most| (most, reals)))
    }

    fn handed_on(&self, address: u64) -> u8 {
        self.known.handed_on(self.job.entry, address)
    }

    fn written_for(&self, address: u64) -> Option<u8> {
        self.known.written_for(address)
    }

    fn named(&self) -> Option<usize> {
        self.job.ground.named_arguments(self.job.entry)
    }

    fn jumps_out(&mut self, address: u64) -> Result<bool, Stop> {
        Ok(self.body.jumps_out(self.job.ground, address))
    }
}

/// How the lifter is told what an argument of `printf` is read as.
const fn bits_of(read: Reads) -> u32 {
    match read {
        Reads::Whole(bits) => bits,
        Reads::Real => REAL,
    }
}

impl Around for Here<'_> {
    fn is_function(&self, address: u64) -> bool {
        self.ground.functions.is_start(address)
    }

    fn register(&self, place: Place) -> Option<&str> {
        self.ground.target.registers.get(&place).map(String::as_str)
    }

    fn called(&self, address: u64) -> ouro_tree::Called {
        let found = self.found(address);
        let signature = found.and_then(|found| found.signature.as_ref());
        ouro_tree::Called {
            gives_signed: signature.is_some_and(|signature| signature.gives_signed),
            pure: false,
            never_returns: !self.ground.functions.comes_back(address),
        }
    }

    fn forks(&self, _name: &str) -> bool {
        false
    }

    fn library(&self, address: u64) -> Option<&str> {
        self.ground.library_at(address)
    }

    fn variable(&self, address: u64) -> Option<(&str, Type)> {
        let (name, known) = self.ground.borrowed(address)?;
        Some((name, known.ty()))
    }

    fn prototype(&self, address: u64) -> Option<&Prototype> {
        self.found(address)?.prototype.as_ref()
    }

    fn unnamed(&self, held: Place) -> Option<usize> {
        let named = self.ground.named_arguments(self.entry)?;
        let registers = &self.ground.target.conventions.integers;
        let at = |place: &Place| (place.space, place.offset);
        let index = registers.iter().position(|place| at(place) == at(&held))?;
        index.checked_sub(named)
    }

    fn widths(&self) -> Widths {
        self.ground.widths()
    }
}

impl Ground<'_> {
    /// The function of a library at an address. A stub goes by the name of
    /// what it hands on to.
    pub fn library_at(&self, address: u64) -> Option<&str> {
        self.header(address)?.called.name.as_deref()
    }

    /// How many arguments of a function have a name, if any number may follow
    /// them and the first of those come in registers.
    fn named_arguments(&self, entry: u64) -> Option<usize> {
        let named = *self.varying.get(&entry)? as usize;
        let registers = 1..self.target.conventions.integers.len();
        registers.contains(&named).then_some(named)
    }

    fn widths(&self) -> Widths {
        let address = 8 * self.target.machine.pointer_size;
        let long = match self.program.format() {
            Format::Elf | Format::MachO => address,
            Format::Pe => 32,
        };
        Widths { address, long }
    }

    /// Write a name as the languages of C's family can have it.
    fn name(&self, kind: &str, address: u64, out: &mut String) {
        let Some(name) = self.program.name_at(address) else {
            let _ = write!(out, "{kind}_{address:08x}");
            return;
        };
        out.push_str(&self.names.name(address, name));
    }
}

impl Names for Ground<'_> {
    fn function(&self, address: u64, out: &mut String) {
        self.name("FUN", address, out);
    }

    fn global(&self, address: u64, out: &mut String) {
        self.name("DAT", address, out);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::ground::{Found, Functions, Jumps};
    use crate::known::Memory;
    use crate::order::Order;
    use crate::reach::{Open, Passed};
    use crate::testing::{CODE, corpus, ground};

    #[test]
    fn what_most_of_those_take_that_may_be_chosen_counts() {
        let mut ground = ground(b"");
        ground.functions = Functions::new(vec![16, 32, 48, 64]);
        ground.choices.insert(8, vec![16, 32, 48, 64]);
        for (index, params) in [(0, 3), (1, 1), (2, 3)] {
            let signature = Some(Signature {
                params,
                ..Signature::default()
            });
            ground.functions.tell(
                index,
                Found {
                    signature,
                    ..Found::default()
                },
            );
        }
        let (memory, jumps) = (Memory::of(&ground), Jumps::default());
        let calls = crate::calls::Calls::of(&ground, &[None, None, None, None]);
        let mut body = Body::default();
        body.slots.push(8);
        let mut others = Others {
            job: ground.job(16, &jumps),
            body: &body,
            known: &Surveyed::of(&ground, &memory, &calls, &Order::of(&calls.lists)),
        };
        let through = |slot| others.through(slot).unwrap().count;
        assert_eq!([8, 16].map(through), [Count::Exactly(3), Count::AsSet]);
    }

    #[test]
    fn what_is_there_for_an_open_call_is_told() {
        let (ground, jumps) = (ground(b""), Jumps::default());
        let passed = Passed {
            reads: 0b1,
            open: vec![Open {
                address: CODE,
                written: 0b10,
                found: 0,
            }],
            ..Passed::default()
        };
        let calls = crate::calls::Calls::by(vec![passed, Passed::default()]);
        let memory = Memory::of(&ground);
        let others = Others {
            job: ground.job(CODE, &jumps),
            body: &Body::default(),
            known: &Surveyed::of(&ground, &memory, &calls, &Order::of(&calls.lists)),
        };
        assert_eq!([CODE, CODE + 1].map(|at| others.handed_on(at)), [0b1, 0]);
        let written = [CODE, CODE + 1].map(|at| others.written_for(at));
        assert_eq!(written, [Some(0b10), None]);
    }

    /// Three functions that take any number of arguments, of which two come in
    /// registers. The first has a name for one of these, the second for none
    /// and the third for both.
    fn varying() -> Ground<'static> {
        let mut ground = ground(b"");
        ground.varying = [(16, 1), (32, 0), (48, 2)].into_iter().collect();
        ground
    }

    #[test]
    fn those_without_a_name_may_follow_in_registers() {
        let ground = varying();
        let (memory, jumps) = (Memory::of(&ground), Jumps::default());
        let calls = crate::calls::Calls::of(&ground, &[None, None]);
        let known = &Surveyed::of(&ground, &memory, &calls, &Order::of(&calls.lists));
        for (entry, named, most) in [(16, Some(1), None), (32, None, Some(0)), (48, None, None)] {
            let others = Others {
                job: ground.job(entry, &jumps),
                body: &Body::default(),
                known,
            };
            assert_eq!(others.named(), named, "{entry}");
            assert_eq!(known.most_arguments(entry), most, "{entry}");
        }
    }

    #[test]
    fn those_without_a_name_are_counted_from_behind_the_others() {
        let ground = varying();
        let unnamed = |entry| {
            let here = Here {
                ground: &ground,
                entry,
                calls: &[],
            };
            let registers = &ground.target.conventions.integers;
            let half = Place {
                size: 4,
                ..registers[1]
            };
            [registers[0], registers[1], half].map(|place| here.unnamed(place))
        };
        assert_eq!(unnamed(16), [None, Some(0), Some(0)]);
        assert_eq!([32, 48].map(unnamed), [[None; 3]; 2]);
    }

    #[test]
    fn a_program_without_libraries_reports_its_guard_itself() {
        let bytes = corpus("basic.static");
        let program = ouro_program::Program::read(&bytes).unwrap();
        let ground = Ground {
            program: &program,
            ..ground(b"")
        };
        let (memory, jumps) = (Memory::of(&ground), Jumps::default());
        let calls = crate::calls::Calls::of(&ground, &[None, None]);
        let others = Others {
            job: ground.job(16, &jumps),
            body: &Body::default(),
            known: &Surveyed::of(&ground, &memory, &calls, &Order::of(&calls.lists)),
        };
        let reports = |name| {
            let address = program.names().find(|one| one.1 == name).unwrap().0;
            others.reports_the_guard(address)
        };
        assert!(reports("__stack_chk_fail_local") && !reports("main"));
    }

    #[test]
    fn a_function_knows_those_it_calls() {
        let mut ground = ground(b"");
        ground.functions = Functions::new(vec![16, 32, 48, 64]);
        for index in [0, 1, 3] {
            ground.functions.tell(index, Found::default());
        }
        let here = Here {
            ground: &ground,
            entry: 64,
            calls: &[16, 48],
        };
        // The second is done, but may be so by chance. The third is not. The
        // last is the function itself, which is made a second time.
        let is_known = |address| here.found(address).is_some();
        assert_eq!([16, 32, 48, 64].map(is_known), [true, false, false, true]);
    }

    #[test]
    fn a_function_knows_how_far_those_reach_that_it_calls() {
        let mut ground = ground(b"");
        ground.functions = Functions::new(vec![16, 32, 48]);
        let first = Reached {
            bytes: 4,
            ..Reached::default()
        };
        let told = Found {
            reaches: Some(vec![first, Reached::default()]),
            ..Found::default()
        };
        ground.functions.tell(0, told);
        ground.functions.tell(1, Found::default());
        let (memory, jumps) = (Memory::of(&ground), Jumps::default());
        let calls = crate::calls::Calls::of(&ground, &[None, None, None]);
        let mut body = Body::default();
        body.calls.extend([16, 32]);
        let others = Others {
            job: ground.job(48, &jumps),
            body: &body,
            known: &Surveyed::of(&ground, &memory, &calls, &Order::of(&calls.lists)),
        };
        // More may be passed than it takes. Of the second nothing was found,
        // and the last is not called.
        let reach = |(target, index)| others.reaches(target, index);
        let nothing = Some(Reached::default());
        assert_eq!(
            [(16, 0), (16, 1), (16, 2), (32, 0), (64, 0)].map(reach),
            [Some(first), nothing, nothing, None, None]
        );
    }
}

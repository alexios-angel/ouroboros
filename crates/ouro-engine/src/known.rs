//! What is known of a program once each of its functions was looked at: the
//! answers to what the steps on one function ask.

use ouro_analysis::Pointers;
use ouro_ir::objects::{self, Facts, Objects, Symbol};
use ouro_ir::{Count, Known, Referred, Signature};
use ouro_program::Program;

use crate::body::Refers;
use crate::calls::Calls;
use crate::ground::Ground;
use crate::order::Order;

/// A text that nothing but its letters tells of has at least this many.
const SHORTEST_TEXT: usize = 4;
/// It has no more than this.
const LONGEST_TEXT: usize = 1 << 12;

/// What a function was given that nobody is known to call, if it hands on the first
/// of that by a jump: the object that it is a function of, and one argument more. By
/// their C++ names a little more than half of them have that many, and the C would be
/// wrong without one that is missing. Of those that hand on another object two of
/// three were given no more than their own.
const BY_NOBODY: u8 = 0b11;

/// The memory of a program and its symbols, as its objects are laid out by.
pub(crate) struct Memory<'a> {
    segments: Vec<objects::Segment<'a>>,
    symbols: Vec<Symbol<'a>>,
}

impl<'a> Memory<'a> {
    pub fn of(ground: &Ground<'a>) -> Self {
        let program = ground.program;
        let segments = program.segments().iter();
        let mut sizes = program.sizes().iter().peekable();
        // Both are in the order of the addresses.
        let mut size_at = move |address| {
            while sizes.next_if(|size| size.0 < address).is_some() {}
            let size = sizes.peek().filter(|size| size.0 == address);
            size.map_or(0, |size| size.1)
        };
        let symbols = program.names().map(|(address, name)| Symbol {
            address,
            size: size_at(address),
            name,
            is_function: ground.functions.is_start(address),
        });
        Self {
            segments: segments.map(memory_of).collect(),
            symbols: symbols.collect(),
        }
    }
}

const fn memory_of<'a>(segment: &'a ouro_program::Segment<'_>) -> objects::Segment<'a> {
    objects::Segment {
        start: segment.start,
        stop: segment.start.saturating_add(segment.size),
        is_writable: segment.writable,
        is_executable: segment.executable,
        bytes: segment.bytes,
    }
}

/// A program whose functions were all looked at.
pub(crate) struct Surveyed<'a> {
    pub ground: &'a Ground<'a>,
    /// Whom each function calls.
    calls: &'a Calls,
    /// Its memory, in pieces.
    pub objects: Objects<'a>,
    /// The addresses that the loader puts into the data, the lowest first.
    pointed: Vec<u64>,
    /// Those that the data may hold besides.
    held: Option<Pointers>,
    /// For each function, whether somebody reads its result.
    read: Vec<bool>,
    /// For each, whether somebody reads the upper half of a wide one.
    pairs: Vec<bool>,
    /// For each, how many arguments it has at most.
    most: Vec<u8>,
    /// For each, the arguments that its callers give it, if any of them tells.
    given: Vec<Option<u8>>,
    /// For each, which arguments it needs by its own code and by that of
    /// those it calls.
    needed: Vec<u8>,
}

impl<'a> Surveyed<'a> {
    pub fn of(
        ground: &'a Ground<'a>,
        memory: &'a Memory<'a>,
        calls: &'a Calls,
        order: &Order,
    ) -> Self {
        let program = ground.program;
        let moves = ground.moves();
        let mut pointed: Vec<u64> = program.pointers().iter().map(|one| one.1).collect();
        pointed.sort_unstable();
        pointed.dedup();
        let mut known = Self {
            ground,
            calls,
            objects: Objects::new(Facts {
                segments: &memory.segments,
                symbols: &memory.symbols,
                functions: ground.functions.starts(),
                references: &ground.named,
                has_pages: ground.has_pages(),
                is_in_one_piece: program.language().starts_with("x86"),
                moves,
            }),
            pointed,
            // The loader has to know each address in a program that moves.
            held: (!moves).then(|| pointers_in(program)),
            read: Vec::new(),
            pairs: Vec::new(),
            most: Vec::new(),
            given: Vec::new(),
            needed: calls.needed(order),
        };
        let starts = ground.functions.starts();
        let is_seen = |index: usize| calls.is_whole() && known.is_only_called(starts[index]);
        known.read = calls.read(|index| !is_seen(index));
        let second = ground.target.passing.second();
        known.pairs = calls.pairs(&known.read, &known.needed, second);
        (known.most, known.given) = calls.arguments(order, &known.pairs, &ground.target.passing);
        known
    }

    /// Whether some data holds an address.
    fn is_held(&self, address: u64) -> bool {
        let held = self.held.as_ref();
        self.pointed.binary_search(&address).is_ok() || held.is_some_and(|held| held.hold(address))
    }

    /// Whether nothing but calls and jumps lead to a function.
    fn is_only_called(&self, entry: u64) -> bool {
        let reference = self.ground.reference_to(entry);
        reference.is_none_or(|one| !one.is_taken && !one.is_reached) && !self.is_held(entry)
    }

    /// Whether somebody reads the result of a function.
    fn is_result_read(&self, entry: u64) -> bool {
        let index = self.ground.functions.index_of(entry);
        index.is_none_or(|index| self.read[index])
    }

    /// Whether somebody reads the upper half of its result, in a register of
    /// its own.
    pub fn is_pair_read(&self, entry: u64) -> bool {
        let index = self.ground.functions.index_of(entry);
        index.is_some_and(|index| self.pairs[index])
    }

    /// How many arguments it has at most in registers for whole numbers. If any
    /// number may follow those with a name, C reads them from behind the last
    /// of these. So where none has a name, nothing is known of the others.
    pub fn most_arguments(&self, entry: u64) -> Option<usize> {
        if let Some(named) = self.ground.varying.get(&entry) {
            return (*named == 0).then_some(0);
        }
        let index = self.ground.functions.index_of(entry)?;
        let most = usize::from(self.most[index]);
        (most < self.ground.target.conventions.integers.len()).then_some(most)
    }

    /// The registers for whole numbers that it was given something in, by its
    /// callers or by what its code does, or `by_nobody` if nobody is known to call
    /// it. If any number of arguments may follow those with a name, only these count.
    fn given(&self, entry: u64, by_nobody: u8) -> u8 {
        let Some(index) = self.ground.functions.index_of(entry) else {
            return 0;
        };
        let named = self.ground.varying.get(&entry);
        let most = named.map_or(self.most[index].into(), |named| *named);
        let those = (1_u32.checked_shl(most)).map_or(u8::MAX, |above| (above - 1) as u8);
        (self.given[index].unwrap_or(by_nobody) | self.needed[index]) & those
    }

    /// The registers in which a function hands on what it was given, by the call or
    /// jump at an address, if nobody knows how many arguments that takes. The first
    /// nearly always has the object that both are functions of.
    pub fn handed_on(&self, entry: u64, address: u64) -> u8 {
        let found = self.calls.open_at(address).map(|open| open.found);
        found.map_or(0, |found| {
            let by_nobody = if found & 1 == 0 { 1 } else { BY_NOBODY };
            self.given(entry, by_nobody) & (found | 1)
        })
    }

    /// The registers that were written for the call or jump at an address, if
    /// nobody knows how many arguments that takes.
    pub fn written_for(&self, address: u64) -> Option<u8> {
        Some(self.calls.open_at(address)?.written)
    }

    /// How many arguments a function takes, as far as the first looks at all
    /// of them tell. Where all registers are taken, more may be on the stack.
    pub fn arguments(&self, entry: u64) -> Option<Count> {
        let index = self.ground.functions.index_of(entry)?;
        let needed = self.needed[index];
        let count = (u8::BITS - needed.leading_zeros()).min(self.most[index].into());
        let registers = self.ground.target.conventions.integers.len() as u32;
        match needed {
            // Nobody looked at it.
            u8::MAX => None,
            _ if count < registers => Some(Count::Exactly(count)),
            _ => Some(Count::AtLeast(registers)),
        }
    }
}

/// The addresses in the program that its data may hold.
fn pointers_in(program: &Program<'_>) -> Pointers {
    let data = program.segments().iter().filter(|one| !one.executable);
    let starts = program.segments().iter().map(|one| one.start);
    let stops = program.segments().iter().map(|one| one.start + one.size);
    let within = starts.min().unwrap_or(0)..stops.max().unwrap_or(0);
    Pointers::found(data.map(|one| one.bytes), &within)
}

const fn is_letter(byte: u8) -> bool {
    matches!(byte, b' '..=b'~' | b'\t' | b'\n' | b'\r')
}

/// What is known of a program, for the steps on one of its functions.
pub(crate) struct Nearby<'a> {
    pub known: &'a Surveyed<'a>,
    /// What that function refers to.
    pub refers: &'a Refers,
    /// The functions that it calls.
    pub calls: &'a [u64],
}

impl Known for Nearby<'_> {
    fn function_at(&self, address: u64) -> Option<&str> {
        let ground = self.known.ground;
        let is_function = ground.functions.is_start(address);
        is_function.then(|| ground.program.name_at(address).unwrap_or_default())
    }

    /// The lifter names the functions of libraries alone.
    fn function_named(&self, _name: &str) -> Option<u64> {
        None
    }

    fn signature_at(&self, entry: u64) -> Option<&Signature> {
        let ground = self.known.ground;
        if let Some(header) = ground.header(entry) {
            return Some(&header.signature);
        }
        let found = ground.functions.found_of(self.calls, entry)?;
        found.signature.as_ref()
    }

    fn is_result_read(&self, entry: u64) -> bool {
        self.known.is_result_read(entry)
    }

    fn is_only_called(&self, entry: u64) -> bool {
        self.known.is_only_called(entry)
    }

    fn objects(&self) -> &Objects<'_> {
        &self.known.objects
    }

    fn text_at(&self, address: u64) -> Option<&str> {
        let segment = self.known.ground.program.segment_at(address)?;
        let (before, text) = segment
            .bytes
            .split_at_checked((address - segment.start) as usize)?;
        let begins = !segment.executable && !before.last().is_some_and(|byte| is_letter(*byte));
        let letters = text.iter().take(LONGEST_TEXT + 1);
        let length = letters.take_while(|byte| is_letter(**byte)).count();
        let is_text = (SHORTEST_TEXT..=LONGEST_TEXT).contains(&length);
        let is_whole = begins && is_text && text.get(length) == Some(&0);
        str::from_utf8(&text[..length]).ok().filter(|_| is_whole)
    }

    fn is_held(&self, address: u64) -> bool {
        self.known.is_held(address)
    }

    fn referred_by(&self, _entry: u64) -> Referred<'_> {
        Referred {
            data: &self.refers.data,
            pages: &self.refers.pages,
        }
    }

    fn signature_of(&self, name: &str) -> Option<&Signature> {
        Some(&self.known.ground.library.get(name)?.signature)
    }

    fn takes_text(&self, name: &str, index: usize) -> bool {
        let header = self.known.ground.library.get(name);
        header.is_some_and(|header| header.texts.get(index) == Some(&true))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use ouro_ir::objects::Reference;

    use crate::ground::Found;
    use crate::reach::{Open, Passed};
    use crate::testing::{CODE, CONSTANTS, ground, named};

    /// Ask what is known of a program with these constants.
    fn ask<T>(constants: &[u8], ask: impl FnOnce(&Nearby<'_>) -> T) -> T {
        let mut ground = ground(constants);
        ground.named = vec![Reference {
            is_taken: true,
            ..named(CODE)
        }];
        ground.functions.tell(0, Found::default());
        let memory = Memory::of(&ground);
        let calls = Calls::of(&ground, &[None, None]);
        ask(&Nearby {
            known: &Surveyed::of(&ground, &memory, &calls, &Order::of(&calls.lists)),
            refers: &Refers::default(),
            calls: &[],
        })
    }

    #[test]
    fn a_function_was_given_what_it_needs_and_what_its_callers_give_it() {
        let mut ground = ground(b"");
        let starts = [CODE, CODE + 0x800];
        ground.varying.insert(starts[1], 1);
        let (memory, calls) = (Memory::of(&ground), Calls::of(&ground, &[None, None]));
        let mut known = Surveyed::of(&ground, &memory, &calls, &Order::of(&calls.lists));
        let mut given = |index: usize, given, needed, most| {
            (known.given[index], known.needed[index]) = (given, needed);
            known.most[index] = most;
            known.given(starts[index], 0b1)
        };
        assert_eq!(given(0, Some(0b1), 0b110, 8), 0b111);
        // It has no more than it has at most.
        assert_eq!(given(0, Some(0b1000), 0b110, 2), 0b10);
        // Nobody is known to call it.
        assert_eq!(given(0, None, 0b100, 8), 0b101);
        // Any number of arguments may follow the one with a name.
        assert_eq!(given(1, Some(0b1), 0b110, 8), 0b1);
        assert_eq!(known.given(CODE + 1, 0b1), 0);
    }

    #[test]
    fn what_a_function_was_given_it_hands_on_by_an_open_call() {
        let ground = ground(b"");
        let open = [0b111, 0b110].map(|found| Open {
            address: CODE + u64::from(found & 1),
            written: found,
            found,
        });
        let passed = Passed {
            open: open.to_vec(),
            ..Passed::default()
        };
        let (memory, calls) = (
            Memory::of(&ground),
            Calls::by(vec![passed, Passed::default()]),
        );
        let mut known = Surveyed::of(&ground, &memory, &calls, &Order::of(&calls.lists));
        (known.given[0], known.needed[0]) = (Some(0b1011), 0);
        let handed_on = |known: &Surveyed<'_>| [0, 1, 2].map(|at| known.handed_on(CODE, CODE + at));
        assert_eq!(handed_on(&known), [0b11, 0b11, 0]);
        let written_for = [0, 1, 2].map(|at| known.written_for(CODE + at));
        assert_eq!(written_for, [Some(0b110), Some(0b111), None]);
        // Nobody is known to call it.
        known.given[0] = None;
        assert_eq!(handed_on(&known), [0b1, 0b11, 0]);
    }

    #[test]
    fn a_text_has_four_letters_and_an_end() {
        let constants = b"\x01four\0two\0\xffline\n\0open";
        ask(constants, |known| {
            let text = |at| known.text_at(CONSTANTS + at);
            assert_eq!([text(1), text(11)], [Some("four"), Some("line\n")]);
            // It begins before that, is too short, or does not end.
            assert_eq!([2, 6, 17].map(text), [None; 3]);
            assert_eq!([text(0), known.text_at(CODE)], [None; 2]);
        });
    }

    #[test]
    fn data_can_hold_where_something_is() {
        let constants = [&[0; 3], &(CODE + 0x800).to_le_bytes()[..]].concat();
        ask(&constants, |known| {
            assert!(known.is_held(CODE + 0x800) && !known.is_held(CODE + 0x801));
            // Code takes the address of the first function, and data has that
            // of the second.
            assert!(!known.is_only_called(CODE) && !known.is_only_called(CODE + 0x800));
            assert!(known.is_only_called(CODE + 0x900));
        });
    }

    #[test]
    fn a_function_may_have_no_name() {
        ask(b"", |known| {
            assert_eq!(known.function_at(CODE), Some(""));
            assert_eq!(known.function_at(CODE + 4), None);
            // The other one was not decompiled yet.
            assert!(known.signature_at(CODE + 0x800).is_none());
        });
    }
}

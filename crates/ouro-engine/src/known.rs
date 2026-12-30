//! What is known of a program once each of its functions was looked at: the
//! answers to what the steps on one function ask.

use ouro_analysis::Pointers;
use ouro_ir::objects::{self, Facts, Objects, Symbol};
use ouro_ir::{Known, Referred, Signature};
use ouro_program::{Format, Program};

use crate::body::Refers;
use crate::ground::Ground;

/// A text that nothing but its letters tells of has at least this many.
const SHORTEST_TEXT: usize = 4;
/// It has no more than this.
const LONGEST_TEXT: usize = 1 << 12;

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
    objects: Objects<'a>,
    /// The addresses that the loader puts into the data, the lowest first.
    pointed: Vec<u64>,
    /// Those that the data may hold besides.
    held: Option<Pointers>,
}

impl<'a> Surveyed<'a> {
    pub fn of(ground: &'a Ground<'a>, memory: &'a Memory<'a>) -> Self {
        let program = ground.program;
        let moves = moves(program);
        let mut pointed: Vec<u64> = program.pointers().iter().map(|one| one.1).collect();
        pointed.sort_unstable();
        pointed.dedup();
        Self {
            ground,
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
        }
    }
}

/// Whether a program can be put anywhere.
fn moves(program: &Program<'_>) -> bool {
    program.format() == Format::Elf && program.base() != 0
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
        ground.functions.found(entry)?.signature.as_ref()
    }

    // ponytail: every result counts as read. Look at the callers.
    fn is_result_read(&self, _entry: u64) -> bool {
        true
    }

    fn is_only_called(&self, entry: u64) -> bool {
        let reference = self.known.ground.reference_to(entry);
        reference.is_none_or(|one| !one.is_taken && !one.is_reached) && !self.is_held(entry)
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
        let held = self.known.held.as_ref();
        self.known.pointed.binary_search(&address).is_ok()
            || held.is_some_and(|held| held.hold(address))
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
        ask(&Nearby {
            known: &Surveyed::of(&ground, &memory),
            refers: &Refers::default(),
        })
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

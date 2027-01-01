//! What stays the same while the functions of a program are worked on.

use std::ops::Range;

use ouro_core::number::{Number, ZERO};
use ouro_ir::objects::Reference;
use ouro_library::Variable;
use ouro_program::{Format, Pointer, Program};
use rayon::prelude::*;
use rustc_hash::FxHashMap;

use crate::body::{add_names, joined};
use crate::library::{Header, Library};
use crate::maker::Look;
use crate::names::Renamed;
use crate::target::Target;

mod functions;

pub(crate) use functions::{Found, Functions};

/// Where the jumps of a function go that jump to an address that is worked
/// out, by the address of each.
pub(crate) type Jumps = FxHashMap<u64, Vec<u64>>;

/// No format of a library function is longer than this.
const LONGEST_FORMAT: usize = 1 << 14;

/// A program, its processor, and what is found of its functions.
pub(crate) struct Ground<'a> {
    pub program: &'a Program<'a>,
    pub target: &'a Target,
    /// The functions it takes from libraries.
    pub library: Library<'a>,
    /// What the C calls some things in another way than the program.
    pub names: Renamed,
    pub functions: Functions,
    /// The addresses in the program that its code names, the lowest first.
    pub named: Vec<Reference>,
    /// The functions that may be chosen for a place in memory when the program
    /// starts.
    pub choices: FxHashMap<u64, Vec<u64>>,
    /// The functions that take any number of arguments, each with how many it
    /// takes by name.
    pub varying: FxHashMap<u64, u32>,
}

impl<'a> Ground<'a> {
    /// The work on one of the functions.
    pub const fn job(&'a self, entry: u64, jumps: &'a Jumps) -> Job<'a> {
        Job {
            entry,
            jumps,
            ground: self,
        }
    }

    /// The library function whose address the loader puts at a place in memory.
    pub fn imported(&self, slot: u64) -> Option<&Header> {
        match self.program.pointer_at(slot)? {
            Pointer::Import(import) => self.library.get(&import.name),
            Pointer::Address(_) | Pointer::Chosen(_) => None,
        }
    }

    /// The library function that the program's function at an address does
    /// nothing but hand on to.
    pub fn header(&self, address: u64) -> Option<&Header> {
        self.library.behind(address)
    }

    /// What the variable of a library is called that the loader copies to an address,
    /// and what its header says of it. None where no header has it.
    pub fn borrowed(&self, address: u64) -> Option<(&str, &'static Variable<'static>)> {
        let name = self.program.name_at(address)?;
        let known = ouro_library::variable(name)?;
        self.program.is_copied(address).then_some((name, known))
    }

    /// Whether a call through a place in memory comes back.
    pub fn returns_from(&self, slot: u64) -> bool {
        self.imported(slot).is_none_or(|header| header.returns)
    }

    /// Whether the function at an address comes back, if it does nothing but
    /// hand on to one of a library.
    pub fn returns_from_stub(&self, address: u64) -> bool {
        self.header(address).is_none_or(|header| header.returns)
    }

    /// The text at an address that a function may read as a format. An empty
    /// one that can be written over has yet to be filled in.
    pub fn format_at(&self, address: u64) -> Option<&str> {
        let bytes = self.program.bytes_at(address);
        let letters = bytes.iter().take(LONGEST_FORMAT);
        let text = &bytes[..letters.take_while(|letter| **letter != 0).count()];
        let is_known = !text.is_empty() || self.program.segment_at(address)?.is_constant();
        let is_ended = bytes.get(text.len()) == Some(&0);
        let text = str::from_utf8(text).ok()?;
        (is_known && is_ended && text.is_ascii()).then_some(text)
    }

    /// The number of `size` bytes that memory holds at an address for good.
    pub fn constant(&self, address: u64, size: u32) -> Option<Number> {
        let segment = self.program.segment_at(address)?;
        if !segment.is_constant() {
            return None;
        }
        let held = self.held(address, size)?;
        // Without a loader the program itself fills in what it seals then: where
        // it writes, and where the file has nothing yet.
        let is_told = !segment.writable
            || !self.program.imports().is_empty()
            || held != ZERO && !self.is_written(address, size);
        is_told.then_some(held)
    }

    /// Whether an instruction that names where it writes does so to any of
    /// these bytes.
    fn is_written(&self, address: u64, size: u32) -> bool {
        // None writes more than 64 bytes at once.
        let near = address.saturating_sub(63)..address.saturating_add(size.into());
        let first = self
            .named
            .partition_point(|named| named.address < near.start);
        let near = self.named[first..]
            .iter()
            .take_while(|named| named.address < near.end);
        near.filter(|named| named.written != 0)
            .any(|named| named.address.saturating_add(named.written.into()) > address)
    }

    /// The number of `size` bytes that the file or the loader puts at an
    /// address.
    fn held(&self, address: u64, size: u32) -> Option<Number> {
        let word = u64::from(self.target.machine.pointer_size);
        let is_whole = address.is_multiple_of(word) && u64::from(size) == word;
        match self.program.pointer_at(address - address % word) {
            // The loader fills in the whole address.
            Some(Pointer::Address(held)) if is_whole => Some(Number::from(held)),
            Some(_) => None,
            None => self.number(self.program.bytes_at(address).get(..size as usize)?),
        }
    }

    /// The number that these bytes of memory are.
    fn number(&self, bytes: &[u8]) -> Option<Number> {
        if self.target.conventions.memory_bigendian {
            Number::try_from_be_slice(bytes)
        } else {
            Number::try_from_le_slice(bytes)
        }
    }

    /// From where to where a function goes: to its end as the file tells it,
    /// or else to where the next function starts.
    pub fn extent(&self, entry: u64) -> Range<u64> {
        let told = self.program.functions();
        let at = told.binary_search_by_key(&entry, |start| start.address);
        let start = at.map_or_else(|_| self.program.part_at(entry), |at| Some(&told[at]));
        let end = start.and_then(|start| start.end);
        let end = end.or_else(|| self.functions.next_start(entry));
        entry..end.unwrap_or(u64::MAX)
    }

    /// Add what more functions name.
    pub fn learn_names(&mut self, found: &[(u64, Look)]) {
        let new = found
            .par_iter()
            .flat_map_iter(|(_, look)| look.names.iter().chain(&look.names_beyond));
        let mut new: Vec<_> = new.copied().collect();
        new.par_sort_unstable_by_key(|named| named.address);
        let same = new.par_chunk_by(|one, other| one.address == other.address);
        let new: Vec<_> = same.map(joined).collect();
        add_names(&mut self.named, &new);
    }

    /// Note for each place that is filled when the program starts what may come
    /// there: any of the functions that its chooser names.
    pub fn learn_choices(&mut self, looks: &FxHashMap<u64, Look>) {
        for (slot, chooser) in looks.values().flat_map(|look| &look.chosen) {
            let names = looks.get(chooser).map(|look| &look.names);
            let taken = names.into_iter().flatten().filter(|named| named.is_taken);
            let taken = taken.map(|named| named.address);
            let choices = taken.filter(|address| self.functions.is_start(*address));
            self.choices.insert(*slot, choices.collect());
        }
    }

    /// Note the functions that take any number of arguments.
    pub fn learn_varying(&mut self, looks: &FxHashMap<u64, Look>) {
        let looks = looks.iter();
        let named = looks.filter_map(|(entry, look)| Some((*entry, look.named_arguments?)));
        self.varying = named.collect();
    }

    /// Whether the program can be put anywhere.
    pub fn moves(&self) -> bool {
        self.program.format() == Format::Elf && self.program.base() != 0
    }

    /// Whether an instruction may name a page as the first step to an address
    /// in it.
    pub fn has_pages(&self) -> bool {
        self.program.language().starts_with("AARCH64")
    }

    /// What the code does with an address, where it names it.
    pub fn reference_to(&self, address: u64) -> Option<&Reference> {
        let at = self
            .named
            .binary_search_by_key(&address, |named| named.address);
        Some(&self.named[at.ok()?])
    }

    /// Whether something else begins within a table: code names an address
    /// there.
    pub fn is_cut(&self, table: &Range<u64>) -> bool {
        next_named(&self.named, table.start).is_some_and(|named| named < table.end)
    }

    /// Whether an address is in memory that the program may run.
    pub fn is_code(&self, address: u64) -> bool {
        let segment = self.program.segment_at(address);
        segment.is_some_and(|segment| segment.executable)
    }
}

/// The first of these addresses, which are in order, that comes after another.
pub(crate) fn next_named(named: &[Reference], after: u64) -> Option<u64> {
    let next = named.partition_point(|named| named.address <= after);
    named.get(next).map(|named| named.address)
}

/// A function to work on, and the program it is in.
#[derive(Clone, Copy)]
pub(crate) struct Job<'a> {
    /// Where the function starts.
    pub entry: u64,
    /// Where its computed jumps go, as far as anybody knows.
    pub jumps: &'a Jumps,
    pub ground: &'a Ground<'a>,
}

impl Job<'_> {
    /// Whether another function starts at an address.
    pub fn is_other_function(&self, address: u64) -> bool {
        address != self.entry && self.ground.functions.is_start(address)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{CODE, corpus, ground, named, unseen};

    #[test]
    fn a_table_is_cut_by_what_begins_in_it() {
        let mut ground = crate::testing::ground(b"");
        ground.named = [16, 32, 48].map(named).to_vec();
        assert_eq!(next_named(&ground.named, 15), Some(16));
        assert_eq!(next_named(&ground.named, 16), Some(32));
        assert_eq!(next_named(&ground.named, 48), None);
        assert!(ground.is_cut(&(16..33)) && ground.is_cut(&(8..17)));
        assert!(!ground.is_cut(&(16..32)) && !ground.is_cut(&(49..64)));
    }

    #[test]
    fn what_a_program_seals_itself_is_constant_where_it_does_not_write() {
        let bytes = corpus("basic.static");
        let program = Program::read(&bytes).unwrap();
        let mut ground = unseen(&program);
        // What may be done with the stack, and a random number that the kernel
        // gives when the program starts.
        let (stack, random) = (0x4A_7A10, 0x4A_9008);
        let mut is_constant = |address, written| {
            ground.named = vec![Reference {
                written,
                ..named(address)
            }];
            ground.constant(stack, 4) == Some(Number::from(0x100_0000))
        };
        assert!(is_constant(stack, 0) && is_constant(stack + 2, 0) && is_constant(stack + 4, 4));
        assert!(is_constant(stack - 8, 8) && !is_constant(stack - 8, 9));
        assert!(!is_constant(stack, 4) && !is_constant(stack - 60, 64));
        assert_eq!(ground.constant(random, 8), None);
    }

    #[test]
    fn what_a_loader_seals_is_constant_although_it_is_zero() {
        let bytes = corpus("basic.O2");
        let program = Program::read(&bytes).unwrap();
        // The end of what the loader is told.
        assert_eq!(unseen(&program).constant(0x10_3FA8, 8), Some(ZERO));
    }

    #[test]
    fn a_function_ends_where_the_next_one_starts() {
        let ground = crate::testing::ground(b"");
        assert_eq!(ground.extent(0x1000), 0x1000..0x1800);
        assert_eq!(ground.extent(0x1800), 0x1800..u64::MAX);
        let ground = crate::testing::ground_in_parts(b"", &[(0x1900, 0x1910)]);
        assert_eq!(ground.extent(0x1900), 0x1900..0x1910, "as the file says");
    }

    #[test]
    fn what_is_named_after_a_call_that_never_comes_back_counts_too() {
        let mut ground = ground(b"");
        let look = Look {
            names: vec![named(0x20)],
            names_beyond: vec![named(0x10)],
            ..Look::default()
        };
        // What was known before is still known.
        ground.named = vec![named(0x18)];
        ground.learn_names(&[(CODE, look)]);
        let learned: Vec<_> = ground.named.iter().map(|named| named.address).collect();
        assert_eq!(learned, [0x10, 0x18, 0x20]);
    }

    #[test]
    fn what_all_functions_do_with_an_address_counts() {
        let mut ground = ground(b"");
        let does = |is_taken, written| Reference {
            is_taken,
            written,
            ..named(0x10)
        };
        let look = |named| Look {
            names: vec![named],
            ..Look::default()
        };
        let looks = [does(false, 4), does(true, 0)].map(|named| (CODE, look(named)));
        ground.learn_names(&looks);
        assert_eq!(ground.named, [does(true, 4)]);
    }

    #[test]
    fn what_a_chooser_names_may_be_chosen() {
        let mut ground = ground(b"");
        let (stub, chooser) = (CODE, CODE + 0x800);
        let named = |address, is_taken| Reference {
            is_taken,
            ..named(address)
        };
        let names = vec![
            named(CODE, true),
            named(0x1900, true),
            named(chooser, false),
        ];
        let looks = [
            (
                stub,
                Look {
                    chosen: vec![(8, chooser), (16, 0x1900)],
                    ..Look::default()
                },
            ),
            (
                chooser,
                Look {
                    names,
                    ..Look::default()
                },
            ),
        ];
        ground.learn_choices(&looks.into_iter().collect());
        assert_eq!(ground.choices[&8], [CODE], "the only function it hands out");
        assert!(
            ground.choices[&16].is_empty(),
            "nobody looked at that chooser"
        );
    }
}

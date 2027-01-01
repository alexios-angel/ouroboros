//! What stays the same while the functions of a program are worked on.

use std::ops::Range;
use std::sync::OnceLock;

use ouro_core::number::Number;
use ouro_ir::objects::Reference;
use ouro_ir::{Runs, Signature};
use ouro_program::{Format, Pointer, Program, Sources};
use ouro_tree::Prototype;
use rayon::prelude::*;
use rustc_hash::{FxHashMap, FxHashSet};

use crate::body::join_same;
use crate::library::{Header, Library};
use crate::maker::Look;
use crate::names::Renamed;
use crate::target::Target;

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
        let starts = self.program.functions();
        let at = starts.binary_search_by_key(&address, |start| start.address);
        let is_stub = starts[at.ok()?].said_by.has(Sources::STUB);
        self.library
            .get(self.program.name_at(address).filter(|_| is_stub)?)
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
        if !self.program.segment_at(address)?.is_constant() {
            return None;
        }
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
        let end = at.ok().and_then(|at| told[at].end);
        let end = end.or_else(|| self.functions.next_start(entry));
        entry..end.unwrap_or(u64::MAX)
    }

    /// Add what more functions name.
    pub fn learn_names(&mut self, found: &[(u64, Look)]) {
        let new = found
            .par_iter()
            .flat_map_iter(|(_, look)| look.names.iter().chain(&look.names_beyond));
        self.named.par_extend(new.copied());
        self.named.par_sort_unstable_by_key(|named| named.address);
        join_same(&mut self.named);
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

/// What is found of a function, for those that call it.
#[derive(Clone, Default, Debug)]
pub(crate) struct Found {
    /// What it takes and gives. None where the function could not be read.
    pub signature: Option<Signature>,
    /// The types of what it takes and gives, as its C has them.
    pub prototype: Option<Prototype>,
    /// Which registers a call of it may leave changed, where that is known.
    pub overwrites: Option<Runs>,
    /// How many bytes from where each parameter leads it may read or write,
    /// where that is known.
    pub reaches: Option<Vec<u32>>,
}

/// The functions of a program, and what is found of each.
#[derive(Default)]
pub(crate) struct Functions {
    /// Where each starts, the lowest first.
    starts: Vec<u64>,
    found: Vec<OnceLock<Box<Found>>>,
    /// Those that never come back to who called them.
    ends: FxHashSet<u64>,
}

impl Functions {
    /// The functions that start at these addresses, with nothing found yet.
    pub fn new(mut starts: Vec<u64>) -> Self {
        starts.sort_unstable();
        starts.dedup();
        let found = starts.iter().map(|_| OnceLock::new()).collect();
        Self {
            starts,
            found,
            ends: FxHashSet::default(),
        }
    }

    /// Add functions that start at these addresses.
    pub fn add(&mut self, starts: &[u64]) {
        self.starts.extend(starts);
        self.starts.sort_unstable();
        self.starts.dedup();
        self.found.resize_with(self.starts.len(), OnceLock::new);
    }

    pub fn starts(&self) -> &[u64] {
        &self.starts
    }

    /// The number of the function that starts at an address.
    pub fn index_of(&self, address: u64) -> Option<usize> {
        self.starts.binary_search(&address).ok()
    }

    pub fn is_start(&self, address: u64) -> bool {
        self.index_of(address).is_some()
    }

    /// Where the first function starts that comes after an address.
    pub fn next_start(&self, address: u64) -> Option<u64> {
        let next = self.starts.partition_point(|start| *start <= address);
        self.starts.get(next).copied()
    }

    /// What is found of the function that starts at an address.
    pub fn found(&self, address: u64) -> Option<&Found> {
        let found = self.found[self.index_of(address)?].get()?;
        Some(found)
    }

    /// The same, of one of the functions that `calls` names, the lowest address
    /// first.
    pub fn found_of(&self, calls: &[u64], address: u64) -> Option<&Found> {
        calls.binary_search(&address).ok()?;
        self.found(address)
    }

    /// Say what is found of a function. Only the first word on it counts.
    pub fn tell(&self, index: usize, found: Found) {
        let _ = self.found[index].set(Box::new(found));
    }

    /// Whether a call of the function at an address comes back, as far as
    /// anybody knows.
    pub fn comes_back(&self, address: u64) -> bool {
        !self.ends.contains(&address)
    }

    /// Say of some functions that they never come back.
    pub fn end_with(&mut self, ends: &FxHashSet<u64>) {
        self.ends.extend(ends);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{CODE, ground, named};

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
    fn a_function_ends_where_the_next_one_starts() {
        let ground = crate::testing::ground(b"");
        assert_eq!(ground.extent(0x1000), 0x1000..0x1800);
        assert_eq!(ground.extent(0x1800), 0x1800..u64::MAX);
    }

    #[test]
    fn functions_can_be_added() {
        let mut functions = Functions::new(vec![16, 48]);
        functions.add(&[32, 16]);
        assert_eq!(functions.starts(), [16, 32, 48]);
        assert!(functions.found(48).is_none());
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

    #[test]
    fn a_function_comes_back_as_long_as_nobody_says_no() {
        let mut functions = Functions::new(vec![16, 32]);
        functions.end_with(&std::iter::once(32).collect());
        assert!(functions.comes_back(16) && functions.comes_back(33));
        assert!(!functions.comes_back(32));
    }

    #[test]
    fn the_first_word_on_a_function_counts() {
        let functions = Functions::new(vec![32, 16, 32]);
        assert_eq!(functions.starts(), [16, 32]);
        let found = |params| Found {
            signature: Some(Signature {
                params,
                ..Signature::default()
            }),
            ..Found::default()
        };
        functions.tell(1, found(3));
        functions.tell(1, found(4));
        let said = functions.found(32).unwrap().signature.as_ref();
        assert_eq!(said.unwrap().params, 3);
        assert!(functions.found(16).is_none() && !functions.is_start(17));
    }
}

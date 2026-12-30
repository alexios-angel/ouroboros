//! The global objects of a program: where each begins and how long it is.
//!
//! A symbol with a size says both. Where the file names nothing, the code
//! does: an address it reads or writes begins an object, which runs on to the
//! next such address. One whose address the code takes may be an array it
//! walks, so it runs on over those that are only read and written, to the
//! next whose address is taken as well.
//!
//! Every address belongs to one object, whichever function asks. Two
//! functions that reach the same bytes by different addresses then write them
//! as parts of the same thing. An object too long is only harder to read, and
//! one too short would lose what the code finds past its end: where the two
//! are the choice, an object is long.

/// Where in its page an address is. `AArch64` makes an address in two steps,
/// the first of which names the page.
pub(crate) const PAGE: u64 = 0xFFF;
/// How far before an object an address may lie that an index is added to.
pub(crate) const NEAR: u64 = 64;
/// The most bytes of a global that may be one number.
const WIDEST: u64 = 16;
/// How far back a symbol may begin that ends near an address.
const FAR_BACK: u64 = 1 << 16;
/// The characters an index is counted from: `digits[c - '0']`.
const FIRST: &[u8] = b"0Aa ";
/// What the C library's start-up code puts before the read-only data of a
/// program.
const MARK: &str = "_IO_stdin_used";

/// One global object.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Object {
    /// Where it begins.
    pub address: u64,
    /// How many bytes it has.
    pub size: u64,
}

impl Object {
    /// One past its last byte.
    #[must_use]
    pub const fn stop(self) -> u64 {
        self.address.saturating_add(self.size)
    }
}

/// A piece of the program's memory.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Segment<'a> {
    /// Where it begins.
    pub start: u64,
    /// One past its last byte.
    pub stop: u64,
    /// Whether the program may write to it.
    pub is_writable: bool,
    /// Whether the program may run what is in it.
    pub is_executable: bool,
    /// Its first bytes, as far as the file fills them. Zeros follow.
    pub bytes: &'a [u8],
}

impl<'a> Segment<'a> {
    /// The bytes from an address in it on, as far as the file fills them.
    pub(crate) fn rest(&self, address: u64) -> &'a [u8] {
        let skipped = usize::try_from(address - self.start).ok();
        skipped
            .and_then(|skipped| self.bytes.get(skipped..))
            .unwrap_or_default()
    }

    /// The bytes from an address in it on, up to the first zero. None where
    /// there is no zero.
    pub(crate) fn text_at(&self, address: u64) -> Option<&'a [u8]> {
        let rest = self.rest(address);
        let letters = rest.iter().take_while(|byte| **byte != 0).count();
        (address + (letters as u64) < self.stop).then_some(&rest[..letters])
    }
}

/// A symbol of the program.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Symbol<'a> {
    /// Where what it names begins.
    pub address: u64,
    /// How many bytes that has: 0 when the file does not say.
    pub size: u64,
    /// What it is called. An assembler leaves markers whose name starts with
    /// `$`: they say what kind of bytes follow, and name nothing.
    pub name: &'a str,
    /// Whether it names a function.
    pub is_function: bool,
}

impl Symbol<'_> {
    fn is_marker(&self) -> bool {
        self.name.starts_with('$')
    }

    /// How many bytes of data it says there are. Data inside a function, such
    /// as a table of jumps, is no part of it.
    fn data(&self) -> u64 {
        if self.is_function { 0 } else { self.size }
    }

    const fn stop(&self) -> u64 {
        self.address.saturating_add(self.size)
    }
}

/// An address the program's code refers to.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Reference {
    /// The address.
    pub address: u64,
    /// Whether some instruction has the address itself in its hands, as one
    /// that puts it in a register does.
    pub is_taken: bool,
    /// Whether some instruction only reads or writes the data there.
    pub is_reached: bool,
}

/// What the objects of a program are laid out by. Each list is in the order
/// of the addresses.
#[derive(Clone, Copy, Default, Debug)]
pub struct Facts<'a> {
    /// The pieces of its memory.
    pub segments: &'a [Segment<'a>],
    /// Its symbols. Of those at one address, the one that gives it its name
    /// comes first.
    pub symbols: &'a [Symbol<'a>],
    /// Where its functions are entered.
    pub functions: &'a [u64],
    /// What its code refers to, each address once.
    pub references: &'a [Reference],
    /// Whether an instruction may refer to a page as the first step to an
    /// address in it, as on `AArch64`.
    pub has_pages: bool,
    /// Whether an instruction holds the address it refers to in one piece, as
    /// on x86.
    pub is_in_one_piece: bool,
    /// Whether the program can be put anywhere. Then it works its addresses
    /// out from where it is.
    pub moves: bool,
}

/// The part of a list, in the order of the addresses, that is `within` some.
pub(crate) fn part<T>(
    list: &[T],
    within: std::ops::Range<u64>,
    address: impl Fn(&T) -> u64,
) -> &[T] {
    let start = list.partition_point(|one| address(one) < within.start);
    let rest = &list[start..];
    &rest[..rest.partition_point(|one| address(one) < within.end)]
}

impl<'a> Facts<'a> {
    /// The piece of memory an address is in.
    pub(crate) fn segment_at(&self, address: u64) -> Option<&'a Segment<'a>> {
        let after = self
            .segments
            .partition_point(|segment| segment.start <= address);
        let segment = self.segments[..after].last()?;
        (address < segment.stop).then_some(segment)
    }

    /// The symbols at the addresses `within` some.
    fn symbols(&self, within: std::ops::Range<u64>) -> &'a [Symbol<'a>] {
        part(self.symbols, within, |symbol| symbol.address)
    }

    fn symbols_at(&self, address: u64) -> &'a [Symbol<'a>] {
        self.symbols(address..address.saturating_add(1))
    }

    fn reference_to(&self, address: u64) -> Option<&'a Reference> {
        let found = self
            .references
            .binary_search_by_key(&address, |reference| reference.address);
        found.ok().map(|index| &self.references[index])
    }

    /// Whether the code refers to an address.
    pub(crate) fn is_referred_to(&self, address: u64) -> bool {
        self.reference_to(address).is_some()
    }

    /// Whether some instruction reads or writes the data at an address.
    pub(crate) fn is_reached(&self, address: u64) -> bool {
        self.reference_to(address).is_some_and(|to| to.is_reached)
    }

    fn is_function(&self, address: u64) -> bool {
        self.functions.binary_search(&address).is_ok()
    }

    /// What the symbols call an address.
    pub(crate) fn name_at(&self, address: u64) -> Option<&'a str> {
        let first = self.symbols_at(address).first()?;
        (!first.is_marker()).then_some(first.name)
    }

    fn is_named(&self, address: u64) -> bool {
        self.is_function(address) || self.name_at(address).is_some()
    }
}

/// The laying out of the objects among some bytes that no symbol describes.
struct Gap<'a> {
    segment: &'a Segment<'a>,
    /// Where the last object found so far begins.
    begun: u64,
    /// Whether the code may walk on from one of the objects so far: then what
    /// it only reads or writes may be a part of that.
    is_walked: bool,
    /// The first zero at or after some address that was looked from.
    zero: u64,
}

impl Gap<'_> {
    /// Whether `target` lies in the text that begins at the last object: a
    /// linker keeps a text that is the end of another there.
    fn ends_the_text(&mut self, target: u64) -> bool {
        if self.segment.is_writable {
            return false;
        }
        if self.zero <= self.begun {
            let rest = self.segment.rest(self.begun);
            let letters = rest.iter().take_while(|byte| **byte != 0).count();
            self.zero = self.begun + letters as u64;
        }
        target <= self.zero
    }

    /// Whether an object begins at an address the code refers to.
    fn begins(&mut self, reference: &Reference) -> bool {
        if self.is_walked && self.ends_the_text(reference.address) {
            return false;
        }
        let begins = reference.is_taken || !self.is_walked;
        self.is_walked |= reference.is_taken;
        begins
    }
}

/// The objects of a program, in the order they lie in.
#[derive(Clone, Default, Debug)]
pub struct Objects<'a> {
    pub(crate) facts: Facts<'a>,
    laid: Vec<Object>,
    /// Where those begin that a symbol gives a size.
    sized: Vec<u64>,
}

/// An address an index is added to, and what is known of that.
#[derive(Clone, Copy, Debug)]
pub struct Counted<'a> {
    /// The address.
    pub address: u64,
    /// How many bytes further each step of the index goes.
    pub step: u64,
    /// Whether the index is a character.
    pub by_letter: bool,
    /// The addresses the function's code makes, in order.
    pub made: &'a [u64],
    /// Those of them that are part of some other number.
    pub merged: &'a [u64],
}

impl<'a> Objects<'a> {
    /// Lay out the objects of a program.
    #[must_use]
    pub fn new(facts: Facts<'a>) -> Self {
        let sized = facts.symbols.iter().filter(|symbol| symbol.data() > 0);
        let mut objects = Self {
            facts,
            laid: Vec::new(),
            sized: sized.map(|symbol| symbol.address).collect(),
        };
        for segment in facts.segments {
            objects.lay_out(segment);
        }
        objects
    }

    /// Lay out the objects of one piece of memory: those the symbols say, and
    /// between them those the code does.
    fn lay_out(&mut self, segment: &'a Segment<'a>) {
        let mut free = segment.start;
        let symbols = self.facts.symbols(segment.start..segment.stop);
        let named = symbols.iter().filter(|symbol| !symbol.is_marker());
        let named: Vec<_> = named.map(|one| (one.address, one.data())).collect();
        for here in named.chunk_by(|one, next| one.0 == next.0) {
            let address = here[0].0;
            // ponytail: a symbol inside another's bytes ends it. Go back to
            // the one around it if a program with such symbols comes up.
            self.lay_out_gap(segment, free..address);
            let size = here.iter().map(|(_, size)| *size).max().unwrap_or(0);
            if size > 0 {
                self.laid.push(Object { address, size });
            }
            free = address.saturating_add(size);
        }
        self.lay_out_gap(segment, free..segment.stop);
    }

    /// Lay out the objects among bytes that no symbol describes.
    fn lay_out_gap(&mut self, segment: &'a Segment<'a>, bytes: std::ops::Range<u64>) {
        if bytes.is_empty() {
            return;
        }
        let first = self.facts.reference_to(bytes.start);
        let mut gap = Gap {
            segment,
            begun: bytes.start,
            is_walked: first.is_some_and(|first| first.is_taken)
                && !self.facts.is_function(bytes.start),
            zero: 0,
        };
        let inside = bytes.start + 1..bytes.end;
        for reference in part(self.facts.references, inside, |one| one.address) {
            let is_page = self.facts.has_pages && reference.address & PAGE == 0;
            // A page may be the first half of a reference to another address.
            if !is_page && gap.begins(reference) {
                self.push(gap.begun..reference.address);
                gap.begun = reference.address;
            }
        }
        self.push(gap.begun..bytes.end);
    }

    fn push(&mut self, bytes: std::ops::Range<u64>) {
        self.laid.push(Object {
            address: bytes.start,
            size: bytes.end - bytes.start,
        });
    }

    /// The object that holds the byte at an address. None where the program
    /// has no memory.
    #[must_use]
    pub fn object_at(&self, address: u64) -> Option<Object> {
        self.facts.segment_at(address)?;
        let after = self.laid.partition_point(|one| one.address <= address);
        self.laid[..after].last().copied()
    }

    /// The array that ends right at an address where nothing begins that has
    /// a name and a size, and where nothing is read or written: `stack + 20`,
    /// which a stack that grows down starts at. One symbol of a number is no
    /// array, and what follows it may be anything.
    #[must_use]
    pub fn ended_at(&self, address: u64) -> Option<Object> {
        let facts = &self.facts;
        let last = address.checked_sub(1)?;
        facts.segment_at(last).filter(|one| one.is_writable)?;
        let whole = self.object_at(last)?;
        let is_array = whole.stop() == address && whole.size > WIDEST;
        let begins = facts.symbols_at(address).iter().any(|one| one.size > 0);
        (is_array && !begins && !facts.is_reached(address) && facts.is_named(whole.address))
            .then_some(whole)
    }

    /// The object that begins right after an address an index is added to,
    /// where the address is one of it: `a[i - 1]` is read `i` past the byte
    /// before `a`.
    ///
    /// Nothing holds that byte, or what does ends there. An array with no
    /// more than two items left has no use for an index, and one the code
    /// makes no address in is not what it is after where it makes that of the
    /// next. An index that is a character is counted from the first of its
    /// kind.
    #[must_use]
    pub fn counted_from(&self, from: &Counted<'_>) -> Option<Object> {
        // A small number below zero.
        if from.address >> 63 != 0 {
            return None;
        }
        let around = Around::of(self, from)?;
        if let Some(whole) = self.first_letter(from) {
            return Some(whole);
        }
        let after = self.object_at(around.after);
        let near = after.filter(|_| self.is_near(from, &around))?;
        self.past_the_mark(near, from)
    }

    /// Whether what begins after an address is so near that an index added to
    /// the address is counted from there.
    fn is_near(&self, from: &Counted<'_>, around: &Around) -> bool {
        let gap = around.after - from.address;
        let is_next = match around.before {
            Some(before) => gap <= before + 1,
            None if around.is_free => true,
            None => from.has(around.after) && self.is_apart(from, gap),
        };
        gap <= NEAR && (gap <= 2 * from.step || is_next)
    }

    /// The object, or where it is the mark, the one that lies behind it: no
    /// code of the program's own counts from the mark. The addresses that are
    /// part of some other number are where it may have counted from.
    fn past_the_mark(&self, whole: Object, from: &Counted<'_>) -> Option<Object> {
        if self.facts.name_at(whole.address) != Some(MARK) {
            return Some(whole);
        }
        let first = from.merged.partition_point(|one| *one < whole.stop());
        let behind = from.merged.get(first).copied();
        let behind = behind.filter(|one| *one <= from.address + NEAR);
        self.object_at(behind.unwrap_or_else(|| whole.stop()))
    }

    /// Whether the code names no other address in the object that holds the
    /// one an index is added to. Where no instruction makes that, it is one of
    /// those made and a constant: none may be nearer than `gap` bytes.
    fn is_apart(&self, from: &Counted<'_>, gap: u64) -> bool {
        let Some(holder) = self.object_at(from.address) else {
            return true;
        };
        let is_made = from.has(from.address);
        let others = part(from.made, holder.address..holder.stop(), |one| *one);
        let mut others = others.iter().filter(|one| **one != from.address);
        others.all(|one| !is_made && from.address.abs_diff(*one) > gap)
    }

    /// The object that begins as far after an address as the first character
    /// of a kind says, where the index is a character.
    fn first_letter(&self, from: &Counted<'_>) -> Option<Object> {
        let kinds = FIRST.iter().filter(|_| from.by_letter);
        let begun = kinds.map(|first| from.address + u64::from(*first) * from.step);
        let mut whole = begun
            .filter(|begun| from.has(*begun))
            .filter_map(|begun| self.object_at(begun).filter(|one| one.address == begun));
        whole.next()
    }
}

impl Counted<'_> {
    /// Whether the function's code makes an address.
    fn has(&self, address: u64) -> bool {
        self.made.binary_search(&address).is_ok()
    }

    /// The next address the code makes, where nothing says that something is
    /// at this one: an array with no symbol may begin there.
    fn next_made(&self) -> Option<u64> {
        let next = self.made.partition_point(|made| *made <= self.address);
        let next = self
            .made
            .get(next)
            .copied()
            .filter(|_| !self.has(self.address));
        next.filter(|next| next - self.address <= 2 * self.step)
    }
}

/// What is around an address an index is added to.
struct Around {
    /// Whether nothing that begins before the address, or there, goes on past
    /// it.
    is_free: bool,
    /// How far before it the last of those ends, where none goes on.
    before: Option<u64>,
    /// Where the next object begins.
    after: u64,
}

impl Around {
    /// None where no object begins later, or an array does right there.
    fn of(objects: &Objects<'_>, from: &Counted<'_>) -> Option<Self> {
        let (facts, address) = (&objects.facts, from.address);
        let mut here = facts.symbols_at(address).iter();
        if here.any(|one| one.size > from.step) {
            return None;
        }
        let begun = facts.symbols(address.saturating_sub(FAR_BACK)..address + 1);
        let stop = begun.iter().map(Symbol::stop).max();
        let is_free = stop.is_none_or(|stop| stop <= address);
        let sized = objects.sized.partition_point(|one| *one <= address);
        let sized = objects.sized.get(sized).copied();
        let made = from.next_made().filter(|_| is_free);
        Some(Self {
            is_free,
            before: stop.filter(|_| is_free).map(|stop| address - stop),
            after: sized.into_iter().chain(made).min()?,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Memory that can be written to.
    const DATA: Segment<'_> = Segment {
        start: 0x1000,
        stop: 0x2000,
        is_writable: true,
        is_executable: false,
        bytes: b"one\0two\0",
    };
    /// Memory that can only be read, right after it.
    const FIXED: Segment<'_> = Segment {
        start: 0x2000,
        stop: 0x3000,
        is_writable: false,
        ..DATA
    };
    const BARE: Facts<'_> = Facts {
        segments: &[DATA, FIXED],
        symbols: &[],
        functions: &[],
        references: &[],
        has_pages: false,
        is_in_one_piece: false,
        moves: false,
    };

    const fn named(address: u64, size: u64, name: &str) -> Symbol<'_> {
        Symbol {
            address,
            size,
            name,
            is_function: false,
        }
    }

    /// An address some instruction has in its hands.
    const fn taken(address: u64) -> Reference {
        Reference {
            address,
            is_taken: true,
            is_reached: false,
        }
    }

    /// One that is only read or written.
    const fn reached(address: u64) -> Reference {
        Reference {
            address,
            is_taken: false,
            is_reached: true,
        }
    }

    /// Where the objects of a program begin.
    fn begun(facts: Facts<'_>) -> Vec<u64> {
        let laid = Objects::new(facts).laid;
        let ends = laid.windows(2).all(|two| two[0].stop() <= two[1].address);
        assert!(ends, "none of these lies in another");
        laid.iter().map(|one| one.address).collect()
    }

    /// Where the object begins that `from` is counted from.
    fn from(facts: Facts<'_>, from: Counted<'_>) -> Option<u64> {
        let found = Objects::new(facts).counted_from(&from);
        found.map(|whole| whole.address)
    }

    const fn at(address: u64, step: u64) -> Counted<'static> {
        Counted {
            address,
            step,
            by_letter: false,
            made: &[],
            merged: &[],
        }
    }

    #[test]
    fn a_symbol_says_where_an_object_begins_and_ends() {
        let symbols = &[
            named(0x1010, 8, "short"),
            named(0x1010, 16, "long"),
            named(0x1040, 0, "no_size"),
            named(0x1050, 8, "$marker"),
            Symbol {
                is_function: true,
                ..named(0x1060, 8, "code")
            },
        ];
        let facts = Facts { symbols, ..BARE };
        assert_eq!(
            begun(facts),
            [0x1000, 0x1010, 0x1020, 0x1040, 0x1060, 0x2000]
        );
        let objects = Objects::new(facts);
        let long = Object {
            address: 0x1010,
            size: 16,
        };
        assert_eq!(objects.object_at(0x101F), Some(long));
        assert_eq!(objects.object_at(0x1FFF).map(Object::stop), Some(0x2000));
        assert_eq!(objects.object_at(0xFFF), None);
        assert_eq!(objects.object_at(0x3000), None);
    }

    #[test]
    fn a_symbol_inside_another_ends_it() {
        let symbols = &[named(0x1010, 64, "outer"), named(0x1020, 8, "inner")];
        let objects = Objects::new(Facts { symbols, ..BARE });
        let begins = |address| objects.object_at(address).map(|one| one.address);
        assert_eq!(begins(0x1018), Some(0x1010));
        assert_eq!(begins(0x1024), Some(0x1020));
        assert_eq!(begins(0x1030), Some(0x1028));
    }

    #[test]
    fn an_object_runs_on_over_what_is_only_read_once_its_address_is_taken() {
        let references = &[
            reached(0x1010),
            taken(0x1020),
            reached(0x1030),
            taken(0x1040),
        ];
        let facts = Facts { references, ..BARE };
        assert_eq!(begun(facts), [0x1000, 0x1010, 0x1020, 0x1040, 0x2000]);
        // So it is for what no symbol says where the first of it begins.
        let references = &[taken(0x1000), reached(0x1010)];
        let facts = Facts { references, ..BARE };
        assert_eq!(begun(facts), [0x1000, 0x2000]);
        let functions = &[0x1000];
        let facts = Facts { functions, ..facts };
        assert_eq!(begun(facts), [0x1000, 0x1010, 0x2000]);
    }

    #[test]
    fn the_end_of_a_text_is_a_part_of_it() {
        let references = &[
            taken(0x1000),
            taken(0x1001),
            taken(0x2000),
            taken(0x2003),
            taken(0x2004),
            taken(0x2006),
        ];
        let facts = Facts { references, ..BARE };
        // What can be written to need not stay a text.
        assert_eq!(begun(facts), [0x1000, 0x1001, 0x2000, 0x2004]);
        // Nor is what is only read by the byte taken for one.
        let references = &[reached(0x2001)];
        let facts = Facts { references, ..BARE };
        assert_eq!(begun(facts), [0x1000, 0x2000, 0x2001]);
        let lowest = Segment { start: 0, ..FIXED };
        let facts = Facts {
            segments: &[lowest],
            references: &[taken(0), taken(1), taken(4)],
            ..BARE
        };
        assert_eq!(begun(facts), [0, 4]);
    }

    #[test]
    fn a_page_begins_no_object_where_addresses_are_made_in_two_steps() {
        let wide = Segment {
            stop: 0x4000,
            ..DATA
        };
        let facts = Facts {
            segments: &[wide],
            references: &[taken(0x2000), taken(0x2010)],
            ..BARE
        };
        assert_eq!(begun(facts), [0x1000, 0x2000, 0x2010]);
        let has_pages = true;
        assert_eq!(begun(Facts { has_pages, ..facts }), [0x1000, 0x2010]);
    }

    /// Where the array begins that ends at an address.
    fn ended(facts: Facts<'_>, address: u64) -> Option<u64> {
        let found = Objects::new(facts).ended_at(address);
        found.map(|whole| whole.address)
    }

    #[test]
    fn an_array_ends_where_nothing_else_is() {
        let stack = named(0x1010, 32, "stack");
        let with = |next: &[Symbol<'_>], references: &[Reference]| {
            let symbols = &[&[stack], next].concat();
            let facts = Facts {
                symbols,
                references,
                ..BARE
            };
            ended(facts, 0x1030)
        };
        assert_eq!(with(&[], &[]), Some(0x1010));
        // A symbol that says nothing of a size may be its end.
        assert_eq!(with(&[named(0x1030, 0, "end")], &[]), Some(0x1010));
        assert_eq!(with(&[named(0x1030, 4, "next")], &[]), None);
        assert_eq!(with(&[], &[taken(0x1030)]), Some(0x1010));
        assert_eq!(with(&[], &[reached(0x1030)]), None);
    }

    #[test]
    fn only_an_array_with_a_name_that_can_be_written_to_ends_so() {
        let ended_by = |symbol: Symbol<'_>, address| {
            let symbols = &[symbol];
            ended(Facts { symbols, ..BARE }, address)
        };
        let stack = named(0x1010, 32, "stack");
        assert_eq!(ended_by(stack, 0x1030), Some(0x1010));
        assert_eq!(ended_by(stack, 0x102F), None);
        assert_eq!(ended_by(stack, 0), None);
        assert_eq!(ended_by(named(0x1010, 16, "number"), 0x1020), None);
        assert_eq!(ended_by(named(0x2010, 32, "fixed"), 0x2030), None);
        // Nothing gives what lies before 0x1100 a name, until a function does.
        let references = &[taken(0x1100)];
        let nameless = Facts { references, ..BARE };
        assert_eq!(ended(nameless, 0x1100), None);
        let functions = &[0x1000];
        let entered = Facts {
            functions,
            ..nameless
        };
        assert_eq!(ended(entered, 0x1100), Some(0x1000));
    }

    #[test]
    fn an_index_is_counted_from_right_before_an_array() {
        let symbols = &[named(0x1100, 32, "array")];
        let facts = Facts { symbols, ..BARE };
        assert_eq!(from(facts, at(0x10FC, 4)), Some(0x1100));
        // Nothing else is near.
        assert_eq!(from(facts, at(0x10C0, 4)), Some(0x1100));
        assert_eq!(from(facts, at(0x10BC, 4)), None);
        assert_eq!(from(facts, at(0x1100, 4)), None);
        assert_eq!(from(facts, at(u64::MAX, 4)), None);
        // Something is, and the nearer of the two is meant.
        let symbols = &[named(0x10E0, 5, "number"), symbols[0]];
        let facts = Facts { symbols, ..BARE };
        assert_eq!(from(facts, at(0x10F2, 4)), Some(0x1100));
        assert_eq!(from(facts, at(0x10F1, 4)), None);
        assert_eq!(from(facts, at(0x10F0, 8)), Some(0x1100));
        // An array with more in it than a step is counted from itself.
        let symbols = &[named(0x10F8, 8, "two"), symbols[1]];
        let facts = Facts { symbols, ..BARE };
        assert_eq!(from(facts, at(0x10F8, 4)), None);
        assert_eq!(from(facts, at(0x10F8, 8)), Some(0x1100));
        // A function is no array.
        let symbols = &[Symbol {
            is_function: true,
            ..symbols[1]
        }];
        assert_eq!(from(Facts { symbols, ..BARE }, at(0x10FC, 4)), None);
    }

    #[test]
    fn an_array_the_code_uses_as_well_is_counted_from_itself() {
        let symbols = &[named(0x1000, 0x40, "big"), named(0x1040, 8, "next")];
        let facts = Facts { symbols, ..BARE };
        let made = |made| Counted {
            made,
            ..at(0x1020, 8)
        };
        // Two items are left, and then more.
        assert_eq!(from(facts, at(0x1030, 8)), Some(0x1040));
        assert_eq!(from(facts, made(&[])), None);
        assert_eq!(from(facts, made(&[0x1040])), Some(0x1040));
        assert_eq!(from(facts, made(&[0x1008, 0x1040])), None);
        assert_eq!(from(facts, made(&[0x1020, 0x1040])), Some(0x1040));
        assert_eq!(from(facts, made(&[0x1008, 0x1020, 0x1040])), None);
        // What the code makes in it begins nothing there.
        assert_eq!(from(facts, made(&[0x1024])), None);
        // One further from the address than the next array is another matter,
        // unless the code makes the address itself.
        let near = |made| Counted {
            made,
            ..at(0x1028, 8)
        };
        assert_eq!(from(facts, near(&[0x1000, 0x1040])), Some(0x1040));
        assert_eq!(from(facts, near(&[0x1000, 0x1028, 0x1040])), None);
    }

    #[test]
    fn an_array_may_begin_where_only_the_code_says_so() {
        let references = &[taken(0x1018)];
        let facts = Facts { references, ..BARE };
        let made = |address, made| Counted {
            made,
            ..at(address, 4)
        };
        assert_eq!(from(facts, made(0x1010, &[0x1018])), Some(0x1018));
        assert_eq!(from(facts, made(0x100C, &[0x1018])), None);
        assert_eq!(from(facts, made(0x1010, &[0x1010, 0x1018])), None);
        assert_eq!(from(facts, made(0x1010, &[])), None);
        // A symbol before that is nearer.
        let symbols = &[named(0x1014, 4, "first")];
        let facts = Facts { symbols, ..facts };
        assert_eq!(from(facts, made(0x1010, &[0x1018])), Some(0x1014));
    }

    #[test]
    fn a_character_is_counted_from_the_first_of_its_kind() {
        let symbols = &[named(0x1100, 26, "letters")];
        let facts = Facts { symbols, ..BARE };
        let letter = Counted {
            by_letter: true,
            made: &[0x1100],
            ..at(0x1100 - 0x61, 1)
        };
        assert_eq!(from(facts, letter), Some(0x1100));
        let by_letter = false;
        assert_eq!(
            from(
                facts,
                Counted {
                    by_letter,
                    ..letter
                }
            ),
            None
        );
        assert_eq!(
            from(
                facts,
                Counted {
                    made: &[],
                    ..letter
                }
            ),
            None
        );
        let address = letter.address + 1;
        assert_eq!(from(facts, Counted { address, ..letter }), None);
        // Nothing begins at the sixth letter.
        let made = &[0x1105];
        let sixth = 0x1105 - 0x61;
        let later = Counted {
            made,
            address: sixth,
            ..letter
        };
        assert_eq!(from(facts, later), None);
    }

    #[test]
    fn nothing_is_counted_from_the_mark_of_the_c_library() {
        let symbols = &[named(0x2000, 4, MARK), named(0x2010, 32, "table")];
        let facts = Facts { symbols, ..BARE };
        assert_eq!(from(facts, at(0x1FFC, 4)), Some(0x2004));
        let merged = |merged| Counted {
            merged,
            ..at(0x1FFC, 4)
        };
        assert_eq!(from(facts, merged(&[0x2000, 0x2018])), Some(0x2010));
        assert_eq!(from(facts, merged(&[0x2100])), Some(0x2004));
    }

    #[test]
    fn many_threads_may_look_at_the_same_objects() {
        const fn is_shared<T: Send + Sync>() {}
        const { is_shared::<Objects<'_>>() };
    }
}

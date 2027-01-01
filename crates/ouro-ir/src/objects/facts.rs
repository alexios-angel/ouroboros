//! What a program's file and its code say of its memory.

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
    pub(super) fn is_marker(&self) -> bool {
        self.name.starts_with('$')
    }

    /// How many bytes of data it says there are. Data inside a function, such
    /// as a table of jumps, is no part of it.
    pub(super) fn data(&self) -> u64 {
        if self.is_function { 0 } else { self.size }
    }

    /// One past the last byte of what it names.
    pub(super) const fn stop(&self) -> u64 {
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
    /// How many bytes an instruction writes there, the most if several do. 0 if
    /// none does.
    pub written: u32,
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
    pub(super) fn symbols(&self, within: std::ops::Range<u64>) -> &'a [Symbol<'a>] {
        part(self.symbols, within, |symbol| symbol.address)
    }

    pub(super) fn symbols_at(&self, address: u64) -> &'a [Symbol<'a>] {
        self.symbols(address..address.saturating_add(1))
    }

    pub(super) fn reference_to(&self, address: u64) -> Option<&'a Reference> {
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

    pub(super) fn is_function(&self, address: u64) -> bool {
        self.functions.binary_search(&address).is_ok()
    }

    /// What the symbols call an address.
    pub(crate) fn name_at(&self, address: u64) -> Option<&'a str> {
        let first = self.symbols_at(address).first()?;
        (!first.is_marker()).then_some(first.name)
    }

    pub(super) fn is_named(&self, address: u64) -> bool {
        self.is_function(address) || self.name_at(address).is_some()
    }
}

//! The things a program file says: pieces of memory, where functions start and
//! who says so, and what the loader puts where.

use std::borrow::Cow;
use std::fmt;

/// A piece of memory that the file describes.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Segment<'data> {
    /// What the file calls it.
    pub name: Cow<'data, str>,
    /// Its first address.
    pub start: u64,
    /// How many bytes it has.
    pub size: u64,
    /// Its first bytes, as far as the file has them. The rest starts as zero.
    pub bytes: &'data [u8],
    /// Whether the program may read it.
    pub readable: bool,
    /// Whether the program may write to it.
    pub writable: bool,
    /// Whether the program may run it.
    pub executable: bool,
}

/// Where a function starts.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Start {
    /// Its first address.
    pub address: u64,
    /// The address after its last one, where the file tells.
    pub end: Option<u64>,
    /// Who says that a function starts there.
    pub said_by: Sources,
}

impl Start {
    /// A start of which nobody says where the function ends.
    pub(crate) const fn at(address: u64, said_by: Sources) -> Self {
        Self {
            address,
            end: None,
            said_by,
        }
    }
}

/// The parts of a file that say where a function starts. Several can say it of
/// the same function.
#[derive(Clone, Copy, PartialEq, Eq)]
pub struct Sources(u8);

impl Sources {
    /// The program starts there.
    pub const ENTRY: Self = Self(1);
    /// A symbol calls it a function.
    pub const SYMBOL: Self = Self(1 << 1);
    /// The table that tells how to leave each function while it runs.
    pub const UNWIND: Self = Self(1 << 2);
    /// It stands among the stubs that go on to other programs.
    pub const STUB: Self = Self(1 << 3);
    /// The system calls it when the program starts or ends.
    pub const STARTER: Self = Self(1 << 4);

    /// Whether any of the `others` is among them.
    #[must_use]
    pub const fn has(self, others: Self) -> bool {
        self.0 & others.0 != 0
    }

    /// These and the `others`.
    #[must_use]
    pub const fn with(self, others: Self) -> Self {
        Self(self.0 | others.0)
    }
}

impl fmt::Debug for Sources {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let names = [
            (Self::ENTRY, "ENTRY"),
            (Self::SYMBOL, "SYMBOL"),
            (Self::UNWIND, "UNWIND"),
            (Self::STUB, "STUB"),
            (Self::STARTER, "STARTER"),
        ];
        let said = names.iter().filter(|(source, _)| self.has(*source));
        let said: Vec<&str> = said.map(|(_, name)| *name).collect();
        f.write_str(&said.join(" | "))
    }
}

/// Something another program has, and where the loader puts its address.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Import<'data> {
    /// Where its address is put.
    pub slot: u64,
    /// Its name in the other program.
    pub name: Cow<'data, str>,
    /// The other program, where the file tells.
    pub library: Option<Cow<'data, str>>,
}

/// What the loader puts at an address.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Pointer<'a> {
    /// An address of the program.
    Address(u64),
    /// The address of something another program has.
    Import(&'a Import<'a>),
}

//! The things a program file says: pieces of memory, where functions start and
//! who says so, and what the loader puts where.

use std::borrow::Cow;
use std::fmt;

/// A piece of memory that the file describes.
#[derive(Clone, PartialEq, Eq, Debug)]
#[expect(clippy::struct_excessive_bools, reason = "any of them can go together")]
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
    /// Whether the loader writes there and then forbids it, before the program
    /// starts. That can be so although it is `writable`. A program that needs no
    /// loader does both itself, as the first thing.
    pub sealed: bool,
    /// Whether the program may run it.
    pub executable: bool,
}

impl Segment<'_> {
    /// Whether nothing there ever changes while the program runs.
    #[must_use]
    pub const fn is_constant(&self) -> bool {
        self.sealed || !self.writable
    }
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

    /// Whether only a part of a function starts there. Whoever calls it or
    /// gives it a name of its own knows better.
    pub(crate) const fn is_part(&self) -> bool {
        self.said_by.without(Sources::UNWIND).0 == Sources::PART.0
    }
}

/// Which source file a function or a piece of data came from.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Origin {
    /// The number of the file: its place in [`crate::Program::source_files`].
    pub file: u32,
    /// Whether that file keeps it for itself, as C does with what is `static`:
    /// whoever uses it is of the same file.
    pub is_own: bool,
}

/// The parts of a file that say where a function starts. Several can say it of
/// the same function.
#[derive(Clone, Copy, PartialEq, Eq)]
pub struct Sources(u8);

impl Sources {
    /// The program starts there.
    pub const ENTRY: Self = Self(1);
    /// A symbol calls it a function, or others may ask for it by a name and it
    /// is code.
    pub const SYMBOL: Self = Self(1 << 1);
    /// The table that tells how to leave each function while it runs.
    pub const UNWIND: Self = Self(1 << 2);
    /// It stands among the stubs that go on to other programs.
    pub const STUB: Self = Self(1 << 3);
    /// The system calls it when the program starts or ends, or to choose
    /// another function.
    pub const STARTER: Self = Self(1 << 4);
    /// The linker's own list of all functions, which a Mach-O file has.
    pub const LIST: Self = Self(1 << 5);
    /// Other programs may ask for it by a name or a number, so not all its
    /// callers have to be in this one.
    pub const EXPORT: Self = Self(1 << 6);
    /// It is where a function goes on that started elsewhere: its compiler
    /// moved away what hardly ever runs. Its name says so, or the frame that is
    /// there already when its first byte runs.
    pub(crate) const PART: Self = Self(1 << 7);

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

    /// These but for the `others`.
    pub(crate) const fn without(self, others: Self) -> Self {
        Self(self.0 & !others.0)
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
            (Self::LIST, "LIST"),
            (Self::EXPORT, "EXPORT"),
            (Self::PART, "PART"),
        ];
        let said = names.iter().filter(|(source, _)| self.has(*source));
        let said: Vec<&str> = said.map(|(_, name)| *name).collect();
        f.write_str(&said.join(" | "))
    }
}

/// An entry of the table that tells how to leave each function while it runs.
///
/// A linker takes the entries of one object file after the other, so those of a
/// file stand together.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Unwound {
    /// Where its function starts.
    pub start: u64,
    /// The part that it shares with other entries, by its place in the table. A
    /// linker can sort the entries by it.
    pub shared: usize,
    /// Whether it is the last one of its object file, for sure.
    pub last: bool,
}

/// Something another program has, and where the loader puts its address.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Import<'data> {
    /// Where its address is put.
    pub slot: u64,
    /// Its name in the other program.
    pub name: Cow<'data, str>,
    /// How many bytes past its address the one is that is put there.
    pub added: i64,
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
    /// What the function at this address gives back. The loader calls it before
    /// the program starts, and it chooses the function that suits the processor
    /// best, as `strlen` has several.
    Chosen(u64),
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_is_sealed_is_constant_although_it_is_writable() {
        for (writable, sealed, constant) in [
            (false, false, true),
            (true, false, false),
            (true, true, true),
        ] {
            let segment = Segment {
                name: "s".into(),
                start: 0,
                size: 1,
                bytes: b"",
                readable: true,
                writable,
                sealed,
                executable: false,
            };
            assert_eq!(segment.is_constant(), constant);
        }
    }
}

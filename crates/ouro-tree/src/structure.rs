//! What a structure of a program is, as all functions that use it tell.
//!
//! An address says nothing of what is there. But each function that gets it
//! reads and writes things of some width at some distance from it. Whoever puts
//! that together for a whole program makes structures of it, and gives each a
//! number. A function that is made asks for them through
//! [`Around`](crate::Around).

/// Several things at places of their own, one after another.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Structure {
    /// `s_` and the lowest address of a function that has it, in hexadecimal.
    /// No two have the same.
    pub name: Box<str>,
    /// How many bytes it has, where something says that.
    pub size: Option<u32>,
    /// What is in it, by place. No two share a byte.
    pub fields: Vec<Field>,
}

/// One thing in a structure.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Field {
    /// How many bytes from the start it is.
    pub place: u32,
    /// How many bytes it has.
    pub width: u32,
    /// What it is.
    pub kind: Kind,
    /// What it is called, where that is known.
    pub name: Option<Box<str>>,
}

/// What a field is.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Kind {
    /// A whole number, or something of which nothing is known.
    Whole,
    /// A floating-point number.
    Real,
    /// The address of something.
    Address(There),
    /// The structure with this number, which lies here itself.
    Inside(u32),
}

/// What is at an address.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum There {
    /// Nobody knows.
    Anything,
    /// One whole number of so many bytes, or several.
    Numbers(u32),
    /// One floating-point number of so many bytes, or several.
    Reals(u32),
    /// The addresses of functions. An object with virtual functions begins with
    /// the address of such a table.
    Functions,
    /// The structure with this number, or several of it.
    Structure(u32),
}

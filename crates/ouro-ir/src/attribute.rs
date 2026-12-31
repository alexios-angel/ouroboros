//! What an operation carries, in the one shape that the text form and Python
//! see it in.
//!
//! Inside the crate an operation carries typed fields: a [`Place`], an
//! address, a name. [`Property`] says how each type of field looks from
//! outside, and reads it back.

use std::sync::Arc;

use crate::place::Place;
use ouro_core::number::Number;

mod property;

pub(crate) use property::Property;

/// A name, shared by everything that has it.
pub type Name = Arc<str>;

/// What an operation carries, by name.
pub type Attributes = Vec<(Name, Attr)>;

/// One thing an operation carries.
#[derive(Clone, PartialEq, Eq, Hash, Debug)]
pub enum Attr {
    /// It is there, which is all it says.
    Unit,
    /// A number. One that says nothing of its width is as wide as what the
    /// operation makes.
    Number {
        /// The number, from zero up.
        value: Number,
        /// How many bits it has.
        bits: Option<u32>,
    },
    /// A whole number with a sign, such as an offset.
    Int(i64),
    /// An address.
    Address(u64),
    /// A name or a text.
    Text(Name),
    /// A run of bytes in an address space.
    Place(Place),
    /// Several, in order.
    List(Vec<Attr>),
    /// Small counts, in order.
    Counts(Vec<u32>),
    /// Whole numbers with a sign, in order.
    Ints(Vec<i64>),
    /// Anything else, as the text form has it.
    Other(Name),
}

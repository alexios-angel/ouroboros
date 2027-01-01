//! What the steps that raise a function have to know of its language and its
//! calling convention.

use crate::Stop;
use crate::attribute::Name;
use crate::place::Place;

/// What the language and the calling convention say.
#[derive(Clone, Debug)]
pub struct Conventions {
    /// Whether the most significant byte of a register comes first.
    pub bigendian: bool,
    /// The space named `register`, when the language has one.
    pub register: Option<u32>,
    /// The space named `unique`, where temporaries are.
    pub unique: Option<u32>,
    /// For each space of the language, where its name stands among all their
    /// names put in order. Places are sorted by the name of their space.
    pub ranks: Vec<u32>,
    /// The registers a call reads its arguments from.
    pub arguments: Vec<Place>,
    /// The registers a call leaves its results in, which a return reads.
    pub results: Vec<Place>,
    /// The registers a callee promises to keep.
    pub unaffected: Vec<Place>,
    /// The stack pointer.
    pub pointer: Place,
    /// How many bytes a callee takes off the stack again as it returns.
    pub extra_pop: i64,
    /// The registers a call passes whole numbers and addresses in, in their
    /// order. The arguments a call is cut down to are counted among these.
    pub integers: Vec<Place>,
    /// The register a whole number comes back in, when there is one.
    pub integer_result: Option<Place>,
    /// The registers a call passes floating-point numbers in, in their order.
    pub reals: Vec<Place>,
    /// Whether an argument's place decides its register, as on 64-bit
    /// Windows, where the second argument is in the second register of either
    /// kind.
    pub by_place: bool,
    /// Where a call is passed what its registers do not hold, when the
    /// convention says.
    pub stack: Option<StackArguments>,
    /// `GUARD_FAILURES`: the functions a compiler calls when its stack guard
    /// was overwritten.
    pub guards: Vec<Name>,
    /// `WRITES` of `abi/prototypes.py`: the functions that are told how many
    /// bytes there are from an address on, to write there or to read, each by
    /// its name, which argument is the address, and which says how many. One
    /// may be told that by two arguments, or of two addresses.
    pub writes: Vec<(Name, usize, usize)>,
    /// Whether the most significant byte comes first in memory, which is
    /// where the stack frame is.
    pub memory_bigendian: bool,
    /// The registers known to hold a number wherever a function starts, as
    /// the direction flag of x86 is 0, each with the number.
    pub entered: Vec<(Place, u64)>,
}

/// Where a call is passed what its registers do not hold: a word each, one
/// after the other.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct StackArguments {
    /// How far past the stack pointer the first of them is as the call is made.
    pub first: i64,
    /// How many bytes a word has.
    pub word: u32,
    /// Whether a C `long` has 32 bits, as on Windows.
    pub windows: bool,
}

impl Conventions {
    /// What a place is sorted by: the name of its space, its offset and its
    /// size. Slots of the stack frame are only ever sorted among
    /// themselves, so their space needs no place among the others.
    pub(crate) fn sort_key(&self, place: Place) -> Result<(u32, u64, u32), Stop> {
        if place.space == Place::STACK {
            return Ok((u32::MAX, place.offset, place.size));
        }
        let rank = self
            .ranks
            .get(place.space as usize)
            .ok_or(Stop::Malformed("a place in a space the language has not"))?;
        Ok((*rank, place.offset, place.size))
    }

    /// Whether a callee promises to keep all of a place.
    pub(crate) fn keeps(&self, place: Place) -> bool {
        self.unaffected.iter().any(|kept| {
            place.space == kept.space && kept.offset <= place.offset && place.end() <= kept.end()
        })
    }
}

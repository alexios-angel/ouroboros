//! What an operation carries, in the one shape that the text form and Python
//! see it in.
//!
//! Inside the crate an operation carries typed fields: a [`Place`], an
//! address, a name. [`Property`] says how each type of field looks from
//! outside, and reads it back.

use std::sync::Arc;

use crate::place::Place;
use ouro_core::number::Number;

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

/// How a field of an operation looks from outside.
pub(crate) trait Property: Sized {
    /// What it holds, in a word: how `passes/pcode/flat.py` tells which of its own
    /// attributes the field is.
    const HOLDS: &'static str;

    /// Whether an operation may go without it.
    const OPTIONAL: bool = false;

    /// The field as an attribute. None when it says nothing, and is left out.
    fn to_attr(&self) -> Option<Attr>;

    /// The field an attribute stands for; `None` is one that was left out.
    /// None when the field can't be that.
    fn from_attr(attr: Option<Attr>) -> Option<Self>;
}

/// A field that one kind of attribute holds as it is.
macro_rules! held_as {
    ($($ty:ty: $variant:ident $holds:literal),*) => {$(
        impl Property for $ty {
            const HOLDS: &'static str = $holds;

            fn to_attr(&self) -> Option<Attr> {
                Some(Attr::$variant(self.clone()))
            }

            fn from_attr(attr: Option<Attr>) -> Option<Self> {
                match attr {
                    Some(Attr::$variant(held)) => Some(held),
                    _ => None,
                }
            }
        }
    )*};
}

held_as!(Name: Text "text", Place: Place "place");

impl Property for Number {
    const HOLDS: &'static str = "number";

    fn to_attr(&self) -> Option<Attr> {
        let (value, bits) = (*self, None);
        Some(Attr::Number { value, bits })
    }

    fn from_attr(attr: Option<Attr>) -> Option<Self> {
        match attr? {
            Attr::Number { value, .. } => Some(value),
            // One of 64 bits is read as the number it is with a sign.
            Attr::Int(held) => Some(Self::from(held as u64)),
            Attr::Address(held) => Some(Self::from(held)),
            _ => None,
        }
    }
}

/// A field that is a whole number, and one that is several. The Python tells
/// an address from an offset only by the field it is in, so either is read
/// where its number fits.
macro_rules! whole_number {
    ($ty:ty, alone $one:ident $holds:literal, together $many:ident $hold:literal) => {
        impl Property for $ty {
            const HOLDS: &'static str = $holds;

            fn to_attr(&self) -> Option<Attr> {
                Some(Attr::$one((*self).into()))
            }

            fn from_attr(attr: Option<Attr>) -> Option<Self> {
                match attr? {
                    Attr::Int(held) => held.try_into().ok(),
                    Attr::Address(held) => held.try_into().ok(),
                    _ => None,
                }
            }
        }

        impl Property for Vec<$ty> {
            const HOLDS: &'static str = $hold;

            fn to_attr(&self) -> Option<Attr> {
                Some(Attr::$many(self.iter().map(|held| *held as _).collect()))
            }

            fn from_attr(attr: Option<Attr>) -> Option<Self> {
                match attr? {
                    Attr::$many(held) => Some(held.into_iter().map(|held| held as $ty).collect()),
                    Attr::List(held) => {
                        let one = |held| <$ty>::from_attr(Some(held));
                        held.into_iter().map(one).collect()
                    }
                    _ => None,
                }
            }
        }
    };
}

whole_number!(u32, alone Int "count", together Counts "counts");
whole_number!(i64, alone Int "int", together Ints "ints");
// An address is kept as the 64-bit number it is, and several are written with a sign.
whole_number!(u64, alone Address "address", together Ints "addresses");

/// A flag is there or not.
impl Property for bool {
    const HOLDS: &'static str = "flag";
    const OPTIONAL: bool = true;

    fn to_attr(&self) -> Option<Attr> {
        self.then_some(Attr::Unit)
    }

    fn from_attr(attr: Option<Attr>) -> Option<Self> {
        match attr {
            None => Some(false),
            Some(Attr::Unit) => Some(true),
            Some(_) => None,
        }
    }
}

impl<T: Property> Property for Option<T> {
    const HOLDS: &'static str = T::HOLDS;
    const OPTIONAL: bool = true;

    fn to_attr(&self) -> Option<Attr> {
        self.as_ref().and_then(Property::to_attr)
    }

    fn from_attr(attr: Option<Attr>) -> Option<Self> {
        match attr {
            None => Some(None),
            held => T::from_attr(held).map(Some),
        }
    }
}

impl Property for Vec<Place> {
    const HOLDS: &'static str = "places";

    fn to_attr(&self) -> Option<Attr> {
        Some(Attr::List(self.iter().copied().map(Attr::Place).collect()))
    }

    fn from_attr(attr: Option<Attr>) -> Option<Self> {
        let Some(Attr::List(held)) = attr else {
            return None;
        };
        let place = |held| match held {
            Attr::Place(place) => Some(place),
            _ => None,
        };
        held.into_iter().map(place).collect()
    }
}

/// How many values a branch hands each of two ways. MLIR counts the
/// condition before them.
impl Property for [u32; 2] {
    const HOLDS: &'static str = "handed";

    fn to_attr(&self) -> Option<Attr> {
        Some(Attr::Counts(vec![1, self[0], self[1]]))
    }

    fn from_attr(attr: Option<Attr>) -> Option<Self> {
        match attr {
            Some(Attr::Counts(held)) => match held[..] {
                [1, then, other] => Some([then, other]),
                _ => None,
            },
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn comes_back<T: Property + PartialEq + std::fmt::Debug>(field: T) {
        assert_eq!(T::from_attr(field.to_attr()), Some(field));
    }

    #[test]
    fn a_field_is_what_its_attribute_says() {
        comes_back(-8_i64);
        comes_back(Number::MAX);
        comes_back(u64::MAX);
        comes_back(Name::from("printf"));
        comes_back(true);
        comes_back(false);
        comes_back(None::<Name>);
        comes_back(Some(vec![1_u32, 3]));
        comes_back(vec![0x8000_0000_0000_0000_u64, 7]);
        comes_back(vec![Place::stack(-8, 4)]);
        comes_back([2, 0]);
    }

    #[test]
    fn a_number_is_read_wherever_it_fits() {
        assert_eq!(i64::from_attr(Some(Attr::Address(3))), Some(3));
        assert_eq!(u64::from_attr(Some(Attr::Int(3))), Some(3));
        let below_zero = Number::from_attr(Some(Attr::Int(-1)));
        assert_eq!(below_zero, Some(Number::from(u64::MAX)));
        let several = Attr::List(vec![Attr::Int(3), Attr::Address(u64::MAX)]);
        assert_eq!(
            Vec::from_attr(Some(several.clone())),
            Some(vec![3, u64::MAX])
        );
        assert_eq!(Vec::<u32>::from_attr(Some(several)), None);
    }

    #[test]
    fn a_field_is_not_read_from_something_else() {
        assert_eq!(i64::from_attr(None), None);
        assert_eq!(i64::from_attr(Some(Attr::Address(u64::MAX))), None);
        assert_eq!(u64::from_attr(Some(Attr::Int(-1))), None);
        assert_eq!(bool::from_attr(Some(Attr::Int(1))), None);
        assert_eq!(Option::<Name>::from_attr(Some(Attr::Unit)), None);
        assert_eq!(
            Vec::<Place>::from_attr(Some(Attr::List(vec![Attr::Unit]))),
            None
        );
        // A branch two ways has one condition.
        assert_eq!(
            <[u32; 2]>::from_attr(Some(Attr::Counts(vec![2, 1, 1]))),
            None
        );
    }
}

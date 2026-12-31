//! The operations a function is made of, each written down once.
//!
//! A dialect is a table in a file of its own. An entry gives what the
//! operation carries, its name in the text form, the names of what it reads
//! and makes (`*` before a name says any number of them), and what it does
//! besides making its results. From the table come the enum a pass matches on,
//! the text form and the Python classes. So a new operation is one entry
//! there, and then the compiler names every `match` that has to decide about
//! it.
//!
//! | Module     | What its operations are                                 |
//! |------------|---------------------------------------------------------|
//! | `pcode`    | what p-code is made of besides its computations         |
//! | `high`     | what is known by name                                   |
//! | `cf`       | branches that hand values on, as MLIR has them          |
//! | `scf`      | control flow that holds what it runs, as MLIR has it    |
//! | `upstream` | what else structuring takes from MLIR                   |

use crate::attribute::{Attributes, Property};

/// What an operation does besides making its results.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum Does {
    /// Nothing: it is dead once nothing reads its results.
    Computes,
    /// Something, so it stays when nothing reads its results.
    Acts,
    /// It ends a block.
    Ends,
}

impl Does {
    /// The one word for it.
    #[must_use]
    pub const fn name(self) -> &'static str {
        match self {
            Self::Computes => "computes",
            Self::Acts => "acts",
            Self::Ends => "ends",
        }
    }
}

/// One thing an operation carries, as its table has it.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Carried {
    /// Its name in the text form.
    pub name: &'static str,
    /// What it holds, in a word: `address`, `places`, `text`.
    pub holds: &'static str,
    /// Whether an operation may go without it.
    pub optional: bool,
}

/// One entry of a table, for whoever needs its words and not its value.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Described {
    /// Its name in the text form, the dialect's name first: `pcode.load`.
    pub name: &'static str,
    /// Its name in the enum of its dialect: `Load`.
    pub variant: &'static str,
    /// What each value it reads is, in order.
    pub operands: &'static [&'static str],
    /// What each value it makes is, in order.
    pub results: &'static [&'static str],
    /// What it carries, in order.
    pub properties: &'static [Carried],
    /// What it does besides making its results.
    pub does: Does,
    /// What the table says of it.
    pub about: &'static str,
}

/// The name of a property: what the table gives it, or the name of the field.
macro_rules! property_name {
    ($field:ident) => {
        stringify!($field)
    };
    ($field:ident $name:literal) => {
        $name
    };
}

/// Makes the enum of one dialect from its table, the only one of its file.
macro_rules! dialect {
    (
        $(#[$about:meta])*
        $dialect:ident {$(
            $(#[doc = $doc:literal])+
            $op:ident $({$($field:ident $(as $property:literal)?: $ty:ty),* $(,)?})?
                = $name:literal ($($operand:literal),*) -> ($($result:literal),*), $does:ident;
        )*}
    ) => {
        use $crate::attribute::{Attributes, Property};
        use $crate::dialects::{Carried, Described, Does, take};
        use $crate::kinds::Kind;

        $(#[$about])*
        #[derive(Clone, PartialEq, Eq, Hash, Debug)]
        #[allow(missing_docs, reason = "a field is what the property of its name is")]
        pub enum $dialect {
            $($(#[doc = $doc])+ $op $({$($field: $ty),*})?,)*
        }

        impl $dialect {
            /// The table, in the order it is written.
            pub const ALL: &'static [Described] = &[$(
                Described {
                    name: $name,
                    variant: stringify!($op),
                    operands: &[$($operand),*],
                    results: &[$($result),*],
                    properties: &[$($(Carried {
                        name: property_name!($field $($property)?),
                        holds: <$ty as Property>::HOLDS,
                        optional: <$ty as Property>::OPTIONAL,
                    }),*)?],
                    does: Does::$does,
                    about: concat!($($doc, "\n"),+),
                },
            )*];

            /// Its name in the text form.
            #[must_use]
            pub const fn name(&self) -> &'static str {
                match self {
                    $(Self::$op { .. } => $name,)*
                }
            }

            /// What it does besides making its results.
            #[must_use]
            pub const fn does(&self) -> Does {
                match self {
                    $(Self::$op { .. } => Does::$does,)*
                }
            }

            /// What it carries, by the names the text form has for it.
            #[must_use]
            pub fn properties(&self) -> Attributes {
                let mut found = Attributes::new();
                match self {
                    $(Self::$op $({$($field),*})? => {
                        $($(found.extend(
                            $field.to_attr().map(|attr| (property_name!($field $($property)?).into(), attr)),
                        );)*)?
                    })*
                }
                found
            }

            /// The operation of a name, with what it carries taken out of
            /// `held`. None when the dialect has no operation of that name.
            ///
            /// # Errors
            ///
            /// The name of the property that is missing, or is something else
            /// than the operation carries there.
            pub fn read(name: &str, held: &mut Attributes) -> Option<Result<Self, &'static str>> {
                match name {
                    $($name => {
                        $($(let $field = match take(held, property_name!($field $($property)?)) {
                            Ok(found) => found,
                            Err(missing) => return Some(Err(missing)),
                        };)*)?
                        Some(Ok(Self::$op $({$($field),*})?))
                    })*
                    _ => None,
                }
            }
        }

        impl PartialEq<$dialect> for Kind {
            fn eq(&self, other: &$dialect) -> bool {
                matches!(self, Self::$dialect(held) if held == other)
            }
        }

        impl From<$dialect> for Kind {
            fn from(held: $dialect) -> Self {
                Self::$dialect(held)
            }
        }
    };
}

/// Take the property `name` out of what was read.
fn take<T: Property>(held: &mut Attributes, name: &'static str) -> Result<T, &'static str> {
    let at = held.iter().position(|(found, _)| &**found == name);
    let attr = at.map(|at| held.remove(at).1);
    T::from_attr(attr).ok_or(name)
}

// They stand below the macro they are made with.
mod cf;
mod high;
mod pcode;
mod scf;
mod upstream;

pub use cf::Cf;
pub use high::High;
pub use pcode::{NO_PCODE, Pcode};
pub use scf::Scf;
pub use upstream::Upstream;

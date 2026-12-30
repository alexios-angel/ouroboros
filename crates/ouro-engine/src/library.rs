//! What the headers of libraries say of the functions that a program takes
//! from them.

use ouro_ir::{Called, Count, Gives};
use ouro_library::{Arguments, Held, Type};
use ouro_program::Program;
use rustc_hash::FxHashMap;

/// What is known of a function by its name.
#[derive(Debug)]
pub(crate) struct Header {
    /// What a call of it takes and gives.
    pub called: Called,
    /// Whether it comes back to who called it.
    pub returns: bool,
}

impl Header {
    /// What is known of the function of this name, if only the name.
    pub fn of(name: &str) -> Self {
        let known = ouro_library::called(name);
        let header = ouro_library::function(name);
        // Where nobody can say how the arguments go with it, the rest of the
        // header is of no use.
        let header = header.filter(|_| known.arguments.is_some());
        Self {
            called: Called {
                name: Some(name.into()),
                count: count_of(known.arguments),
                reals: header.map_or_else(Vec::new, |header| header.reals().collect()),
                real_result: header.and_then(|header| real(header.gives())),
                gives: header.map_or(Gives::Unknown, |header| given(header.gives())),
            },
            returns: !known.never_returns,
        }
    }
}

/// How the arguments of a call are counted.
const fn count_of(arguments: Option<Arguments>) -> Count {
    match arguments {
        Some(Arguments::Exactly(count)) => Count::Exactly(count),
        Some(Arguments::AtLeast(count)) => Count::AtLeast(count),
        Some(Arguments::Formatted(fixed)) => Count::Formatted {
            fixed,
            format: fixed - 1,
        },
        None => Count::AsSet,
    }
}

/// In which registers a function gives something of this type.
fn given(ty: Type) -> Gives {
    match ty.held() {
        _ if ty.text() == "void" => Gives::Nothing,
        Some(Held::Signed(16) | Held::Unsigned(16) | Held::Pointer(16) | Held::Struct(16)) => {
            Gives::Pair
        }
        // ponytail: a structure of any other size counts as one register.
        _ => Gives::One,
    }
}

/// How many bytes the number with a fraction takes, if it is one.
fn real(ty: Type) -> Option<u32> {
    match ty.held()? {
        Held::Real(bytes) => Some(bytes),
        _ => None,
    }
}

/// The functions that a program takes from libraries, by their names.
#[derive(Default, Debug)]
pub(crate) struct Library<'a>(FxHashMap<&'a str, Header>);

impl<'a> Library<'a> {
    pub fn of(program: &'a Program<'_>) -> Self {
        let names = program.imports().iter().map(|import| &*import.name);
        Self(names.map(|name| (name, Header::of(name))).collect())
    }

    pub fn get(&self, name: &str) -> Option<&Header> {
        self.0.get(name)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_header_says_how_a_function_is_called() {
        let called = Header::of("strncmp").called;
        assert_eq!(called.name.as_deref(), Some("strncmp"));
        assert_eq!(
            (called.count, called.gives),
            (Count::Exactly(3), Gives::One)
        );
        let count = |name| Header::of(name).called.count;
        assert_eq!(count("open"), Count::AtLeast(2));
        let formatted = Count::Formatted {
            fixed: 2,
            format: 1,
        };
        assert_eq!(count("fprintf"), formatted);
        assert_eq!(Header::of("free").called.gives, Gives::Nothing);
        assert_eq!(Header::of("ldiv").called.gives, Gives::Pair);
        assert!(!Header::of("abort").returns && Header::of("free").returns);
    }

    #[test]
    fn a_header_says_which_numbers_have_a_fraction() {
        let ldexp = Header::of("ldexpf").called;
        assert_eq!((ldexp.reals, ldexp.real_result), (vec![(0, 4)], Some(4)));
        let strncmp = Header::of("strncmp").called;
        assert_eq!((strncmp.reals, strncmp.real_result), (vec![], None));
    }

    #[test]
    fn a_name_nobody_knows_says_nothing_else() {
        // The second takes a number that goes in no usual register.
        for name in ["frobnicate", "lroundl"] {
            let Header { called, returns } = Header::of(name);
            assert!(returns);
            assert_eq!(called.name.as_deref(), Some(name));
            assert_eq!((called.count, called.gives), (Count::AsSet, Gives::Unknown));
        }
    }
}

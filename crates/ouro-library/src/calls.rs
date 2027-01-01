//! How a function of a library is called, by nothing but its name.

use crate::headers::{Function, Held, function};
use crate::returns::{is_for_an_object, never_returns};

/// What the name of a function says of each call of it.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Called {
    /// How many arguments go with it, as [`arguments`] tells.
    pub arguments: Option<Arguments>,
    /// Whether it never comes back, as [`never_returns`] tells.
    pub never_returns: bool,
}

/// What is known of the calls of a function, by the name a linker has for it.
#[must_use]
pub fn called(symbol: &str) -> Called {
    Called {
        arguments: arguments(symbol),
        never_returns: never_returns(symbol),
    }
}

/// How many arguments a function takes.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Arguments {
    /// So many.
    Exactly(u32),
    /// So many, and maybe more after them.
    AtLeast(u32),
    /// So many, the last of which is a format of `printf` or `scanf`, and after
    /// them what that asks for.
    Formatted(u32),
}

/// The functions that no header here declares, with how many arguments each
/// takes, in order.
#[rustfmt::skip]
const WITHOUT_HEADER: &[(&str, u32)] = &[
    ("CloseHandle", 1), ("ExitProcess", 1), ("GetLastError", 0), ("GetModuleHandleA", 1),
    ("GetProcAddress", 2), ("GetStdHandle", 1), ("LoadLibraryA", 1), ("Sleep", 1),
    ("VirtualAlloc", 4), ("VirtualFree", 3), ("VirtualProtect", 4), ("WriteFile", 5),
    ("__assert_fail", 4), ("__cxa_finalize", 1), ("__libc_start_main", 5), ("__stack_chk_fail", 0),
];

/// How the symbols end of what makes an object out of nothing, and of what
/// destroys a whole one. It takes only where that is.
const OF_AN_OBJECT: [&str; 3] = ["C1Ev", "D0Ev", "D1Ev"];

/// How many arguments a function of a library takes, by the name a linker has
/// for it.
///
/// None where nobody says, and for one that takes or gives a number wider than
/// a `double`, which goes by other registers than all the rest.
#[must_use]
pub fn arguments(symbol: &str) -> Option<Arguments> {
    let Some(function) = function(symbol) else {
        let at = WITHOUT_HEADER.binary_search_by_key(&symbol, |(name, _)| name);
        let listed = at.ok().map(|at| WITHOUT_HEADER[at].1);
        // What follows is the version of the library that has it.
        let own = symbol.split('@').next().unwrap_or_default();
        let is_alone = OF_AN_OBJECT.iter().any(|end| own.ends_with(end));
        let alone = || (is_alone && is_for_an_object(symbol)).then_some(1);
        return listed.or_else(alone).map(Arguments::Exactly);
    };
    let count = function.takes().len() as u32;
    if function.takes_format() {
        return Some(Arguments::Formatted(count));
    }
    let is_wide = |ty: crate::Type| matches!(ty.held(), Some(Held::Real(9..)));
    if is_wide(function.gives()) || function.takes().any(|one| is_wide(one.ty)) {
        return None;
    }
    Some(if function.is_variadic() {
        Arguments::AtLeast(count)
    } else {
        Arguments::Exactly(count)
    })
}

impl Function {
    /// Which of the arguments it names are floating-point numbers, the first
    /// being 0, each with how many bytes it has.
    pub fn reals(self) -> impl Iterator<Item = (u32, u32)> {
        let takes = (0..).zip(self.takes());
        takes.filter_map(|(at, one)| match one.ty.held() {
            Some(Held::Real(bytes)) => Some((at, bytes)),
            _ => None,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_name_says_how_many_arguments_there_are() {
        use Arguments::{AtLeast, Exactly, Formatted};
        let said = ["memcpy", "pow", "open", "fprintf", "sscanf"].map(arguments);
        let known = [
            Exactly(3),
            Exactly(2),
            AtLeast(2),
            Formatted(2),
            Formatted(2),
        ];
        assert_eq!(said, known.map(Some));
        assert_eq!(arguments("__libc_start_main"), Some(Exactly(5)));
        // Its format is no text of bytes.
        assert_eq!(arguments("wprintf"), Some(AtLeast(1)));
        assert_eq!(arguments("memcpyx"), None);
        // These make a `locale` and destroy one. The next takes what it is made
        // of, and the last is called `fooD1`.
        for symbol in [
            "_ZNSt6localeC1Ev",
            "_ZNSt6localeD0Ev",
            "_ZNSt6localeD1Ev@GLIBCXX_3.4",
        ] {
            assert_eq!(arguments(symbol), Some(Exactly(1)), "{symbol}");
        }
        assert_eq!(
            ["_ZNSt6localeC1ERKS_", "_ZN1a5fooD1Ev"].map(arguments),
            [None, None]
        );
        // The one gives a `long double`, the other takes one.
        assert_eq!(["strtold", "lroundl"].map(arguments), [None, None]);
    }

    #[test]
    fn a_name_says_both_things_of_a_call() {
        let said = |name| {
            let one = called(name);
            (one.arguments, one.never_returns)
        };
        let exactly = |count| Some(Arguments::Exactly(count));
        assert_eq!(said("memcpy"), (exactly(3), false));
        assert_eq!(said("__assert_fail"), (exactly(4), true));
        // Nobody says what this one takes: `std::terminate`.
        assert_eq!(said("_ZSt9terminatev"), (None, true));
        // `operator delete`, and what `new int[-1]` leads to.
        assert_eq!(said("_ZdlPvm"), (exactly(2), false));
        assert_eq!(said("__cxa_throw_bad_array_new_length"), (exactly(0), true));
    }

    #[test]
    fn a_function_without_a_header_has_none() {
        assert!(WITHOUT_HEADER.is_sorted());
        let mut names = WITHOUT_HEADER.iter().map(|(name, _)| name);
        assert!(names.all(|name| function(name).is_none()));
    }

    #[test]
    fn floating_point_numbers_go_by_registers_of_their_own() {
        let reals = |name| function(name).map(|one| one.reals().collect::<Vec<_>>());
        assert_eq!(reals("pow"), Some(vec![(0, 8), (1, 8)]));
        assert_eq!(reals("ldexpf"), Some(vec![(0, 4)]));
        assert_eq!(reals("memcpy"), Some(vec![]));
    }
}

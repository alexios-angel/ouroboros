//! The formats of C's `printf`: texts that say what the arguments after them
//! are and how they are written.

use logos::Logos;

/// How wide two types of C are. It is not the same on every machine.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Widths {
    /// How many bits an address has.
    pub address: u32,
    /// How many bits a `long` has: 32 on Windows, and elsewhere as many as an
    /// address.
    pub long: u32,
}

/// What an argument is read as.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Reads {
    /// A whole number or an address of so many bits.
    Whole(u32),
    /// A `double`.
    Real,
}

/// A piece of a format: text, or a conversion, which writes an argument.
///
/// A conversion has flags, a width, a precision and a size before the letter
/// that says what it writes. A `*` for a width or a precision is an argument
/// of its own.
#[derive(Logos, Clone, Copy, PartialEq, Eq, Debug)]
#[logos(subpattern layout = r"[-+ #0]*([1-9][0-9]*|\*)?(\.([0-9]*|\*))?")]
#[logos(subpattern size = r"(I64|I32|ll|hh|h|l|w|z|t|j)?")]
enum Piece {
    #[token("%%")]
    #[regex("[^%]+")]
    Text,
    #[regex("%(?&layout)(?&size)[diuxXo]")]
    Number,
    #[regex("%(?&layout)(?&size)[fFeEgGaA]")]
    Real,
    #[regex("%(?&layout)(?&size)[cC]")]
    Letter,
    #[regex("%(?&layout)(?&size)[sS]")]
    #[regex("%(?&layout)p")]
    Address,
}

/// What each argument after a format is read as, in their order. None where
/// the format has something in it that is not known here.
#[must_use]
pub fn arguments(format: &str, widths: Widths) -> Option<Vec<Reads>> {
    let mut found = Vec::new();
    for (piece, at) in Piece::lexer(format).spanned() {
        let (piece, written) = (piece.ok()?, &format[at]);
        if piece == Piece::Text {
            continue;
        }
        found.extend(written.matches('*').map(|_| Reads::Whole(32)));
        let written = &written[..written.len() - 1];
        let size = written.trim_start_matches(|letter: char| !letter.is_ascii_alphabetic());
        match piece {
            Piece::Number => found.extend(widths.number(size)),
            Piece::Real if matches!(size, "" | "l") => found.push(Reads::Real),
            Piece::Letter => found.push(Reads::Whole(32)),
            Piece::Address => found.push(Reads::Whole(widths.address)),
            _ => return None,
        }
    }
    Some(found)
}

impl Widths {
    /// The arguments that a whole number of this size is. One wider than an
    /// address comes in several.
    fn number(self, size: &str) -> impl Iterator<Item = Reads> {
        let bits = match size {
            "ll" | "I64" => 64,
            "l" => self.long,
            "z" | "t" | "j" => self.address.max(32),
            _ => 32,
        };
        let part = Reads::Whole(bits.min(self.address));
        std::iter::repeat_n(part, bits.div_ceil(self.address) as usize)
    }
}

/// A piece of a format with which glibc's checked printf does what printf does.
///
/// A conversion ends in the first letter that is no flag, digit or size;
/// glibc has `'` and `I` for flags too. What the checked one looks at and
/// printf does not is a `%n`, and an argument taken by its number, `%1$d`.
#[derive(Logos)]
enum Unchecked {
    #[token("%%")]
    #[regex("[^%]+")]
    #[regex(r"%[-+ #'I0-9.*hlLqjzt]*[^-+ #'I0-9.*hlLqjzt%$n]")]
    Piece,
}

/// Whether glibc's checked printf (`__printf_chk`, which `_FORTIFY_SOURCE` puts
/// in printf's place) does with a format what printf does.
#[must_use]
pub fn is_unchecked(format: &str) -> bool {
    Unchecked::lexer(format).all(|piece| piece.is_ok())
}

#[cfg(test)]
mod tests {
    use super::*;

    const LINUX: Widths = Widths {
        address: 64,
        long: 64,
    };
    const WINDOWS: Widths = Widths {
        address: 64,
        long: 32,
    };
    const SMALL: Widths = Widths {
        address: 32,
        long: 32,
    };

    /// The bits of each argument, 0 for a `double`.
    fn bits(format: &str, widths: Widths) -> Option<Vec<u32>> {
        let bits = |argument| match argument {
            Reads::Whole(bits) => bits,
            Reads::Real => 0,
        };
        arguments(format, widths).map(|found| found.into_iter().map(bits).collect())
    }

    #[test]
    fn a_format_says_how_wide_each_argument_is() {
        let linux = |format| bits(format, LINUX).unwrap();
        assert_eq!(linux("%d of %s at %p: 100%%, 2 * 2"), [32, 64, 64]);
        assert_eq!(linux("%-08.3lx|%hhu|%zu|%c|%lc"), [64, 32, 64, 32, 32]);
        assert_eq!(linux("%*.*f %lg"), [32, 32, 0, 0]);
        assert!(linux("").is_empty());
    }

    #[test]
    fn a_size_is_not_the_same_on_every_machine() {
        assert_eq!(bits("%ld %lld", WINDOWS), Some(vec![32, 64]));
        assert_eq!(bits("%I64d %I32d", WINDOWS), Some(vec![64, 32]));
        assert_eq!(bits("%ld %lld %p", SMALL), Some(vec![32, 32, 32, 32]));
    }

    #[test]
    fn a_format_that_is_not_known_says_nothing() {
        for format in ["%", "100% ", "%1$d", "%n", "%Lf", "%hf", "%lp", "%y"] {
            assert_eq!(bits(format, LINUX), None, "{format}");
        }
    }

    #[test]
    fn the_checked_printf_looks_at_two_things() {
        for format in ["", "%d%%\n", "%'d %Lf %qd %y", "% \u{e9}"] {
            assert!(is_unchecked(format), "{format}");
        }
        for format in ["%n", "%hhn", "%1$d", "%", "%5%"] {
            assert!(!is_unchecked(format), "{format}");
        }
    }
}

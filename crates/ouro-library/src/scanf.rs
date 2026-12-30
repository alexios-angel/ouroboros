//! The formats of C's `scanf`: texts that say what to read, and into how many
//! places.

use logos::Logos;

/// A piece of a format: text, or a conversion, which reads a value.
///
/// Before the letter that says what is read a conversion has a width and a
/// size. A set of letters, `[a-z]`, may stand for that letter, and a `]` right
/// at its start is one of them.
#[derive(Logos, Clone, Copy, PartialEq, Eq, Debug)]
#[logos(subpattern layout = r"'?[0-9]*(m|I64|I32|ll|hh|h|l|w|z|t|j|q|L)?")]
#[logos(subpattern what = r"([diouxXaAeEfFgGcCsSpn]|\[\^?\]?[^\]]*\])")]
enum Piece {
    #[token("%%")]
    #[regex("[^%]+")]
    Text,
    #[regex("%(?&layout)(?&what)")]
    Kept,
    /// The value goes nowhere.
    #[regex(r"%\*(?&layout)(?&what)")]
    Dropped,
}

/// How many values a format has read to a place that comes after it. None
/// where the format has something in it that is not known here.
#[must_use]
pub fn kept(format: &str) -> Option<usize> {
    let mut count = 0;
    for piece in Piece::lexer(format) {
        count += usize::from(piece.ok()? == Piece::Kept);
    }
    Some(count)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn each_value_that_is_kept_needs_a_place() {
        for (format, count) in [
            ("", 0),
            ("100%% of %d", 1),
            ("%d %5s%n", 3),
            ("%*d %lf", 1),
            ("%[^\n]%*c", 1),
            ("%*[]a-z] %[^]]", 1),
            ("%ms %hhu %lld %Lf", 4),
        ] {
            assert_eq!(kept(format), Some(count), "{format}");
        }
    }

    #[test]
    fn a_format_can_be_unknown() {
        for format in ["%", "%y", "%1$d", "%[abc"] {
            assert_eq!(kept(format), None, "{format}");
        }
    }
}

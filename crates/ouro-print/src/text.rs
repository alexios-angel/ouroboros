//! How C writes a string, and a name it may not have.

use std::borrow::Cow;
use std::fmt::Write as _;

use ouro_tree::Language;

/// What stands for another sign after `??` in C before C23, if the compiler is
/// asked for that: `??/` is a backslash then.
const TRIGRAPHS: [char; 9] = ['=', '/', '\'', '(', ')', '!', '<', '>', '-'];

/// Write bytes, given as text of a letter each, as a literal. C takes every
/// digit after `\x` for one of the number, so one that such a digit follows
/// is written in base eight, where a number has three digits at most.
pub fn quote(out: &mut String, text: &str) {
    out.push('"');
    let mut letters = text.chars().peekable();
    let mut before = ' ';
    while let Some(letter) = letters.next() {
        // Writing to a string never fails.
        match letter {
            '"' | '\\' => {
                out.push('\\');
                out.push(letter);
            }
            '?' if before == '?' && letters.peek().is_some_and(|next| TRIGRAPHS.contains(next)) => {
                out.push_str("\\?");
            }
            '\n' => out.push_str("\\n"),
            '\t' => out.push_str("\\t"),
            ' '..='~' => out.push(letter),
            _ if u32::from(letter) > 0xff && !letter.is_control() => out.push(letter),
            _ if letters.peek().is_some_and(char::is_ascii_hexdigit) => {
                let _ = write!(out, "\\{:03o}", u32::from(letter));
            }
            _ => {
                let _ = write!(out, "\\x{:02x}", u32::from(letter));
            }
        }
        before = letter;
    }
    out.push('"');
}

/// The words of C, which no name may be, in order: those of the types every
/// listing names among them.
#[rustfmt::skip]
const C: [&str; 54] = [
    "NULL", "auto", "bool", "break", "case", "char", "code", "const", "continue", "default", "do",
    "double", "else", "enum", "extern", "false", "float", "float32_t", "float64_t", "for", "goto",
    "if", "inline", "int", "int16_t", "int32_t", "int64_t", "int8_t", "intptr_t", "long",
    "ptrdiff_t", "register", "restrict", "return", "short", "signed", "size_t", "sizeof", "ssize_t",
    "static", "struct", "switch", "true", "typedef", "uint16_t", "uint32_t", "uint64_t", "uint8_t",
    "uintptr_t", "union", "unsigned", "void", "volatile", "while",
];

/// The words C++ has besides, in order.
#[rustfmt::skip]
const CXX: [&str; 56] = [
    "alignas", "alignof", "and", "and_eq", "asm", "bitand", "bitor", "catch", "char16_t",
    "char32_t", "char8_t", "class", "co_await", "co_return", "co_yield", "compl", "concept",
    "const_cast", "consteval", "constexpr", "constinit", "decltype", "delete", "dynamic_cast",
    "explicit", "export", "friend", "mutable", "namespace", "new", "noexcept", "not", "not_eq",
    "nullptr", "operator", "or", "or_eq", "private", "protected", "public", "reinterpret_cast",
    "requires", "static_assert", "static_cast", "template", "this", "thread_local", "throw", "try",
    "typeid", "typename", "using", "virtual", "wchar_t", "xor", "xor_eq",
];

/// Whether a language can write a name as it is.
#[must_use]
pub fn fits(name: &str, language: Language) -> bool {
    let mut letters = name.bytes();
    let is_letter = |letter: u8| letter.is_ascii_alphabetic() || letter == b'_';
    letters.next().is_some_and(is_letter)
        && letters.all(|letter| is_letter(letter) || letter.is_ascii_digit())
        && C.binary_search(&name).is_err()
        && (language == Language::C || CXX.binary_search(&name).is_err())
}

/// A name as a language can write it: the one given, with `_` for each sign
/// it may not have, and one after it where the language has the word for
/// itself. A sign beyond ASCII may not even show: it is written as its
/// number.
#[must_use]
pub fn fitting(name: &str, language: Language) -> Cow<'_, str> {
    if fits(name, language) {
        return Cow::Borrowed(name);
    }
    let mut made = String::with_capacity(name.len() + 1);
    if name.starts_with(|first: char| first.is_ascii_digit()) {
        made.push('_');
    }
    for letter in name.chars() {
        if letter.is_ascii_alphanumeric() {
            made.push(letter);
        } else if letter.is_ascii() {
            made.push('_');
        } else {
            let _ = write!(made, "u{:04x}", u32::from(letter));
        }
    }
    if !fits(&made, language) {
        made.push('_');
    }
    Cow::Owned(made)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_string_says_every_byte() {
        let quoted = |text| {
            let mut out = String::new();
            quote(&mut out, text);
            out
        };
        assert_eq!(quoted("a\tb\n"), r#""a\tb\n""#);
        assert_eq!(quoted("\"\\"), r#""\"\\""#);
        assert_eq!(quoted("\u{1}b\u{1}x\u{e9}"), r#""\001b\x01x\xe9""#);
        // Three signs that some compilers read as one.
        assert_eq!(quoted("??/ ???( ?/ ??"), r#""?\?/ ??\?( ?/ ??""#);
    }

    #[test]
    fn a_name_is_made_to_fit() {
        assert!(C.is_sorted() && CXX.is_sorted());
        let fits_c = |name| fits(name, Language::C);
        assert!(fits_c("count_2") && fits_c("delete"));
        assert!(!["2nd", "a.b", "int", ""].into_iter().any(fits_c));
        assert_eq!(fitting("a.b$c", Language::C), "a_b_c");
        assert_eq!(fitting("2nd", Language::C), "_2nd");
        assert_eq!(fitting("delete", Language::Cxx), "delete_");
        assert_eq!(fitting("\u{e9}t", Language::C), "u00e9t");
        assert_eq!(fitting("", Language::C), "_");
    }
}

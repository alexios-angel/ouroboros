//! Names of source files among the data of a program.
//!
//! `assert` puts them there, and so does most of what writes a log.

/// The longest name that is taken. A file system takes 255 bytes, and a number
/// may have to be added.
const LONGEST: usize = 240;

/// How source files of C, C++ and Objective-C end. Headers are left out: what
/// stands in one may be written out in any file.
const C_FAMILY: [&str; 9] = ["c", "C", "cc", "cpp", "CPP", "cxx", "c++", "m", "mm"];

/// How those of other languages end. Endings that other files have too are left
/// out, such as `.d` and `.s`.
const OTHERS: [&str; 9] = ["rs", "go", "swift", "zig", "f", "F", "f90", "F90", "pas"];

/// The name of a source file that these bytes begin with: one of that length,
/// or one up to a zero.
///
/// A name has only letters, digits and a few signs. What has a space is a text
/// that ends with one.
pub(crate) fn source_name(bytes: &[u8], length: Option<usize>) -> Option<&str> {
    let plain = bytes.iter().take(LONGEST + 1).take_while(|b| is_plain(**b));
    let plain = plain.count();
    let end = length.unwrap_or(plain);
    if end > plain.min(LONGEST) || length.is_none() && bytes.get(end) != Some(&0) {
        return None;
    }
    let name = std::str::from_utf8(&bytes[..end]).ok()?;
    let (stem, ending) = name.rsplit_once('.')?;
    let is_named = stem.ends_with(|last: char| last.is_ascii_alphanumeric() || last == '_');
    (is_named && is_source(ending)).then_some(name)
}

/// What a symbol for a source file calls it. GNU's linker makes one with the
/// name of the object file where that has none, and then the ending is not
/// known: it is left out.
pub(crate) fn name_in_symbol(symbol: &str) -> Option<&str> {
    let bytes = symbol.as_bytes();
    let Some(stem) = symbol.strip_suffix(".o") else {
        return source_name(bytes, Some(bytes.len()));
    };
    let is_name = bytes.len() <= LONGEST && bytes.iter().all(|byte| is_plain(*byte));
    // All that LLVM optimizes as one is called `ld-temp.o`.
    (is_name && !["", "ld-temp"].contains(&stem)).then_some(stem)
}

/// Whether source files end so.
pub(crate) fn is_source(ending: &str) -> bool {
    C_FAMILY.contains(&ending) || is_of_other_language(ending)
}

/// Whether source files end so that are not of C's family.
pub(crate) fn is_of_other_language(ending: &str) -> bool {
    OTHERS.contains(&ending)
}

fn is_plain(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || b"/._-\\:+~@".contains(&byte)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn name(text: &str) -> Option<&str> {
        source_name(text.as_bytes(), None)
    }

    #[test]
    fn a_symbol_calls_a_source_file_or_an_object_file() {
        let named = ["a.cc", "malloc.o", "x.cpp.o"].map(name_in_symbol);
        assert_eq!(named, [Some("a.cc"), Some("malloc"), Some("x.cpp")]);
        let long = format!("{}.o", "a".repeat(LONGEST));
        let others = [
            "",
            ".o",
            "ld-temp.o",
            "<artificial>",
            "a b.o",
            "a.5bd-cgu.6",
        ];
        for other in others.into_iter().chain([&long[..]]) {
            assert_eq!(name_in_symbol(other), None, "{other}");
        }
    }

    #[test]
    fn a_name_goes_up_to_a_zero() {
        for text in ["../../base/x_y.cc", "a.c", "C:\\src\\Main.CPP", "x_.c++"] {
            assert_eq!(name(&format!("{text}\0more")), Some(text));
        }
        // One byte more is too much.
        let longest = format!("{}.rs", "x".repeat(237));
        assert_eq!(name(&format!("{longest}\0")), Some(&longest[..]));
        assert_eq!(name(&format!("x{longest}\0")), None);
    }

    #[test]
    fn a_name_can_have_a_length() {
        let text = b"src/lib.rssrc/main.rs: ";
        assert_eq!(source_name(text, Some(10)), Some("src/lib.rs"));
        assert_eq!(source_name(text, Some(21)), Some("src/lib.rssrc/main.rs"));
        for length in [0, 9, 11, 23, 24, usize::MAX] {
            assert_eq!(source_name(text, Some(length)), None);
        }
    }

    #[test]
    fn other_texts_are_no_names() {
        let texts = [
            "x.c", // No zero behind it.
            "x.h\0",
            "cannot open x.c\0",
            "a\nb.c\0",
            "\x1b[2Jx.c\0",
            "\u{202e}x.c\0",
            ".c\0",
            "src/.c\0",
            "*.c\0",
            "x.\0",
            "x\0",
            "\0",
            "",
        ];
        assert_eq!(texts.map(name), [None; 13]);
    }
}

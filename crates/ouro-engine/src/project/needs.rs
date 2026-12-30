//! What has to stand before the functions of a file.

use std::collections::{BTreeMap, BTreeSet};

use ouro_library::Function;

use super::mentions::Outside;
use super::{Kept, OURO};

/// The headers of what takes numbers of any type, by how its names begin.
const GENERIC: [(&str, &str); 2] = [("atomic_", "stdatomic.h"), ("stdc_", "stdbit.h")];

/// The types that many headers have, and the one that is there for them.
const PLAIN: [(&str, &str); 4] = [
    ("FILE", "stdio.h"),
    ("size_t", "stddef.h"),
    ("va_list", "stdarg.h"),
    ("wchar_t", "stddef.h"),
];

/// What a file needs to be told.
#[derive(Default)]
pub(crate) struct Needs<'a> {
    pub headers: Headers,
    /// The headers of other files.
    pub others: BTreeSet<&'a str>,
    /// Declarations of functions that libraries have and no header shows.
    pub told: BTreeMap<&'a str, String>,
    /// Functions of which only the name is known.
    pub unknown: BTreeMap<&'a str, &'a Outside>,
    /// Functions of the file that are used before they are defined.
    pub early: BTreeSet<u32>,
}

/// Headers of libraries, as they are included.
#[derive(Default)]
pub(crate) struct Headers {
    /// Those of C's own library, which need no order.
    plain: BTreeSet<&'static str>,
    /// Those of others, in the order they need.
    others: Vec<&'static str>,
}

impl<'a> Needs<'a> {
    /// Add a function that the program does not have.
    pub fn outside(&mut self, one: &'a Outside) {
        let name = &*one.name;
        let generic = GENERIC.iter().find(|(start, _)| name.starts_with(start));
        if let Some(known) = ouro_library::function(name) {
            self.headers.add(known);
            if known.needs() == "checked" || known.name != name {
                self.told.insert(name, declaration(name, known));
            }
        } else if let Some((_, header)) = generic {
            self.headers.plain.insert(header);
        } else if !ouro_library::is_built_in(name) && !is_in_ouro(name) {
            let known = self.unknown.entry(name).or_insert(one);
            if known.bits < one.bits {
                *known = one;
            }
        }
    }
}

impl Headers {
    fn add(&mut self, known: Function) {
        if known.library() == "libc" {
            return self.plain.extend(known.headers());
        }
        for header in known.headers() {
            if !self.others.contains(header) {
                self.others.push(header);
            }
        }
    }

    /// Add those that have a type.
    pub fn add_type(&mut self, name: &str) {
        if let Some((_, header)) = PLAIN.iter().find(|(plain, _)| *plain == name) {
            self.plain.insert(header);
        } else if let Some(user) = ouro_library::user_of(name) {
            self.add(user);
        }
    }

    /// Add those that have the types which a heading names.
    pub fn add_heading(&mut self, kept: &Kept) {
        let words: BTreeSet<&str> = words(&kept.heading).collect();
        let types = kept.mentions.types.iter();
        let types = types.filter(|ty| words.contains(&***ty));
        types.for_each(|ty| self.add_type(ty));
    }

    /// The lines that include them.
    pub fn lines(&self) -> impl Iterator<Item = String> {
        let all = self.plain.iter().chain(&self.others);
        all.map(|name| format!("#include <{name}>"))
    }
}

impl Outside {
    /// How it is declared. Nobody knows what it takes.
    pub fn declaration(&self) -> String {
        format!("{} {}(ANYTHING);", self.gives, self.name)
    }
}

/// The declaration of a function that its header does not show by this name.
fn declaration(name: &str, known: Function) -> String {
    let takes = known.takes().map(|one| one.ty.text());
    let takes = takes.chain(known.is_variadic().then_some("..."));
    let takes: Vec<&str> = takes.collect();
    let takes = if takes.is_empty() {
        "void".to_owned()
    } else {
        takes.join(", ")
    };
    format!("{} {name}({takes});", known.gives().text())
}

/// Whether `ouro.h` has a word.
fn is_in_ouro(name: &str) -> bool {
    words(OURO).any(|word| word == name)
}

/// The names in a text of C.
fn words(text: &str) -> impl Iterator<Item = &str> {
    text.split(|letter: char| letter != '_' && !letter.is_ascii_alphanumeric())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn outside(name: &str, bits: u32) -> Outside {
        Outside {
            name: name.into(),
            bits,
            gives: format!("uint{bits}_t").into(),
        }
    }

    /// The lines of all that a file with these functions needs.
    fn needs(outside: &[Outside]) -> [Vec<String>; 3] {
        let mut needs = Needs::default();
        for one in outside {
            needs.outside(one);
        }
        let unknown = needs.unknown.values().map(|one| one.declaration());
        let told = needs.told.into_values().collect();
        [needs.headers.lines().collect(), told, unknown.collect()]
    }

    #[test]
    fn a_function_of_a_library_is_in_its_headers() {
        let names = [
            "strlen",
            "deflate",
            "atomic_load",
            "__isoc99_sscanf",
            // The compiler has the first, and `ouro.h` the second.
            "__sync_synchronize",
            "popcount64",
            "cpuid",
        ];
        let [headers, told, unknown] = needs(&names.map(|name| outside(name, 64)));
        let wanted = ["stdatomic.h", "stdio.h", "string.h", "zlib.h"];
        assert_eq!(headers, wanted.map(|name| format!("#include <{name}>")));
        let wanted = "int __isoc99_sscanf(const char *, const char *, ...);";
        assert_eq!(told, [wanted]);
        assert_eq!(unknown, ["uint64_t cpuid(ANYTHING);"]);
    }

    #[test]
    fn what_nobody_knows_gives_the_most_that_is_read() {
        let [_, _, unknown] = needs(&[32, 128, 8].map(|bits| outside("rdtsc", bits)));
        assert_eq!(unknown, ["uint128_t rdtsc(ANYTHING);"]);
    }

    #[test]
    fn a_type_needs_a_header_too() {
        let mut headers = Headers::default();
        for name in ["gzFile", "tm", "size_t", "made_up"] {
            headers.add_type(name);
        }
        let wanted = ["stddef.h", "time.h", "zlib.h"];
        let wanted = wanted.map(|name| format!("#include <{name}>"));
        assert_eq!(headers.lines().collect::<Vec<_>>(), wanted);
    }
}

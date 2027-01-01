//! What has to stand before the functions of a file.

use std::collections::{BTreeMap, BTreeSet};
use std::sync::LazyLock;

use ouro_library::{Function, Type, Variable};
use rustc_hash::FxHashSet;

use super::mentions::Outside;
use super::{Kept, OURO};

/// The headers of what takes numbers of any type, by how its names begin.
const GENERIC: [(&str, &str); 2] = [("atomic_", "stdatomic.h"), ("stdc_", "stdbit.h")];

/// The types that many headers have, and the one that is there for them.
const PLAIN: [(&str, &str); 7] = [
    ("FILE", "stdio.h"),
    ("off_t", "sys/types.h"),
    ("pid_t", "sys/types.h"),
    ("size_t", "stddef.h"),
    ("ssize_t", "sys/types.h"),
    ("va_list", "stdarg.h"),
    ("wchar_t", "stddef.h"),
];

/// The words of `ouro.h`.
static OURS: LazyLock<FxHashSet<&str>> = LazyLock::new(|| words(OURO).collect());

/// What a file needs to be told.
#[derive(Default)]
pub(crate) struct Needs<'a> {
    /// The headers that have a name which the file knows something of the
    /// program by. It cannot include them.
    pub taken: BTreeSet<&'static str>,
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
            let mut headers = known.headers().iter();
            let is_taken = headers.any(|header| self.taken.contains(header));
            if is_taken {
                self.headers.add_plain(known);
            } else {
                self.headers.add(known);
            }
            if is_taken || known.needs() == "checked" || known.name != name {
                self.told.insert(name, declaration(name, known));
            }
        } else if let Some(known) = ouro_library::variable(name) {
            self.variable(name, known);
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

impl<'a> Needs<'a> {
    /// Add a variable of a library.
    fn variable(&mut self, name: &'a str, known: &'static Variable<'static>) {
        if !self.taken.contains(known.header) {
            self.headers.plain.insert(known.header);
            return;
        }
        self.headers.add_types_of([known.ty()]);
        let of = known.ty.find('[').unwrap_or(known.ty.len());
        let (of, count) = known.ty.split_at(of);
        self.told
            .insert(name, format!("extern {of} {name}{count};"));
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

    /// Add those that have the types which a declaration of a function names,
    /// as far as they have nothing but types.
    fn add_plain(&mut self, known: Function) {
        self.add_types_of(known.takes().map(|one| one.ty).chain([known.gives()]));
    }

    /// The same for some types.
    fn add_types_of(&mut self, types: impl IntoIterator<Item = Type>) {
        let names = types.into_iter().flat_map(Type::names);
        let plain = names.filter_map(|name| PLAIN.iter().find(|(plain, _)| *plain == name));
        self.plain.extend(plain.map(|(_, header)| header));
    }

    /// Add those that have a type.
    pub fn add_type(&mut self, name: &str) {
        if let Some((_, header)) = PLAIN.iter().find(|(plain, _)| *plain == name) {
            self.plain.insert(header);
        } else if let Some(user) = ouro_library::user_of(name) {
            self.add(user);
        }
    }

    /// Add those that have the types which the declaration of a function names.
    pub fn add_named(&mut self, kept: &Kept) {
        named(kept).for_each(|ty| self.add_type(ty));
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

/// The types that the declaration of a function calls by a name of their own.
fn named(kept: &Kept) -> impl Iterator<Item = &str> {
    let is_named = |ty: &&str| words(&kept.heading).any(|word| word == *ty);
    let types = kept.mentions.types.iter().map(|ty| &**ty);
    types.filter(is_named)
}

/// Whether the declaration of a function names a type of another library than C's own.
pub(super) fn is_foreign(kept: &Kept) -> bool {
    let is_plain = |ty: &str| PLAIN.iter().any(|(plain, _)| *plain == ty);
    let mut users = named(kept)
        .filter(|ty| !is_plain(ty))
        .filter_map(ouro_library::user_of);
    users.any(|user| user.library() != "libc")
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

/// Whether `ouro.h` has a word, or the header for numbers of so many bits that it
/// includes.
pub(super) fn is_in_ouro(name: &str) -> bool {
    let number = name.strip_prefix('u').unwrap_or(name);
    OURS.contains(name) || number.starts_with("int") && number.ends_with("_t")
}

/// The names in a text of C.
pub(super) fn words(text: &str) -> impl Iterator<Item = &str> {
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
    fn a_header_with_a_name_of_the_program_is_not_included() {
        let mut needs = Needs {
            taken: ["string.h", "unistd.h"].into(),
            ..Needs::default()
        };
        let names = ["strlen", "read", "puts"].map(|name| outside(name, 64));
        for one in &names {
            needs.outside(one);
        }
        let told: Vec<&str> = needs.told.values().map(String::as_str).collect();
        let wanted = [
            "ssize_t read(int, void *, size_t);",
            "size_t strlen(const char *);",
        ];
        assert_eq!(told, wanted);
        let wanted = ["stddef.h", "stdio.h", "sys/types.h"];
        let wanted = wanted.map(|name| format!("#include <{name}>"));
        assert_eq!(needs.headers.lines().collect::<Vec<_>>(), wanted);
    }

    #[test]
    fn a_variable_of_a_library_is_in_its_header_too() {
        let stdout = outside("stdout", 64);
        let [headers, _, unknown] = needs(std::slice::from_ref(&stdout));
        assert_eq!(
            (&headers[..], unknown.len()),
            (&["#include <stdio.h>".to_owned()][..], 0)
        );
        let mut needs = Needs {
            taken: ["stdio.h", "time.h"].into(),
            ..Needs::default()
        };
        let others = [stdout, outside("tzname", 64)];
        for one in &others {
            needs.outside(one);
        }
        let told: Vec<&str> = needs.told.values().map(String::as_str).collect();
        assert_eq!(told, ["extern FILE * stdout;", "extern char * tzname[2];"]);
        assert!(needs.unknown.is_empty());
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

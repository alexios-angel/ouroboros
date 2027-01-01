//! What the headers of well-known libraries say: what each function takes and
//! gives, the named constants it accepts, and what to include for it.
//!
//! `tools/abi/harvest.py` reads the headers and writes one file of JSON for
//! each library, which the Python reads too. `build.rs` puts them into the
//! compiled crate. They are read once, when something is first asked of them.

use std::cmp::Reverse;
use std::sync::LazyLock;

use rustc_hash::FxHashMap;

use crate::file::{Constants, Declared, Library, Variable};

/// The libraries, in the order of their files' names. Where two have something
/// of one name, the first counts.
static LIBRARIES: LazyLock<Vec<Library<'static>>> = LazyLock::new(|| {
    let written = include_bytes!(concat!(env!("OUT_DIR"), "/libraries"));
    postcard::from_bytes(written).expect("it is what build.rs wrote")
});

/// The words of C that a type may have.
const WORDS: [&str; 16] = [
    "_Bool", "_Complex", "char", "const", "double", "enum", "float", "int", "long", "restrict",
    "short", "signed", "struct", "union", "unsigned", "void",
];

/// Every function, by each name that linkers have for it. The last one put in
/// for a name stays, so what counts most comes last.
static FUNCTIONS: LazyLock<FxHashMap<&'static str, Function>> = LazyLock::new(|| {
    let all = || LIBRARIES.iter().rev().flat_map(Library::functions);
    let other_names = all().flat_map(|one| one.other_names().map(move |name| (name, one)));
    let own_names = all().map(|one| (one.name, one));
    other_names.chain(own_names).collect()
});

/// The function that a linker knows by a name. None where no header here
/// declares it.
#[must_use]
pub fn function(name: &str) -> Option<Function> {
    FUNCTIONS.get(name).copied()
}

/// For each type that functions take or give, by the name it has without
/// `struct`, a function of the header that has the most functions with it.
/// Every library may use the types of C's own, so that one counts first.
static USERS: LazyLock<FxHashMap<&'static str, Function>> = LazyLock::new(|| {
    let mut counts: FxHashMap<(&str, &str), (u32, Function)> = FxHashMap::default();
    for function in LIBRARIES.iter().flat_map(Library::functions) {
        let takes = function.takes().map(|one| one.ty);
        for name in takes.chain([function.gives()]).flat_map(Type::names) {
            let header = function.headers().last().copied().unwrap_or_default();
            let user = counts.entry((name, header)).or_insert((0, function));
            user.0 += 1;
        }
    }
    let mut counts: Vec<_> = counts.into_iter().collect();
    // What counts most comes last, and stays.
    counts.sort_unstable_by_key(|((_, header), (count, user))| {
        (user.library() == "libc", *count, Reverse(*header))
    });
    let each = counts.into_iter();
    each.map(|((name, _), (_, user))| (name, user)).collect()
});

/// A function that takes or gives a type, by the name that has without `struct`
/// before it. The headers of the function have the type too.
#[must_use]
pub fn user_of(ty: &str) -> Option<Function> {
    USERS.get(ty).copied()
}

/// Whether C has a type without any header: one of its own, or a structure by its
/// name alone, which is enough for its address.
#[must_use]
pub fn is_plain(ty: &str) -> bool {
    ty.contains("struct ") || names_in(ty).next().is_none()
}

/// The words of a type that are no words of C.
fn names_in(ty: &str) -> impl Iterator<Item = &str> {
    let words = ty.split(|letter: char| letter != '_' && !letter.is_ascii_alphanumeric());
    words.filter(|word| {
        let is_name = word.starts_with(|letter: char| !letter.is_ascii_digit());
        is_name && !WORDS.contains(word)
    })
}

/// The variable of this name that a library has for programs to read, such as
/// `stdin`.
#[must_use]
pub fn variable(name: &str) -> Option<&'static Variable<'static>> {
    LIBRARIES.iter().find_map(|one| one.variables.get(name))
}

/// Whether a function is one of the compiler's own, or of a header that has it
/// for numbers of any type: nobody declares it, and it takes each argument as
/// it is.
#[must_use]
pub fn is_built_in(name: &str) -> bool {
    let starts = ["__builtin_", "__sync_", "atomic_", "stdc_"];
    starts.iter().any(|start| name.starts_with(start))
}

impl Library<'static> {
    fn functions(&'static self) -> impl Iterator<Item = Function> {
        self.functions.iter().map(move |(name, declared)| Function {
            name,
            library: self,
            declared,
        })
    }

    /// The constants that a parameter takes: by its type where the header has a
    /// type for them, or else by its name.
    fn taken(&'static self, ty: &str, name: &str) -> Option<&'static Constants<'static>> {
        let by_type = self.taken_by_type.get(ty);
        let group = by_type.or_else(|| self.taken_by_name.get(name))?;
        self.constants.get(group)
    }
}

/// A function of a library, as its header declares it.
#[derive(Clone, Copy)]
pub struct Function {
    /// The name its header gives it.
    pub name: &'static str,
    library: &'static Library<'static>,
    declared: &'static Declared<'static>,
}

/// What a function takes in one place.
#[derive(Clone, Copy)]
pub struct Parameter {
    /// Its type.
    pub ty: Type,
    /// Its name. Empty where the header gives none.
    pub name: &'static str,
    /// The named constants it takes, if it takes any.
    pub constants: Option<&'static Constants<'static>>,
}

impl Function {
    /// The library it is of.
    #[must_use]
    pub fn library(self) -> &'static str {
        self.library.name
    }

    /// The headers to include for it, in the order they need.
    #[must_use]
    pub fn headers(self) -> &'static [&'static str] {
        let own = self.declared.header.as_slice();
        if own.is_empty() {
            &self.library.headers
        } else {
            own
        }
    }

    /// What a compiler has to be told for the headers to declare it: `gnu` for
    /// what only `_GNU_SOURCE` shows, `checked` for what a header declares only
    /// to itself. Empty for nothing.
    #[must_use]
    pub fn needs(self) -> &'static str {
        self.declared.needs
    }

    /// The type of what it gives.
    #[must_use]
    pub fn gives(self) -> Type {
        Type(self.declared.returns)
    }

    /// What it takes, in order.
    #[must_use]
    pub fn takes(self) -> impl ExactSizeIterator<Item = Parameter> {
        let each = self.declared.parameters.iter();
        each.map(move |(ty, name)| Parameter {
            ty: Type(ty),
            name,
            constants: self.library.taken(ty, name),
        })
    }

    /// Whether any number of arguments may follow those it names.
    #[must_use]
    pub fn is_variadic(self) -> bool {
        self.declared.variadic
    }

    /// The place of the format of `printf` it takes last, where it takes one:
    /// that says what the arguments after it are.
    #[must_use]
    pub fn format_at(self) -> Option<usize> {
        let writes = self.takes_format() && !self.name.ends_with("scanf");
        writes.then(|| self.declared.parameters.len() - 1)
    }

    /// Whether what it takes last is a format of `printf` or `scanf`, which
    /// says what the arguments after it are.
    pub(crate) fn takes_format(self) -> bool {
        let last = self.declared.parameters.last();
        let is_format = last.is_some_and(|(ty, name)| {
            *ty == "const char *" && matches!(*name, "format" | "fmt" | "zFormat")
        });
        is_format && self.is_variadic()
    }

    /// The other names linkers have for it. A header may send the calls of one
    /// function to another, so only a name that is its own with something
    /// before it, or `_chk` after it, says which was called.
    fn other_names(self) -> impl Iterator<Item = &'static str> {
        let symbols = self.declared.symbols.iter().copied();
        symbols.filter(move |symbol| {
            let unchecked = symbol.strip_suffix("_chk").unwrap_or(symbol);
            let before = symbol.strip_suffix(self.name);
            before.is_some_and(|before| before.ends_with('_'))
                || unchecked.trim_start_matches('_') == self.name
        })
    }
}

/// A type, as a header writes it: `const char *`, `size_t`.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Type(&'static str);

/// What the machine takes a value for, and how many bytes it has.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Held {
    /// A whole number with a sign.
    Signed(u32),
    /// A whole number without a sign.
    Unsigned(u32),
    /// A floating-point number.
    Real(u32),
    /// An address. One of more bytes than an address has is that of an array
    /// of its own, as a `va_list` is.
    Pointer(u32),
    /// A structure.
    Struct(u32),
}

impl Type {
    /// The type as it is written.
    #[must_use]
    pub const fn text(self) -> &'static str {
        self.0
    }

    /// The words in it that are no words of C.
    pub fn names(self) -> impl Iterator<Item = &'static str> {
        names_in(self.0)
    }

    /// What the machine takes a value of this type for. None where no header
    /// said.
    #[must_use]
    pub fn held(self) -> Option<Held> {
        if self.0.contains('*') {
            return Some(Held::Pointer(8));
        }
        let said = LIBRARIES.iter().find_map(|one| one.kinds.get(self.0))?;
        let (kind, bytes) = said.split_at_checked(1)?;
        let bytes = bytes.parse().ok()?;
        Some(match kind {
            "i" => Held::Signed(bytes),
            "u" => Held::Unsigned(bytes),
            "f" => Held::Real(bytes),
            "p" => Held::Pointer(bytes),
            _ => Held::Struct(bytes),
        })
    }
}

impl Variable<'static> {
    /// Its type. An array has its brackets there.
    #[must_use]
    pub const fn ty(&self) -> Type {
        Type(self.ty)
    }
}

impl Constants<'_> {
    /// A number by its name, or by the names of its bits. None where there is
    /// no name for it, or for some bit of it.
    #[must_use]
    pub fn spell(&self, number: i64) -> Option<String> {
        if let Some(name) = self.values.get(&number) {
            return Some((*name).to_owned());
        }
        if !self.bits || number <= 0 {
            return None;
        }
        let is_set = |bit: i64| bit > 0 && bit.count_ones() == 1 && number & bit != 0;
        let set = || self.values.iter().filter(|(bit, _)| is_set(**bit));
        let named = set().fold(0, |named, (bit, _)| named | bit);
        let names: Vec<_> = set().map(|(_, name)| *name).collect();
        (named == number).then(|| names.join(" | "))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn known(name: &str) -> Function {
        function(name).expect("a header declares it")
    }

    #[test]
    fn a_function_takes_and_gives_what_its_header_says() {
        let found = known("strtol");
        let takes: Vec<_> = found.takes().map(|one| (one.ty.text(), one.name)).collect();
        let pointers = [("const char *", "nptr"), ("char **", "endptr")];
        assert_eq!((&takes[..2], takes[2]), (&pointers[..], ("int", "base")));
        assert_eq!(found.gives().held(), Some(Held::Signed(8)));
        assert_eq!(found.library(), "libc");
        assert!(!found.is_variadic() && known("printf").is_variadic());
        assert!(function("strtol_").is_none());
    }

    #[test]
    fn a_type_is_what_the_machine_takes_it_for() {
        let held = |text| Type(text).held();
        assert_eq!(held("const char *"), Some(Held::Pointer(8)));
        assert_eq!(held("__gnuc_va_list"), Some(Held::Pointer(24)));
        assert_eq!(held("double"), Some(Held::Real(8)));
        assert_eq!(held("size_t"), Some(Held::Unsigned(8)));
        assert_eq!(held("div_t"), Some(Held::Struct(8)));
        assert_eq!(held("z_streamp"), None);
    }

    #[test]
    fn a_type_is_plain_if_c_has_it_without_a_header() {
        let plain = ["const char *", "long int", "const struct tm *", ""];
        assert!(plain.iter().all(|ty| is_plain(ty)));
        assert!(
            !["FILE *", "const size_t", "gzFile"]
                .iter()
                .any(|ty| is_plain(ty))
        );
    }

    #[test]
    fn a_format_stands_last_of_what_is_named() {
        let at = |name| known(name).format_at();
        assert_eq!((at("printf"), at("snprintf")), (Some(0), Some(2)));
        // It reads what it takes, or takes no more after it.
        assert_eq!(
            (at("sscanf"), at("vprintf"), at("strlen")),
            (None, None, None)
        );
        assert!(is_built_in("__sync_synchronize") && !is_built_in("printf"));
    }

    #[test]
    fn a_function_is_found_by_the_other_names_linkers_have_for_it() {
        assert_eq!(known("__isoc99_scanf").name, "scanf");
        assert_eq!(known("__longjmp_chk").name, "longjmp");
    }

    #[test]
    fn a_function_without_a_header_of_its_own_needs_those_of_its_library() {
        assert_eq!(known("strtol").headers(), ["stdlib.h"]);
        assert_eq!(known("deflate").headers(), ["zlib.h"]);
    }

    #[test]
    fn a_type_is_in_the_headers_of_those_that_use_it() {
        let headers = |ty| user_of(ty).map(Function::headers);
        assert_eq!(headers("tm"), Some(&["time.h"][..]));
        assert_eq!(headers("regex_t"), Some(&["regex.h"][..]));
        assert_eq!(headers("gzFile"), Some(&["zlib.h"][..]));
        // `getmntent` takes one, and most of what is in `stdio.h`.
        assert_eq!(headers("FILE"), Some(&["stdio.h"][..]));
        // Functions of other libraries take a `size_t` too.
        assert_eq!(user_of("size_t").unwrap().library(), "libc");
        assert!(["struct", "8", ""].iter().all(|ty| user_of(ty).is_none()));
    }

    #[test]
    fn a_constant_has_a_name() {
        let taken = |name, index| known(name).takes().nth(index).unwrap().constants;
        let flush = taken("deflate", 1).unwrap();
        assert_eq!(flush.spell(4).as_deref(), Some("Z_FINISH"));
        assert_eq!(flush.spell(7), None);
        let level = taken("deflateInit2_", 1).unwrap();
        assert_eq!(level.spell(-1).as_deref(), Some("Z_DEFAULT_COMPRESSION"));
        assert!(taken("deflate", 0).is_none());
    }

    #[test]
    fn bits_have_a_name_each() {
        let taken = known("sqlite3_open_v2").takes().nth(2).unwrap().constants;
        let open = taken.unwrap();
        let both = "SQLITE_OPEN_READWRITE | SQLITE_OPEN_CREATE";
        assert_eq!(open.spell(6).as_deref(), Some(both));
        assert_eq!(open.spell(0), None);
        assert_eq!(open.spell(6 | 1 << 40), None);
        assert_eq!(open.spell(-1), None);
        // A name for several bits, `CURL_GLOBAL_DEFAULT`, is not one of theirs.
        let taken = known("curl_global_init").takes().next().unwrap().constants;
        let each = "CURL_GLOBAL_SSL | CURL_GLOBAL_WIN32 | CURL_GLOBAL_ACK_EINTR";
        assert_eq!(taken.unwrap().spell(7).as_deref(), Some(each));
    }

    #[test]
    fn a_variable_says_what_to_include() {
        let stdin = variable("stdin").unwrap();
        let said = (stdin.ty, stdin.header, stdin.needs);
        assert_eq!(said, ("FILE *", "stdio.h", ""));
        assert!(variable("strtol").is_none());
    }
}

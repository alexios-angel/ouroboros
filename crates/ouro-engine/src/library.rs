//! What the headers of libraries say of the functions that a program takes
//! from them.

use ouro_core::Opcode::{IntSExt, IntZExt};
use ouro_ir::{Called, Count, Gives, Signature};
use ouro_library::{Arguments, Function, Held, Type};
use ouro_program::{Program, Sources};
use rustc_hash::FxHashMap;

/// What is known of a function by its name.
#[derive(Debug)]
pub(crate) struct Header {
    /// What a call of it takes and gives.
    pub called: Called,
    /// The same, as it is found of the functions of the program itself.
    pub signature: Signature,
    /// For each argument, whether it is a text that the function reads.
    pub texts: Vec<bool>,
    /// Whether it comes back to who called it.
    pub returns: bool,
}

impl Header {
    /// The same for a program of a language in which an operation on the lower
    /// half of a register clears the upper one. A result of 32 bits then has
    /// nothing above them that anybody may count on, whatever its type is: a
    /// caller that needs its sign there puts it there itself.
    fn in_language(mut self, language: &str) -> Self {
        let is_cleared = ["x86", "AARCH64"]
            .iter()
            .any(|one| language.starts_with(one));
        if let Some((_, way)) = self.signature.widened.as_mut().filter(|_| is_cleared) {
            *way = IntZExt;
        }
        // ponytail: on some systems with ARM it gives back where the object is, and
        // nobody asks here which those are.
        let name = self.called.name.as_deref();
        if language.starts_with("x86") && name.is_some_and(ouro_library::is_for_an_object) {
            self.called.gives = Gives::Nothing;
        }
        self
    }

    /// What is known of the function of this name, if only the name.
    pub fn of(name: &str) -> Self {
        let known = ouro_library::called(name);
        let header = ouro_library::function(name);
        // Where nobody can say how the arguments go with it, the rest of the
        // header is of no use.
        let header = header.filter(|_| known.arguments.is_some());
        let signature = header.map(signature_of).unwrap_or_default();
        Self {
            called: Called {
                name: Some(name.into()),
                count: count_of(known.arguments),
                reals: signature.reals.clone(),
                real_result: signature.real_result,
                gives: header.map_or(Gives::Unknown, |header| given(header.gives())),
                idle: 0..0,
            },
            signature,
            texts: header.map(texts_of).unwrap_or_default(),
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

fn texts_of(header: Function) -> Vec<bool> {
    let takes = header.takes();
    takes.map(|one| one.ty.text() == "const char *").collect()
}

fn signature_of(header: Function) -> Signature {
    let whole = |held: Option<Held>| match held? {
        Held::Signed(bytes) => Some((bytes, IntSExt)),
        Held::Unsigned(bytes) | Held::Pointer(bytes) | Held::Struct(bytes) => {
            Some((bytes, IntZExt))
        }
        Held::Real(_) => None,
    };
    let widths = (0..).zip(header.takes());
    let widths = widths.filter_map(|(at, one)| Some((at, whole(one.ty.held())?.0)));
    let gives = header.gives().held();
    Signature {
        params: header.takes().len() as u32,
        returns: header.gives().text() != "void",
        gives_signed: matches!(gives, Some(Held::Signed(_))),
        widened: whole(gives),
        real_result: match gives {
            Some(Held::Real(bytes)) => Some(bytes),
            _ => None,
        },
        reals: header.reals().collect(),
        widths: widths.collect(),
        ..Signature::default()
    }
}

/// The functions that a program takes from libraries.
#[derive(Default, Debug)]
pub(crate) struct Library<'a> {
    by_name: FxHashMap<&'a str, Header>,
    /// What each stub goes by, by its address.
    stubs: FxHashMap<u64, &'a str>,
}

impl<'a> Library<'a> {
    pub fn of(program: &'a Program<'_>) -> Self {
        let of = |name: &str| Header::of(name).in_language(program.language());
        let imports = program.imports().iter().map(|import| &*import.name);
        let mut by_name: FxHashMap<_, _> = imports.map(|name| (name, of(name))).collect();
        // A stub can also lead to a function of the program. Of one that no
        // header knows its own code says more than its name.
        let starts = program.functions().iter();
        let stubs = starts.filter(|start| start.said_by.has(Sources::STUB));
        let stubs = stubs.filter_map(|stub| Some((stub.address, program.name_at(stub.address)?)));
        let stubs: FxHashMap<_, _> = stubs.collect();
        for name in stubs.values().copied() {
            let header = || Some(of(name)).filter(|header| header.called.count != Count::AsSet);
            if !by_name.contains_key(name)
                && let Some(header) = header()
            {
                by_name.insert(name, header);
            }
        }
        Self { by_name, stubs }
    }

    pub fn get(&self, name: &str) -> Option<&Header> {
        self.by_name.get(name)
    }

    /// The function that the stub at an address hands on to.
    pub fn behind(&self, stub: u64) -> Option<&Header> {
        self.get(self.stubs.get(&stub)?)
    }

    /// Whether nothing says for sure how many arguments that function takes.
    pub fn is_open(&self, stub: u64) -> bool {
        let header = self.behind(stub);
        header.is_some_and(|header| !matches!(header.called.count, Count::Exactly(_)))
    }
}

#[cfg(test)]
impl<'a> Library<'a> {
    /// One with these stubs, each of what has this name.
    pub fn with(stubs: &[(u64, &'a str)]) -> Self {
        let named = stubs.iter().map(|(_, name)| (*name, Header::of(name)));
        Self {
            by_name: named.collect(),
            stubs: stubs.iter().copied().collect(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_header_says_how_a_function_is_called() {
        let Header { called, texts, .. } = Header::of("strncmp");
        assert_eq!(called.name.as_deref(), Some("strncmp"));
        assert_eq!(
            (called.count, called.gives),
            (Count::Exactly(3), Gives::One)
        );
        assert_eq!(texts, [true, true, false]);
        let count = |name| Header::of(name).called.count;
        assert_eq!(count("open"), Count::AtLeast(2));
        let formatted = Count::Formatted {
            fixed: 2,
            format: 1,
        };
        assert_eq!(count("fprintf"), formatted);
        for name in ["free", "_ZdlPvm"] {
            assert_eq!(Header::of(name).called.gives, Gives::Nothing);
        }
        assert_eq!(Header::of("ldiv").called.gives, Gives::Pair);
        assert!(!Header::of("abort").returns && Header::of("free").returns);
    }

    #[test]
    fn a_stub_is_open_if_no_header_has_all_arguments() {
        let stubs = [(0, "free"), (1, "open"), (2, "printf"), (3, "_ZNSolsEi")];
        let library = Library::with(&stubs);
        let is_open = [0, 1, 2, 3, 4].map(|stub| library.is_open(stub));
        assert_eq!(is_open, [false, true, true, true, false]);
    }

    #[test]
    fn a_header_says_how_wide_everything_is() {
        let Signature {
            widths,
            widened,
            gives_signed,
            ..
        } = Header::of("strncmp").signature;
        assert_eq!(widths, [(0, 8), (1, 8), (2, 8)]);
        assert!(gives_signed);
        assert_eq!(widened, Some((4, IntSExt)));
        let ldexp = Header::of("ldexpf");
        assert_eq!(ldexp.called.reals, [(0, 4)]);
        assert_eq!(ldexp.called.real_result, Some(4));
        assert_eq!(ldexp.signature.widths, [(1, 4)]);
        assert_eq!(ldexp.signature.widened, None);
        assert_eq!(Header::of("getuid").signature.widened, Some((4, IntZExt)));
    }

    #[test]
    fn nothing_counts_above_a_result_where_the_processor_clears_that() {
        let widened = |name, language| Header::of(name).in_language(language).signature.widened;
        let languages = [
            "x86:LE:64:default",
            "AARCH64:LE:64:v8A",
            "RISCV:LE:64:default",
        ];
        let ways = languages.map(|language| widened("strcmp", language).unwrap().1);
        assert_eq!(ways, [IntZExt, IntZExt, IntSExt]);
        assert_eq!(widened("free", languages[0]), None);
    }

    #[test]
    fn what_destroys_an_object_gives_nothing() {
        let gives = |name, language| Header::of(name).in_language(language).called.gives;
        let [x86, arm] = ["x86:LE:64:default", "AARCH64:LE:64:AppleSilicon"];
        assert_eq!(gives("_ZNSt6localeD1Ev", x86), Gives::Nothing);
        assert_eq!(gives("_ZNSt6localeD1Ev", arm), Gives::Unknown);
        assert_eq!(gives("_ZNSt6locale7classicEv", x86), Gives::Unknown);
    }

    #[test]
    fn a_name_nobody_knows_says_nothing_else() {
        // The second takes a number that goes in no usual register.
        for name in ["frobnicate", "lroundl"] {
            let Header {
                called,
                signature,
                texts,
                returns,
            } = Header::of(name);
            assert_eq!(called.name.as_deref(), Some(name));
            assert_eq!((called.count, called.gives), (Count::AsSet, Gives::Unknown));
            assert_eq!(
                (signature, texts, returns),
                (Signature::default(), vec![], true)
            );
        }
    }
}

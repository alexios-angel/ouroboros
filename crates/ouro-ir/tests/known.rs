//! The passes that ask what is known of the program, on functions of the test
//! corpus and of the little programs of the unit tests.
//!
//! `known.txt` holds functions as a pass is given them, with what it is told
//! of the program, and what is left of each, which is what the Python that did
//! this work before left. They are few, chosen so that all that the passes do
//! there is done in one of these. With `OURO_RECORD=1` set, what comes out is
//! written there: for a change that is meant to change it.

use std::collections::BTreeMap;
use std::fmt::Write as _;

use ouro_core::Opcode::{IntSExt, IntZExt};
use ouro_ir::objects::{Facts, Objects, Reference, Segment, Symbol};
use ouro_ir::{Context, Conventions, Function, Known, Place, Referred, Second, Signature};
use serde::{Deserialize, Serialize};

/// What a pass was told as the record was made. It may ask nothing else, but
/// what a function takes and gives: of one that is not there nothing is known.
#[derive(Serialize, Deserialize, Default)]
#[serde(default)]
pub(crate) struct Answers {
    pub(crate) function_at: BTreeMap<u64, Option<String>>,
    pub(crate) function_named: BTreeMap<String, Option<u64>>,
    pub(crate) gives_nothing: BTreeMap<u64, bool>,
    pub(crate) is_result_read: BTreeMap<u64, bool>,
    pub(crate) is_only_called: BTreeMap<u64, bool>,
    pub(crate) text_at: BTreeMap<u64, Option<String>>,
    pub(crate) is_held: BTreeMap<u64, bool>,
    /// What the function refers to, and the pages it makes.
    pub(crate) data: Vec<(u64, bool)>,
    pub(crate) pages: Vec<u64>,
    pub(crate) signature_of: BTreeMap<String, Option<Callee>>,
    pub(crate) takes_text: BTreeMap<String, BTreeMap<usize, bool>>,
    pub(crate) memory: Memory,
}

/// The memory of the program, as far as the function has to do with it.
#[derive(Serialize, Deserialize, Default)]
#[serde(default)]
pub(crate) struct Memory {
    /// Where each piece starts and stops, whether it may be written to, and
    /// whether it may be run.
    pub(crate) segments: Vec<(u64, u64, bool, bool)>,
    /// What bytes are where, each of them a letter. The others are zeros.
    pub(crate) bytes: Vec<(u64, String)>,
    /// The address of each symbol, its size, whether it is a function's, and
    /// its name.
    pub(crate) symbols: Vec<(u64, u64, bool, String)>,
    pub(crate) functions: Vec<u64>,
    /// What code refers to, whether it takes the address, and whether it reads
    /// or writes there.
    pub(crate) references: Vec<(u64, bool, bool)>,
    pub(crate) has_pages: bool,
    pub(crate) is_in_one_piece: bool,
    pub(crate) moves: bool,
}

impl Memory {
    /// The bytes of one piece, up to the last that the record has.
    fn filled(&self, (start, stop, ..): (u64, u64, bool, bool)) -> Vec<u8> {
        let mut filled = Vec::new();
        for (address, letters) in &self.bytes {
            if (start..stop).contains(address) {
                filled.resize(usize::try_from(address - start).unwrap(), 0);
                filled.extend(letters.chars().map(|one| u8::try_from(one).unwrap()));
            }
        }
        filled
    }

    fn laid_out<T>(&self, then: impl FnOnce(Objects<'_>) -> T) -> T {
        let filled: Vec<_> = self.segments.iter().map(|one| self.filled(*one)).collect();
        let segments = self
            .segments
            .iter()
            .zip(&filled)
            .map(|(one, bytes)| Segment {
                start: one.0,
                stop: one.1,
                is_writable: one.2,
                is_executable: one.3,
                bytes,
            });
        let symbols = self.symbols.iter().map(|one| Symbol {
            address: one.0,
            size: one.1,
            is_function: one.2,
            name: &one.3,
        });
        let references = self.references.iter().map(|one| Reference {
            address: one.0,
            is_taken: one.1,
            is_reached: one.2,
            written: 0,
        });
        then(Objects::new(Facts {
            segments: &segments.collect::<Vec<_>>(),
            symbols: &symbols.collect::<Vec<_>>(),
            functions: &self.functions,
            references: &references.collect::<Vec<_>>(),
            has_pages: self.has_pages,
            is_in_one_piece: self.is_in_one_piece,
            moves: self.moves,
        }))
    }
}

/// What is known of a function that is called: the bytes that are used of its
/// parameters and of its result, and whether that is widened as a signed
/// number is.
#[derive(Serialize, Deserialize, Default)]
#[serde(default)]
pub(crate) struct Callee {
    pub(crate) reals: Vec<(u32, u32)>,
    pub(crate) widths: Vec<(u32, u32)>,
    pub(crate) real_result: Option<u32>,
    pub(crate) widened: Option<(u32, bool)>,
}

impl Callee {
    fn signature(&self) -> Signature {
        let way = |is_signed| if is_signed { IntSExt } else { IntZExt };
        Signature {
            reals: self.reals.clone(),
            widths: self.widths.clone(),
            real_result: self.real_result,
            widened: self
                .widened
                .map(|(width, is_signed)| (width, way(is_signed))),
            ..Signature::default()
        }
    }
}

/// The answers, with what is made from them.
struct Told<'a> {
    answers: &'a Answers,
    objects: Objects<'a>,
    signatures: BTreeMap<&'a str, Option<Signature>>,
}

impl Answers {
    /// Have a pass ask.
    fn told<T>(&self, pass: impl FnOnce(&Told<'_>) -> T) -> T {
        let callees = self.signature_of.iter();
        let signatures = callees.map(|(name, callee)| {
            let signature = callee.as_ref().map(Callee::signature);
            (name.as_str(), signature)
        });
        let signatures = signatures.collect();
        self.memory.laid_out(|objects| {
            pass(&Told {
                answers: self,
                objects,
                signatures,
            })
        })
    }
}

impl Known for Told<'_> {
    fn function_at(&self, address: u64) -> Option<&str> {
        self.answers.function_at[&address].as_deref()
    }

    fn function_named(&self, name: &str) -> Option<u64> {
        self.answers.function_named[name]
    }

    fn gives_nothing(&self, entry: u64) -> bool {
        self.answers.gives_nothing[&entry]
    }

    fn is_result_read(&self, entry: u64) -> bool {
        self.answers.is_result_read[&entry]
    }

    fn is_only_called(&self, entry: u64) -> bool {
        self.answers.is_only_called[&entry]
    }

    fn objects(&self) -> &Objects<'_> {
        &self.objects
    }

    fn text_at(&self, address: u64) -> Option<&str> {
        self.answers.text_at[&address].as_deref()
    }

    fn is_held(&self, address: u64) -> bool {
        self.answers.is_held[&address]
    }

    fn referred_by(&self, _: u64) -> Referred<'_> {
        Referred {
            data: &self.answers.data,
            pages: &self.answers.pages,
        }
    }

    fn signature_of(&self, name: &str) -> Option<&Signature> {
        self.signatures.get(name)?.as_ref()
    }

    fn takes_text(&self, name: &str, index: usize) -> bool {
        self.answers.takes_text[name][&index]
    }
}

/// A place, by its space, its offset and its size.
type Bytes = (u32, u64, u32);

fn place((space, offset, size): Bytes) -> Place {
    Place {
        space,
        offset,
        size,
    }
}

/// What is known of a function besides its operations.
#[derive(Serialize, Deserialize, Default)]
#[serde(default)]
pub(crate) struct About {
    pub(crate) spaces: Vec<String>,
    pub(crate) entry: u64,
    pub(crate) params: u32,
    pub(crate) returns: bool,
    pub(crate) gives_signed: bool,
    pub(crate) real_result: Option<u32>,
    pub(crate) reals: Vec<(u32, u32)>,
    /// Whether the second register of a result is one too.
    pub(crate) gives_pair: bool,
    /// Where the parameters come in, and what else could be one.
    pub(crate) registers: Vec<Bytes>,
    /// Where the calling convention has whole numbers.
    pub(crate) integers: Vec<Bytes>,
    pub(crate) integer_result: Option<Bytes>,
    pub(crate) answers: Answers,
}

impl About {
    fn signature(&self) -> Signature {
        Signature {
            params: self.params,
            returns: self.returns,
            gives_signed: self.gives_signed,
            real_result: self.real_result,
            reals: self.reals.clone(),
            second: if self.gives_pair {
                Second::Pair
            } else {
                Second::Unsaid
            },
            registers: self.registers.iter().copied().map(place).collect(),
            ..Signature::default()
        }
    }

    fn conventions(&self) -> Conventions {
        Conventions {
            integers: self.integers.iter().copied().map(place).collect(),
            integer_result: self.integer_result.map(place),
            // Nothing here asks for the rest.
            bigendian: false,
            memory_bigendian: false,
            register: None,
            unique: None,
            ranks: vec![],
            arguments: vec![],
            results: vec![],
            unaffected: vec![],
            pointer: place((0, 0, 8)),
            extra_pop: 0,
            reals: vec![],
            by_place: false,
            stack: None,
            guards: vec![],
            writes: vec![],
            entered: vec![],
        }
    }

    /// What `pass` leaves of the function `text` is: what it takes and gives,
    /// what the pass says besides, and the function.
    pub(crate) fn after(&self, pass: &str, text: &str) -> String {
        let spaces: Vec<_> = self.spaces.iter().map(|name| (**name).into()).collect();
        let mut function = Function::from_text(text, &spaces).expect("it is a function");
        let mut signature = self.signature();
        let said = self.answers.told(|known| {
            let context = Context {
                known,
                conventions: &self.conventions(),
                entry: self.entry,
            };
            match pass {
                "unread" => function.forget_unread(&mut signature).map(|()| vec![]),
                "results" => function.forget_leftover_result(&context, &mut signature),
                "types" => function
                    .name_addresses(&context, &mut signature)
                    .map(|()| vec![]),
                "structures" => function
                    .recover_structures(&context, &mut signature)
                    .map(|()| vec![]),
                _ => panic!("no pass is named {pass}"),
            }
        });
        let said = said.expect("the pass goes on to its end");
        signature.registers.clear();
        let left = function.to_text("f", &spaces);
        format!("{signature:?}\n{said:?}\n{}\n", left.trim_end())
    }
}

/// One function of the record, and what a pass leaves of it now.
struct Case<'a> {
    title: &'a str,
    /// What the pass is given, as the record has it.
    given: &'a str,
    wanted: &'a str,
    made: String,
}

impl<'a> Case<'a> {
    fn read(case: &'a str) -> Self {
        let (title, rest) = case.split_once('\n').expect("it has a title");
        let (given, wanted) = rest.rsplit_once("\n---\n").expect("it has an answer");
        let (about, text) = given.split_once("\n---\n").expect("it has a function");
        let about: About = serde_json::from_str(about).unwrap();
        let (pass, _) = title.split_once(' ').expect("the pass comes first");
        Self {
            title,
            given,
            wanted,
            made: about.after(pass, text),
        }
    }
}

#[test]
fn the_corpus_is_left_as_it_was() {
    let path = concat!(env!("CARGO_MANIFEST_DIR"), "/tests/known.txt");
    let record = std::fs::read_to_string(path).unwrap();
    let cases: Vec<_> = record.split("=== ").skip(1).map(Case::read).collect();
    if std::env::var_os("OURO_RECORD").is_some() {
        let mut again = String::new();
        for Case {
            title, given, made, ..
        } in &cases
        {
            write!(again, "=== {title}\n{given}\n---\n{made}").unwrap();
        }
        return std::fs::write(path, again).unwrap();
    }
    let different = cases.iter().filter(|case| case.made != case.wanted);
    let different: Vec<_> = different
        .map(|case| format!("{}\n{}", case.title, case.made))
        .collect();
    assert!(different.is_empty(), "{}", different.join("\n"));
    let of = |pass: &str| {
        cases
            .iter()
            .filter(|case| case.title.starts_with(pass))
            .count()
    };
    let passes = ["unread ", "results ", "types ", "structures "];
    assert_eq!(passes.map(of), [7, 14, 7, 2]);
}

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

use ouro_ir::{Context, Conventions, Function, Known, Place, Second, Signature};
use serde::{Deserialize, Serialize};

/// What a pass was told as the record was made. It may ask nothing else.
#[derive(Serialize, Deserialize, Default)]
#[serde(default)]
pub(crate) struct Answers {
    pub(crate) function_at: BTreeMap<u64, Option<String>>,
    pub(crate) function_named: BTreeMap<String, Option<u64>>,
    pub(crate) gives_nothing: BTreeMap<u64, bool>,
    pub(crate) is_result_read: BTreeMap<u64, bool>,
    pub(crate) is_only_called: BTreeMap<u64, bool>,
}

impl Known for Answers {
    fn function_at(&self, address: u64) -> Option<&str> {
        self.function_at[&address].as_deref()
    }

    fn function_named(&self, name: &str) -> Option<u64> {
        self.function_named[name]
    }

    fn gives_nothing(&self, entry: u64) -> bool {
        self.gives_nothing[&entry]
    }

    fn is_result_read(&self, entry: u64) -> bool {
        self.is_result_read[&entry]
    }

    fn is_only_called(&self, entry: u64) -> bool {
        self.is_only_called[&entry]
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
            pointer: place((0, 0, 0)),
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
        let context = Context {
            known: &self.answers,
            conventions: &self.conventions(),
            entry: self.entry,
        };
        let said = match pass {
            "unread" => function.forget_unread(&mut signature).map(|()| vec![]),
            "results" => function.forget_leftover_result(&context, &mut signature),
            _ => panic!("no pass is named {pass}"),
        };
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
    assert_eq!([of("unread "), of("results ")], [7, 14]);
}

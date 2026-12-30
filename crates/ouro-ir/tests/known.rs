//! The passes that find what a function takes and gives, on functions of the
//! test corpus and of the little programs of the unit tests.
//!
//! `known.txt` holds functions as a pass is given them, and what is left of
//! each, which is what the Python that did this work before left. They are
//! few, chosen so that all that the pass does there is done in one of these.
//! With `OURO_RECORD=1` set, what comes out is written there: for a change
//! that is meant to change it.

use std::fmt::Write as _;

use ouro_ir::{Function, Place, Second, Signature};
use serde::{Deserialize, Serialize};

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
    pub(crate) params: u32,
    pub(crate) returns: bool,
    pub(crate) gives_signed: bool,
    pub(crate) real_result: Option<u32>,
    pub(crate) reals: Vec<(u32, u32)>,
    /// Whether the second register of a result is one too.
    pub(crate) gives_pair: bool,
    /// Where the parameters come in, and what else could be one.
    pub(crate) registers: Vec<Bytes>,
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
        }
    }

    /// What `pass` leaves of the function `text` is: what it takes and gives,
    /// and the function.
    pub(crate) fn after(&self, pass: &str, text: &str) -> String {
        let spaces: Vec<_> = self.spaces.iter().map(|name| (**name).into()).collect();
        let mut function = Function::from_text(text, &spaces).expect("it is a function");
        let mut signature = self.signature();
        let done = match pass {
            "unread" => function.forget_unread(&mut signature),
            _ => panic!("no pass is named {pass}"),
        };
        done.expect("the pass goes on to its end");
        signature.registers.clear();
        let left = function.to_text("f", &spaces);
        format!("{signature:?}\n{}\n", left.trim_end())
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
    assert_eq!(cases.len(), 7);
}

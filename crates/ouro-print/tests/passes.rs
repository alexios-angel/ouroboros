//! Each pass over the tree, on a few functions of the test corpus.
//!
//! `passes/<pass>.txt` holds the tree of each function before the pass, how
//! that reads as C, and how it reads after the pass, which is what the Python
//! pass of that name made of it. With `OURO_RECORD=1` set, what comes out now
//! is written there: for a change that is meant to change it.

use std::collections::BTreeMap;
use std::fmt::Write as _;

use ouro_print::{Language, Names, fitting, write_function};
use ouro_tree::{Tree, passes};

/// What is known of the program around a function.
#[derive(serde::Deserialize)]
struct Around {
    names: BTreeMap<u64, String>,
}

impl Around {
    fn named(&self, address: u64, out: &mut String) {
        out.push_str(&fitting(&self.names[&address], Language::C));
    }
}

impl Names for Around {
    fn function(&self, address: u64, out: &mut String) {
        self.named(address, out);
    }

    fn global(&self, address: u64, out: &mut String) {
        self.named(address, out);
    }
}

/// One function of a record.
struct Case<'a> {
    title: &'a str,
    around: Around,
    tree: Tree,
    /// All of it but the C after the pass.
    given: &'a str,
    before: &'a str,
    after: &'a str,
}

impl<'a> Case<'a> {
    fn read(case: &'a str) -> Self {
        let (given, after) = case.split_once("\n--- after\n").expect("it has C after");
        let (head, before) = given.split_once("\n--- before\n").expect("it has C before");
        let mut lines = head.split('\n');
        let mut line = || lines.next().expect("it has a title, a program and a tree");
        Self {
            title: line(),
            around: serde_json::from_str(line()).unwrap(),
            tree: serde_json::from_str(line()).unwrap(),
            given,
            before,
            after: after.trim_end(),
        }
    }

    /// The tree as C.
    fn written(&self) -> String {
        let name = self.title.split(' ').next_back().unwrap_or_default();
        let name = fitting(name, Language::C);
        let mut out = String::new();
        write_function(&self.tree, &name, &self.around, Language::C, &mut out);
        out.trim_end().to_owned()
    }
}

/// Run a pass over each function of its record, and compare the C.
fn check(pass: &str, run: impl Fn(&mut Tree, &Around)) {
    let path = format!("{}/tests/passes/{pass}.txt", env!("CARGO_MANIFEST_DIR"));
    let record = std::fs::read_to_string(&path).unwrap();
    let is_recording = std::env::var_os("OURO_RECORD").is_some();
    let mut again = String::new();
    for case in record.split("=== ").skip(1) {
        let mut case = Case::read(case);
        assert_eq!(
            case.written(),
            case.before,
            "{} before the pass",
            case.title
        );
        run(&mut case.tree, &case.around);
        let made = case.written();
        assert!(is_recording || made == case.after, "{}\n{made}", case.title);
        write!(again, "=== {}\n--- after\n{made}\n", case.given).unwrap();
    }
    if is_recording {
        std::fs::write(path, again).unwrap();
    }
}

#[test]
fn narrow() {
    check("narrow", |tree, _| passes::narrow(tree));
}

//! Each pass over the tree, on a few functions of the test corpus.
//!
//! `passes/<pass>.txt` holds the tree of each function before the pass, how
//! that reads as C, and how it reads after the pass, which is what the Python
//! pass of that name made of it. With `OURO_RECORD=1` set, what comes out now
//! is written there: for a change that is meant to change it.

mod around;
mod run;

use std::fmt::Write as _;

use around::Around;
use ouro_print::{Language, fitting, write_function};
use ouro_tree::{Callee, Expr, ExprKind, StmtKind, Tree, Ty, passes};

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

/// Passes that are to change what a function calls or gives to that.
const CHANGE_CALLS: [&str; 2] = ["c_convert", "c_library"];

/// Run a pass over each function of its record, compare the C, and see whether
/// the function still does what it did.
fn check(pass: &str, change: impl Fn(&mut Tree, &Around)) {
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
        let before = run::all_set(&case.tree);
        change(&mut case.tree, &case.around);
        let made = case.written();
        if !CHANGE_CALLS.contains(&pass) {
            let mut after = before.clone();
            change(&mut after, &case.around);
            let difference = run::difference(&before, &after, &case.around);
            assert_eq!(difference, None, "{}", case.title);
        }
        assert!(is_recording || made == case.after, "{}\n{made}", case.title);
        write!(again, "=== {}\n--- after\n{made}\n", case.given).unwrap();
    }
    if is_recording {
        std::fs::write(path, again).unwrap();
    }
}

/// A tree broken in one place, for each place: with another number, or with the
/// opposite of a comparison.
fn broken(tree: &Tree) -> Vec<Tree> {
    let exprs = tree.all_exprs().into_iter();
    let broken = exprs.filter_map(|expr| {
        let kind = match tree[expr].kind {
            ExprKind::Const(number) => ExprKind::Const(number ^ 1),
            ExprKind::Binary(op, one, two) => ExprKind::Binary(op.opposite()?, one, two),
            _ => return None,
        };
        let mut broken = tree.clone();
        broken[expr].kind = kind;
        Some(broken)
    });
    broken.collect()
}

/// What the runs are worth: they notice more than two breaks of three. They
/// miss one where no run gets to, a bound that is one off when no run has the
/// number between, and a value that nobody sees later.
#[test]
fn most_breaks_are_noticed() {
    let cases = include_str!("passes/loops.txt").split("=== ").skip(1);
    let (mut noticed, mut all) = (0, 0);
    for case in cases {
        let case = Case::read(case);
        let tree = run::all_set(&case.tree);
        let broken = broken(&tree);
        let found = broken
            .iter()
            .map(|each| run::difference(&tree, each, &case.around));
        noticed += found.flatten().count();
        all += broken.len();
    }
    assert!(noticed * 3 > all * 2, "{noticed} of {all}");
}

/// Each of its functions whose title is a sentence is there for one rule.
#[test]
fn copies() {
    check("copies", |tree, around| {
        passes::copies(tree, around.entry);
    });
}

#[test]
fn pointers() {
    check("pointers", |tree, _| passes::pointers(tree));
}

#[test]
fn coalesce() {
    check("coalesce", |tree, _| passes::coalesce(tree));
}

/// Each of its functions with a name in words is there for one rule. The last has
/// a jump back, of which the Python knows less.
#[test]
fn loops() {
    check("loops", |tree, _| passes::loops(tree));
}

#[test]
fn returns() {
    check("returns", |tree, around| passes::returns(tree, around));
}

#[test]
fn narrow() {
    check("narrow", |tree, _| passes::narrow(tree));
}

#[test]
fn c_library() {
    check("c_library", |tree, around| passes::c_library(tree, around));
}

#[test]
fn operators() {
    check("operators", |tree, _| passes::operators(tree));
}

#[test]
fn c_casts() {
    check("c_casts", |tree, around| passes::c_casts(tree, around));
}

#[test]
fn c_negatives() {
    check("c_negatives", |tree, _| passes::c_negatives(tree));
}

#[test]
fn c_convert() {
    check("c_convert", |tree, around| {
        passes::c_convert(tree, around.entry, around, around.language());
    });
}

/// What the pass leaves of a call that gives and takes these, where a number of
/// 32 bits is read of it. Without a name, the program's own `sqrt` is called.
fn after_c_library(callee: &str, gives: Ty, takes: &[(u64, Ty)]) -> Expr {
    let around = r#"{"names": {"16": "sqrt"}, "library": [], "word": 8, "os": "linux"}"#;
    let around: Around = serde_json::from_str(around).unwrap();
    let mut tree = Tree::default();
    let given = takes.iter().map(|(number, ty)| tree.number(*number, *ty));
    let given: Vec<_> = given.collect();
    let callee = match callee {
        "" => Callee::Function(16),
        name => Callee::Named(tree.texts.add(name)),
    };
    let call = tree.call(callee, &given, true, gives);
    let read = tree.cast(Ty::unsigned(32), call);
    let stmt = tree.stmt(StmtKind::Expr(read));
    let body = tree.block();
    tree[body].push(stmt);
    tree.body = Some(body);
    passes::c_library(&mut tree, &around);
    tree[call]
}

/// C has one text for a call of `sqrt` and for the processor's own.
#[test]
fn a_square_root_is_the_same_called_or_worked_out() {
    const WIDE: Ty = Ty::real(64);
    const SMALL: Ty = Ty::real(32);
    let is_called = |callee, gives, takes: &[Ty]| {
        let given: Vec<_> = takes.iter().map(|ty| (0, *ty)).collect();
        let left = after_c_library(callee, gives, &given);
        matches!(left.kind, ExprKind::Call(_))
    };
    assert!(!is_called("sqrt", WIDE, &[WIDE]) && !is_called("sqrtf", SMALL, &[SMALL]));
    assert!(is_called("sqrt", SMALL, &[SMALL]) && is_called("sqrtf", WIDE, &[WIDE]));
    assert!(is_called("sqrt", WIDE, &[]) && is_called("sqrt", WIDE, &[WIDE, WIDE]));
    assert!(is_called("sqrt", Ty::BYTE, &[WIDE]) && is_called("sin", WIDE, &[WIDE]));
    assert!(is_called("", WIDE, &[WIDE]), "the program has its own");
}

#[test]
fn what_atoi_gives_is_an_int() {
    let word = Ty::unsigned(64);
    let given = [(4096, word), (0, word), (10, Ty::INT)];
    let left = after_c_library("strtol", Ty::int(64, true), &given);
    assert_eq!(left.ty, Ty::INT);
}

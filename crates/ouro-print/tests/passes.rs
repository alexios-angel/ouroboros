//! Each pass over the tree, on a few functions of the test corpus.
//!
//! `passes/<pass>.txt` holds the tree of each function before the pass, how
//! that reads as C, and how it reads after the pass, which is what the Python
//! pass of that name made of it. Only `pointers` is meant to do more than that
//! one, and its record is of its own making. With `OURO_RECORD=1` set, what
//! comes out now is written there: for a change that is meant to change it.

mod around;
mod run;

use std::fmt::Write as _;

use around::Around;
use ouro_print::{Language, Printer, fitting};
use ouro_tree::{
    Callee, Expr, ExprId, ExprKind, Operator, StmtKind, Tree, Ty, VarId, VarName, passes,
};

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
        let printer = Printer {
            tree: &self.tree,
            names: &self.around,
            language: Language::C,
        };
        printer.write(&name, &mut out);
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
        let (before, other) = (run::all_set(&case.tree), jumbled(&case.tree));
        change(&mut case.tree, &case.around);
        let made = case.written();
        case.tree = other;
        change(&mut case.tree, &case.around);
        assert_eq!(case.written(), made, "{} in another order", case.title);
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

/// The same function with its expressions in another order, each part made after
/// what holds it, and each once more where it is no part of the function. Passes
/// leave such things behind, and what the next one does must not depend on them.
fn jumbled(tree: &Tree) -> Tree {
    let mut tree = tree.clone();
    let stmts = tree.all_stmts().into_iter();
    let mut waiting: Vec<_> = stmts.flat_map(|stmt| tree.exprs_of(stmt)).collect();
    while let Some(expr) = waiting.pop() {
        // One that keeps its parts may share them with what stood in its place.
        if !expr.index().is_multiple_of(3) {
            make_parts_again(&mut tree, expr);
        }
        waiting.extend(tree.parts(expr));
    }
    for expr in tree.all_exprs() {
        let Expr { kind, ty } = tree[expr];
        tree.expr(kind, ty);
    }
    tree
}

/// Put a new expression in the place of each part of one, but for those in lists.
fn make_parts_again(tree: &mut Tree, expr: ExprId) {
    let mut kind = tree[expr].kind;
    let parts: [Option<&mut ExprId>; 3] = match &mut kind {
        ExprKind::Read(one)
        | ExprKind::Address(one)
        | ExprKind::Unary(_, one)
        | ExprKind::Cast(one)
        | ExprKind::Implied(one)
        | ExprKind::Step { place: one, .. }
        | ExprKind::Deref(one)
        | ExprKind::Member(one, _) => [Some(one), None, None],
        ExprKind::Binary(_, one, two)
        | ExprKind::Element(one, two)
        | ExprKind::Assign(_, one, two) => [Some(one), Some(two), None],
        ExprKind::Choose(one, two, three) => [Some(one), Some(two), Some(three)],
        _ => return,
    };
    for part in parts.into_iter().flatten() {
        let Expr { kind, ty } = tree[*part];
        *part = tree.expr(kind, ty);
    }
    tree[expr].kind = kind;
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

/// `first; return number;`, with a variable that nothing has set.
fn giving(number: u64, first: impl Fn(&mut Tree, VarId) -> StmtKind) -> Tree {
    let mut tree = Tree::default();
    let name = VarName::Known(tree.texts.add("x"));
    let x = tree.declare(name, Ty::INT);
    let first = first(&mut tree, x);
    let number = tree.number(number, Ty::INT);
    let stmts = [first, StmtKind::Return(Some(number))].map(|kind| tree.stmt(kind));
    let body = tree.block();
    tree[body].extend(stmts);
    tree.body = Some(body);
    tree
}

/// Whether a run tells two functions apart that know no other.
fn are_told_apart(one: &Tree, two: &Tree) -> bool {
    let around = r#"{"names": {}, "library": [], "word": 8, "os": "linux"}"#;
    let around: Around = serde_json::from_str(around).unwrap();
    run::difference(one, two, &around).is_some()
}

/// Whether the runs go on past a statement, to what the function gives.
fn is_passed(first: impl Fn(&mut Tree, VarId) -> StmtKind) -> bool {
    are_told_apart(&giving(7, &first), &giving(8, &first))
}

/// `if (x) { x = 1; }`, or `if (x) { f(); }`.
fn asking(tree: &mut Tree, x: VarId, calls: bool) -> StmtKind {
    let does = if calls {
        let callee = Callee::Named(tree.texts.add("f"));
        tree.call(callee, &[], false, Ty::INT)
    } else {
        let (place, one) = (tree.var(x), tree.number(1, Ty::INT));
        tree.assign(place, one)
    };
    let does = tree.stmt(StmtKind::Expr(does));
    let (then, other) = (tree.block(), tree.block());
    tree[then].push(does);
    StmtKind::If(tree.read_var(x), then, other)
}

/// Nobody knows which way an `if` goes that asks for a variable nothing has set.
/// A run goes on after it, unless others can tell the ways apart.
#[test]
fn a_run_goes_on_after_a_test_that_nobody_knows() {
    assert!(is_passed(|tree, x| asking(tree, x, false)));
    assert!(!is_passed(|tree, x| asking(tree, x, true)));
}

/// `if (x) { return 7; }`
fn leaving(tree: &mut Tree, x: VarId) -> StmtKind {
    let seven = tree.number(7, Ty::INT);
    let gives = tree.stmt(StmtKind::Return(Some(seven)));
    let (then, other) = (tree.block(), tree.block());
    tree[then].push(gives);
    StmtKind::If(tree.read_var(x), then, other)
}

/// Where one way of such an `if` leaves, what the function gives is known if
/// both ways give that.
#[test]
fn a_run_takes_both_ways_where_one_leaves() {
    let plain = |number| giving(number, |tree, x| asking(tree, x, false));
    assert!(!are_told_apart(&plain(7), &giving(7, leaving)));
    assert!(are_told_apart(&plain(8), &giving(8, leaving)));
}

/// To divide by what nobody knows may end the run.
#[test]
fn a_run_may_end_at_a_division_by_an_unknown_number() {
    let divided = |tree: &mut Tree, by| {
        let one = tree.number(1, Ty::INT);
        StmtKind::Expr(tree.binary(Operator::Div, one, by, Ty::INT))
    };
    assert!(is_passed(|tree, _| {
        let two = tree.number(2, Ty::INT);
        divided(tree, two)
    }));
    assert!(!is_passed(|tree, x| {
        let unknown = tree.read_var(x);
        divided(tree, unknown)
    }));
}

/// `DAT = value;`
fn setting(value: impl Fn(&mut Tree) -> ExprId) -> Tree {
    giving(7, |tree, _| {
        let place = tree.expr(ExprKind::Global(256), Ty::unsigned(32));
        let value = value(tree);
        StmtKind::Expr(tree.assign(place, value))
    })
}

/// `DAT = DAT;` does nothing that others can tell.
#[test]
fn a_run_tells_no_place_that_is_set_to_what_it_holds() {
    let nothing = giving(7, |tree, x| StmtKind::Expr(tree.read_var(x)));
    let same = setting(|tree| {
        let place = tree.expr(ExprKind::Global(256), Ty::unsigned(32));
        tree.read(place)
    });
    assert!(!are_told_apart(&same, &nothing));
    let other = setting(|tree| tree.number(5, Ty::unsigned(32)));
    assert!(are_told_apart(&other, &nothing));
}

/// `DAT = 1 ? (int8_t)-1 : 0u;` sets it to 0xffffffff.
#[test]
fn a_choice_gives_a_value_of_its_own_type() {
    let wide = Ty::unsigned(32);
    let chosen = setting(|tree| {
        let sides = [(1, Ty::BOOL), (0xff, Ty::int(8, true)), (0, wide)];
        let [test, one, two] = sides.map(|(number, ty)| tree.number(number, ty));
        tree.expr(ExprKind::Choose(test, one, two), wide)
    });
    let number = setting(|tree| tree.number(0xffff_ffff, wide));
    assert!(!are_told_apart(&chosen, &number));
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
    check("pointers", |tree, around| {
        passes::pointers(tree, around.entry, around);
    });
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

/// Each of its functions with a name in words is there for one rule.
#[test]
fn branches() {
    check("branches", |tree, around| passes::branches(tree, around));
}

/// Each of its functions with a name in words is there for one rule.
#[test]
fn guards() {
    check("guards", |tree, around| passes::guards(tree, around));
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

//! Functions made at random, run block by block and run as the statements they
//! are raised to: both have to do the same, in the same order.
//!
//! Each block asks one question, with its own number and what it was handed,
//! and goes on where the answer says. Some ask nothing, or go by what was
//! answered before the first block, so that several end with the same test.
//! Most of these functions are such as no compiler makes, with loops that are
//! entered in several places.

mod random;

use std::fmt::Write as _;
use std::ops::Range;

use ouro_ir::{Function, Place, Signature};
use ouro_print::{Language, Names, Printer};
use ouro_tree::{
    Arm, Around, BlockId, CallId, Called, ExprId, ExprKind, Label, Operator, Prefix, StmtId,
    StmtKind, SwitchId, Tree, VarId, Widths,
};
use random::{Random, least_wrong};

/// The number that the question before the first block is asked with.
const BEFORE: u64 = 99;

/// What a variable holds before it is set: no answer, and not 0.
const UNSET: u64 = 77;

/// How many questions a run asks before it is cut off: a loop may go round
/// for good.
const ENOUGH: usize = 60;

/// The questions a run asked, each with the block and what that was handed.
struct Asked {
    questions: Vec<(u64, u64)>,
    random: Random,
}

impl Asked {
    const fn new(seed: u64) -> Self {
        Self {
            questions: Vec::new(),
            random: Random(seed),
        }
    }

    /// The answer to a question. None once enough were asked.
    fn ask(&mut self, block: u64, handed: u64) -> Option<u64> {
        self.questions.push((block, handed));
        (!self.is_enough()).then(|| self.random.below(4))
    }

    const fn is_enough(&self) -> bool {
        self.questions.len() >= ENOUGH
    }
}

/// What a block hands on.
#[derive(Clone, Copy)]
enum Hands {
    Answer,
    Handed,
    Zero,
}

/// A way on to another block.
#[derive(Clone, Copy)]
struct Way {
    to: usize,
    hands: Hands,
}

/// What an `if` goes by, besides whether the answer of its block is 0:
/// whether that of the first question is, or is not.
#[derive(Clone, Copy, PartialEq)]
enum Before {
    IsZero,
    IsNot,
}

/// How a block goes on: out of the function with no way, by an `if` or by a
/// `switch`, whose first way is for every answer that has none.
struct Block {
    ways: Vec<Way>,
    is_switch: bool,
    before: Option<Before>,
    /// Whether it asks a question of its own.
    asks: bool,
}

impl Block {
    /// `onto` are the blocks it may lead to.
    fn random(random: &mut Random, onto: Range<usize>) -> Self {
        let ways = [0, 1, 1, 2, 2, 2, 2, 2, 3, 4][random.place(10)];
        let ways = if onto.is_empty() { 0 } else { ways };
        let is_switch = ways > 2 || random.below(6) == 0;
        let goes_by = [Some(Before::IsZero), Some(Before::IsNot), None][random.place(3)];
        let before = goes_by.filter(|_| ways == 2 && !is_switch);
        // One that goes by an answer of its own has to ask for it.
        let asks = (before.is_none() && ways > 1) || random.below(3) > 0;
        let handed = if asks { Hands::Answer } else { Hands::Handed };
        let way = |_| Way {
            to: onto.start + random.place(onto.len()),
            hands: [handed, Hands::Handed, Hands::Zero][random.place(3)],
        };
        Self {
            ways: (0..ways).map(way).collect(),
            is_switch,
            before,
            asks,
        }
    }

    /// Have it end much as another block does, with its ways the same way round
    /// or not.
    fn take_after(&mut self, other: &Self, random: &mut Random) {
        let turned = random.place(2);
        for (side, way) in self.ways.iter_mut().enumerate() {
            let Way { to, hands } = other.ways[side ^ turned];
            way.to = to;
            let is_answer = matches!(hands, Hands::Answer);
            if random.below(4) > 0 && (self.asks || !is_answer) {
                way.hands = hands;
            }
        }
        if random.below(4) > 0 {
            let is_zero = (other.before == Some(Before::IsZero)) == (turned == 0);
            self.before = Some([Before::IsNot, Before::IsZero][usize::from(is_zero)]);
        }
    }

    fn way(&self, answer: u64, first: u64) -> Option<&Way> {
        if let Some(before) = self.before {
            let holds = (first == 0) == (before == Before::IsZero);
            return self.ways.get(usize::from(!holds));
        }
        let answer = usize::try_from(answer).unwrap();
        let number = if self.is_switch || answer == 0 {
            answer
        } else {
            1
        };
        self.ways.get(number).or(self.ways.first())
    }
}

/// Up to nine blocks. Of those that go by the first question, some lead to
/// where another one does, as copies of one test do. Half of the functions
/// have no way back.
fn random_blocks(random: &mut Random) -> Vec<Block> {
    let count = 1 + random.place(9);
    let first = if random.below(2) == 0 { count } else { 0 };
    let blocks = (1..=count).map(|next| Block::random(random, next.min(first)..count));
    let mut blocks: Vec<_> = blocks.collect();
    let goes_by = |at: &usize| blocks[*at].before.is_some();
    let alike: Vec<_> = (0..count).filter(goes_by).collect();
    for pair in alike.windows(2).rev() {
        let (first, second) = blocks.split_at_mut(pair[1]);
        first[pair[0]].take_after(&second[0], random);
    }
    blocks
}

/// How the operation at the end of a block is written: its name, what goes by
/// the answer, its other attribute, and the type of that answer.
fn ending(at: usize, block: &Block) -> (&'static str, String, String, &'static str) {
    let ones = vec!["1"; block.ways.len()].join(", ");
    if block.is_switch && block.ways.len() > 1 {
        let numbers: Vec<_> = (1..block.ways.len()).map(|at| at.to_string()).collect();
        let segments = format!(
            "case_operand_segments = array<i32: {ones}>, case_values = array<i64: {}>",
            numbers.join(", ")
        );
        ("cf.switch", format!("%r{at}"), segments, "i32")
    } else {
        let segments = format!("operandSegmentSizes = array<i32: 1, {ones}>");
        ("cf.cond_br", format!("%b{at}"), segments, "i1")
    }
}

/// A question in the text form of a function, whose answer is `%r` and `name`.
fn write_question(name: &str, number: u64, handed: &str, out: &mut String) {
    write!(
        out,
        r#"  %k{name} = "pcode.const"() <{{value = {number} : i32}}> : () -> i32
  %r{name} = "high.call"(%k{name}, {handed}) <{{callee = "ask"}}> : (i32, i32) -> i32
"#
    )
    .unwrap();
}

/// A block in the text form of a function.
fn write_block(at: usize, block: &Block, out: &mut String) {
    writeln!(out, "^bb{at}(%x{at}: i32):").unwrap();
    if block.asks {
        write_question(&at.to_string(), at as u64, &format!("%x{at}"), out);
    }
    let (asked, compares) = match block.before {
        None => (format!("%r{at}"), "equal"),
        Some(Before::IsZero) => ("%rf".into(), "equal"),
        Some(Before::IsNot) => ("%rf".into(), "notequal"),
    };
    if ending(at, block).0 == "cf.cond_br" && block.ways.len() == 2 {
        write!(
            out,
            r#"  %c{at} = "pcode.int_{compares}"({asked}, %zero) : (i32, i32) -> i8
  %b{at} = "pcode.bool"(%c{at}) : (i8) -> i1
"#
        )
        .unwrap();
    }
    let given = |way: &Way| match way.hands {
        Hands::Answer => format!("%r{at}"),
        Hands::Handed => format!("%x{at}"),
        Hands::Zero => "%zero".into(),
    };
    let given: Vec<_> = block.ways.iter().map(given).collect();
    let to: Vec<_> = block
        .ways
        .iter()
        .map(|way| format!("^bb{}", way.to))
        .collect();
    let (given, to, types) = (
        given.join(", "),
        to.join(", "),
        vec!["i32"; to.len()].join(", "),
    );
    let (name, by, segments, ty) = ending(at, block);
    match block.ways.len() {
        0 => writeln!(out, r#"  "pcode.return"() : () -> ()"#),
        1 => writeln!(out, r#"  "cf.br"({given})[{to}] : ({types}) -> ()"#),
        _ => writeln!(
            out,
            r#"  "{name}"({by}, {given})[{to}] <{{{segments}}}> : ({ty}, {types}) -> ()"#
        ),
    }
    .unwrap();
}

fn text(blocks: &[Block]) -> String {
    let mut out = String::from(
        r#""func.func"() <{function_type = () -> (), sym_name = "f"}> ({
  %zero = "pcode.const"() <{value = 0 : i32}> : () -> i32
"#,
    );
    write_question("f", BEFORE, "%zero", &mut out);
    out.push_str("  \"cf.br\"(%zero)[^bb0] : (i32) -> ()\n");
    for (at, block) in blocks.iter().enumerate() {
        write_block(at, block, &mut out);
    }
    out.push_str("}) : () -> ()\n");
    out
}

/// A program that nothing is known of.
struct Nowhere;

impl Around for Nowhere {
    fn is_function(&self, _: u64) -> bool {
        false
    }

    fn register(&self, _: Place) -> Option<&str> {
        None
    }

    fn called(&self, _: u64) -> Called {
        Called::default()
    }

    fn forks(&self, _: &str) -> bool {
        false
    }

    fn library(&self, _: u64) -> Option<&str> {
        None
    }

    fn widths(&self) -> Widths {
        let (address, long) = (64, 64);
        Widths { address, long }
    }
}

impl Names for Nowhere {
    fn function(&self, _: u64, _: &mut String) {}

    fn global(&self, _: u64, _: &mut String) {}
}

fn raised(text: &str) -> Tree {
    let spaces = ["const", "ram", "register"].map(Into::into);
    let function = Function::from_text(text, &spaces).expect("it is a function");
    let mut tree = Tree::default();
    ouro_tree::raise(&function, &Signature::default(), &Nowhere, &mut tree).unwrap();
    tree
}

/// Where control goes after a statement.
enum Flow {
    On,
    Break,
    Continue,
    Goto(Label),
    /// Nowhere: the function was left, or enough was asked.
    Over,
}

/// Runs the statements of a function.
struct Runner<'t> {
    tree: &'t Tree,
    /// What each variable holds, by its number.
    held: Vec<u64>,
    asked: Asked,
}

impl Runner<'_> {
    fn block(&mut self, block: BlockId) -> Flow {
        self.rest(block, 0)
    }

    /// Run a block from one of its statements on. A `goto` goes to a label
    /// right in this block, or else in one around it: none goes into a block.
    fn rest(&mut self, block: BlockId, mut at: usize) -> Flow {
        while let Some(stmt) = self.tree[block].get(at) {
            at = match self.stmt(*stmt) {
                Flow::On => at + 1,
                Flow::Goto(label) => match self.place_of(label, block) {
                    Some(place) => place,
                    None => return Flow::Goto(label),
                },
                away => return away,
            };
        }
        Flow::On
    }

    /// Which statement of a block a label is, if it is one.
    fn place_of(&self, label: Label, block: BlockId) -> Option<usize> {
        let mut stmts = self.tree[block].iter();
        stmts.position(|stmt| matches!(self.tree[*stmt].kind, StmtKind::Label(one) if one == label))
    }

    fn stmt(&mut self, stmt: StmtId) -> Flow {
        match self.tree[stmt].kind {
            StmtKind::Local(_) | StmtKind::Label(_) => Flow::On,
            StmtKind::Expr(expr) => self.value(expr).map_or(Flow::Over, |_| Flow::On),
            StmtKind::Return(_) => Flow::Over,
            StmtKind::If(test, then, other) => match self.value(test) {
                Some(0) => self.block(other),
                Some(_) => self.block(then),
                None => Flow::Over,
            },
            StmtKind::While(test, body) => self.turns(test, body),
            StmtKind::Switch(by, ways) => self.cases(by, ways),
            StmtKind::Break => Flow::Break,
            StmtKind::Continue => Flow::Continue,
            StmtKind::Goto(label) => Flow::Goto(label),
            _ => panic!("{:?} is not made here", self.tree[stmt].kind),
        }
    }

    fn turns(&mut self, test: ExprId, body: BlockId) -> Flow {
        loop {
            match self.value(test) {
                Some(0) => return Flow::On,
                Some(_) => {}
                None => return Flow::Over,
            }
            match self.block(body) {
                Flow::On | Flow::Continue => {}
                Flow::Break => return Flow::On,
                away => return away,
            }
        }
    }

    /// A `switch`: a case with no `break` at its end goes on into the next.
    /// All of them stand in one block, so a `goto` may lead from one to
    /// another.
    fn cases(&mut self, by: ExprId, ways: SwitchId) -> Flow {
        let Some(number) = self.value(by) else {
            return Flow::Over;
        };
        let ways = &self.tree[ways];
        let taken = |arm: &Arm| arm.numbers.contains(&i128::from(number));
        let first = ways.arms.iter().position(taken);
        let mut at = (first.unwrap_or(ways.arms.len()), 0);
        let mut bodies: Vec<_> = ways.arms.iter().map(|arm| arm.body).collect();
        bodies.push(ways.default);
        while let Some(body) = bodies.get(at.0) {
            at = match self.rest(*body, at.1) {
                Flow::On => (at.0 + 1, 0),
                Flow::Break => return Flow::On,
                Flow::Goto(label) => match self.case_of(label, &bodies) {
                    Some(place) => place,
                    None => return Flow::Goto(label),
                },
                away => return away,
            };
        }
        Flow::On
    }

    /// Which of the cases a label is in, and which statement of it.
    fn case_of(&self, label: Label, bodies: &[BlockId]) -> Option<(usize, usize)> {
        let mut places = (0..).zip(bodies);
        places.find_map(|(case, body)| Some((case, self.place_of(label, *body)?)))
    }

    /// What an expression is worth. None once enough was asked.
    fn value(&mut self, expr: ExprId) -> Option<u64> {
        Some(match self.tree[expr].kind {
            ExprKind::Const(number) => number,
            ExprKind::Read(place) => self.held[self.var(place).index()],
            ExprKind::Cast(one) | ExprKind::Implied(one) => self.value(one)?,
            ExprKind::Unary(Prefix::IsFalse, one) => u64::from(self.value(one)? == 0),
            ExprKind::Binary(op, one, two) => self.joined(op, one, two)?,
            ExprKind::Assign(None, place, value) => {
                let value = self.value(value)?;
                let var = self.var(place).index();
                self.held[var] = value;
                value
            }
            ExprKind::Call(call) => self.ask(call)?,
            ref other => panic!("{other:?} is not made here"),
        })
    }

    /// Ask what a block asks: with its number and what it was handed.
    fn ask(&mut self, call: CallId) -> Option<u64> {
        let given = self.tree.listed(self.tree[call].arguments);
        let (block, handed) = (self.value(given[0])?, self.value(given[1])?);
        self.asked.ask(block, handed)
    }

    fn var(&self, place: ExprId) -> VarId {
        let ExprKind::Var(var) = self.tree[place].kind else {
            panic!("only variables are set and read here");
        };
        var
    }

    fn joined(&mut self, op: Operator, one: ExprId, two: ExprId) -> Option<u64> {
        let first = self.value(one)?;
        let holds = match op {
            Operator::Both => first != 0 && self.value(two)? != 0,
            Operator::Either => first != 0 || self.value(two)? != 0,
            Operator::Equal => first == self.value(two)?,
            Operator::NotEqual => first != self.value(two)?,
            _ => panic!("{op:?} is not made here"),
        };
        Some(u64::from(holds))
    }
}

/// What a run of the statements asks. None where a jump finds no label.
fn run_statements(tree: &Tree, seed: u64) -> Option<Vec<(u64, u64)>> {
    let mut runner = Runner {
        tree,
        held: vec![UNSET; tree.var_count()],
        asked: Asked::new(seed),
    };
    let flow = runner.block(tree.body.expect("it has a body"));
    matches!(flow, Flow::On | Flow::Over).then_some(runner.asked.questions)
}

/// What a run of the blocks asks. None where it goes round for good and asks
/// nothing.
fn run_blocks(blocks: &[Block], seed: u64) -> Option<Vec<(u64, u64)>> {
    let mut asked = Asked::new(seed);
    let first = asked.ask(BEFORE, 0).expect("more than one is enough");
    let (mut at, mut handed) = (0, 0);
    // Blocks that ask nothing may go round for good.
    for _ in 0..ENOUGH * blocks.len() {
        let block = &blocks[at];
        let own = block.asks.then(|| asked.ask(at as u64, handed));
        let Some(answer) = own.unwrap_or(Some(0)) else {
            break;
        };
        let Some(way) = block.way(answer, first) else {
            return Some(asked.questions);
        };
        handed = match way.hands {
            Hands::Answer => answer,
            Hands::Handed => handed,
            Hands::Zero => 0,
        };
        at = way.to;
    }
    asked.is_enough().then_some(asked.questions)
}

/// Whether the statements that some blocks are raised to do what they do,
/// whatever the answers are.
fn is_right(blocks: &[Block], text: &str) -> bool {
    let tree = raised(text);
    (0..8).all(|seed| {
        run_blocks(blocks, seed).is_none_or(|asked| run_statements(&tree, seed) == Some(asked))
    })
}

/// The random blocks with this number, where their statements do something
/// else.
fn wrong(seed: u64) -> Option<String> {
    let blocks = random_blocks(&mut Random(seed));
    let text = text(&blocks);
    (!is_right(&blocks, &text)).then_some(text)
}

#[test]
fn statements_do_what_the_blocks_do() {
    let Some(text) = least_wrong(wrong) else {
        return;
    };
    panic!("{text}\n{}", c_of(&text));
}

/// A block that leads to these, and hands them 0.
fn block(ways: &[usize], before: Option<Before>, asks: bool) -> Block {
    let ways: Vec<_> = ways.iter().map(|to| (*to, Hands::Zero)).collect();
    handing(&ways, before, asks)
}

/// A block that leads to these, by a `switch` if there are more than two, and
/// what it hands to each.
fn handing(ways: &[(usize, Hands)], before: Option<Before>, asks: bool) -> Block {
    Block {
        ways: ways
            .iter()
            .map(|(to, hands)| Way {
                to: *to,
                hands: *hands,
            })
            .collect(),
        is_switch: ways.len() > 2,
        before,
        asks,
    }
}

/// The C of some blocks, which has to do what they do.
fn right_c(blocks: &[Block]) -> String {
    let text = text(blocks);
    assert!(is_right(blocks, &text), "{text}");
    c_of(&text)
}

/// The C of a function in its text form.
fn c_of(text: &str) -> String {
    let mut c = String::new();
    let printer = Printer {
        tree: &raised(text),
        names: &Nowhere,
        language: Language::C,
    };
    printer.write("f", &mut c);
    c
}

#[test]
fn a_test_that_two_sides_make_is_asked_once() {
    // `if (a) { ask(1); } if (first) { ask(3); } ask(4);`, where each side of
    // the first `if` asks for the second by itself.
    let c = right_c(&[
        block(&[1, 2], None, true),
        block(&[3, 4], Some(Before::IsNot), true),
        block(&[4, 3], Some(Before::IsZero), false),
        block(&[4], None, true),
        block(&[], None, true),
    ]);
    assert!(!c.contains("goto"), "{c}");
    assert_eq!(c.matches("if (").count(), 2, "{c}");
}

#[test]
fn what_two_sides_set_before_the_same_test_is_set_first() {
    // As above, but each side hands on what it was answered.
    let mut blocks = [
        block(&[1, 2], None, true),
        block(&[3, 4], Some(Before::IsNot), true),
        block(&[4, 3], Some(Before::IsZero), true),
        block(&[4], None, true),
        block(&[], None, true),
    ];
    for way in blocks[1..3].iter_mut().flat_map(|block| &mut block.ways) {
        way.hands = Hands::Answer;
    }
    let c = right_c(&blocks);
    assert!(!c.contains("goto"), "{c}");
    assert_eq!(c.matches("if (").count(), 2, "{c}");
}

#[test]
fn what_some_ways_go_past_is_written_on_the_others() {
    // Both 1 and 2 go on to 3 or past it.
    let c = right_c(&[
        block(&[1, 2], None, true),
        block(&[3, 4], None, true),
        block(&[3, 4], None, true),
        block(&[4], None, true),
        block(&[5], None, true),
        block(&[], None, true),
    ]);
    assert!(!c.contains("goto"), "{c}");
    assert_eq!(c.matches("ask(3").count(), 2, "{c}");
}

#[test]
fn ways_that_go_further_out_count_as_going_past() {
    // As above, but 0 goes to 5 as well, past all of it.
    let c = right_c(&[
        block(&[1, 5], None, true),
        block(&[2, 3], None, true),
        block(&[4, 5], None, true),
        block(&[4, 5], None, true),
        block(&[5], None, true),
        block(&[6], None, true),
        block(&[], None, true),
    ]);
    assert!(!c.contains("goto"), "{c}");
    assert_eq!(c.matches("ask(4").count(), 2, "{c}");
}

#[test]
fn what_only_a_way_from_elsewhere_goes_past_stands_once() {
    // `if (a) { if (b) { ask(2); } else { ask(3); } ask(4); }`, where only 0
    // goes to 5 without 4, and that is not one of those that meet there.
    let c = right_c(&[
        block(&[1, 5], None, true),
        block(&[2, 3], None, true),
        block(&[4], None, true),
        block(&[4], None, true),
        block(&[5], None, true),
        block(&[6, 7], None, true),
        block(&[], None, true),
        block(&[], None, true),
    ]);
    assert!(!c.contains("goto"), "{c}");
    assert_eq!(c.matches("ask(4").count(), 1, "{c}");
}

#[test]
fn a_short_block_before_the_end_is_written_with_it() {
    // Both 1 and 2 go on to 3 or 4, and those go out of the function.
    let c = right_c(&[
        block(&[1, 2], None, true),
        block(&[3, 4], None, true),
        block(&[3, 4], None, true),
        block(&[5], None, true),
        block(&[5], None, true),
        block(&[], None, false),
    ]);
    assert!(!c.contains("goto"), "{c}");
    // One of the two comes next anyway.
    let written = ["ask(3", "ask(4"].map(|asked| c.matches(asked).count());
    assert_eq!(written.iter().sum::<usize>(), 3, "{c}");
}

#[test]
fn an_end_that_one_way_leads_to_goes_on_to_what_comes_next() {
    // `if (a) { ask(1); } else { ask(2); } return;`, with one `return`.
    let c = right_c(&[
        block(&[1, 2], None, true),
        block(&[3], None, true),
        block(&[3], None, true),
        block(&[], None, true),
    ]);
    assert!(!c.contains("goto"), "{c}");
    assert_eq!(c.matches("ask(3").count(), 1, "{c}");
}

/// Blocks with a loop that begins with 4. The ways out of it go through 1, which
/// others go past: it is copied, and hands this on.
fn left_through_a_copy(hands: Hands) -> [Block; 6] {
    let (zero, handed) = (Hands::Zero, Hands::Handed);
    [
        handing(&[(4, zero), (1, zero), (2, zero)], None, true),
        handing(&[(2, hands)], None, true),
        handing(&[(0, zero)], None, true),
        handing(&[(5, zero), (1, handed)], None, true),
        handing(&[(4, Hands::Answer), (5, zero), (3, handed)], None, true),
        handing(&[(3, zero)], None, true),
    ]
}

#[test]
fn what_a_copied_block_hands_on_is_set_before_the_loop_is_left() {
    right_c(&left_through_a_copy(Hands::Handed));
    right_c(&left_through_a_copy(Hands::Answer));
}

#[test]
fn only_what_a_copied_block_alone_can_tell_is_set_before_the_loop_is_left() {
    let text = text(&left_through_a_copy(Hands::Zero)).replace("(%k1, %x1)", "(%k1, %zero)");
    let handing = |value: &str| format!(r#"  "cf.br"({value})[^bb2]"#);
    for (value, is_told) in [("%rf", true), ("%r1", false), ("%x1", false)] {
        let sum = format!(r#"  %s = "pcode.int_add"({value}, %k1) : (i32, i32) -> i32"#);
        let sum = format!("{sum}\n{}", handing("%s"));
        let c = c_of(&text.replace(&handing("%zero"), &sum));
        let before = format!(" + 1;\n{}break;", " ".repeat(20));
        assert_eq!(!c.contains(&before), is_told, "{value} {c}");
    }
}

#[test]
fn a_block_that_sets_values_for_a_test_is_not_gone_past() {
    // 3 and 4 ask the same and set other values before, and so do 1 and 2, which
    // lead to 3.
    let (zero, answer) = (Hands::Zero, Hands::Answer);
    let is_zero = Some(Before::IsZero);
    right_c(&[
        handing(&[(1, zero), (2, zero)], None, true),
        handing(&[(3, zero), (5, zero)], is_zero, false),
        handing(&[(3, zero), (5, answer)], is_zero, true),
        handing(&[(6, zero), (7, zero)], is_zero, false),
        handing(&[(6, answer), (7, zero)], is_zero, true),
        handing(&[(4, zero), (8, zero)], None, true),
        block(&[], None, true),
        block(&[], None, true),
        block(&[], None, true),
    ]);
}

#[test]
fn a_block_that_sets_values_for_a_test_is_not_short() {
    // Three ways lead to 5, which asks and sets two values for what 6 asks too.
    // Before that, 1 and 2 save a jump where their test is asked once.
    let (zero, handed, answer) = (Hands::Zero, Hands::Handed, Hands::Answer);
    let (is_zero, is_not) = (Some(Before::IsZero), Some(Before::IsNot));
    let onto = [(8, handed), (7, zero)];
    let c = right_c(&[
        block(&[1, 2], None, true),
        handing(&[(3, answer), (4, answer)], is_not, true),
        handing(&[(4, answer), (3, answer)], is_zero, true),
        block(&[4], None, true),
        handing(
            &[(5, handed), (6, handed), (5, zero), (5, answer)],
            None,
            true,
        ),
        handing(&onto, is_not, true),
        handing(&onto, is_not, false),
        block(&[], None, true),
        block(&[], None, true),
    ]);
    assert_eq!(c.matches("ask(5").count(), 1, "{c}");
}

#[test]
fn a_test_is_asked_twice_where_others_would_have_to_jump_past_it() {
    // 3 and 4 ask the same, and hand on other values. 1 and 2 go past that.
    let (zero, handed, answer) = (Hands::Zero, Hands::Handed, Hands::Answer);
    let is_zero = Some(Before::IsZero);
    let c = right_c(&[
        handing(&[(1, answer), (2, answer)], None, true),
        handing(&[(5, answer), (3, handed)], None, true),
        handing(&[(5, answer), (4, handed)], None, true),
        handing(&[(6, zero), (5, handed)], is_zero, false),
        handing(&[(6, zero), (5, zero)], is_zero, false),
        block(&[6], None, true),
        block(&[], None, true),
    ]);
    assert!(!c.contains("goto"), "{c}");
}

#[test]
fn a_test_that_three_blocks_ask_is_all_that_its_place_does() {
    // 2 and 3 hand on the same, and 1 something else.
    let (zero, handed) = (Hands::Zero, Hands::Handed);
    let (is_zero, is_not) = (Some(Before::IsZero), Some(Before::IsNot));
    let c = right_c(&[
        handing(&[(2, zero), (3, zero), (1, zero)], None, true),
        handing(&[(4, zero), (5, handed)], is_not, false),
        handing(&[(5, zero), (4, zero)], is_zero, true),
        handing(&[(4, zero), (5, zero)], is_not, true),
        block(&[], None, true),
        block(&[], None, true),
    ]);
    assert_eq!(c.matches("ask(2").count(), 1, "{c}");
}

//! Functions made at random, run block by block and run as the statements they
//! are raised to: both have to do the same, in the same order.
//!
//! Each block asks one question, with its own number and what it was handed,
//! and goes on where the answer says. Most of these functions are such as no
//! compiler makes, with loops that are entered in several places.

use std::fmt::Write as _;

use ouro_ir::{Function, Place, Signature};
use ouro_print::{Language, Names, write_function};
use ouro_tree::{
    Arm, Around, BlockId, CallId, Called, ExprId, ExprKind, Label, Operator, Prefix, StmtId,
    StmtKind, SwitchId, Tree, VarId, Widths,
};

/// How many questions a run asks before it is cut off: a loop may go round
/// for good.
const ENOUGH: usize = 60;

/// Numbers that look random, and are the same each time.
struct Random(u64);

impl Random {
    fn below(&mut self, limit: u64) -> u64 {
        self.0 = self.0.wrapping_mul(0x5851_f42d_4c95_7f2d);
        self.0 = self.0.wrapping_add(0x1405_7b7e_f767_814f);
        (self.0 >> 33) % limit
    }

    fn place(&mut self, count: usize) -> usize {
        usize::try_from(self.below(count as u64)).unwrap()
    }
}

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
        (self.questions.len() < ENOUGH).then(|| self.random.below(4))
    }
}

/// A way on to another block, which is handed the answer or else what this
/// one was handed.
struct Way {
    to: usize,
    hands_answer: bool,
}

/// How a block goes on: out of the function with no way, by an `if` or by a
/// `switch`, whose first way is for every answer that has none.
struct Block {
    ways: Vec<Way>,
    is_switch: bool,
}

impl Block {
    fn random(random: &mut Random, count: usize) -> Self {
        let ways = [0, 1, 1, 2, 2, 2, 2, 2, 3, 4][random.place(10)];
        let way = |_| Way {
            to: random.place(count),
            hands_answer: random.below(2) == 0,
        };
        Self {
            ways: (0..ways).map(way).collect(),
            is_switch: ways > 2 || random.below(6) == 0,
        }
    }

    fn way(&self, answer: u64) -> Option<&Way> {
        let answer = usize::try_from(answer).unwrap();
        let number = if self.is_switch || answer == 0 {
            answer
        } else {
            1
        };
        self.ways.get(number).or(self.ways.first())
    }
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

/// A block in the text form of a function.
fn write_block(at: usize, block: &Block, out: &mut String) {
    write!(
        out,
        r#"^bb{at}(%x{at}: i32):
  %k{at} = "pcode.const"() <{{value = {at} : i32}}> : () -> i32
  %r{at} = "high.call"(%k{at}, %x{at}) <{{callee = "ask"}}> : (i32, i32) -> i32
  %c{at} = "pcode.int_equal"(%r{at}, %zero) : (i32, i32) -> i8
  %b{at} = "pcode.bool"(%c{at}) : (i8) -> i1
"#
    )
    .unwrap();
    let given = |way: &Way| format!("%{}{at}", if way.hands_answer { "r" } else { "x" });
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
  "cf.br"(%zero)[^bb0] : (i32) -> ()
"#,
    );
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
        held: vec![0; tree.var_count()],
        asked: Asked::new(seed),
    };
    let flow = runner.block(tree.body.expect("it has a body"));
    matches!(flow, Flow::On | Flow::Over).then_some(runner.asked.questions)
}

fn run_blocks(blocks: &[Block], seed: u64) -> Vec<(u64, u64)> {
    let mut asked = Asked::new(seed);
    let (mut at, mut handed) = (0, 0);
    while let Some(answer) = asked.ask(at as u64, handed) {
        let Some(way) = blocks[at].way(answer) else {
            break;
        };
        if way.hands_answer {
            handed = answer;
        }
        at = way.to;
    }
    asked.questions
}

/// Whether the statements that some blocks are raised to do what they do,
/// whatever the answers are.
fn is_right(blocks: &[Block], text: &str) -> bool {
    let tree = raised(text);
    (0..8).all(|seed| run_statements(&tree, seed) == Some(run_blocks(blocks, seed)))
}

#[test]
fn statements_do_what_the_blocks_do() {
    let wrong = (0..3_000).filter_map(|seed| {
        let mut random = Random(seed);
        let count = 1 + random.place(9);
        let blocks: Vec<_> = (0..count)
            .map(|_| Block::random(&mut random, count))
            .collect();
        let text = text(&blocks);
        (!is_right(&blocks, &text)).then_some(text)
    });
    let least = wrong.min_by_key(String::len);
    let Some(text) = least else { return };
    let mut c = String::new();
    write_function(&raised(&text), "f", &Nowhere, Language::C, &mut c);
    panic!("{text}\n{c}");
}

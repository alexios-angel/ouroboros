//! Bit-vector expressions, simplified as they are built.
//!
//! What an operation gives for numbers is what SMT-LIB says: dividing by zero
//! gives all ones and leaves the dividend, and a shift by the width or more
//! leaves zeros, or copies of the sign.

use indexmap::IndexSet;
use rustc_hash::{FxBuildHasher, FxHashMap, FxHashSet};
use smallvec::SmallVec;
use zorn_term::Bits;

/// An expression, by its number in its [`Exprs`]. They are numbered in the
/// order in which they were first built.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash, Debug)]
pub struct Expr(u32);

impl Expr {
    /// Where the table has it.
    #[must_use]
    pub const fn index(self) -> usize {
        self.0 as usize
    }
}

/// What makes one number out of two of the same width. The last three give a
/// single bit.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub enum Binary {
    /// `a + b`
    Add,
    /// `a - b`
    Sub,
    /// `a * b`
    Mul,
    /// `a & b`
    And,
    /// `a | b`
    Or,
    /// `a ^ b`
    Xor,
    /// `a << b`
    Shl,
    /// `a >> b`, with zeros coming in.
    LShr,
    /// `a >> b`, with copies of the sign coming in.
    AShr,
    /// `a / b`, without signs.
    UDiv,
    /// `a % b`, without signs.
    URem,
    /// `a == b`
    Eq,
    /// `a < b`, without signs.
    Ult,
    /// `a < b`, with signs.
    Slt,
}

impl Binary {
    /// Every one of them.
    pub const ALL: [Self; 14] = [
        Self::Add,
        Self::Sub,
        Self::Mul,
        Self::And,
        Self::Or,
        Self::Xor,
        Self::Shl,
        Self::LShr,
        Self::AShr,
        Self::UDiv,
        Self::URem,
        Self::Eq,
        Self::Ult,
        Self::Slt,
    ];

    /// What Python calls it.
    #[must_use]
    pub const fn name(self) -> &'static str {
        match self {
            Self::Add => "add",
            Self::Sub => "sub",
            Self::Mul => "mul",
            Self::And => "and",
            Self::Or => "or",
            Self::Xor => "xor",
            Self::Shl => "shl",
            Self::LShr => "lshr",
            Self::AShr => "ashr",
            Self::UDiv => "udiv",
            Self::URem => "urem",
            Self::Eq => "eq",
            Self::Ult => "ult",
            Self::Slt => "slt",
        }
    }

    /// The one of a name.
    #[must_use]
    pub fn from_name(name: &str) -> Option<Self> {
        Self::ALL.into_iter().find(|op| op.name() == name)
    }

    const fn gives_truth(self) -> bool {
        matches!(self, Self::Eq | Self::Ult | Self::Slt)
    }

    const fn is_commutative(self) -> bool {
        matches!(
            self,
            Self::Add | Self::Mul | Self::And | Self::Or | Self::Xor | Self::Eq
        )
    }

    /// What it gives for two numbers.
    pub(crate) fn of(self, a: &Bits, b: &Bits) -> Bits {
        match self {
            Self::Add => a.add(b),
            Self::Sub => a.sub(b),
            Self::Mul => a.mul(b),
            Self::And => a.and(b),
            Self::Or => a.or(b),
            Self::Xor => a.xor(b),
            Self::Shl => a.shl(b),
            Self::LShr => a.lshr(b),
            Self::AShr => a.ashr(b),
            Self::UDiv => a.udiv(b),
            Self::URem => a.urem(b),
            Self::Eq => truth(a == b),
            Self::Ult => truth(a.ult(b)),
            Self::Slt => truth(a.slt(b)),
        }
    }
}

fn truth(holds: bool) -> Bits {
    Bits::new(1, holds.into())
}

/// What an expression is made of.
#[derive(Clone, PartialEq, Eq, Hash, Debug)]
pub enum Node {
    /// A number.
    Const(Bits),
    /// A number nothing is known of but how many bits it has.
    Unknown {
        /// What tells it from the others.
        name: Box<str>,
        /// How many bits it has.
        width: u32,
    },
    /// An operation on two expressions of the same width.
    Binary(Binary, Expr, Expr),
    /// Every bit turned.
    Not(Expr),
    /// The second when the first is one, else the third.
    Ite(Expr, Expr, Expr),
    /// Some neighbouring bits of an expression.
    Extract {
        /// What they are taken from.
        of: Expr,
        /// The lowest of them.
        low: u32,
        /// How many they are.
        width: u32,
    },
    /// The first above the second.
    Concat(Expr, Expr),
    /// With zeros above it, up to a width.
    ZeroExtend(Expr, u32),
    /// With copies of its sign above it, up to a width.
    SignExtend(Expr, u32),
}

impl Node {
    /// What the operation is called.
    #[must_use]
    pub const fn name(&self) -> &'static str {
        match self {
            Self::Const(_) => "const",
            Self::Unknown { .. } => "var",
            Self::Binary(op, ..) => op.name(),
            Self::Not(_) => "not",
            Self::Ite(..) => "ite",
            Self::Extract { .. } => "extract",
            Self::Concat(..) => "concat",
            Self::ZeroExtend(..) => "zext",
            Self::SignExtend(..) => "sext",
        }
    }

    /// The expressions it is made from.
    pub fn operands(&self) -> impl Iterator<Item = Expr> + use<> {
        let operands = match *self {
            Self::Const(_) | Self::Unknown { .. } => [None; 3],
            Self::Not(a)
            | Self::Extract { of: a, .. }
            | Self::ZeroExtend(a, _)
            | Self::SignExtend(a, _) => [Some(a), None, None],
            Self::Binary(_, a, b) | Self::Concat(a, b) => [Some(a), Some(b), None],
            Self::Ite(a, b, c) => [Some(a), Some(b), Some(c)],
        };
        operands.into_iter().flatten()
    }
}

/// A table of expressions. Building one that is in it gives the same
/// [`Expr`], so two are equal when their numbers are.
///
/// # Panics
///
/// What builds an expression panics when the widths don't fit together, as
/// indexing past the end of a slice does.
#[derive(Debug)]
pub struct Exprs {
    nodes: IndexSet<Node, FxBuildHasher>,
    /// How wide each of them is.
    widths: Vec<u32>,
}

impl Default for Exprs {
    fn default() -> Self {
        let mut exprs = Self {
            nodes: IndexSet::default(),
            widths: Vec::new(),
        };
        let first = [true, false].map(|holds| exprs.constant(truth(holds)));
        debug_assert_eq!(first, [Self::TRUE, Self::FALSE]);
        exprs
    }
}

impl Exprs {
    /// A single bit that is one.
    pub const TRUE: Expr = Expr(0);
    /// A single bit that is zero.
    pub const FALSE: Expr = Expr(1);

    /// How many expressions there are.
    #[must_use]
    pub fn count(&self) -> usize {
        self.nodes.len()
    }

    /// What an expression is made of.
    #[must_use]
    pub fn node(&self, expr: Expr) -> &Node {
        &self.nodes[expr.index()]
    }

    /// How many bits an expression has.
    #[must_use]
    pub fn width(&self, expr: Expr) -> u32 {
        self.widths[expr.index()]
    }

    /// The number an expression is, when it is one.
    #[must_use]
    pub fn number(&self, expr: Expr) -> Option<&Bits> {
        match self.node(expr) {
            Node::Const(number) => Some(number),
            _ => None,
        }
    }

    fn make(&mut self, node: Node) -> Expr {
        let width = match &node {
            Node::Const(number) => number.width(),
            Node::Unknown { width, .. }
            | Node::Extract { width, .. }
            | Node::ZeroExtend(_, width)
            | Node::SignExtend(_, width) => *width,
            Node::Binary(op, ..) if op.gives_truth() => 1,
            Node::Binary(_, a, _) | Node::Not(a) | Node::Ite(_, a, _) => self.width(*a),
            Node::Concat(high, low) => self.width(*high) + self.width(*low),
        };
        let (index, is_new) = self.nodes.insert_full(node);
        if is_new {
            self.widths.push(width);
        }
        Expr(u32::try_from(index).expect("fewer than 2^32 expressions"))
    }

    /// A number.
    pub fn constant(&mut self, number: Bits) -> Expr {
        self.make(Node::Const(number))
    }

    fn zero(&mut self, width: u32) -> Expr {
        self.constant(Bits::zero(width))
    }

    /// A number nothing is known of, by its name.
    pub fn unknown(&mut self, name: &str, width: u32) -> Expr {
        fits(width > 0, "an unknown has at least one bit");
        self.make(Node::Unknown {
            name: name.into(),
            width,
        })
    }

    /// An operation on two expressions of the same width.
    pub fn binary(&mut self, op: Binary, a: Expr, b: Expr) -> Expr {
        fits(self.width(a) == self.width(b), "both sides are as wide");
        if let (Some(a), Some(b)) = (self.number(a), self.number(b)) {
            let number = op.of(a, b);
            return self.constant(number);
        }
        // Numbers go second, and the rest in one fixed order, so that equal
        // things look equal.
        let turned = self.number(a).is_some() || (self.number(b).is_none() && a > b);
        let (a, b) = if op.is_commutative() && turned {
            (b, a)
        } else {
            (a, b)
        };
        if let Some(number) = self.number(b).cloned() {
            self.with_number(op, a, b, &number)
        } else if a == b {
            self.with_itself(op, a)
        } else {
            self.make(Node::Binary(op, a, b))
        }
    }

    /// An operation whose second side, `b`, is a number.
    fn with_number(&mut self, op: Binary, a: Expr, b: Expr, number: &Bits) -> Expr {
        use Binary::{AShr, Add, And, Eq, LShr, Mul, Or, Shl, Slt, Sub, UDiv, URem, Ult, Xor};
        let width = number.width();
        let past_the_end = number.to_u64().is_none_or(|by| by >= width.into());
        match op {
            Add | Sub | Or | Xor | Shl | LShr | AShr if number.is_zero() => a,
            Mul | And if number.is_zero() => b,
            Ult if number.is_zero() => Self::FALSE,
            And if number.is_ones() => a,
            Or if number.is_ones() => b,
            Mul | UDiv if number.is_one() => a,
            Shl | LShr if past_the_end => self.zero(width),
            Sub => {
                let less = self.constant(number.neg());
                self.binary(Add, a, less)
            }
            Eq if width == 1 && number.is_one() => a,
            Eq if width == 1 => self.not(a),
            Add => match self.sum_with_a_number(a) {
                Some((inner, known)) => {
                    let sum = self.constant(known.add(number));
                    self.binary(Add, inner, sum)
                }
                None => self.make(Node::Binary(op, a, b)),
            },
            Mul | And | Or | Xor | Shl | LShr | AShr | UDiv | URem | Eq | Ult | Slt => {
                self.make(Node::Binary(op, a, b))
            }
        }
    }

    /// The two sides of a sum whose second is a number.
    fn sum_with_a_number(&self, expr: Expr) -> Option<(Expr, Bits)> {
        match *self.node(expr) {
            Node::Binary(Binary::Add, a, b) => Some((a, self.number(b)?.clone())),
            _ => None,
        }
    }

    /// An operation with the same expression on both sides.
    fn with_itself(&mut self, op: Binary, a: Expr) -> Expr {
        match op {
            Binary::And | Binary::Or => a,
            Binary::Xor | Binary::Sub | Binary::URem => self.zero(self.width(a)),
            Binary::Ult | Binary::Slt => Self::FALSE,
            Binary::Eq => Self::TRUE,
            Binary::Add
            | Binary::Mul
            | Binary::Shl
            | Binary::LShr
            | Binary::AShr
            | Binary::UDiv => self.make(Node::Binary(op, a, a)),
        }
    }

    /// Every bit turned.
    pub fn not(&mut self, a: Expr) -> Expr {
        match self.node(a) {
            Node::Const(number) => {
                let number = number.not();
                self.constant(number)
            }
            Node::Not(inner) => *inner,
            _ => self.make(Node::Not(a)),
        }
    }

    /// The number that makes zero with this one.
    pub fn negate(&mut self, a: Expr) -> Expr {
        let width = self.width(a);
        if self.number(a).is_some() {
            let zero = self.zero(width);
            return self.binary(Binary::Sub, zero, a);
        }
        let (turned, one) = (self.not(a), self.constant(Bits::one(width)));
        self.binary(Binary::Add, turned, one)
    }

    /// `then` when `test` is one, else `other`.
    pub fn ite(&mut self, test: Expr, then: Expr, other: Expr) -> Expr {
        let width = self.width(then);
        fits(self.width(test) == 1, "a test has one bit");
        fits(width == self.width(other), "both ways are as wide");
        if let Some(known) = self.number(test) {
            return if known.is_one() { then } else { other };
        }
        match (self.number(then), self.number(other)) {
            _ if then == other => then,
            (Some(yes), Some(_)) if width == 1 && yes.is_one() => test,
            (Some(_), Some(_)) if width == 1 => self.not(test),
            _ => self.make(Node::Ite(test, then, other)),
        }
    }

    /// `width` bits of an expression, from the bit `low` up.
    pub fn extract(&mut self, of: Expr, low: u32, width: u32) -> Expr {
        let whole = self.width(of);
        let end = low.checked_add(width);
        let is_inside = width > 0 && end.is_some_and(|end| end <= whole);
        fits(is_inside, "a part has no more bits than the whole");
        if width == whole {
            return of;
        }
        match *self.node(of) {
            Node::Const(ref number) => {
                let part = number.extract(low + width - 1, low);
                self.constant(part)
            }
            Node::Extract { of, low: first, .. } => self.extract(of, first + low, width),
            Node::Concat(_, lower) if low + width <= self.width(lower) => {
                self.extract(lower, low, width)
            }
            Node::Concat(high, lower) if low >= self.width(lower) => {
                self.extract(high, low - self.width(lower), width)
            }
            Node::ZeroExtend(inner, _) | Node::SignExtend(inner, _)
                if low + width <= self.width(inner) =>
            {
                self.extract(inner, low, width)
            }
            _ => self.make(Node::Extract { of, low, width }),
        }
    }

    /// The first expression above the second.
    pub fn concat(&mut self, high: Expr, low: Expr) -> Expr {
        if let (Some(high), Some(low)) = (self.number(high), self.number(low)) {
            let both = high.concat(low);
            return self.constant(both);
        }
        let both = self.width(high) + self.width(low);
        match (self.node(high), self.node(low)) {
            // Two neighbouring parts of one expression are one part.
            (
                &Node::Extract { of, low: above, .. },
                &Node::Extract {
                    of: same,
                    low: first,
                    width,
                },
            ) if of == same && above == first + width => self.extract(of, first, both),
            _ => self.make(Node::Concat(high, low)),
        }
    }

    /// With zeros above it, up to a width.
    pub fn zero_extend(&mut self, a: Expr, width: u32) -> Expr {
        self.extend(a, width, Bits::zero_extend, Node::ZeroExtend)
    }

    /// With copies of its sign above it, up to a width.
    pub fn sign_extend(&mut self, a: Expr, width: u32) -> Expr {
        self.extend(a, width, Bits::sign_extend, Node::SignExtend)
    }

    fn extend(
        &mut self,
        a: Expr,
        width: u32,
        number: impl Fn(&Bits, u32) -> Bits,
        node: impl Fn(Expr, u32) -> Node,
    ) -> Expr {
        fits(width >= self.width(a), "an expression only gets wider");
        let more = width - self.width(a);
        match self.number(a) {
            _ if more == 0 => a,
            Some(known) => {
                let known = number(known, more);
                self.constant(known)
            }
            None => self.make(node(a, width)),
        }
    }

    /// What `find` gives for every expression under `roots`, each from what
    /// it gave for the operands.
    pub(crate) fn each_from_its_operands<T>(
        &self,
        roots: &[Expr],
        mut find: impl FnMut(Expr, &[&T]) -> T,
    ) -> FxHashMap<Expr, T> {
        let mut found = FxHashMap::default();
        for expr in self.post_order(roots) {
            let one = {
                let of = self.node(expr).operands().map(|operand| &found[&operand]);
                find(expr, &of.collect::<SmallVec<[&T; 3]>>())
            };
            found.insert(expr, one);
        }
        found
    }

    /// Every expression under `roots`, each after its operands.
    #[must_use]
    pub fn post_order(&self, roots: &[Expr]) -> Vec<Expr> {
        let (mut order, mut seen) = (Vec::new(), FxHashSet::default());
        let mut stack: Vec<(Expr, bool)> = roots.iter().rev().map(|root| (*root, false)).collect();
        while let Some((expr, is_done)) = stack.pop() {
            if is_done {
                order.push(expr);
            } else if seen.insert(expr) {
                stack.push((expr, true));
                stack.extend(self.node(expr).operands().map(|operand| (operand, false)));
            }
        }
        order
    }

    /// The expression as text: its operation with the operands in brackets,
    /// and each number and unknown with its width. An expression can stand in
    /// many places of another, so a long text is cut off.
    #[must_use]
    pub fn show(&self, root: Expr) -> String {
        const LONGEST: usize = 10_000;
        let (mut text, mut stack) = (String::new(), vec![Part::Expr(root)]);
        while let Some(part) = stack.pop() {
            if text.len() > LONGEST {
                return text + "...";
            }
            match part {
                Part::Text(piece) => text += &piece,
                Part::Expr(expr) => stack.extend(self.parts(expr).into_iter().rev()),
            }
        }
        text
    }

    /// The text of an expression, with its operands still to be written.
    fn parts(&self, expr: Expr) -> Vec<Part> {
        let node = self.node(expr);
        let text = match node {
            Node::Const(number) => format!("{:#x}:{}", number.to_biguint(), number.width()),
            Node::Unknown { name, width } => format!("{name}:{width}"),
            _ => node.name().into(),
        };
        let mut parts = vec![Part::Text(text)];
        for operand in node.operands() {
            let before = if parts.len() == 1 { "(" } else { ", " };
            parts.extend([Part::Text(before.into()), Part::Expr(operand)]);
        }
        match node {
            Node::Const(_) | Node::Unknown { .. } => {}
            Node::Extract { low, .. } => parts.push(Part::Text(format!(", {low})"))),
            _ => parts.push(Part::Text(")".into())),
        }
        parts
    }
}

/// Stop when the widths of what is built don't fit together.
#[track_caller]
fn fits(holds: bool, rule: &str) {
    assert!(holds, "{rule}");
}

/// What [`Exprs::show`] still has to write.
enum Part {
    Text(String),
    Expr(Expr),
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{NAMES, recipes};
    use proptest::prelude::*;

    fn numbers(width: u32) -> impl Strategy<Value = [Bits; 3]> {
        any::<[u64; 3]>().prop_map(move |numbers| numbers.map(|number| Bits::new(width, number)))
    }

    proptest! {
        /// Whatever is simplified on the way, an expression comes to what the
        /// operations it was built with give.
        #[test]
        fn simplifying_changes_no_number(
            (recipe, unknowns) in (1_u32..70).prop_flat_map(|width| (recipes(width), numbers(width)))
        ) {
            let mut exprs = Exprs::default();
            let built = recipe.build(&mut exprs, unknowns[0].width());
            let model = NAMES.map(Into::into).into_iter().zip(unknowns.clone()).collect();
            let found = exprs.evaluate(&[built], &model);
            prop_assert_eq!(&found[0], &recipe.number(&unknowns), "{}", exprs.show(built));
            // Its bits that are known are those it has.
            let known = exprs.known_bits(built);
            prop_assert!(known.ones.and(&found[0]) == known.ones, "{}", exprs.show(built));
            prop_assert!(known.zeros.and(&found[0]).is_zero(), "{}", exprs.show(built));
        }
    }

    /// What an operation gives for two numbers of four bits, in plain
    /// arithmetic.
    fn plain(op: Binary, a: u64, b: u64) -> u64 {
        let signed = |number: u64| (number ^ 8).cast_signed() - 8;
        match op {
            Binary::Add => a + b,
            Binary::Sub => 16 + a - b,
            Binary::Mul => a * b,
            Binary::And => a & b,
            Binary::Or => a | b,
            Binary::Xor => a ^ b,
            Binary::Shl => a << b,
            Binary::LShr => a >> b,
            Binary::AShr => (signed(a) >> b).cast_unsigned(),
            Binary::UDiv => a.checked_div(b).unwrap_or(15),
            Binary::URem => a.checked_rem(b).unwrap_or(a),
            Binary::Eq => (a == b).into(),
            Binary::Ult => (a < b).into(),
            Binary::Slt => (signed(a) < signed(b)).into(),
        }
    }

    #[test]
    fn an_operation_gives_what_plain_arithmetic_does() {
        for op in Binary::ALL {
            let width = if op.gives_truth() { 1 } else { 4 };
            for (a, b) in (0..16).flat_map(|a| (0..16).map(move |b| (a, b))) {
                let found = op.of(&Bits::new(4, a), &Bits::new(4, b));
                let number = Bits::new(width, plain(op, a, b));
                assert_eq!(found, number, "{} of {a} and {b}", op.name());
            }
            assert_eq!(Binary::from_name(op.name()), Some(op));
        }
        assert_eq!(Binary::from_name("not"), None);
    }

    #[test]
    fn operands_come_before_what_is_made_of_them_and_once() {
        let mut exprs = Exprs::default();
        let [x, y] = ["x", "y"].map(|name| exprs.unknown(name, 32));
        let sum = exprs.binary(Binary::Add, x, y);
        let product = exprs.binary(Binary::Mul, sum, y);
        let [under, both] = [vec![product], vec![x, product]];
        assert_eq!(exprs.post_order(&under), [y, x, sum, product]);
        assert_eq!(exprs.post_order(&both), [x, y, sum, product]);
    }

    #[test]
    fn equal_expressions_have_one_number() {
        let mut exprs = Exprs::default();
        let [x, y] = ["x", "y"].map(|name| exprs.unknown(name, 32));
        let [one, two, three] = [1, 2, 3].map(|number| exprs.constant(Bits::new(32, number)));
        let sum = exprs.binary(Binary::Add, x, y);
        assert_eq!(exprs.binary(Binary::Add, y, x), sum);
        assert_eq!(exprs.show(sum), "add(x:32, y:32)");
        let next = exprs.binary(Binary::Add, x, one);
        let sum = exprs.binary(Binary::Add, next, two);
        assert_eq!(exprs.binary(Binary::Add, three, x), sum);
        let count = exprs.count();
        let taken = exprs.binary(Binary::Sub, sum, three);
        assert_eq!((taken, exprs.count()), (x, count + 2));
    }

    #[test]
    fn an_operation_that_says_nothing_new_is_left_out() {
        use Binary::{AShr, Add, And, Eq, LShr, Mul, Or, Shl, Slt, Sub, UDiv, URem, Ult, Xor};
        let mut exprs = Exprs::default();
        let (x, t) = (exprs.unknown("x", 8), exprs.unknown("t", 1));
        let mut is = |op, a: Expr, number, text: &str| {
            let number = exprs.constant(Bits::new(exprs.width(a), number));
            let made = exprs.binary(op, a, number);
            assert_eq!(exprs.show(made), text, "{} with {number:?}", op.name());
        };
        for op in [Add, Sub, Or, Xor, Shl, LShr, AShr] {
            is(op, x, 0, "x:8");
        }
        for (op, number) in [(Mul, 0), (And, 0), (Shl, 8), (LShr, 9)] {
            is(op, x, number, "0x0:8");
        }
        for (op, number) in [(Mul, 1), (UDiv, 1), (And, 255)] {
            is(op, x, number, "x:8");
        }
        is(Or, x, 255, "0xff:8");
        is(Ult, x, 0, "0x0:1");
        is(Sub, x, 1, "add(x:8, 0xff:8)");
        is(Eq, t, 1, "t:1");
        is(Eq, t, 0, "not(t:1)");
        let kept = [(Shl, 7), (LShr, 7), (AShr, 9), (Mul, 2), (UDiv, 0)];
        for (op, number) in kept
            .into_iter()
            .chain([(URem, 1), (Eq, 1), (Eq, 0), (Slt, 0)])
        {
            is(op, x, number, &format!("{}(x:8, {number:#x}:8)", op.name()));
        }
        let mut is = |op: Binary, text: &str| {
            let made = exprs.binary(op, x, x);
            assert_eq!(exprs.show(made), text, "{} with itself", op.name());
        };
        for op in [And, Or] {
            is(op, "x:8");
        }
        for op in [Xor, Sub, URem] {
            is(op, "0x0:8");
        }
        for (op, text) in [(Ult, "0x0:1"), (Slt, "0x0:1"), (Eq, "0x1:1")] {
            is(op, text);
        }
        for op in [Add, Mul, Shl, LShr, AShr, UDiv] {
            is(op, &format!("{}(x:8, x:8)", op.name()));
        }
    }

    #[test]
    fn a_bit_turned_twice_is_that_bit() {
        let mut exprs = Exprs::default();
        let (x, one) = (exprs.unknown("x", 8), exprs.constant(Bits::one(8)));
        let turned = exprs.not(x);
        assert_eq!(exprs.not(turned), x);
        let made = [turned, exprs.negate(x), exprs.not(one), exprs.negate(one)];
        let texts = ["not(x:8)", "add(not(x:8), 0x1:8)", "0xfe:8", "0xff:8"];
        assert_eq!(made.map(|expr| exprs.show(expr)), texts);
    }

    #[test]
    fn a_choice_that_is_settled_is_none() {
        let mut exprs = Exprs::default();
        let (t, x, y) = (
            exprs.unknown("t", 1),
            exprs.unknown("x", 8),
            exprs.unknown("y", 8),
        );
        let [one, zero] = [1, 0].map(|number| exprs.constant(Bits::new(8, number)));
        let made = [
            (exprs.ite(Exprs::TRUE, x, y), "x:8"),
            (exprs.ite(Exprs::FALSE, x, y), "y:8"),
            (exprs.ite(t, x, x), "x:8"),
            (exprs.ite(t, Exprs::TRUE, Exprs::FALSE), "t:1"),
            (exprs.ite(t, Exprs::FALSE, Exprs::TRUE), "not(t:1)"),
            (exprs.ite(t, x, y), "ite(t:1, x:8, y:8)"),
            (exprs.ite(t, one, zero), "ite(t:1, 0x1:8, 0x0:8)"),
        ];
        for (made, text) in made {
            assert_eq!(exprs.show(made), text);
        }
    }

    #[test]
    fn a_part_is_taken_from_where_its_bits_are() {
        let mut exprs = Exprs::default();
        let (x, y) = (exprs.unknown("x", 8), exprs.unknown("y", 8));
        let (part, both) = (exprs.extract(x, 2, 5), exprs.concat(x, y));
        let number = exprs.constant(Bits::new(16, 0x1234));
        let parts = [
            (exprs.extract(x, 0, 8), "x:8"),
            (part, "extract(x:8, 2)"),
            (exprs.extract(part, 1, 3), "extract(x:8, 3)"),
            (exprs.extract(number, 4, 8), "0x23:8"),
            (exprs.extract(both, 0, 8), "y:8"),
            (exprs.extract(both, 8, 8), "x:8"),
            (exprs.extract(both, 2, 4), "extract(y:8, 2)"),
            (exprs.extract(both, 9, 7), "extract(x:8, 1)"),
            (exprs.extract(both, 7, 2), "extract(concat(x:8, y:8), 7)"),
        ];
        for (part, text) in parts {
            assert_eq!(exprs.show(part), text);
        }
    }

    #[test]
    fn what_is_widened_keeps_its_low_bits() {
        let mut exprs = Exprs::default();
        let (x, high) = (exprs.unknown("x", 8), exprs.constant(Bits::new(4, 9)));
        assert_eq!([exprs.zero_extend(x, 8), exprs.sign_extend(x, 8)], [x, x]);
        for (wide, name) in [
            (exprs.zero_extend(x, 16), "zext"),
            (exprs.sign_extend(x, 16), "sext"),
        ] {
            let parts =
                [(0, 8), (1, 7), (1, 8)].map(|(low, width)| exprs.extract(wide, low, width));
            let across = format!("extract({name}(x:8), 1)");
            let texts = parts.map(|part| exprs.show(part));
            assert_eq!(texts, ["x:8", "extract(x:8, 1)", &across]);
        }
        let numbers = [
            exprs.zero_extend(high, 8),
            exprs.sign_extend(high, 8),
            exprs.concat(high, high),
        ];
        assert_eq!(
            numbers.map(|number| exprs.show(number)),
            ["0x9:8", "0xf9:8", "0x99:8"]
        );
    }

    #[test]
    fn widths_that_do_not_fit_are_refused() {
        let is_refused = |build: fn(&mut Exprs, Expr) -> Expr| {
            let built = std::panic::catch_unwind(|| {
                let mut exprs = Exprs::default();
                let x = exprs.unknown("x", 8);
                build(&mut exprs, x)
            });
            built.is_err()
        };
        let refused: [fn(&mut Exprs, Expr) -> Expr; 9] = [
            |exprs, _| exprs.unknown("nothing", 0),
            |exprs, x| exprs.binary(Binary::Add, x, Exprs::TRUE),
            |exprs, x| exprs.ite(x, x, x),
            |exprs, x| exprs.ite(Exprs::TRUE, x, Exprs::TRUE),
            |exprs, x| exprs.extract(x, 0, 0),
            |exprs, x| exprs.extract(x, 1, 8),
            |exprs, x| exprs.extract(x, u32::MAX, 8),
            |exprs, x| exprs.zero_extend(x, 7),
            |exprs, x| exprs.sign_extend(x, 7),
        ];
        assert_eq!(refused.map(is_refused), [true; 9]);
        assert!(!is_refused(|exprs, x| exprs.extract(x, 1, 7)));
    }

    #[test]
    fn neighbouring_parts_are_one_part() {
        let mut exprs = Exprs::default();
        let x = exprs.unknown("x", 32);
        let [low, middle, high] = [0, 8, 16].map(|from| exprs.extract(x, from, 8));
        let both = exprs.concat(middle, low);
        assert_eq!(both, exprs.extract(x, 0, 16));
        let upper = exprs.concat(high, middle);
        assert_eq!(upper, exprs.extract(x, 8, 16));
        let apart = exprs.concat(high, low);
        assert_eq!(
            exprs.show(apart),
            "concat(extract(x:32, 16), extract(x:32, 0))"
        );
        assert_eq!(exprs.extract(apart, 8, 8), high);
    }

    #[test]
    fn an_expression_is_shown_with_its_widths_and_cut_off_when_long() {
        let mut exprs = Exprs::default();
        let x = exprs.unknown("x", 8);
        let number = exprs.constant(Bits::new(8, 0x1f));
        let mut sum = exprs.binary(Binary::Mul, x, number);
        assert_eq!(exprs.show(sum), "mul(x:8, 0x1f:8)");
        for length in 1..8 {
            sum = exprs.unknown(&"x".repeat(length), 8);
            for _ in 0..200 {
                sum = exprs.binary(Binary::Mul, sum, sum);
            }
            let text = exprs.show(sum);
            assert!(text.ends_with("...") && text.len() < 10_100);
        }
    }
}

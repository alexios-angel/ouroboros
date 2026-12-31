//! Whether conditions can hold together.
//!
//! A few numbers tried and the bits that are known answer many questions at
//! once. [Zorn](https://github.com/alexios-angel/zorn), a solver in pure Rust,
//! is asked the others.

use std::collections::BTreeMap;

use zorn_solver::{Answer as Found, Limits, Solver};
use zorn_term::{Bits, Op, Term, Terms};

use crate::expr::{Binary, Expr, Exprs, Node};

/// A number for every unknown, by its name.
pub type Model = BTreeMap<Box<str>, Bits>;

/// Whether conditions can hold together.
#[derive(Clone, PartialEq, Eq, Debug)]
pub enum Answer {
    /// They do for these numbers.
    Sat(Model),
    /// They never do.
    Unsat,
    /// The search gave up. That says nothing about the answer.
    Unknown,
}

impl Exprs {
    /// Every unknown under some expressions, with its width. Where two
    /// unknowns share a name they are one, as wide as the wider: the other
    /// has its low bits.
    #[must_use]
    pub fn unknowns(&self, roots: &[Expr]) -> BTreeMap<&str, u32> {
        let mut widths = BTreeMap::new();
        for expr in self.post_order(roots) {
            if let Node::Unknown { name, width } = self.node(expr) {
                let widest = widths.entry(&**name).or_insert(*width);
                *widest = (*widest).max(*width);
            }
        }
        widths
    }

    /// Whether all conditions are one when the unknowns have these numbers.
    #[must_use]
    pub fn hold(&self, conditions: &[Expr], model: &Model) -> bool {
        let found = self.evaluate(conditions, model);
        found.iter().all(Bits::is_one)
    }

    /// The first of a few simple choices of numbers for which all conditions
    /// hold.
    #[must_use]
    pub fn guess(&self, conditions: &[Expr]) -> Option<Model> {
        let unknowns = self.unknowns(conditions);
        let each = |number: &dyn Fn(u64, u32) -> Bits| -> Model {
            let numbered = (0..).zip(&unknowns);
            numbered
                .map(|(place, (name, width))| ((*name).into(), number(place, *width)))
                .collect()
        };
        let guesses = [
            each(&|_, width| Bits::zero(width)),
            each(&|_, width| Bits::ones(width)),
            each(&|_, width| Bits::one(width)),
            each(&|place, width| Bits::new(width, place + 2)),
        ];
        guesses
            .into_iter()
            .find(|guess| self.hold(conditions, guess))
    }

    /// Whether one of the conditions is zero whatever the unknowns are, as
    /// far as single bits show it.
    #[must_use]
    pub fn is_ruled_out(&self, conditions: &[Expr]) -> bool {
        let mut conditions = conditions.iter();
        conditions.any(|condition| self.known_bits(*condition).zeros.is_one())
    }

    /// Ask Zorn. It gives up after this many steps of its own, which is at
    /// the same place every time.
    #[must_use]
    pub fn search(&self, conditions: &[Expr], steps: u64) -> Answer {
        let mut solver = Solver::new();
        let mut asked = BTreeMap::new();
        for (name, width) in self.unknowns(conditions) {
            let terms = solver.terms_mut();
            let sort = terms.bit_vec_sort(width);
            asked.insert(name, terms.constant(name, sort));
        }
        let mut writer = Writer {
            exprs: self,
            terms: solver.terms_mut(),
            asked: &asked,
        };
        for formula in writer.formulas(conditions) {
            solver.assert(formula);
        }
        let limits = Limits {
            steps: Some(steps),
            ..Limits::default()
        };
        match solver.check(&[], &limits) {
            Found::Sat => Answer::Sat(numbers(&solver, asked)),
            Found::Unsat => Answer::Unsat,
            Found::Unknown(_) => Answer::Unknown,
        }
    }
}

/// Writes expressions as terms of Zorn's.
struct Writer<'a> {
    exprs: &'a Exprs,
    terms: &'a mut Terms,
    /// A constant of Zorn's for every unknown.
    asked: &'a BTreeMap<&'a str, Term>,
}

impl Writer<'_> {
    /// The conditions as formulas.
    fn formulas(&mut self, conditions: &[Expr]) -> Vec<Term> {
        let exprs = self.exprs;
        let made = exprs.each_from_its_operands(conditions, |expr, of: &[&Term]| {
            let operands: Vec<Term> = of.iter().map(|term| **term).collect();
            self.term(exprs.node(expr), &operands)
        });
        let conditions = conditions.iter();
        conditions
            .map(|condition| self.is_one(made[condition]))
            .collect()
    }

    /// One expression, when its operands are terms.
    fn term(&mut self, node: &Node, operands: &[Term]) -> Term {
        let (exprs, terms) = (self.exprs, &mut *self.terms);
        match node {
            Node::Const(number) => terms.bits(number),
            Node::Unknown { name, width } => {
                terms.make_indexed(Op::Extract, &[width - 1, 0], &[self.asked[&**name]])
            }
            Node::Binary(op, ..) => self.binary(*op, operands),
            Node::Not(_) => terms.make(Op::BvNot, operands),
            Node::Ite(..) => {
                let test = self.is_one(operands[0]);
                let ways = [test, operands[1], operands[2]];
                self.terms.make(Op::Ite, &ways)
            }
            Node::Extract { low, width, .. } => {
                terms.make_indexed(Op::Extract, &[low + width - 1, *low], operands)
            }
            Node::Concat(..) => terms.make(Op::Concat, operands),
            Node::ZeroExtend(a, width) => {
                terms.make_indexed(Op::ZeroExtend, &[width - exprs.width(*a)], operands)
            }
            Node::SignExtend(a, width) => {
                terms.make_indexed(Op::SignExtend, &[width - exprs.width(*a)], operands)
            }
        }
    }

    /// Whether a term of one bit is one.
    fn is_one(&mut self, bit: Term) -> Term {
        let one = self.terms.bits(&Bits::one(1));
        self.terms.make(Op::Eq, &[bit, one])
    }

    /// An operation on two terms. Zorn's comparisons are true or false, and ours
    /// are one or zero.
    fn binary(&mut self, op: Binary, operands: &[Term]) -> Term {
        let op = match op {
            Binary::Add => Op::BvAdd,
            Binary::Sub => Op::BvSub,
            Binary::Mul => Op::BvMul,
            Binary::And => Op::BvAnd,
            Binary::Or => Op::BvOr,
            Binary::Xor => Op::BvXor,
            Binary::Shl => Op::BvShl,
            Binary::LShr => Op::BvLshr,
            Binary::AShr => Op::BvAshr,
            Binary::UDiv => Op::BvUdiv,
            Binary::URem => Op::BvUrem,
            Binary::Eq => Op::BvComp,
            Binary::Ult => return self.truth(Op::BvUlt, operands),
            Binary::Slt => return self.truth(Op::BvSlt, operands),
        };
        self.terms.make(op, operands)
    }

    fn truth(&mut self, op: Op, operands: &[Term]) -> Term {
        let holds = self.terms.make(op, operands);
        let [one, zero] = [1, 0].map(|number| self.terms.bits(&Bits::new(1, number)));
        self.terms.make(Op::Ite, &[holds, one, zero])
    }
}

/// The number of each unknown, once the solver has found some.
fn numbers(solver: &Solver, asked: BTreeMap<&str, Term>) -> Model {
    let (terms, model) = (solver.terms(), solver.model().expect("the answer was sat"));
    let number = |term| {
        let function = terms.function(term).expect("a declared constant");
        model.apply(terms, function, &[]).as_bits().clone()
    };
    let asked = asked.into_iter();
    asked
        .map(|(name, term)| (name.into(), number(term)))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{NAMES, recipes};
    use proptest::prelude::*;

    /// More steps than any question of these tests needs.
    const ENOUGH: u64 = 10_000_000;

    /// Every choice of three numbers of a width.
    fn choices(width: u32) -> impl Iterator<Item = Model> {
        (0..1_u64 << (3 * width)).map(move |packed| {
            let number = |place| Bits::new(width, packed >> (width * place));
            let numbered = (0..).zip(NAMES);
            numbered
                .map(|(place, name)| (name.into(), number(place)))
                .collect()
        })
    }

    proptest! {
        /// Whether an expression can be a number is what trying every value
        /// says, and the numbers given make it so.
        #[test]
        fn an_answer_is_what_trying_every_value_gives(
            (width, recipe, wanted) in (1_u32..5).prop_flat_map(|width| (Just(width), recipes(width), any::<u64>()))
        ) {
            let mut exprs = Exprs::default();
            let built = recipe.build(&mut exprs, width);
            let wanted = exprs.constant(Bits::new(width, wanted));
            let conditions = [exprs.binary(Binary::Eq, built, wanted)];
            let reached = choices(width).any(|model| exprs.hold(&conditions, &model));
            match exprs.search(&conditions, ENOUGH) {
                Answer::Sat(model) => prop_assert!(reached && exprs.hold(&conditions, &model)),
                Answer::Unsat => prop_assert!(!reached),
                Answer::Unknown => prop_assert!(false, "{} is too hard", exprs.show(conditions[0])),
            }
            // What needs no search never says otherwise.
            if let Some(model) = exprs.guess(&conditions) {
                prop_assert!(exprs.hold(&conditions, &model));
            }
            prop_assert!(!(reached && exprs.is_ruled_out(&conditions)));
        }
    }

    /// Whether an expression is a number, as an expression.
    fn is(exprs: &mut Exprs, expr: Expr, number: &Bits) -> Expr {
        let number = exprs.constant(number.clone());
        exprs.binary(Binary::Eq, expr, number)
    }

    /// An expression for each thing that can be done with two numbers.
    fn one_of_each(exprs: &mut Exprs, x: Expr, y: Expr) -> Vec<Expr> {
        let mut built = Binary::ALL.map(|op| exprs.binary(op, x, y)).to_vec();
        let (is_less, both) = (exprs.binary(Binary::Ult, x, y), exprs.concat(x, y));
        built.extend([both, exprs.not(x), exprs.ite(is_less, x, y)]);
        built.extend([exprs.extract(both, 1, 2), exprs.zero_extend(x, 5)]);
        built.push(exprs.sign_extend(x, 5));
        built
    }

    /// Zorn is asked whether an expression can come to anything else than it
    /// does here, for each operation and every two numbers of two bits.
    #[test]
    fn an_operation_means_the_same_to_zorn() {
        let mut exprs = Exprs::default();
        let [x, y] = ["x", "y"].map(|name| exprs.unknown(name, 2));
        for expr in one_of_each(&mut exprs, x, y) {
            for model in choices(2) {
                let number = exprs.evaluate(&[expr], &model).remove(0);
                let is_number = is(&mut exprs, expr, &number);
                let mut conditions = vec![exprs.not(is_number)];
                conditions.push(is(&mut exprs, x, &model["x"]));
                conditions.push(is(&mut exprs, y, &model["y"]));
                let answer = exprs.search(&conditions, ENOUGH);
                assert_eq!(answer, Answer::Unsat, "{}", exprs.show(is_number));
            }
        }
    }

    /// The numbers that are guessed for `x` and `y`.
    fn guessed(exprs: &Exprs, conditions: &[Expr]) -> Option<[u64; 2]> {
        let model = exprs.guess(conditions)?;
        Some(["x", "y"].map(|name| model[name].to_u64().expect("eight bits")))
    }

    #[test]
    fn a_few_numbers_are_tried_in_one_order() {
        let mut exprs = Exprs::default();
        let [x, y] = ["x", "y"].map(|name| exprs.unknown(name, 8));
        let two = exprs.constant(Bits::new(8, 2));
        let is_zero = is(&mut exprs, x, &Bits::zero(8));
        let all = [
            exprs.binary(Binary::Eq, x, y),
            exprs.not(is_zero),
            exprs.binary(Binary::Ult, x, two),
        ];
        let found = [1, 2, 3].map(|count| guessed(&exprs, &all[..count]));
        assert_eq!(found, [Some([0, 0]), Some([255, 255]), Some([1, 1])]);
        let less = exprs.binary(Binary::Ult, x, y);
        assert_eq!(guessed(&exprs, &[less]), Some([2, 3]));
        let less = exprs.binary(Binary::Ult, y, x);
        assert_eq!(guessed(&exprs, &[less]), None);
    }

    #[test]
    fn one_condition_that_is_never_met_rules_all_out() {
        let mut exprs = Exprs::default();
        let x = exprs.unknown("x", 8);
        let [high, one] = [0xf0, 1].map(|number| exprs.constant(Bits::new(8, number)));
        let even = exprs.binary(Binary::And, x, high);
        let [maybe, never] = [x, even].map(|side| exprs.binary(Binary::Eq, side, one));
        assert!(exprs.is_ruled_out(&[maybe, never]));
        assert!(!exprs.is_ruled_out(&[maybe]));
        assert!(!exprs.is_ruled_out(&[]));
    }

    #[test]
    fn a_search_gives_up_at_the_same_step_every_time() {
        let mut exprs = Exprs::default();
        let [x, y] = ["x", "y"].map(|name| exprs.unknown(name, 32));
        let product = exprs.binary(Binary::Mul, x, y);
        let [one, prime] = [1, 0x7fff_ffff].map(|number| exprs.constant(Bits::new(32, number)));
        let conditions = [
            exprs.binary(Binary::Eq, product, prime),
            exprs.binary(Binary::Ult, one, x),
            exprs.binary(Binary::Ult, x, y),
        ];
        assert_eq!(exprs.search(&conditions, 50), Answer::Unknown);
        let found = exprs.search(&conditions, ENOUGH);
        assert!(matches!(&found, Answer::Sat(model) if exprs.hold(&conditions, model)));
        assert_eq!(exprs.search(&conditions, ENOUGH), found);
    }

    #[test]
    fn unknowns_of_one_name_are_one_number() {
        let mut exprs = Exprs::default();
        let [narrow, wide] = [8, 16].map(|width| exprs.unknown("x", width));
        let widened = exprs.zero_extend(narrow, 16);
        let number = exprs.constant(Bits::new(16, 0x1234));
        let is_number = exprs.binary(Binary::Eq, wide, number);
        let same = exprs.binary(Binary::Eq, widened, wide);
        assert_eq!(exprs.search(&[same, is_number], ENOUGH), Answer::Unsat);
        let low = exprs.constant(Bits::new(8, 0x34));
        let is_low = exprs.binary(Binary::Eq, narrow, low);
        let model = Model::from([("x".into(), Bits::new(16, 0x1234))]);
        assert_eq!(
            exprs.search(&[is_low, is_number], ENOUGH),
            Answer::Sat(model)
        );
    }
}

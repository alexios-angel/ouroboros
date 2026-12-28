//! What expressions come to: their numbers once every unknown has one, and the
//! bits that are the same whatever the unknowns are.

use zorn_term::Bits;

use crate::check::Model;
use crate::expr::{Binary, Expr, Exprs, Node};

/// The bits of an expression that are surely zero, and those that are surely
/// one.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Known {
    /// One for each bit that is zero.
    pub zeros: Bits,
    /// One for each bit that is one.
    pub ones: Bits,
}

impl Exprs {
    /// The number of each root when the unknowns have these numbers. One
    /// without a number is zero, and one narrower than its number has the low
    /// bits of it.
    #[must_use]
    pub fn evaluate(&self, roots: &[Expr], model: &Model) -> Vec<Bits> {
        let numbers =
            self.each_from_its_operands(roots, |expr, of| number_of(self.node(expr), of, model));
        roots.iter().map(|root| numbers[root].clone()).collect()
    }

    /// The bits of an expression that don't hang on its unknowns.
    #[must_use]
    pub fn known_bits(&self, root: Expr) -> Known {
        let known = self.each_from_its_operands(&[root], |expr, of| self.known_from(expr, of));
        known[&root].clone()
    }

    /// The same, when that of the operands is known.
    fn known_from(&self, expr: Expr, of: &[&Known]) -> Known {
        let width = self.width(expr);
        let nothing = || Known {
            zeros: Bits::zero(width),
            ones: Bits::zero(width),
        };
        match self.node(expr) {
            Node::Const(number) => Known {
                zeros: number.not(),
                ones: number.clone(),
            },
            Node::Unknown { .. } | Node::SignExtend(..) => nothing(),
            Node::Binary(op, _, b) => match self.number(*b) {
                Some(by) if matches!(op, Binary::Shl | Binary::LShr) => of[0].shifted(*op, by),
                _ => of[0].with(*op, of[1]).unwrap_or_else(nothing),
            },
            Node::Not(_) => Known {
                zeros: of[0].ones.clone(),
                ones: of[0].zeros.clone(),
            },
            Node::Ite(..) => Known {
                zeros: of[1].zeros.and(&of[2].zeros),
                ones: of[1].ones.and(&of[2].ones),
            },
            Node::Extract { low, .. } => of[0].each(|bits| bits.extract(low + width - 1, *low)),
            Node::Concat(..) => Known {
                zeros: of[0].zeros.concat(&of[1].zeros),
                ones: of[0].ones.concat(&of[1].ones),
            },
            Node::ZeroExtend(a, _) => {
                let more = width - self.width(*a);
                Known {
                    zeros: Bits::ones(more).concat(&of[0].zeros),
                    ones: of[0].ones.zero_extend(more),
                }
            }
        }
    }
}

/// What an expression comes to when its operands come to these numbers.
fn number_of(node: &Node, of: &[&Bits], model: &Model) -> Bits {
    match node {
        Node::Const(number) => number.clone(),
        Node::Unknown { name, width } => {
            let given = model.get(name).map(Bits::to_biguint);
            Bits::from_biguint(*width, given.unwrap_or_default())
        }
        Node::Binary(op, ..) => op.of(of[0], of[1]),
        Node::Not(_) => of[0].not(),
        Node::Ite(..) if of[0].is_one() => of[1].clone(),
        Node::Ite(..) => of[2].clone(),
        Node::Extract { low, width, .. } => of[0].extract(low + width - 1, *low),
        Node::Concat(..) => of[0].concat(of[1]),
        Node::ZeroExtend(_, width) => of[0].zero_extend(width - of[0].width()),
        Node::SignExtend(_, width) => of[0].sign_extend(width - of[0].width()),
    }
}

impl Known {
    fn each(&self, change: impl Fn(&Bits) -> Bits) -> Self {
        Self {
            zeros: change(&self.zeros),
            ones: change(&self.ones),
        }
    }

    /// Moved by a number that is known, up or down. What comes in is zeros.
    fn shifted(&self, op: Binary, by: &Bits) -> Self {
        let all = Bits::ones(by.width());
        let kept = op.of(&all, by);
        Self {
            zeros: op.of(&self.zeros, by).or(&kept.not()),
            ones: op.of(&self.ones, by),
        }
    }

    /// What an operation leaves known of two sides. None for nothing.
    fn with(&self, op: Binary, other: &Self) -> Option<Self> {
        let (zeros, ones) = match op {
            Binary::And => (self.zeros.or(&other.zeros), self.ones.and(&other.ones)),
            Binary::Or => (self.zeros.and(&other.zeros), self.ones.or(&other.ones)),
            Binary::Xor => (
                self.zeros.and(&other.zeros).or(&self.ones.and(&other.ones)),
                self.zeros.and(&other.ones).or(&self.ones.and(&other.zeros)),
            ),
            Binary::Add | Binary::Sub | Binary::Mul => {
                // The low bits that are zero in both stay zero.
                let low = self.zeros.and(&other.zeros).trailing_ones();
                let width = self.zeros.width();
                let above = Bits::ones(width).shl(&Bits::new(width, low.into()));
                (above.not(), Bits::zero(width))
            }
            Binary::Eq => {
                let apart = self.zeros.and(&other.ones).or(&self.ones.and(&other.zeros));
                (Bits::new(1, (!apart.is_zero()).into()), Bits::zero(1))
            }
            Binary::Shl
            | Binary::LShr
            | Binary::AShr
            | Binary::UDiv
            | Binary::URem
            | Binary::Ult
            | Binary::Slt => return None,
        };
        Some(Self { zeros, ones })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The highest bit first: `?` for one that isn't known.
    fn shown(exprs: &Exprs, expr: Expr) -> String {
        let known = exprs.known_bits(expr);
        let widths = [&known.zeros, &known.ones].map(Bits::width);
        assert_eq!(widths, [exprs.width(expr); 2]);
        let is_set = |bits: &Bits, at| bits.extract(at, at).is_one();
        let bits = (0..exprs.width(expr)).rev();
        let bits = bits.map(
            |at| match (is_set(&known.zeros, at), is_set(&known.ones, at)) {
                (false, false) => '?',
                (true, false) => '0',
                (false, true) => '1',
                (true, true) => 'X',
            },
        );
        bits.collect()
    }

    /// An unknown whose two low bits are zero, and one with two bits set.
    fn half_known(exprs: &mut Exprs) -> [Expr; 2] {
        let [x, y] = ["x", "y"].map(|name| exprs.unknown(name, 4));
        let [high, set] = [12, 5].map(|number| exprs.constant(Bits::new(4, number)));
        let odd = exprs.binary(Binary::Or, y, set);
        [exprs.binary(Binary::And, x, high), odd]
    }

    #[test]
    fn a_bit_is_known_when_both_sides_settle_it() {
        let mut exprs = Exprs::default();
        let [even, odd] = half_known(&mut exprs);
        let sides = [even, odd].map(|expr| shown(&exprs, expr));
        assert_eq!(sides, ["??00", "?1?1"]);
        let settled = [
            (Binary::And, "??00"),
            (Binary::Or, "?1?1"),
            (Binary::Xor, "???1"),
            (Binary::Add, "????"),
            (Binary::Shl, "????"),
            (Binary::Eq, "0"),
            (Binary::Ult, "?"),
        ];
        for (op, bits) in settled {
            let made = exprs.binary(op, even, odd);
            assert_eq!(shown(&exprs, made), bits, "{}", exprs.show(made));
        }
    }

    #[test]
    fn a_number_on_one_side_settles_more_bits() {
        let mut exprs = Exprs::default();
        let [even, odd] = half_known(&mut exprs);
        let settled = [
            (Binary::Add, even, 12, "??00"),
            (Binary::Sub, even, 12, "??00"),
            (Binary::Mul, even, 12, "??00"),
            (Binary::Eq, even, 1, "0"),
            (Binary::Eq, odd, 12, "0"),
            (Binary::Eq, even, 4, "?"),
            (Binary::Xor, odd, 5, "?0?0"),
            (Binary::Shl, odd, 2, "?100"),
            (Binary::LShr, odd, 2, "00?1"),
            (Binary::AShr, odd, 2, "????"),
        ];
        for (op, side, number, bits) in settled {
            let number = exprs.constant(Bits::new(4, number));
            let made = exprs.binary(op, side, number);
            assert_eq!(shown(&exprs, made), bits, "{}", exprs.show(made));
        }
    }

    #[test]
    fn a_bit_that_only_moves_stays_known() {
        let mut exprs = Exprs::default();
        let [even, odd] = half_known(&mut exprs);
        let (test, both) = (exprs.unknown("t", 1), exprs.concat(even, odd));
        let moved = [
            (both, "??00?1?1"),
            (exprs.extract(both, 1, 4), "0?1?"),
            (exprs.not(odd), "?0?0"),
            (exprs.ite(test, both, both), "??00?1?1"),
            (exprs.ite(test, even, odd), "????"),
            (exprs.zero_extend(odd, 6), "00?1?1"),
            (exprs.sign_extend(odd, 6), "??????"),
        ];
        for (made, bits) in moved {
            assert_eq!(shown(&exprs, made), bits, "{}", exprs.show(made));
        }
        let five = exprs.constant(Bits::new(4, 5));
        let either = exprs.ite(test, odd, five);
        assert_eq!(
            [five, either].map(|expr| shown(&exprs, expr)),
            ["0101", "?1?1"]
        );
    }

    #[test]
    fn an_unknown_without_a_number_is_zero_and_a_narrow_one_has_its_low_bits() {
        let mut exprs = Exprs::default();
        let [wide, narrow] = [16, 8].map(|width| exprs.unknown("x", width));
        let other = exprs.unknown("y", 8);
        let model = Model::from([("x".into(), Bits::new(16, 0x1234))]);
        let numbers = exprs.evaluate(&[wide, narrow, other], &model);
        let expected = [(16, 0x1234), (8, 0x34), (8, 0)];
        assert_eq!(
            numbers,
            expected.map(|(width, number)| Bits::new(width, number))
        );
    }
}

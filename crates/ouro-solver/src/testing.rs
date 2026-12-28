//! Made-up expressions for the tests.

use proptest::prelude::*;
use proptest::sample::select;

use crate::{Binary, Bits, Expr, Exprs};

/// How to build an expression, and what it has to come to.
#[derive(Clone, Debug)]
pub(crate) enum Recipe {
    Number(u64),
    Unknown(usize),
    Binary(Binary, Box<[Recipe; 2]>),
    Not(Box<Recipe>),
    Negate(Box<Recipe>),
    /// Two that are compared, then what to take when it holds and when not.
    Ite(Binary, Box<[Recipe; 4]>),
    /// As many bits as every expression has, out of two side by side that
    /// were widened by one bit.
    Part {
        low: u32,
        is_signed: bool,
        sides: Box<[Recipe; 2]>,
    },
}

pub(crate) const NAMES: [&str; 3] = ["x", "y", "z"];

/// Recipes of a few levels for expressions of a width.
pub(crate) fn recipes(width: u32) -> impl Strategy<Value = Recipe> {
    let leaf = prop_oneof![
        any::<u64>().prop_map(Recipe::Number),
        (0..NAMES.len()).prop_map(Recipe::Unknown),
    ];
    leaf.prop_recursive(3, 24, 4, move |inner| {
        let two = || (inner.clone(), inner.clone()).prop_map(|(a, b)| Box::new([a, b]));
        let four = (two(), two()).prop_map(|(a, b)| {
            let ([a, b], [c, d]) = (*a, *b);
            Box::new([a, b, c, d])
        });
        prop_oneof![
            4 => (select(&Binary::ALL[..11]), two()).prop_map(|(op, sides)| Recipe::Binary(op, sides)),
            1 => inner.clone().prop_map(|one| Recipe::Not(one.into())),
            1 => inner.clone().prop_map(|one| Recipe::Negate(one.into())),
            1 => (select(&Binary::ALL[11..]), four).prop_map(|(op, sides)| Recipe::Ite(op, sides)),
            1 => (0..=width, any::<bool>(), two())
                .prop_map(|(low, is_signed, sides)| Recipe::Part { low, is_signed, sides }),
        ]
    })
}

impl Recipe {
    /// What it is made of.
    fn under(&self) -> &[Self] {
        match self {
            Self::Number(_) | Self::Unknown(_) => &[],
            Self::Not(a) | Self::Negate(a) => std::slice::from_ref(a),
            Self::Binary(_, sides) | Self::Part { sides, .. } => &**sides,
            Self::Ite(_, sides) => &**sides,
        }
    }

    pub(crate) fn build(&self, exprs: &mut Exprs, width: u32) -> Expr {
        let of = self.under().iter().map(|one| one.build(exprs, width));
        let of: Vec<_> = of.collect();
        match self {
            Self::Number(number) => exprs.constant(Bits::new(width, *number)),
            Self::Unknown(name) => exprs.unknown(NAMES[*name], width),
            Self::Binary(op, _) => exprs.binary(*op, of[0], of[1]),
            Self::Not(_) => exprs.not(of[0]),
            Self::Negate(_) => exprs.negate(of[0]),
            Self::Ite(op, _) => {
                let test = exprs.binary(*op, of[0], of[1]);
                exprs.ite(test, of[2], of[3])
            }
            Self::Part { low, is_signed, .. } => {
                let both = exprs.concat(of[0], of[1]);
                let wider = if *is_signed {
                    exprs.sign_extend(both, 2 * width + 1)
                } else {
                    exprs.zero_extend(both, 2 * width + 1)
                };
                exprs.extract(wider, *low, width)
            }
        }
    }

    /// The number the recipe says, worked out without an [`Exprs`].
    pub(crate) fn number(&self, unknowns: &[Bits; 3]) -> Bits {
        let of = self.under().iter().map(|one| one.number(unknowns));
        let (of, width) = (of.collect::<Vec<_>>(), unknowns[0].width());
        match self {
            Self::Number(number) => Bits::new(width, *number),
            Self::Unknown(name) => unknowns[*name].clone(),
            Self::Binary(op, _) => op.of(&of[0], &of[1]),
            Self::Not(_) => of[0].not(),
            Self::Negate(_) => of[0].neg(),
            Self::Ite(op, _) if op.of(&of[0], &of[1]).is_one() => of[2].clone(),
            Self::Ite(..) => of[3].clone(),
            Self::Part { low, is_signed, .. } => {
                let both = of[0].concat(&of[1]);
                let wider = if *is_signed {
                    both.sign_extend(1)
                } else {
                    both.zero_extend(1)
                };
                wider.extract(low + width - 1, *low)
            }
        }
    }
}

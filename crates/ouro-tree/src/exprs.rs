//! What several passes ask of an expression, and how a truth is turned over.

use crate::around::Around;
use crate::text::Texts;
use crate::tree::{Callee, ExprId, ExprKind, Operator, Prefix, Tree, VarId};
use crate::ty::Ty;

impl Callee {
    /// The name of the library function that is called. None where it is one
    /// of the program's own, or what a value is the address of.
    #[must_use]
    pub fn library<'a>(self, texts: &'a Texts, around: &'a dyn Around) -> Option<&'a str> {
        match self {
            Self::Named(name) => Some(texts.get(name)),
            Self::Function(address) => around.library(address),
            Self::Value(_) => None,
        }
    }
}

impl Operator {
    /// Whether a comparison holds of two numbers. Nothing else does.
    pub(crate) const fn holds(self, left: i128, right: i128) -> bool {
        match self {
            Self::Equal => left == right,
            Self::NotEqual => left != right,
            Self::Less => left < right,
            Self::LessEqual => left <= right,
            Self::Greater => left > right,
            Self::GreaterEqual => left >= right,
            _ => false,
        }
    }

    /// What an operator makes of two whole numbers, before that is kept as a
    /// type has it. None for one that divides, shifts or asks something.
    pub(crate) fn worked_out(self, left: i128, right: i128) -> Option<i128> {
        match self {
            Self::Add => Some(left.wrapping_add(right)),
            Self::Sub => Some(left.wrapping_sub(right)),
            Self::Mul => Some(left.wrapping_mul(right)),
            Self::And => Some(left & right),
            Self::Or => Some(left | right),
            Self::Xor => Some(left ^ right),
            _ => None,
        }
    }
}

/// The lowest bits of a number, of which there are 64 at most.
pub(crate) fn lowest_bits(number: i128, wide: u32) -> u64 {
    let above = u64::BITS.saturating_sub(wide);
    let kept = (number as u64).checked_shl(above);
    kept.map_or(0, |bits| bits >> above)
}

impl Tree {
    /// What a type of whole numbers keeps of a number, as C converts it. None
    /// for any other type.
    pub(crate) fn kept_as(&self, number: i128, ty: Ty) -> Option<i128> {
        let (bits, is_signed) = self.types.bare(ty).whole()?;
        let above = 128_u32.checked_sub(bits)?;
        let cut = number << above;
        Some(match (bits, is_signed) {
            // Any number but 0 is true.
            (1, _) => i128::from(number != 0),
            (_, true) => cut >> above,
            (_, false) => (cut as u128 >> above) as i128,
        })
    }

    /// How many bits a whole number has, or the one a place holds, by whatever
    /// name its type goes. 0 for anything else.
    #[must_use]
    pub fn whole_bits(&self, expr: ExprId) -> u32 {
        let bare = self.types.bare(self[expr].ty);
        bare.whole().map_or(0, |(bits, _)| bits)
    }

    /// Whether working an expression out does nothing but give a value, so
    /// that nobody can tell whether it is done.
    #[must_use]
    pub fn is_idle(&self, expr: ExprId) -> bool {
        !self.any_under(expr, &|part| self.acts(part))
    }

    /// What is cast, where an expression is a cast.
    #[must_use]
    pub fn before_cast(&self, expr: ExprId) -> Option<ExprId> {
        match self[expr].kind {
            ExprKind::Cast(inner) | ExprKind::Implied(inner) => Some(inner),
            _ => None,
        }
    }

    /// What gives the lowest `wide` bits of a whole number, past the casts that
    /// keep those.
    pub(crate) fn lowest(&self, mut value: ExprId, wide: u32) -> ExprId {
        while let Some(inner) = self.before_cast(value)
            && self.whole_bits(value).min(self.whole_bits(inner)) >= wide
        {
            value = inner;
        }
        value
    }

    /// Whether an expression gives a floating-point number.
    pub(crate) fn is_real(&self, expr: ExprId) -> bool {
        self.types.bare(self[expr].ty).real_bits().is_some()
    }

    /// The variable that an expression reads.
    pub(crate) fn read_var_of(&self, expr: ExprId) -> Option<VarId> {
        let is_read = matches!(self[expr].kind, ExprKind::Read(_));
        self.var_of(expr).filter(|_| is_read)
    }

    /// Whether an expression, or one under it, reads a variable.
    pub(crate) fn reads_var(&self, expr: ExprId, var: VarId) -> bool {
        self.any_under(expr, &|part| self.read_var_of(part) == Some(var))
    }

    /// The variable that an assignment `x = y` copies, as it is or as a whole
    /// number just as wide.
    #[must_use]
    pub fn copied(&self, assign: ExprId) -> Option<VarId> {
        let ExprKind::Assign(_, place, mut value) = self[assign].kind else {
            return None;
        };
        let wide = self.whole_bits(place);
        let keeps_all = |expr| wide != 0 && self.whole_bits(expr) == wide;
        while let Some(inner) = self.before_cast(value)
            && keeps_all(value)
            && keeps_all(inner)
        {
            value = inner;
        }
        self.read_var_of(value)
    }

    /// The opposite of a truth that is only asked whether it is 0, made by
    /// changing its expression where that can be.
    pub fn negated(&mut self, expr: ExprId) -> ExprId {
        if let ExprKind::Unary(Prefix::IsFalse, inner) = self[expr].kind {
            return inner;
        }
        if let Some(kind) = self.turned_over(expr) {
            self[expr].kind = kind;
            return expr;
        }
        self.unary(Prefix::IsFalse, expr)
    }

    /// The same for a truth whose number is asked for as well: `!x` turns over to
    /// `x` then only where that is 0 or 1.
    pub(crate) fn negated_number(&mut self, expr: ExprId) -> ExprId {
        match self[expr].kind {
            ExprKind::Unary(Prefix::IsFalse, inner) if !self.is_truth(inner) => {
                self.unary(Prefix::IsFalse, expr)
            }
            _ => self.negated(expr),
        }
    }

    /// What says the opposite of a comparison, or of truths that are joined.
    /// None for anything else, and for a comparison of floating-point numbers:
    /// a NaN is neither less than a number nor not less.
    fn turned_over(&mut self, expr: ExprId) -> Option<ExprKind> {
        let ExprKind::Binary(op, left, right) = self[expr].kind else {
            return None;
        };
        if op.joins() {
            // By De Morgan: both sides turn over, and what joins them.
            let (left, right) = (self.negated(left), self.negated(right));
            return Some(ExprKind::Binary(op.flipped(), left, right));
        }
        let op = op.opposite().filter(|_| !self.is_real(left))?;
        Some(ExprKind::Binary(op, left, right))
    }

    /// Whether an expression is a truth, 0 or 1.
    #[must_use]
    pub fn is_truth(&self, expr: ExprId) -> bool {
        self[expr].ty == Ty::BOOL
    }

    /// The truth that a value is, by itself or made a whole number.
    pub(crate) fn truth_in(&self, value: ExprId) -> Option<ExprId> {
        Some(self.before_whole(value)).filter(|truth| self.is_truth(*truth))
    }

    /// What a value was before it was made a whole number of more than one bit:
    /// 0 and 1 stay what they were.
    pub(crate) fn before_whole(&self, value: ExprId) -> ExprId {
        let inner = self.before_cast(value);
        inner
            .filter(|_| self.whole_bits(value) > 1)
            .unwrap_or(value)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_type_keeps_of_a_number_what_it_has_room_for() {
        let tree = Tree::default();
        let kept = |number, ty| tree.kept_as(number, ty);
        assert_eq!(kept(300, Ty::unsigned(8)), Some(44));
        assert_eq!(kept(200, Ty::int(8, true)), Some(-56));
        assert_eq!(kept(-1, Ty::unsigned(64)), Some(0xffff_ffff_ffff_ffff));
        let truths = [0, 1, 2].map(|number| kept(number, Ty::BOOL));
        assert_eq!(truths, [0, 1, 1].map(Some));
        assert_eq!(kept(1, Ty::real(64)), None);
    }

    #[test]
    fn an_operator_works_out_two_numbers() {
        use Operator::{Add, And, Div, Mul, Or, Sub, Xor};
        let made = [Add, Sub, Mul, And, Or, Xor, Div].map(|op| op.worked_out(6, 3));
        let known = [9, 3, 18, 2, 7, 5].map(Some);
        assert_eq!((&made[..6], made[6]), (&known[..], None));
    }
}

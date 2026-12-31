//! Which values are sure to be the same number, though each was worked out by
//! itself.

use ouro_core::Opcode::{
    self, IntEqual, IntLess, IntLessEqual, IntNotEqual, IntSLess, IntSLessEqual,
};
use ouro_ir::ValueId;
use ouro_ir::kinds::Kind;

use super::Raiser;

/// The comparison that holds where one does not, and whether it has the sides
/// the other way round.
const fn opposite(opcode: Opcode) -> Option<(Opcode, bool)> {
    match opcode {
        IntEqual => Some((IntNotEqual, false)),
        IntNotEqual => Some((IntEqual, false)),
        IntLess => Some((IntLessEqual, true)),
        IntLessEqual => Some((IntLess, true)),
        IntSLess => Some((IntSLessEqual, true)),
        IntSLessEqual => Some((IntSLess, true)),
        _ => None,
    }
}

impl Raiser<'_> {
    /// Whether two values are the same, or are worked out in the same way
    /// where they are read.
    pub(crate) fn is_same(&self, one: ValueId, other: ValueId) -> bool {
        one == other
            || self.worked_out(one, other).is_some_and(|[one, other]| {
                self.function[one].kind() == self.function[other].kind()
                    && self.are_same(one, other, false)
            })
    }

    /// The operations that work out two values of one width where those are
    /// read. None where one has a variable, which may be set to anything.
    fn worked_out(&self, one: ValueId, other: ValueId) -> Option<[ouro_ir::OpId; 2]> {
        let is_there = |value| self.in_place.has(value);
        if !is_there(one) || !is_there(other) || self.bits(one) != self.bits(other) {
            return None;
        }
        Some([self.function.maker(one)?, self.function.maker(other)?])
    }

    /// Whether two operations read the same, or do so when the second one's
    /// values are taken from the last to the first.
    fn are_same(&self, one: ouro_ir::OpId, other: ouro_ir::OpId, is_crossed: bool) -> bool {
        let [one, other] = [one, other].map(|op| self.function[op].operands());
        let count = other.len();
        let side = |at: usize| if is_crossed { count - 1 - at } else { at };
        let mut sides = one.iter().enumerate();
        one.len() == count && sides.all(|(at, value)| self.is_same(*value, other[side(at)]))
    }

    /// Whether two truths are the same, or one is just what the other is not.
    /// None where neither is sure.
    pub(crate) fn asks_same(&self, one: ValueId, other: ValueId) -> Option<bool> {
        let ([one, other], is_turned) = self.under_both(one, other);
        if self.is_same(one, other) {
            return Some(!is_turned);
        }
        let [first, second] = self.worked_out(one, other)?;
        let Kind::Compute(opcode) = self.function[first].kind() else {
            return None;
        };
        let (opposite, is_crossed) = opposite(*opcode)?;
        let is_opposite = *self.function[second].kind() == opposite;
        (is_opposite && self.are_same(first, second, is_crossed)).then_some(is_turned)
    }

    /// The values that two truths pass on, and whether just one of them turns
    /// that over.
    fn under_both(&self, one: ValueId, other: ValueId) -> ([ValueId; 2], bool) {
        let mut is_turned = false;
        let under = [one, other].map(|mut value| {
            while let Some((inner, turns)) = self.truth_under(value) {
                is_turned ^= turns;
                value = inner;
            }
            value
        });
        (under, is_turned)
    }
}

//! What C makes of operators, and what that needs of their sides.

use super::{Convert, Given, INT};
use crate::tree::{ExprId, Operator, Prefix};
use crate::ty::Ty;

/// Two values and the operator between them, with the type of what it gives.
#[derive(Clone, Copy)]
pub struct Operation {
    pub op: Operator,
    pub sides: [ExprId; 2],
    pub ty: Ty,
}

/// Whether the low bits of what an operator gives depend on nothing but the low
/// bits of its sides.
const fn is_low(op: Operator) -> bool {
    use Operator::{Add, And, Mul, Or, Sub, Xor};
    matches!(op, Add | Sub | Mul | And | Or | Xor)
}

/// Operators between two values.
impl Convert<'_> {
    pub fn binary(&mut self, operation: Operation) -> Given {
        let Operation { op, sides, ty } = operation;
        let [left, right] = sides;
        self.expr(left);
        self.expr(right);
        if op.joins() {
            self.asked(left);
            self.asked(right);
            return Given::exactly(INT);
        }
        if let Some(to) = self.tree.types.pointee(ty) {
            self.reached(left, to);
            self.exact(right);
            return Given::exactly(ty);
        }
        if matches!(op, Operator::And | Operator::Or | Operator::Xor)
            && self.tree.constant_of(right).is_some()
        {
            self.given[right.index()] = self.constant(right, true);
        }
        let types = sides.map(|side| self.given(side).ty);
        if types.iter().any(|ty| self.is_address(*ty)) {
            return self.on_addresses(operation);
        }
        if types.iter().any(|ty| self.is_real(*ty)) {
            return self.on_reals(operation);
        }
        match op {
            Operator::Left | Operator::Right => self.shift(operation),
            _ if is_low(op) => self.low(operation),
            _ => self.whole(operation),
        }
    }

    fn on_reals(&mut self, Operation { op, sides, .. }: Operation) -> Given {
        use Operator::{Add, Div, Mul, Sub};
        let [one, other] = sides.map(|side| self.exact(side).ty);
        let is_number = matches!(op, Add | Sub | Mul | Div);
        Given::exactly(if is_number {
            self.worked_out(one, other)
        } else {
            INT
        })
    }

    /// An operator that takes an address for a number.
    fn on_addresses(&mut self, operation: Operation) -> Given {
        let Operation { op, sides, ty } = operation;
        if !is_low(op) {
            return self.beside_address(operation);
        }
        for side in sides {
            if self.is_address(self.given(side).ty) {
                self.cast(side, ty);
            }
        }
        self.low(operation)
    }

    /// An operator that asks for the whole of an address and of what stands
    /// beside it. C compares two addresses, and one with 0, as they are.
    fn beside_address(&mut self, operation: Operation) -> Given {
        let Operation { op, sides, .. } = operation;
        let [one, other] = sides.map(|side| self.given(side).ty);
        let addresses = [one, other].map(|ty| self.is_address(ty));
        if addresses == [true, true] {
            if !self.goes_for(one, other) && one != self.anywhere() {
                self.cast(sides[1], one);
            }
            return Given::exactly(INT);
        }
        let [address, number] = if addresses[1] {
            [sides[1], sides[0]]
        } else {
            sides
        };
        let is_equality = matches!(op, Operator::Equal | Operator::NotEqual);
        if is_equality && self.is_zero(number) {
            return Given::exactly(INT);
        }
        self.cast(address, Ty::unsigned(self.around.widths().address));
        self.whole(operation)
    }

    /// An operator whose low bits are right in any type wide enough to hold
    /// them.
    fn low(&mut self, operation: Operation) -> Given {
        let Operation { op, sides, ty } = operation;
        if self.bits(self.shared(sides)) < self.bits(ty) {
            // An `int` would lose what goes past its width.
            let is_constant = self.tree.constant_of(sides[0]).is_some();
            self.cast(sides[usize::from(is_constant)], ty);
        }
        let shared = self.shared(sides);
        if shared == self.tree.types.number(ty) {
            return Given::exactly(shared);
        }
        let [one, other] = sides.map(|side| self.given(side).is_exact && self.is_positive(side));
        let is_exact = match op {
            Operator::And => one || other,
            Operator::Or | Operator::Xor => one && other,
            _ => one && other && self.stays_within(operation),
        };
        Given {
            ty: shared,
            is_exact,
        }
    }

    fn shift(&mut self, Operation { op, sides, ty }: Operation) -> Given {
        let [value, count] = sides;
        self.exact(count);
        if op == Operator::Right {
            let given = self.exact(value).ty;
            return Given::exactly(self.tree.types.number(given).promoted());
        }
        let mut made = self.tree.types.number(self.given(value).ty).promoted();
        if made.bits() < Some(self.bits(ty)) {
            let given = self.cast(value, ty).ty;
            made = self.tree.types.number(given).promoted();
        }
        let is_exact = made == self.tree.types.number(ty);
        Given { ty: made, is_exact }
    }

    /// A division or a comparison, which asks for the whole of both its sides,
    /// in the type that the tree's own types make: a side that C would read as
    /// another number is cast.
    fn whole(&mut self, operation: Operation) -> Given {
        let Operation { op, sides, .. } = operation;
        let [one, other] = sides.map(|side| self.tree[side].ty);
        let meant = self.worked_out(one, other);
        for side in sides {
            if self.agrees(operation, meant) {
                break;
            }
            let own = self.tree[side].ty;
            let is_narrow = self.bits(own) < 32;
            self.cast(side, if is_narrow { own } else { meant });
        }
        let is_number = matches!(op, Operator::Div | Operator::Rem);
        Given::exactly(if is_number { self.shared(sides) } else { INT })
    }

    /// Whether C reads both sides of a division or a comparison as the numbers
    /// they are in the type `meant`.
    fn agrees(&self, Operation { op, sides, .. }: Operation, meant: Ty) -> bool {
        let shared = self.shared(sides);
        let is_equality = matches!(op, Operator::Equal | Operator::NotEqual);
        let is_same = shared == meant || is_equality && shared.bits() == meant.bits();
        let is_exact = sides.map(|side| self.given(side).is_exact);
        let fills = sides.map(|side| Some(self.bits_of(side)) >= meant.bits());
        if is_same && (is_exact[0] || fills[0]) && (is_exact[1] || fills[1]) {
            return true;
        }
        let is_positive = sides.iter().all(|side| self.is_positive(*side));
        is_exact == [true, true] && (is_positive || meant.is_signed() && shared.is_signed())
    }

    /// The type that C works an operator out in whose sides are of two types.
    fn worked_out(&self, one: Ty, other: Ty) -> Ty {
        let types = &self.tree.types;
        types.number(one).shared(types.number(other))
    }

    /// The type that C works what is made of two values out in.
    fn shared(&self, sides: [ExprId; 2]) -> Ty {
        let [one, other] = sides.map(|side| self.given(side).ty);
        self.worked_out(one, other)
    }
}

/// Other operators.
impl Convert<'_> {
    /// A value set to a place, or worked out with what is there.
    pub fn assign(&mut self, op: Option<Operator>, place: ExprId, value: ExprId) -> Given {
        self.found_by(place);
        self.expr(value);
        let held = self.tree[place].ty;
        match op {
            None => self.fit(value, held),
            Some(Operator::Left | Operator::Right) => _ = self.exact(value),
            Some(_) if self.is_address(held) => _ = self.exact(value),
            Some(_) if self.is_address(self.given(value).ty) => _ = self.cast(value, held),
            Some(op) if is_low(op) => {}
            Some(_) => self.agree(value, held),
        }
        self.unchanged(held)
    }

    /// Have the value of `place /= value` be a number of the type of the place.
    fn agree(&mut self, value: ExprId, held: Ty) {
        let given = self.exact(value).ty;
        let is_signed = |ty| self.tree.types.number(ty).is_signed();
        let is_read_right = !is_signed(held) && self.is_positive(value);
        if !is_read_right && !self.worked_out(given, held).is_signed() {
            self.cast(value, held);
        }
    }

    pub fn unary(&mut self, op: Prefix, value: ExprId, ty: Ty) -> Given {
        self.expr(value);
        if op == Prefix::IsFalse {
            self.asked(value);
            return Given::exactly(INT);
        }
        let given = self.given(value);
        if self.is_real(given.ty) {
            return given;
        }
        let promoted = |ty| self.tree.types.number(ty).promoted();
        let mut made = promoted(given.ty);
        if made.bits() < Some(self.bits(ty)) || self.is_address(given.ty) {
            let given = self.cast(value, ty).ty;
            made = self.tree.types.number(given).promoted();
        }
        let is_exact = made == self.tree.types.number(ty);
        Given { ty: made, is_exact }
    }

    /// A cast that the tree has.
    pub fn cast_of(&mut self, value: ExprId, ty: Ty) -> Given {
        self.expr(value);
        let word = self.around.widths().address;
        if self.is_address(ty) {
            self.whole_address(value);
        } else if self.is_address(self.given(value).ty) {
            if self.bits(ty) != word {
                self.cast(value, Ty::unsigned(word));
            }
        } else if ty == Ty::BOOL {
            self.asked(value);
        } else if self.is_real(ty) || self.bits(ty) > self.bits_of(value) {
            self.exact(value);
        }
        self.unchanged(ty)
    }

    /// A cast that is not written, as C makes it: what is read is what it is
    /// of.
    pub fn implied(&mut self, value: ExprId, ty: Ty) -> Given {
        self.expr(value);
        let mut given = self.given(value);
        if self.is_address(given.ty) || self.is_address(ty) {
            return given;
        }
        let types = &self.tree.types;
        let (to, from) = (types.number(ty), types.number(self.tree[value].ty));
        let is_real = to.real_bits().is_some();
        if to.bits() > from.bits() || is_real {
            given = self.exact(value);
        }
        given.is_exact &= is_real || to.keeps_every(from);
        given
    }

    /// `test ? then : other`.
    pub fn choose(&mut self, test: ExprId, arms: [ExprId; 2], ty: Ty) -> Given {
        self.expr(test);
        self.asked(test);
        for arm in arms {
            self.expr(arm);
            self.fit(arm, ty);
        }
        if self.is_address(ty) {
            return Given::exactly(ty);
        }
        let mut shared = self.shared(arms);
        let is_kept = shared.is_signed() || arms.iter().all(|arm| self.is_positive(*arm));
        let holds = |arm: &ExprId| self.given(*arm).is_exact && self.holds(ty, *arm);
        if shared.real_bits().is_some() || is_kept && arms.iter().all(holds) {
            return Given::exactly(shared);
        }
        if shared.bits() < Some(self.bits(ty)) {
            self.cast(arms[0], ty);
            shared = self.shared(arms);
        }
        let is_exact = shared == self.tree.types.number(ty);
        Given {
            ty: shared,
            is_exact,
        }
    }
}

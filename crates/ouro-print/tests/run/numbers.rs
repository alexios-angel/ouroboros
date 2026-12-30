//! What conversions and operators make of values, as C has them.

use std::cmp::Ordering;

use ouro_tree::{Operator, Ty, Type, Types};

use super::Halt;

/// The bits of a value, which are those of a `double` for every floating-point
/// number. None where nothing is known of it.
pub type Value = Option<u64>;

/// Works out what depends on the types of a tree.
#[derive(Clone, Copy)]
pub struct Numbers<'t>(pub &'t Types);

impl Numbers<'_> {
    fn whole(self, ty: Ty) -> Option<(u32, bool)> {
        self.0.bare(ty).whole()
    }

    pub fn is_real(self, ty: Ty) -> bool {
        self.0.bare(ty).real_bits().is_some()
    }

    /// How many bytes a type has. A structure counts as many as an address:
    /// none is held as a whole here.
    pub fn size(self, ty: Ty) -> u64 {
        let bare = self.0.bare(ty);
        if let Type::Array(of, count) = self.0.get(bare) {
            return self.size(of) * count;
        }
        bare.bits().map_or(8, |bits| u64::from(bits.div_ceil(8)))
    }

    /// The number one, with its type, as it is added to a value of a type.
    pub fn one_for(self, ty: Ty) -> (u64, Ty) {
        if self.is_real(ty) {
            (1f64.to_bits(), ty)
        } else {
            (1, Ty::INT)
        }
    }

    /// As much of a whole number as a type holds: of a truth, whether it is
    /// something else than 0.
    pub fn fit(self, number: i128, ty: Ty) -> Value {
        match self.whole(ty) {
            Some((1, _)) => Some(u64::from(number != 0)),
            Some((65.., _)) => None,
            Some((bits, _)) => Some(number as u64 & u64::MAX >> (64 - bits)),
            None => Some(number as u64),
        }
    }

    /// The whole number that bits are, with the sign its type has.
    pub fn number(self, value: u64, ty: Ty) -> i128 {
        match self.whole(ty) {
            Some((bits @ 1..=64, true)) => {
                let above = 64 - bits;
                i128::from((value << above) as i64 >> above)
            }
            _ => i128::from(value),
        }
    }

    /// Whether a value is something else than 0.
    pub fn is_true(self, value: u64, ty: Ty) -> bool {
        if self.is_real(ty) {
            return f64::from_bits(value) != 0.0;
        }
        value != 0
    }

    /// A value as one of another type.
    #[expect(clippy::cast_precision_loss, reason = "C rounds here as well")]
    pub fn converted(self, value: u64, from: Ty, to: Ty) -> Value {
        if self.whole(to) == Some((1, false)) {
            return Some(u64::from(self.is_true(value, from)));
        }
        match (self.is_real(from), self.is_real(to)) {
            (false, false) => self.fit(self.number(value, from), to),
            (false, true) => Some(self.rounded(self.number(value, from) as f64, to)),
            (true, false) => self.fit(f64::from_bits(value) as i128, to),
            (true, true) => Some(self.rounded(f64::from_bits(value), to)),
        }
    }

    /// A floating-point number as exactly as a type holds it.
    fn rounded(self, real: f64, ty: Ty) -> u64 {
        let is_short = self.0.bare(ty).real_bits() == Some(32);
        let real = if is_short {
            f64::from(real as f32)
        } else {
            real
        };
        real.to_bits()
    }

    /// A value as a call is given it: C makes an `int` of a shorter number.
    pub fn given(self, value: u64, ty: Ty) -> u64 {
        match self.whole(ty) {
            Some((..32, _)) => u64::from(self.number(value, ty) as u32),
            _ => value,
        }
    }

    /// The bits that memory has for a value.
    pub fn stored(self, value: u64, ty: Ty) -> u64 {
        if self.0.bare(ty).real_bits() == Some(32) {
            return u64::from((f64::from_bits(value) as f32).to_bits());
        }
        value
    }

    /// The value that memory has as some bits.
    pub fn loaded(self, bits: u64, ty: Ty) -> u64 {
        if self.0.bare(ty).real_bits() == Some(32) {
            return f64::from(f32::from_bits(bits as u32)).to_bits();
        }
        bits
    }

    /// The type that C works two whole numbers out in.
    fn common(self, sides: [Ty; 2]) -> Ty {
        let sides = sides.map(|ty| match self.whole(ty) {
            Some((..32, _)) => (32, true),
            Some(known) => known,
            None => (64, false),
        });
        let bits = sides[0].0.max(sides[1].0);
        let is_signed = sides.iter().all(|(own, signed)| *signed || *own < bits);
        Ty::int(bits, is_signed)
    }

    /// What an operator makes of two values with their types, as a value of
    /// another.
    pub fn worked(self, op: Operator, sides: [(u64, Ty); 2], ty: Ty) -> Result<Value, Halt> {
        let types = sides.map(|(_, ty)| ty);
        if self.is_real(types[0]) {
            let reals = sides.map(|(value, _)| f64::from_bits(value));
            return Ok(self.worked_of_reals(op, reals, ty));
        }
        let is_shift = matches!(op, Operator::Left | Operator::Right);
        let common = self.common(types);
        let numbers = sides.map(|(value, own)| {
            let number = self.number(value, own);
            if is_shift {
                return Some(number);
            }
            let value = self.fit(number, common)?;
            Some(self.number(value, common))
        });
        let [Some(left), Some(right)] = numbers else {
            return Ok(None);
        };
        let made = self.next_to(op, [left, right], types, ty);
        let made = made.map_or_else(|| of_numbers(op, left, right), Ok)?;
        Ok(self.fit(made, ty))
    }

    fn worked_of_reals(self, op: Operator, [left, right]: [f64; 2], ty: Ty) -> Value {
        let real = match op {
            Operator::Add => left + right,
            Operator::Sub => left - right,
            Operator::Mul => left * right,
            Operator::Div => left / right,
            _ => return holds(op, left.partial_cmp(&right)).map(u64::from),
        };
        Some(self.rounded(real, ty))
    }

    /// An address some items further on or back. None for any other sum, as one
    /// that is a number of its own counts bytes.
    fn next_to(self, op: Operator, sides: [i128; 2], types: [Ty; 2], ty: Ty) -> Option<i128> {
        let ([left, right], size) = (sides, self.item(ty)?);
        match (op, types.map(|ty| self.item(ty).is_some())) {
            (Operator::Add, [true, false]) => Some(left + right * size),
            (Operator::Add, [false, true]) => Some(left * size + right),
            (Operator::Sub, [true, false]) => Some(left - right * size),
            _ => None,
        }
    }

    /// How many bytes one more of an address is.
    fn item(self, ty: Ty) -> Option<i128> {
        let to = self.0.pointee(ty)?;
        Some(i128::from(self.size(to)))
    }
}

fn of_numbers(op: Operator, left: i128, right: i128) -> Result<i128, Halt> {
    let shift = right.clamp(0, 127);
    Ok(match op {
        Operator::Add => left + right,
        Operator::Sub => left - right,
        Operator::Mul => left.wrapping_mul(right),
        Operator::Div | Operator::Rem if right == 0 => return Err(Halt),
        Operator::Div => left / right,
        Operator::Rem => left % right,
        Operator::And => left & right,
        Operator::Or => left | right,
        Operator::Xor => left ^ right,
        Operator::Left => left << shift,
        Operator::Right => left >> shift,
        _ => i128::from(holds(op, Some(left.cmp(&right))).ok_or(Halt)?),
    })
}

/// Whether a comparison holds of two that stand in an order. A NaN stands in
/// none with anything.
fn holds(op: Operator, order: Option<Ordering>) -> Option<bool> {
    Some(match op {
        Operator::Equal => order == Some(Ordering::Equal),
        Operator::NotEqual => order != Some(Ordering::Equal),
        Operator::Less => order.is_some_and(Ordering::is_lt),
        Operator::LessEqual => order.is_some_and(Ordering::is_le),
        Operator::Greater => order.is_some_and(Ordering::is_gt),
        Operator::GreaterEqual => order.is_some_and(Ordering::is_ge),
        _ => return None,
    })
}

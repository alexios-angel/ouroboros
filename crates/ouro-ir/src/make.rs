//! Operations that more than one step makes: those of p-code, by the same
//! rules for what can't be (a value of no bytes, or of too many), and a
//! switch.

use std::ops::Range;

use ouro_core::Opcode::{self, Piece, SubPiece};

use crate::Stop;
use crate::function::{BlockId, Function, NewOp, OpId, TypeId, ValueId};
use crate::kinds::{Cf, High, Pcode};
use crate::place::Place;
use ouro_core::number::{Number, mask};

/// The type of a value `size` bytes wide. There is none of no bytes, or of
/// more than a width can say.
pub(crate) fn int_type(function: &mut Function, size: u64) -> Result<TypeId, Stop> {
    match u32::try_from(size) {
        Ok(size) if (1..1 << 27).contains(&size) => Ok(function.int_type(size)),
        _ => Err(Stop::NotRepeated("a value of no bytes, or of too many")),
    }
}

/// The present contents of a place.
pub(crate) fn read_of(function: &mut Function, place: Place) -> Result<OpId, Stop> {
    let ty = int_type(function, u64::from(place.size))?;
    Ok(function.make(Pcode::Read { varnode: place }, &[], ty))
}

/// `value` put into a place.
pub(crate) fn write_of(function: &mut Function, place: Place, value: ValueId) -> OpId {
    function.create(NewOp::reading(Pcode::Write { varnode: place }, &[value]))
}

/// A number cut to `size` bytes. A constant wider than a number is the number
/// as it is.
pub(crate) fn constant_of(
    function: &mut Function,
    number: Number,
    size: u32,
) -> Result<OpId, Stop> {
    let ty = int_type(function, u64::from(size))?;
    let number = mask(size).map_or(number, |mask| number & mask);
    Ok(function.make_constant(ty, number))
}

/// A computation with a result `size` bytes wide.
pub(crate) fn compute(
    function: &mut Function,
    opcode: Opcode,
    inputs: &[ValueId],
    size: u64,
) -> Result<OpId, Stop> {
    let ty = int_type(function, size)?;
    Ok(function.make(opcode, inputs, ty))
}

/// One case of a switch: its number, where it leads and what it hands on.
pub(crate) type Case = (i64, BlockId, Vec<ValueId>);

/// A branch with any number of cases. It reads the flag, then what the
/// default is handed, then what each case is; it leads to the default and
/// then to each case.
pub(crate) fn switch(
    function: &mut Function,
    flag: ValueId,
    cases: &[Case],
    default: (BlockId, &[ValueId]),
) -> OpId {
    let mut operands = vec![flag];
    operands.extend_from_slice(default.1);
    let mut successors = vec![default.0];
    let mut handed = vec![default.1.len() as u32];
    for (_, block, values) in cases {
        operands.extend_from_slice(values);
        successors.push(*block);
        handed.push(values.len() as u32);
    }
    let cases = cases.iter().map(|(number, ..)| *number).collect();
    let made = NewOp::reading(Cf::Switch { cases, handed }, &operands);
    function.create(made.leading_to(&successors))
}

/// Makes operations, and puts each right before the same one.
pub(crate) struct Before<'a> {
    pub function: &'a mut Function,
    pub op: OpId,
}

impl Function {
    /// To make operations right before `op`.
    pub(crate) const fn before(&mut self, op: OpId) -> Before<'_> {
        Before { function: self, op }
    }
}

impl Before<'_> {
    /// Put an operation there that is in no block yet.
    pub(crate) fn put(&mut self, made: OpId) -> Result<(), Stop> {
        self.function.insert_before(made, self.op)
    }

    fn value(&mut self, made: OpId) -> Result<ValueId, Stop> {
        self.put(made)?;
        Ok(self.function.result(made))
    }

    /// A number cut to `size` bytes.
    pub(crate) fn constant(&mut self, number: Number, size: u32) -> Result<ValueId, Stop> {
        let made = constant_of(self.function, number, size)?;
        self.value(made)
    }

    /// The name of an address `size` bytes wide.
    pub(crate) fn name(&mut self, name: High, size: u32) -> Result<ValueId, Stop> {
        let ty = int_type(self.function, size.into())?;
        let made = self.function.make(name, &[], ty);
        self.value(made)
    }

    /// A computation as wide as the first value it reads.
    pub(crate) fn compute(
        &mut self,
        opcode: Opcode,
        inputs: [ValueId; 2],
    ) -> Result<ValueId, Stop> {
        let size = self.function.size_of(inputs[0])?;
        let made = compute(self.function, opcode, &inputs, size.into())?;
        self.value(made)
    }

    /// Some of the bytes of a value, counted from the lowest.
    pub(crate) fn part(&mut self, value: ValueId, bytes: Range<u32>) -> Result<ValueId, Stop> {
        match self.function.constant(value) {
            Some(number) => self.constant(number >> (8 * bytes.start), bytes.end - bytes.start),
            None => self.cut(value, bytes),
        }
    }

    /// The same, with an operation that cuts them out even where the value is
    /// a number.
    pub(crate) fn cut(&mut self, value: ValueId, bytes: Range<u32>) -> Result<ValueId, Stop> {
        let skipped = self.constant(Number::from(bytes.start), 4)?;
        let size = bytes.end - bytes.start;
        let made = compute(self.function, SubPiece, &[value, skipped], size.into())?;
        self.value(made)
    }

    /// Two values put together, the upper bytes first.
    pub(crate) fn join(&mut self, high: ValueId, low: ValueId) -> Result<ValueId, Stop> {
        let size = self.function.size_of(high)? + self.function.size_of(low)?;
        let made = compute(self.function, Piece, &[high, low], size.into())?;
        self.value(made)
    }

    /// Have `value` take the place of what the operation at hand makes, and
    /// that go.
    pub(crate) fn replace(self, value: ValueId) -> Result<(), Stop> {
        let old = self.function.result(self.op);
        self.function.replace_all_uses_with(old, value);
        self.function.erase_op(self.op, true)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{back, x86_function};

    #[test]
    fn two_values_of_any_width_are_put_together() {
        let mut function = x86_function(&back(&["rax"]));
        let op = function.ops_in_order().pop().unwrap();
        let mut before = function.before(op);
        let [high, low] = [4, 2].map(|size| before.constant(Number::from(1_u32), size).unwrap());
        let joined = before.join(high, low).unwrap();
        assert_eq!(function.size_of(joined).ok(), Some(6));
    }
}

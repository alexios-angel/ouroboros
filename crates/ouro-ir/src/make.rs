//! The operations of p-code, made as lifting and the steps to SSA form both
//! need them, by the same rules for what can't be: a value of no bytes, a
//! constant wider than a number holds.

use ouro_core::Opcode;

use crate::Stop;
use crate::function::{Function, NewOp, OpId, TypeId, ValueId};
use crate::kinds::Pcode;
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

/// A number cut to `size` bytes.
pub(crate) fn constant_of(
    function: &mut Function,
    number: Number,
    size: u32,
) -> Result<OpId, Stop> {
    let ty = int_type(function, u64::from(size))?;
    let mask = mask(size).ok_or(Stop::NotRepeated("a constant wider than a number holds"))?;
    Ok(function.make_constant(ty, number & mask))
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

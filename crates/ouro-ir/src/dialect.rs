//! The operations of the `pcode` dialect, made as `dialects/pcode.py` makes
//! them.
//!
//! Lifting and the steps that make SSA form both make reads, writes,
//! constants and computations, and both go by the same rules for what the
//! Python would refuse: a value of no bytes, a constant wider than a number
//! holds.

use crate::Stop;
use crate::carried::{Carried, More, Place};
use crate::function::{Function, NewOp, OpId, TypeId, ValueId};
use crate::kinds::{READ, WRITE};
use crate::number::{Number, mask};

/// The type of a value `size` bytes wide: `int_type`. A type of no bytes, or
/// of more than a width can say, is left to the Python.
pub(crate) fn int_type(function: &mut Function, size: u64) -> Result<TypeId, Stop> {
    match u32::try_from(size) {
        Ok(size) if (1..1 << 27).contains(&size) => Ok(function.int_type(size)),
        _ => Err(Stop::NotRepeated("a value of no bytes, or of too many")),
    }
}

/// `ReadOp.of`: the present contents of a place.
pub(crate) fn read_of(function: &mut Function, place: Place) -> Result<OpId, Stop> {
    let ty = int_type(function, u64::from(place.size))?;
    let carried = function.records.id_of(Carried {
        at: None,
        more: More::Place(place),
    });
    Ok(function.create(NewOp::reading(READ, &[]).making(&[ty]).carrying(carried)))
}

/// `WriteOp.of`: `value` put into a place.
pub(crate) fn write_of(function: &mut Function, place: Place, value: ValueId) -> OpId {
    let carried = function.records.id_of(Carried {
        at: None,
        more: More::Place(place),
    });
    function.create(NewOp::reading(WRITE, &[value]).carrying(carried))
}

/// `ConstOp.of`: a number cut to `size` bytes.
pub(crate) fn constant_of(
    function: &mut Function,
    number: Number,
    size: u32,
) -> Result<OpId, Stop> {
    let ty = int_type(function, u64::from(size))?;
    let mask = mask(size).ok_or(Stop::NotRepeated("a constant wider than a number holds"))?;
    Ok(function.make_constant(ty, number & mask))
}

/// `compute`: a computation with a result `size` bytes wide.
pub(crate) fn compute(
    function: &mut Function,
    opcode: u32,
    inputs: &[ValueId],
    size: u64,
) -> Result<OpId, Stop> {
    let ty = int_type(function, size)?;
    Ok(function.make(opcode, inputs, ty))
}

//! What a computation was given, and what the computations before it were.

use crate::Stop;
use crate::function::{Function, Operands, ValueId};
use ouro_core::Opcode::{self, IntAdd};
use ouro_core::number::{Number, ZERO};

/// Both of exactly two inputs.
pub(crate) fn two(values: &[ValueId]) -> Result<(ValueId, ValueId), Stop> {
    match values {
        [x, y] => Ok((*x, *y)),
        _ => Err(Stop::NotRepeated(
            "a computation that has not just two inputs",
        )),
    }
}

/// The input at one place.
pub(crate) fn at(values: &[ValueId], index: usize) -> Result<ValueId, Stop> {
    values
        .get(index)
        .copied()
        .ok_or(Stop::NotRepeated("a computation with too few inputs"))
}

/// The inputs of the computation that made `value`, if it is of this kind,
/// where they are.
fn made_of(function: &Function, value: ValueId, opcode: Opcode) -> Option<&[ValueId]> {
    let maker = &function[function.maker(value)?];
    (maker.kind == opcode).then_some(&maker.operands[..])
}

/// The inputs of the computation that made `value`, if it is of this kind.
pub(crate) fn inputs_of(function: &Function, value: ValueId, opcode: Opcode) -> Option<Operands> {
    made_of(function, value, opcode).map(Operands::from_slice)
}

/// The two inputs of the computation that made `value`, if it is of this kind.
pub(crate) fn sides(
    function: &Function,
    value: ValueId,
    opcode: Opcode,
) -> Result<Option<(ValueId, ValueId)>, Stop> {
    let Some(found) = made_of(function, value, opcode) else {
        return Ok(None);
    };
    Ok(Some((at(found, 0)?, at(found, 1)?)))
}

/// A value as another one and the constant added to it.
pub(crate) fn apart(function: &Function, value: ValueId) -> Result<(ValueId, Number), Stop> {
    if let Some((base, added)) = sides(function, value, IntAdd)?
        && let Some(number) = function.constant(added)
    {
        return Ok((base, number));
    }
    Ok((value, ZERO))
}

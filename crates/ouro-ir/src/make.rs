//! Operations that more than one step makes: those of p-code, by the same
//! rules for what can't be (a value of no bytes, or of too many), and a
//! switch.

use ouro_core::Opcode;

use crate::Stop;
use crate::function::{BlockId, Function, NewOp, OpId, TypeId, ValueId};
use crate::kinds::{Cf, Pcode};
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

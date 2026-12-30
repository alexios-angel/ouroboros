//! Which of its result registers a function hands something back in.
//!
//! A calling convention hands whole numbers back in one register and
//! floating-point numbers in another. Nothing in the code of a function says
//! which of the two its caller looks at. So it is read off what the function
//! leaves there: a result is made for the return, while the other register
//! holds what is left of earlier work.
//!
//! ponytail: a rule of thumb. A function that stores a number and also returns
//! it is taken to only store it. Types read from debug information would
//! settle that.

use ouro_core::number::ZERO;

use crate::conventions::Conventions;
use crate::function::{Function, ValueId};
use crate::pairs::is_untouched;
use crate::stop::Stop;
use crate::web::{Web, is_width, makes_real, opcode_of};

/// How wide the floating-point number is that the function hands back. None
/// when it hands back a whole number, or nothing.
pub(crate) fn result_width(
    function: &Function,
    conventions: &Conventions,
) -> Result<Option<u32>, Stop> {
    let mut exits = function.exits();
    exits.retain(|exit| function[*exit].operands.len() > 1);
    if exits.is_empty() {
        return Ok(None);
    }
    let handed = |index: usize| {
        let values = exits.iter().map(|exit| function[*exit].operands[index]);
        Web::of(function, values.collect(), conventions.pointer)
    };
    let (whole, real) = (handed(0)?, handed(1)?);
    let mut made = whole.leaves.clone();
    made.retain(|leaf| !is_untouched(function, *leaf, conventions.integer_result));
    let Some(width) = real.width()? else {
        let is_alone = made.is_empty() && is_a_small_constant(&real)?;
        return Ok((is_alone && !real.is_stored()).then_some(8));
    };
    let is_the_result = if made.is_empty() {
        !real.is_stored()
    } else {
        outweighs(&real, &whole, made)?
    };
    Ok(is_the_result.then_some(width))
}

/// Whether a function that leaves `made` of its own in the register for whole
/// numbers, beside a number in the other one, hands back the number.
fn outweighs(real: &Web<'_>, whole: &Web<'_>, mut made: Vec<ValueId>) -> Result<bool, Stop> {
    let function = real.function;
    // The register for whole numbers may only have been the way to the other one.
    let is_constant = |leaf: ValueId| function.constant(leaf).is_some();
    made.retain(|leaf| is_constant(*leaf) || !real.leaves.contains(leaf));
    let is_real = |leaf: &ValueId| opcode_of(function, *leaf).is_some_and(makes_real);
    if made.is_empty()
        || made.iter().any(is_real)
        || (whole.is_used() && real.is_only_handed_on()?)
    {
        return Ok(true);
    }
    let is_called = |leaf: &ValueId| {
        let maker = function.maker(*leaf);
        maker.is_some_and(|maker| function[maker].kind.is_call())
    };
    let is_left_over = made.iter().all(is_called) || !whole.readers_outside_the_frame().is_empty();
    Ok(real.readers_outside_the_frame().is_empty() && is_left_over)
}

/// Whether a web shows a constant, and none that is of another width than
/// numbers have.
fn is_a_small_constant(web: &Web<'_>) -> Result<bool, Stop> {
    let mut found = false;
    for leaf in &web.leaves {
        let known = web.function.constant(*leaf);
        found |= known.is_some();
        let is_zero = known.unwrap_or(ZERO) == ZERO;
        if !is_zero && !is_width(web.function.size_of(*leaf)?) {
            return Ok(false);
        }
    }
    Ok(found)
}

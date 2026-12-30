//! Which of its result registers a function hands something back in.
//!
//! A calling convention hands whole numbers back in one register and
//! floating-point numbers in another. Whenever a function returns there is
//! something in both, if only what is left of earlier work, and nothing in
//! its code says which of the two its caller looks at. Three clues tell:
//!
//! - A compiler leaves out what nobody reads. So what a function works out for
//!   nothing but the return is read by whoever called it.
//! - A result is there on every way out. A register that still holds, on one
//!   of them, what the caller had in it is none, unless a caller is known to
//!   read it. A call that never comes back is no way out.
//! - A call may leave anything in either register, so what it left says little.
//!
//! ponytail: rules of thumb. A function that stores a number and also returns
//! it, while it leaves the other register alone, is taken to only store it.
//! Types read from debug information would settle that.

use std::iter::successors;

use ouro_core::Opcode::Piece;
use ouro_core::number::ZERO;

use crate::conventions::Conventions;
use crate::function::{Function, OpId, ValueId};
use crate::inputs::inputs_of;
use crate::kinds::{Kind, Pcode};
use crate::pairs::{SECOND, is_untouched};
use crate::place::Place;
use crate::reals::read_width;
use crate::stop::Stop;
use crate::web::{Web, gives_real, is_width, makes_real, opcode_of, shows_real};

/// How wide the floating-point number is that the function hands back. None
/// when it hands back a whole number, or nothing.
pub(crate) fn result_width(
    function: &Function,
    conventions: &Conventions,
) -> Result<Option<u32>, Stop> {
    if leaves_with_nothing(function) {
        return Ok(None);
    }
    let mut exits = ways_out(function);
    exits.retain(|exit| function[*exit].operands.len() > 1);
    let handed = |index: usize| {
        let values = exits.iter().map(|exit| function[*exit].operands[index]);
        Web::of(function, values.collect(), conventions.pointer)
    };
    let (whole, real) = (handed(0)?, handed(1)?);
    let Some(width) = number_in(&real, conventions)? else {
        return Ok(None);
    };
    let is_the_result = is_the_result(&whole, &real, conventions.integer_result)?;
    Ok(is_the_result.then_some(width))
}

/// Whether the function hands back what its returns name first, which comes in
/// `register`. It does not when that is on some way out what the caller had
/// there, unless that may have been its first argument, given back, or
/// `is_read` says that a caller may read it.
pub(crate) fn hands_back(
    function: &Function,
    conventions: &Conventions,
    (register, is_read): (Option<Place>, bool),
) -> Result<bool, Stop> {
    if leaves_with_nothing(function) {
        return Ok(false);
    }
    let exits = ways_out(function).into_iter();
    let handed = exits.filter_map(|exit| function[exit].operands.first().copied());
    let handed: Vec<_> = handed.collect();
    let upper =
        (handed.iter()).filter_map(|value| inputs_of(function, *value, Piece)?.first().copied());
    let upper = Web::of(function, upper.collect(), conventions.pointer)?;
    let web = Web::of(function, handed, conventions.pointer)?;
    // One number in two registers is there where one half of it is.
    let second = conventions.results.get(SECOND).copied();
    let is_argument = register.is_some_and(|register| conventions.integers.contains(&register));
    let is_there = if is_argument || is_read {
        is_there_once
    } else {
        is_there
    };
    Ok(is_there(&web, register) || is_there(&upper, second))
}

/// Whether some value of a web is in `register` on some way out.
fn is_there_once(web: &Web<'_>, register: Option<Place>) -> bool {
    let is_left = |leaf: &ValueId| is_untouched(web.function, *leaf, register);
    !web.leaves.iter().all(is_left)
}

/// Whether the values of a web are in `register` on every way out.
fn is_there(web: &Web<'_>, register: Option<Place>) -> bool {
    let is_left = |leaf: &ValueId| is_untouched(web.function, *leaf, register);
    !web.leaves.is_empty() && !web.leaves.iter().any(is_left)
}

/// Whether some way out surely hands back nothing. That is so where the
/// function jumps to one that comes back with nothing.
fn leaves_with_nothing(function: &Function) -> bool {
    let mut exits = function.exits().into_iter();
    exits.any(|exit| function[exit].operands.is_empty())
}

/// The returns that tell what the function hands back. One at the address of a
/// call may be for a callee that never comes back. When nothing is known of
/// what that gives, it says nothing of the other ways out.
fn ways_out(function: &Function) -> Vec<OpId> {
    let mut exits = function.exits();
    exits.retain(|exit| {
        let mut values = function[*exit].operands.iter();
        let is_nothing = values.all(|value| is_lost(function, *value));
        !(is_nothing && is_at_a_call(function, *exit))
    });
    exits
}

/// Whether nothing is known of a value, or of either half of it.
fn is_lost(function: &Function, value: ValueId) -> bool {
    let is_it = |value: &ValueId| is_untouched(function, *value, None);
    let halves = inputs_of(function, value, Piece);
    is_it(&value) || halves.is_some_and(|halves| halves.iter().all(is_it))
}

/// Whether a return comes right after a call and at the same address.
fn is_at_a_call(function: &Function, exit: OpId) -> bool {
    let mut before = successors(function[exit].prev, |op| function[*op].prev);
    // What nothing is known of after a call is made right after it, and what is
    // given back in two registers is put together there.
    let is_made_there =
        |op: &OpId| function[*op].kind == Pcode::Undef || function[*op].kind == Piece;
    let last = before.find(|op| !is_made_there(op));
    let call = last.filter(|op| function[*op].kind.is_call());
    call.is_some_and(|call| function[call].at == function[exit].at)
}

/// How wide the number is that the register for them holds. None when that
/// holds something else, or on some way out what the caller had in it.
fn number_in(real: &Web<'_>, conventions: &Conventions) -> Result<Option<u32>, Stop> {
    for leaf in &real.leaves {
        if is_left_alone(real.function, *leaf, conventions)? {
            return Ok(None);
        }
    }
    let constant = is_a_small_constant(real)?.then_some(8);
    Ok(real.width()?.or(constant))
}

/// Whether a value is what a register for floating-point numbers held as the
/// function was called, and no parameter: the function reads no number there.
fn is_left_alone(
    function: &Function,
    value: ValueId,
    conventions: &Conventions,
) -> Result<bool, Stop> {
    match function.maker(value).map(|maker| &function[maker].kind) {
        Some(Kind::Pcode(Pcode::Undef)) => Ok(true),
        Some(Kind::Pcode(Pcode::Input { varnode })) => {
            let start = |place: &Place| (place.space, place.offset);
            let mut reals = conventions.reals.iter();
            let is_theirs = reals.any(|real| start(real) == start(varnode));
            Ok(is_theirs && read_width(function, value)?.is_none())
        }
        _ => Ok(false),
    }
}

/// Whether the number in `real` is what the function hands back, and not what
/// is in `register`, the one for whole numbers.
fn is_the_result(whole: &Web<'_>, real: &Web<'_>, register: Option<Place>) -> Result<bool, Stop> {
    let function = whole.function;
    let is_real = |leaf: &ValueId| opcode_of(function, *leaf).is_some_and(makes_real);
    if whole.leaves.iter().any(is_real) {
        // That register was the number's way to the other one.
        return Ok(true);
    }
    let is_made = is_made_for_the_return(real)?;
    let mut leaves = whole.leaves.iter();
    if leaves.any(|leaf| is_untouched(function, *leaf, register)) {
        return Ok(is_made || !real.is_stored()?);
    }
    Ok(is_made && !is_whole(whole, real)?)
}

/// Whether a web shows a number that is worked out for the return alone.
fn is_made_for_the_return(real: &Web<'_>) -> Result<bool, Stop> {
    for leaf in real.made_for_the_return()? {
        if shows_real(real.function, leaf)? && !gives_real(real.function, leaf) {
            return Ok(true);
        }
    }
    Ok(false)
}

/// Whether the register for whole numbers holds something that is worked out
/// for the return alone, and not on its way to the other one, or nothing but
/// constants.
fn is_whole(whole: &Web<'_>, real: &Web<'_>) -> Result<bool, Stop> {
    let function = whole.function;
    if (whole.leaves.iter()).all(|leaf| is_plain_constant(function, *leaf)) {
        return Ok(true);
    }
    let is_called = |leaf: ValueId| {
        let maker = function.maker(leaf);
        maker.is_some_and(|maker| function[maker].kind.is_call())
    };
    let mut made = whole.made_for_the_return()?.into_iter();
    Ok(made.any(|leaf| !is_called(leaf) && !real.leaves.contains(&leaf)))
}

/// Whether a value is a constant that nothing takes for an address.
fn is_plain_constant(function: &Function, value: ValueId) -> bool {
    let is_address = |kind: &Kind| *kind == Pcode::Load || *kind == Pcode::Store;
    let mut readers = function.readers(value);
    function.constant(value).is_some()
        && !readers.any(|read| read.index == 0 && is_address(&function[read.op].kind))
}

/// Whether a web shows a constant, and nothing that is of another width than
/// numbers have, but for a zero.
fn is_a_small_constant(web: &Web<'_>) -> Result<bool, Stop> {
    let mut found = false;
    for leaf in &web.leaves {
        let known = web.function.constant(*leaf);
        found |= known.is_some();
        if known != Some(ZERO) && !is_width(web.function.size_of(*leaf)?) {
            return Ok(false);
        }
    }
    Ok(found)
}

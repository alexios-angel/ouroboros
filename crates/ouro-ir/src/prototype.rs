//! What each call passes, and what the function itself takes and hands back:
//! `passes/pcode/prototype.py`.
//!
//! SSA form hands every call all the argument registers of the calling
//! convention. [`trim_calls`] cuts each call down to the arguments its callee
//! takes: as many as the Python knows it to take ([`Calls`]), or as many as
//! the caller set. [`trim_returns`] and [`own_signature`] then see what the
//! function hands back, and the second counts the parameters it reads. A
//! result that takes two registers (`passes/pcode/pairs.py`) is not repeated here:
//! a function that may have one to do with is left to the Python.

use rustc_hash::FxHashSet;

use crate::Stop;
use crate::carried::{Carried, More, Place};
use crate::function::{Def, Function, NewOp, OpId, Operands, TypeId, ValueId};
use crate::kinds::opcode::{INT_ADD, INT_MULT, INT_SUB, INT_ZEXT, SUBPIECE};
use crate::kinds::{CALL, CALLIND, HIGH_CALL, INPUT, LOAD, RETURN, UNDEF};
use crate::number::Number;
use crate::reals;
use crate::ssa::{Conventions, Runs};

/// How many blocks a value is followed through, from one that hands it on to
/// the next. The Python follows one as deep as its interpreter lets it, which
/// is some hundreds of blocks; a function that goes deeper than this is left
/// to it.
const DEEPEST: usize = 200;

/// How the number of arguments a call passes is found: the ways of
/// `argument_count`.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Count {
    /// The callee's own signature, or the table of library functions, says
    /// how many.
    Exactly(u32),
    /// A library function that takes a format: how many arguments it always
    /// takes, and which of them is the format. Each conversion in the
    /// format's text is one argument more.
    Formatted {
        /// The arguments it always takes.
        fixed: u32,
        /// Which argument is the format, the first being 0.
        format: u32,
    },
    /// A library's header says how many there are, and that more may follow:
    /// that many, or as many as the caller set if those are more.
    AtLeast(u32),
    /// A C++ name states its parameters. It does not say whether an object
    /// comes first, so one more is kept when the caller set one more.
    Mangled(u32),
    /// Nothing is known of the callee: as many as the caller set.
    AsSet,
}

impl Count {
    /// The way the Python names by this number, with the two numbers it tells
    /// with it: a count and, for a function that takes a format, which of
    /// its arguments that is.
    #[must_use]
    pub const fn from_numbers(way: u32, count: u32, format: u32) -> Option<Self> {
        Some(match way {
            0 => Self::Exactly(count),
            1 => Self::Formatted {
                fixed: count,
                format,
            },
            2 => Self::AtLeast(count),
            3 => Self::Mangled(count),
            4 => Self::AsSet,
            _ => return None,
        })
    }
}

/// Which of its result registers a callee gives something back in: the ways
/// of `passes/pcode/pairs.py` the twin repeats. The Python keeps the others, where
/// both registers hold one result or the second is left alone, to itself.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Gives {
    /// None: a library's header says so.
    Nothing,
    /// One: a library's header names a type that fits one.
    One,
    /// One, unless the caller reads the second.
    Unknown,
}

impl Gives {
    /// The way the Python names by this number.
    #[must_use]
    pub const fn from_number(number: u32) -> Option<Self> {
        Some(match number {
            0 => Self::Nothing,
            1 => Self::One,
            4 => Self::Unknown,
            _ => return None,
        })
    }

    /// The first result that holds nothing the callee gave.
    const fn lost_from(self) -> usize {
        match self {
            Self::Nothing => 0,
            Self::One => SECOND,
            Self::Unknown => usize::MAX,
        }
    }
}

/// Which result of a call the second register is: it comes after the one for
/// whole numbers and the one for floating-point numbers.
const SECOND: usize = 2;

/// What the Python knows of where a call goes: `Called` of
/// `passes/pcode/prototype.py`.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Called {
    /// The number `flat.py` writes the callee's name as, when it has a name.
    /// A call of a function with a name becomes a `high.call` of that name.
    pub name: Option<u32>,
    /// How the number of its arguments is found.
    pub count: Count,
    /// Which registers it gives something back in.
    pub gives: Gives,
}

/// What [`trim_calls`] asks of the program: `Calls` of `passes/pcode/prototype.py`.
pub trait Calls {
    /// The function at `target`, for a call of a known address.
    ///
    /// # Errors
    ///
    /// When the Python fails, or answers with what is no [`Called`].
    fn at(&mut self, target: u64) -> Result<Called, Stop>;

    /// What is imported at `slot`, for a call through a pointer loaded from
    /// there.
    ///
    /// # Errors
    ///
    /// When the Python fails, or answers with what is no [`Called`].
    fn through(&mut self, slot: u64) -> Result<Called, Stop>;

    /// A callee nothing is known of, for any other computed call.
    ///
    /// # Errors
    ///
    /// When the Python fails, or answers with what is no [`Called`].
    fn nobody(&mut self) -> Result<Called, Stop>;

    /// Which registers a call of the function at `target` may leave changed.
    /// `None` where that is not known.
    ///
    /// # Errors
    ///
    /// When the Python fails, or answers with what are no [`Runs`].
    fn overwrites(&mut self, target: u64) -> Result<Option<Runs>, Stop>;

    /// How many values the format text at `address` asks for: `conversions`
    /// of what `c_string` finds there. `None` when no text is there.
    ///
    /// # Errors
    ///
    /// When the Python fails, or answers with what is no count.
    fn conversions(&mut self, address: u64) -> Result<Option<u32>, Stop>;

    /// How far below where it was on entry the function's first block puts the
    /// stack pointer: a number below zero.
    ///
    /// # Errors
    ///
    /// When the Python fails, or answers with what 64 bits do not hold.
    fn depth(&mut self) -> Result<i64, Stop>;
}

/// What [`own_signature`] finds of the function.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Signature {
    /// How many parameters it reads.
    pub params: u32,
    /// Whether it hands a value back.
    pub returns: bool,
}

/// Every operation of the function, in the order of its blocks:
/// `tuple(region.walk())`.
fn walk(function: &Function) -> Vec<OpId> {
    function
        .blocks_in_order()
        .flat_map(|block| function.ops_of(block))
        .collect()
}

/// An address the program is asked about. One that 64 bits do not hold is
/// left to the Python, which has no widest number.
fn address(number: Number) -> Result<u64, Stop> {
    u64::try_from(number).map_err(|_| Stop::NotRepeated("an address wider than 64 bits"))
}

/// `_is_set`: whether the caller put this value in its register, as far as
/// can be told. A value that arrives from several places was set only if all
/// of them set it.
fn is_set(function: &Function, value: ValueId) -> Result<bool, Stop> {
    arrives_set(function, value, &mut FxHashSet::default(), 0)
}

/// [`is_set`], for a value met `depth` blocks from the one that was asked
/// about. `seen` are the block arguments already asked about on the way.
fn arrives_set(
    function: &Function,
    value: ValueId,
    seen: &mut FxHashSet<ValueId>,
    depth: usize,
) -> Result<bool, Stop> {
    let (block, index) = match function[value].def {
        // A register nothing is known of, or one as the caller of this
        // function left it, was not set here. The second register of a
        // result holds nothing a call is known to have put there.
        Def::Result { op, index } => {
            return Ok(match function[op].kind {
                UNDEF | INPUT => false,
                CALL | CALLIND | HIGH_CALL => (index as usize) < SECOND,
                _ => true,
            });
        }
        Def::Argument { block, index } => (block, index as usize),
    };
    // An argument met again is one this is inside of, or one found set.
    if !seen.insert(value) {
        return Ok(true);
    }
    if depth == DEEPEST {
        return Err(Stop::NotRepeated(
            "a value handed on through too many blocks",
        ));
    }
    let mut coming = Vec::new();
    for edge in function.predecessors(block)? {
        let handed = function.edge_operands(edge)?;
        let other = handed.get(index).ok_or(Stop::NotRepeated(
            "a branch hands on less than its block takes",
        ))?;
        coming.push(*other);
    }
    // A block nothing leads to is handed nothing.
    if coming.is_empty() {
        return Ok(false);
    }
    for other in coming {
        if !arrives_set(function, other, seen, depth + 1)? {
            return Ok(false);
        }
    }
    Ok(true)
}

/// `_set_count`: how many of the registers count as set, which is all up to
/// the last one that was.
fn set_count(function: &Function, values: &[ValueId]) -> Result<usize, Stop> {
    let mut count = 0;
    for (index, value) in values.iter().enumerate() {
        if is_set(function, *value)? {
            count = index + 1;
        }
    }
    Ok(count)
}

/// `argument_count`: how many of `values`, the argument registers in their
/// order, a call passes.
fn argument_count(
    function: &Function,
    calls: &mut dyn Calls,
    count: Count,
    values: &[ValueId],
) -> Result<usize, Stop> {
    let counted = match count {
        Count::Exactly(count) => count as usize,
        Count::Formatted { fixed, format } => {
            let fixed = fixed as usize;
            match values.get(format as usize) {
                // The call does not reach as far as the format.
                None => fixed,
                Some(format) => {
                    let asked = match function.constant(*format) {
                        Some(text) => calls.conversions(address(text)?)?,
                        None => None,
                    };
                    match asked {
                        Some(conversions) if fixed + conversions as usize > values.len() => {
                            return Err(Stop::NotRepeated("arguments passed on the stack"));
                        }
                        Some(conversions) => fixed + conversions as usize,
                        // Without the format's text, what was set is what
                        // there is to go by.
                        None => fixed.max(set_count(function, values)?),
                    }
                }
            }
        }
        Count::AtLeast(count) => (count as usize).max(set_count(function, values)?),
        Count::Mangled(count) => {
            let count = count as usize;
            count + usize::from(set_count(function, values)? > count)
        }
        Count::AsSet => set_count(function, values)?,
    };
    Ok(counted.min(values.len()))
}

/// The address a computed call's pointer was loaded from, when that is a
/// constant: what `callee_of` looks an import up by.
fn slot_of(function: &Function, callee: ValueId) -> Option<Number> {
    let load = function.maker(callee)?;
    if function[load].kind != LOAD {
        return None;
    }
    function.constant(*function[load].operands.first()?)
}

/// `callee_of`: what the Python knows of where a call goes. `target` is the
/// address of a call that says where it goes, and `callee` the pointer of a
/// computed one.
fn callee_of(
    function: &Function,
    calls: &mut dyn Calls,
    target: Option<u64>,
    callee: Option<ValueId>,
) -> Result<Called, Stop> {
    if let Some(target) = target {
        return calls.at(target);
    }
    match callee.and_then(|callee| slot_of(function, callee)) {
        Some(slot) => calls.through(address(slot)?),
        None => calls.nobody(),
    }
}

/// `trim_calls`: cut every call down to the arguments its callee takes. A
/// call of a function with a name becomes a `high.call` of that name.
pub(crate) fn trim_calls(
    function: &mut Function,
    conventions: &Conventions,
    calls: &mut dyn Calls,
) -> Result<(), Stop> {
    reals::none_worked_out(function)?;
    for op in walk(function) {
        let kind = function[op].kind;
        if !matches!(kind, CALL | CALLIND) {
            continue;
        }
        // A call that does not say which registers it reads is passed over.
        let Carried {
            at,
            more: More::Registers { target, registers },
        } = function.carried(op)?.clone()
        else {
            continue;
        };
        let operands = function[op].operands.clone();
        // A computed call reads where it goes before its arguments.
        let (callee, arguments) = if kind == CALLIND {
            let (callee, arguments) = operands
                .split_first()
                .ok_or(Stop::Malformed("a computed call of nothing"))?;
            (Some(*callee), arguments)
        } else {
            (None, &operands[..])
        };
        if registers.inputs.len() != arguments.len() {
            return Err(Stop::NotRepeated(
                "a call that reads other than its registers",
            ));
        }
        // Only whole numbers and addresses are counted among the arguments.
        let values: Vec<ValueId> = registers
            .inputs
            .iter()
            .zip(arguments)
            .filter(|(register, _)| conventions.integers.contains(register))
            .map(|(_, value)| *value)
            .collect();
        let called = callee_of(function, calls, target, callee)?;
        if !matches!(called.count, Count::Exactly(_)) {
            let real = registers.inputs.iter().zip(arguments);
            let real = real.filter(|(register, _)| conventions.reals.contains(register));
            let real: Vec<ValueId> = real.map(|(_, value)| *value).collect();
            reals::none_passed(function, &real)?;
        }
        let kept = &values[..argument_count(function, calls, called.count, &values)?];

        let (kind, read, more) = if let Some(name) = called.name {
            (HIGH_CALL, Operands::from_slice(kept), More::Named(name))
        } else {
            // A call of no name stays what it was, and no longer says which
            // registers its operands arrive in.
            let read = callee.into_iter().chain(kept.iter().copied()).collect();
            let outputs = registers.outputs;
            (kind, read, More::Outputs { target, outputs })
        };
        let result_types: Vec<TypeId> = function
            .results(op)
            .map(|result| function[result].ty)
            .collect();
        let carried = function.records.id_of(Carried { at, more });
        let new = NewOp::reading(kind, &read).making(&result_types);
        let made = function.create(new.carrying(carried));
        function.insert_before(made, op)?;
        for (old, new) in function.results(op).zip(function.results(made)) {
            function.replace_all_uses_with(old, new);
        }
        function.erase_op(op, true)?;
        forget(function, made, called.gives.lost_from())?;
    }
    Ok(())
}

/// `forget`: have what reads the results of a call from the one at `first`
/// on read nothing known.
fn forget(function: &mut Function, call: OpId, first: usize) -> Result<(), Stop> {
    for result in function.results(call).skip(first) {
        if function.is_read(result) {
            let ty = function[result].ty;
            let nothing = function.create(NewOp::reading(UNDEF, &[]).making(&[ty]));
            function.insert_before(nothing, call)?;
            function.replace_all_uses_with(result, function.result(nothing));
        }
    }
    Ok(())
}

/// Every return of the function, in the order of its blocks.
fn exits_of(function: &Function) -> Vec<OpId> {
    let mut ops = walk(function);
    ops.retain(|op| function[*op].kind == RETURN);
    ops
}

/// Whether two values may be the halves of one product, sum or difference:
/// where `is_upper_half` of `passes/pcode/pairs.py` says so, and more often. A yes
/// too many costs time and never an answer.
fn may_be_upper_half(function: &Function, high: ValueId, low: ValueId) -> bool {
    let kind = |value: ValueId| function.maker(value).map(|maker| function[maker].kind);
    let Some(maker) = function.maker(high) else {
        return false;
    };
    match function[maker].kind {
        SUBPIECE => kind(low) == Some(INT_MULT),
        INT_ADD | INT_SUB => {
            let widened = |side: &ValueId| kind(*side) == Some(INT_ZEXT);
            kind(low) == kind(high) && function[maker].operands.iter().any(widened)
        }
        _ => false,
    }
}

/// `join_returns`, for a function no caller is known to take two registers
/// from: every return hands back what the first register holds, and not the
/// second. One that may hand back both is left to the Python.
pub(crate) fn trim_returns(function: &mut Function) -> Result<(), Stop> {
    let mut exits = exits_of(function);
    exits.retain(|exit| function[*exit].operands.len() > SECOND);
    let halves = |exit: &OpId| {
        let values = &function[*exit].operands;
        may_be_upper_half(function, values[SECOND], values[0])
    };
    if !exits.is_empty() && exits.iter().all(halves) {
        return Err(TWO_REGISTERS);
    }
    for exit in exits {
        let kept = Operands::from_slice(&function[exit].operands[..SECOND]);
        replace_return(function, exit, &kept)?;
    }
    Ok(())
}

/// Why a function is left to the Python for a result of two registers.
const TWO_REGISTERS: Stop = Stop::NotRepeated("a result that takes two registers");

/// Stop when the function reads the second register of a call's result:
/// where `find_pairs` finds something.
fn none_in_two_registers(function: &Function) -> Result<(), Stop> {
    for op in walk(function) {
        if matches!(function[op].kind, CALL | CALLIND | HIGH_CALL)
            && let Some(second) = function.results(op).nth(SECOND)
            && function.is_read(second)
        {
            return Err(TWO_REGISTERS);
        }
    }
    Ok(())
}

/// A return of `values` in place of `exit`. It carries what the old one
/// carried: the address it came from.
fn replace_return(function: &mut Function, exit: OpId, values: &[ValueId]) -> Result<(), Stop> {
    let carried = function[exit].carried;
    let made = function.create(NewOp::reading(RETURN, values).carrying(carried));
    function.insert_before(made, exit)?;
    function.erase_op(exit, true)
}

/// One past the last byte of a place, as a number that cannot go round.
fn end(place: Place) -> u128 {
    u128::from(place.offset) + u128::from(place.size)
}

/// The place an input is of.
fn input_place(function: &Function, op: OpId) -> Result<Place, Stop> {
    match function.carried(op)?.more {
        More::Place(place) => Ok(place),
        _ => Err(Stop::Malformed("an input that names no place")),
    }
}

/// How many parameters there are if `read`, a register the function reads as
/// its caller left it, holds one: the place of the last argument register it
/// lies within, counted from one. Zero when it lies within none.
fn parameters_up_to(conventions: &Conventions, read: Place) -> usize {
    let within = |register: &Place| {
        read.space == register.space
            && register.offset <= read.offset
            && end(read) <= end(*register)
    };
    let last = conventions.integers.iter().rposition(within);
    last.map_or(0, |index| index + 1)
}

/// Whether a return hands back a value of the function's own. A register
/// nothing is known of, or the result register as the caller left it, is none.
fn hands_back(function: &Function, conventions: &Conventions, exit: OpId) -> Result<bool, Stop> {
    let Some(value) = function[exit].operands.first() else {
        return Ok(false);
    };
    let Some(maker) = function.maker(*value) else {
        return Ok(true);
    };
    Ok(match function[maker].kind {
        UNDEF => false,
        INPUT => Some(input_place(function, maker)?) != conventions.integer_result,
        _ => true,
    })
}

/// `own_signature`: count the parameters the function reads, see whether it
/// hands a value back, and leave every return with that value or with none.
pub(crate) fn own_signature(
    function: &mut Function,
    conventions: &Conventions,
) -> Result<Signature, Stop> {
    none_in_two_registers(function)?;
    reals::none_returned(function, conventions)?;
    let ops = walk(function);
    let mut params = 0;
    for op in &ops {
        if function[*op].kind == INPUT && function.is_read(function.result(*op)) {
            let read = input_place(function, *op)?;
            params = params.max(parameters_up_to(conventions, read));
        }
    }

    let exits = exits_of(function);
    let mut returns = false;
    for exit in &exits {
        returns |= hands_back(function, conventions, *exit)?;
    }
    for exit in exits {
        let kept: Operands = function[exit]
            .operands
            .iter()
            .copied()
            .take(usize::from(returns))
            .collect();
        replace_return(function, exit, &kept)?;
    }
    reals::none_read(function, conventions)?;
    Ok(Signature {
        params: params as u32,
        returns,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::carried::Registers;
    use crate::function::BlockId;
    use crate::function::testing::{Build, readers, text};
    use crate::kinds::STORE;
    use crate::kinds::opcode::INT_ADD;
    use crate::number::ONE;
    use crate::testing::{Callees, NOBODY, Question, conventions, register};

    /// The one type these functions have: 64 bits.
    const QUAD: usize = 0;

    /// What a read, a write or an input of `place` carries.
    fn of(place: Place) -> Carried {
        Carried {
            at: None,
            more: More::Place(place),
        }
    }

    /// What a call in SSA form carries, made at 0x1000.
    fn registers(target: Option<u64>, inputs: &[Place], outputs: &[Place]) -> Carried {
        Carried {
            at: Some(0x1000),
            more: More::Registers {
                target,
                registers: Registers {
                    inputs: inputs.to_vec(),
                    outputs: outputs.to_vec(),
                },
            },
        }
    }

    /// What a register held when the function was entered.
    fn input(build: &mut Build, block: BlockId, place: Place) -> ValueId {
        let op = build.carrying(block, INPUT, of(place), &[], &[QUAD], &[]);
        build.result(op)
    }

    /// A return of `values`, that came from 0x1009.
    fn ret(build: &mut Build, block: BlockId, values: &[ValueId]) -> OpId {
        let carried = Carried {
            at: Some(0x1009),
            more: More::Nothing,
        };
        build.carrying(block, RETURN, carried, values, &[], &[])
    }

    /// A function of one block whose values a test asks about: one a
    /// computation made, one nothing is known of, and one as the caller left
    /// it.
    fn three_values() -> (Function, [ValueId; 3]) {
        let mut build = Build::new(&[64]);
        let block = build.block(&[]);
        let entry = input(&mut build, block, register(0, 8));
        let unknown = build.op(block, UNDEF, &[], QUAD);
        let made = build.op(block, INT_ADD, &[entry, entry], QUAD);
        ret(&mut build, block, &[]);
        (build.done(), [made, unknown, entry])
    }

    #[test]
    fn each_way_of_counting_has_its_number() {
        let fixed = Count::Formatted {
            fixed: 7,
            format: 2,
        };
        let ways = [0, 1, 2, 3, 4].map(|way| Count::from_numbers(way, 7, 2));
        let expected = [
            Count::Exactly(7),
            fixed,
            Count::AtLeast(7),
            Count::Mangled(7),
            Count::AsSet,
        ];
        assert_eq!(ways, expected.map(Some));
        assert_eq!(Count::from_numbers(5, 7, 2), None);
    }

    #[test]
    fn a_value_is_set_unless_nothing_here_wrote_it() {
        let (function, [made, unknown, entry]) = three_values();
        assert_eq!(is_set(&function, made), Ok(true));
        assert_eq!(is_set(&function, unknown), Ok(false));
        assert_eq!(is_set(&function, entry), Ok(false));
    }

    /// A function whose last block takes three arguments from two blocks:
    /// one both set, one only the first sets, and one the last block hands
    /// itself round a loop.
    fn joined() -> (Function, [ValueId; 3]) {
        let mut build = Build::new(&[64]);
        let first = build.block(&[]);
        let second = build.block(&[]);
        let join = build.block(&[QUAD, QUAD, QUAD]);
        let set = build.constant(first, 1, QUAD);
        build.split(first, set, (join, &[set, set, set]), (second, &[]));
        let unknown = build.op(second, UNDEF, &[], QUAD);
        build.branch(second, join, &[set, unknown, set]);
        let arguments = [0, 1, 2].map(|index| build.argument(join, index));
        let again = [arguments[0], arguments[1], arguments[2]];
        build.branch(join, join, &again);
        (build.done(), arguments)
    }

    #[test]
    fn a_value_that_arrives_from_several_places_is_set_if_all_set_it() {
        let (function, [both, one, round]) = joined();
        assert_eq!(is_set(&function, both), Ok(true));
        assert_eq!(is_set(&function, one), Ok(false));
        // Round the loop it is handed itself, which says nothing against it.
        assert_eq!(is_set(&function, round), Ok(true));
    }

    #[test]
    fn a_block_nothing_leads_to_is_handed_nothing() {
        let mut build = Build::new(&[64]);
        let block = build.block(&[QUAD]);
        let argument = build.argument(block, 0);
        ret(&mut build, block, &[]);
        assert_eq!(is_set(&build.done(), argument), Ok(false));
    }

    /// A value handed on through `blocks` blocks, one to the next: the
    /// argument of the last.
    fn handed_through(blocks: usize) -> (Function, ValueId) {
        let mut build = Build::new(&[64]);
        let first = build.block(&[]);
        let mut value = build.constant(first, 1, QUAD);
        let mut from = first;
        for _ in 0..blocks {
            let next = build.block(&[QUAD]);
            build.branch(from, next, &[value]);
            value = build.argument(next, 0);
            from = next;
        }
        ret(&mut build, from, &[]);
        (build.done(), value)
    }

    #[test]
    fn a_value_handed_on_through_too_many_blocks_is_left_to_the_python() {
        let (function, value) = handed_through(DEEPEST);
        assert_eq!(is_set(&function, value), Ok(true));
        let (function, value) = handed_through(DEEPEST + 1);
        let stop = Stop::NotRepeated("a value handed on through too many blocks");
        assert_eq!(is_set(&function, value), Err(stop));
    }

    #[test]
    fn a_branch_that_hands_on_less_than_its_block_takes_is_left_to_the_python() {
        let mut build = Build::new(&[64]);
        let first = build.block(&[]);
        let second = build.block(&[QUAD]);
        build.branch(first, second, &[]);
        let argument = build.argument(second, 0);
        ret(&mut build, second, &[]);
        let stop = Stop::NotRepeated("a branch hands on less than its block takes");
        assert_eq!(is_set(&build.done(), argument), Err(stop));
    }

    #[test]
    fn the_registers_set_are_all_up_to_the_last_one_set() {
        let (function, [made, unknown, entry]) = three_values();
        assert_eq!(set_count(&function, &[]), Ok(0));
        assert_eq!(set_count(&function, &[unknown, entry]), Ok(0));
        assert_eq!(set_count(&function, &[made, unknown]), Ok(1));
        assert_eq!(set_count(&function, &[unknown, made, entry]), Ok(2));
    }

    #[test]
    fn a_count_that_is_known_is_kept_and_what_was_set_fills_in_the_rest() {
        let (function, [made, unknown, entry]) = three_values();
        // Three registers, of which the first two count as set.
        let values = [unknown, made, entry];
        let mut calls = Callees::default();
        let mut count = |way| argument_count(&function, &mut calls, way, &values);

        assert_eq!(count(Count::Exactly(1)), Ok(1));
        // No call passes more than the registers there are.
        assert_eq!(count(Count::Exactly(9)), Ok(3));
        assert_eq!(count(Count::AtLeast(1)), Ok(2));
        assert_eq!(count(Count::AtLeast(3)), Ok(3));
        // One more than the name states is kept only when one more was set.
        assert_eq!(count(Count::Mangled(1)), Ok(2));
        assert_eq!(count(Count::Mangled(2)), Ok(2));
        assert_eq!(count(Count::Mangled(0)), Ok(1));
        assert_eq!(count(Count::Mangled(9)), Ok(3));
        assert_eq!(count(Count::AsSet), Ok(2));
        // None of these asks anything of the program.
        assert_eq!(calls.asked, []);
    }

    /// A function of one block with the values a call of a function that
    /// takes a format might pass: the address of a text that asks for two
    /// values, the address of none, a value nothing is known of and one a
    /// computation made.
    fn formats() -> (Function, [ValueId; 4], Callees) {
        let mut build = Build::new(&[64]);
        let block = build.block(&[]);
        let text = build.constant(block, 0x4000, QUAD);
        let no_text = build.constant(block, 0x5000, QUAD);
        let unknown = build.op(block, UNDEF, &[], QUAD);
        let made = build.op(block, INT_ADD, &[text, text], QUAD);
        ret(&mut build, block, &[]);
        let mut calls = Callees::default();
        calls.formats.insert(0x4000, 2);
        (build.done(), [text, no_text, unknown, made], calls)
    }

    #[test]
    fn a_format_adds_an_argument_for_each_value_it_asks_for() {
        let (function, [text, no_text, unknown, made], mut calls) = formats();
        let format = |fixed, format| Count::Formatted { fixed, format };

        // The format is the second argument, and its text asks for two more.
        let values = [unknown, text, unknown, unknown, unknown];
        let counted = argument_count(&function, &mut calls, format(2, 1), &values);
        assert_eq!(counted, Ok(4));
        assert_eq!(calls.asked, [Question::Conversions(0x4000)]);

        // No text is where the format points: what was set is gone by.
        let values = [no_text, unknown, made, unknown];
        let counted = argument_count(&function, &mut calls, format(1, 0), &values);
        assert_eq!(counted, Ok(3));
        let counted = argument_count(&function, &mut calls, format(4, 0), &values);
        assert_eq!(counted, Ok(4));
        assert_eq!(calls.asked[1..], [Question::Conversions(0x5000); 2]);

        // The format is no constant: nothing is asked.
        let values = [made, unknown, unknown];
        let counted = argument_count(&function, &mut calls, format(2, 0), &values);
        assert_eq!(counted, Ok(2));
        // More is asked for than there are registers for.
        let counted = argument_count(&function, &mut calls, format(2, 0), &[text, made, made]);
        let stop = Stop::NotRepeated("arguments passed on the stack");
        assert_eq!(counted, Err(stop));
        calls.asked.pop();
        // The call has fewer registers than reach the format.
        let counted = argument_count(&function, &mut calls, format(1, 3), &values);
        assert_eq!(counted, Ok(1));
        assert_eq!(calls.asked.len(), 3);
    }

    #[test]
    fn a_format_at_an_address_wider_than_64_bits_is_left_to_the_python() {
        let (mut function, [text, ..], mut calls) = formats();
        let maker = function.maker(text).unwrap();
        function[maker].number = ONE << 64;
        let count = Count::Formatted {
            fixed: 1,
            format: 0,
        };
        let counted = argument_count(&function, &mut calls, count, &[text]);
        let stop = Stop::NotRepeated("an address wider than 64 bits");
        assert_eq!(counted, Err(stop));
        assert_eq!(calls.asked, []);
    }

    /// A function that calls 0x2000 with two argument registers, the first
    /// set and the second not, and returns what the call gives.
    fn calling(carried: Carried) -> Function {
        let mut build = Build::new(&[64]);
        let block = build.block(&[]);
        let set = build.constant(block, 5, QUAD);
        let entry = input(&mut build, block, register(8, 8));
        build.op(block, INT_ADD, &[set, entry], QUAD);
        let call = build.carrying(block, CALL, carried, &[set, entry], &[QUAD], &[]);
        let given = build.result(call);
        ret(&mut build, block, &[given]);
        build.done()
    }

    /// The registers of the calls these tests make.
    fn both() -> Carried {
        let arguments = [register(0, 8), register(8, 8)];
        registers(Some(0x2000), &arguments, &[register(0, 8)])
    }

    #[test]
    fn a_call_of_a_function_with_a_name_becomes_a_call_by_that_name() {
        let mut function = calling(both());
        let mut calls = Callees::default();
        let named = Called {
            name: Some(7),
            count: Count::Exactly(2),
            gives: Gives::Unknown,
        };
        calls.at.insert(0x2000, named);
        trim_calls(&mut function, &conventions(), &mut calls).unwrap();
        let expected = "^0(): v0 = const 5; v1 = input[2:8:8](); v2 = INT_ADD(v0, v1); \
                        v4 = high.call[named#7 @1000](v0, v1); return[@1009](v4)";
        assert_eq!(text(&function), [expected]);
        assert_eq!(calls.asked, [Question::At(0x2000)]);
        // The new call reads its arguments after everything that read them.
        let set = ValueId::new(0);
        assert_eq!(readers(&function, set), [(5, 0), (2, 0)]);
    }

    #[test]
    fn a_call_of_no_name_stays_a_call_and_keeps_where_it_goes() {
        let mut function = calling(both());
        let mut calls = Callees::default();
        trim_calls(&mut function, &conventions(), &mut calls).unwrap();
        // Nothing is known of the callee, so the one register set is passed.
        let expected = "^0(): v0 = const 5; v1 = input[2:8:8](); v2 = INT_ADD(v0, v1); \
                        v4 = call[->2000 out(2:0:8) @1000](v0); return[@1009](v4)";
        assert_eq!(text(&function), [expected]);
        assert_eq!(calls.asked, [Question::At(0x2000)]);
    }

    /// A function that calls 0x2000, stores what the call leaves in each of
    /// its three result registers, and returns the last of them.
    fn giving_three() -> Function {
        let mut build = Build::new(&[64]);
        let block = build.block(&[]);
        let outputs = [register(0, 8), register(64, 8), register(8, 8)];
        let carried = registers(Some(0x2000), &[], &outputs);
        let call = build.carrying(block, CALL, carried, &[], &[QUAD, QUAD, QUAD], &[]);
        let first = build.result(call);
        let results = [0, 1, 2].map(|index| ValueId::new(first.index() + index));
        for value in &results[..2] {
            build.carrying(
                block,
                STORE,
                Carried::default(),
                &[*value, *value],
                &[],
                &[],
            );
        }
        ret(&mut build, block, &[results[0], results[1], results[2]]);
        build.done()
    }

    #[test]
    fn what_a_callee_does_not_give_is_nothing_known() {
        let after = |gives| {
            let mut function = giving_three();
            let mut calls = Callees::default();
            calls.at.insert(0x2000, Called { gives, ..NOBODY });
            trim_calls(&mut function, &conventions(), &mut calls).unwrap();
            text(&function).remove(0)
        };
        let count = |gives| after(gives).matches("= undef()").count();
        assert_eq!(count(Gives::Unknown), 0);
        assert_eq!(count(Gives::One), 1);
        assert_eq!(count(Gives::Nothing), 3);
        assert!(after(Gives::One).ends_with("return[@1009](v3, v4, v6)"));
        let numbers = [0, 1, 2, 3, 4].map(Gives::from_number);
        let (nothing, one) = (Some(Gives::Nothing), Some(Gives::One));
        assert_eq!(numbers, [nothing, one, None, None, Some(Gives::Unknown)]);
    }

    #[test]
    fn the_second_register_after_a_call_is_not_set_by_it() {
        let function = giving_three();
        let set = [0, 1, 2].map(|index| is_set(&function, ValueId::new(index)));
        assert_eq!(set, [Ok(true), Ok(true), Ok(false)]);
    }

    #[test]
    fn a_return_hands_back_the_first_register_alone() {
        let mut function = giving_three();
        trim_returns(&mut function).unwrap();
        assert!(text(&function)[0].ends_with("return[@1009](v0, v1)"));
        assert_eq!(none_in_two_registers(&function), Ok(()));
        assert_eq!(none_in_two_registers(&giving_three()), Err(TWO_REGISTERS));
    }

    #[test]
    fn a_return_of_what_may_be_two_halves_is_left_to_the_python() {
        // The low half worked out by `low`, and the high one as `high` of it
        // and of a flag widened by `widened`.
        let trimmed = |high: u32, low: u32, widened: u32| {
            let mut build = Build::new(&[64]);
            let block = build.block(&[]);
            let a = input(&mut build, block, register(0, 8));
            let low = build.op(block, low, &[a, a], QUAD);
            let flag = build.op(block, widened, &[a], QUAD);
            let high = build.op(block, high, &[a, flag], QUAD);
            ret(&mut build, block, &[low, a, high]);
            trim_returns(&mut build.done())
        };
        for (high, low) in [(INT_ADD, INT_ADD), (INT_SUB, INT_SUB), (SUBPIECE, INT_MULT)] {
            assert_eq!(trimmed(high, low, INT_ZEXT), Err(TWO_REGISTERS));
        }
        for (high, low, widened) in [
            (INT_ADD, INT_SUB, INT_ZEXT),
            (INT_ADD, INT_ADD, LOAD),
            (SUBPIECE, INT_ADD, INT_ZEXT),
            (INT_MULT, INT_MULT, INT_ZEXT),
        ] {
            assert_eq!(trimmed(high, low, widened), Ok(()));
        }
    }

    #[test]
    fn a_call_that_names_no_registers_is_passed_over() {
        let decoded = Carried {
            at: Some(0x1000),
            more: More::Target(0x2000),
        };
        let mut function = calling(decoded);
        let before = text(&function);
        let mut calls = Callees::default();
        trim_calls(&mut function, &conventions(), &mut calls).unwrap();
        assert_eq!(text(&function), before);
        assert_eq!(calls.asked, []);
    }

    #[test]
    fn only_the_registers_of_whole_numbers_are_counted() {
        // The second register is none of the two that whole numbers go in.
        let arguments = [register(40, 8), register(8, 8)];
        let carried = registers(Some(0x2000), &arguments, &[register(0, 8)]);
        let mut function = calling(carried);
        let mut calls = Callees::default();
        let named = Called {
            name: None,
            count: Count::Exactly(2),
            gives: Gives::Unknown,
        };
        calls.at.insert(0x2000, named);
        trim_calls(&mut function, &conventions(), &mut calls).unwrap();
        let expected = "^0(): v0 = const 5; v1 = input[2:8:8](); v2 = INT_ADD(v0, v1); \
                        v4 = call[->2000 out(2:0:8) @1000](v1); return[@1009](v4)";
        assert_eq!(text(&function), [expected]);
    }

    #[test]
    fn a_call_that_reads_other_than_its_registers_is_left_to_the_python() {
        let one = registers(Some(0x2000), &[register(0, 8)], &[register(0, 8)]);
        let mut function = calling(one);
        let found = trim_calls(&mut function, &conventions(), &mut Callees::default());
        let stop = Stop::NotRepeated("a call that reads other than its registers");
        assert_eq!(found, Err(stop));
    }

    /// A function that calls through a pointer: one loaded from 0x3000 when
    /// `loaded`, and one it was handed otherwise.
    fn calling_through(loaded: bool) -> Function {
        let mut build = Build::new(&[64]);
        let block = build.block(&[]);
        let slot = build.constant(block, 0x3000, QUAD);
        let pointer = if loaded {
            build.op(block, LOAD, &[slot], QUAD)
        } else {
            input(&mut build, block, register(16, 8))
        };
        let carried = registers(None, &[register(0, 8)], &[register(0, 8)]);
        let call = build.carrying(block, CALLIND, carried, &[pointer, slot], &[QUAD], &[]);
        let given = build.result(call);
        build.carrying(block, STORE, Carried::default(), &[slot, given], &[], &[]);
        ret(&mut build, block, &[]);
        build.done()
    }

    #[test]
    fn a_call_through_a_pointer_loaded_from_a_constant_is_of_what_is_imported_there() {
        let mut function = calling_through(true);
        let mut calls = Callees::default();
        let named = Called {
            name: Some(3),
            count: Count::AsSet,
            gives: Gives::Unknown,
        };
        calls.through.insert(0x3000, named);
        trim_calls(&mut function, &conventions(), &mut calls).unwrap();
        // The call by name no longer reads the pointer.
        let expected = "^0(): v0 = const 12288; v1 = load(v0); \
                        v3 = high.call[named#3 @1000](v0); store(v0, v3); return[@1009]()";
        assert_eq!(text(&function), [expected]);
        assert_eq!(calls.asked, [Question::Through(0x3000)]);
    }

    #[test]
    fn a_computed_call_of_no_name_keeps_its_pointer() {
        let mut function = calling_through(true);
        let mut calls = Callees::default();
        trim_calls(&mut function, &conventions(), &mut calls).unwrap();
        let expected = "^0(): v0 = const 12288; v1 = load(v0); \
                        v3 = callind[out(2:0:8) @1000](v1, v0); store(v0, v3); return[@1009]()";
        assert_eq!(text(&function), [expected]);
        assert_eq!(calls.asked, [Question::Through(0x3000)]);
    }

    #[test]
    fn of_any_other_computed_call_nothing_is_known() {
        let mut function = calling_through(false);
        let mut calls = Callees::default();
        // The slot is known, but the pointer was not loaded from it.
        calls.through.insert(0x3000, NOBODY);
        trim_calls(&mut function, &conventions(), &mut calls).unwrap();
        let expected = "^0(): v0 = const 12288; v1 = input[2:10:8](); \
                        v3 = callind[out(2:0:8) @1000](v1, v0); store(v0, v3); return[@1009]()";
        assert_eq!(text(&function), [expected]);
        assert_eq!(calls.asked, [Question::Nobody]);
    }

    #[test]
    fn a_pointer_loaded_from_an_address_wider_than_64_bits_is_left_to_the_python() {
        let mut function = calling_through(true);
        function[OpId::new(0)].number = ONE << 64;
        let found = trim_calls(&mut function, &conventions(), &mut Callees::default());
        assert_eq!(
            found,
            Err(Stop::NotRepeated("an address wider than 64 bits"))
        );
    }

    #[test]
    fn a_parameter_is_an_argument_register_the_function_reads() {
        let conventions = conventions();
        let count = |place| parameters_up_to(&conventions, place);
        assert_eq!(count(register(0, 8)), 1);
        assert_eq!(count(register(8, 8)), 2);
        // Part of a register is that register, wherever in it the part lies.
        assert_eq!(count(register(12, 4)), 2);
        assert_eq!(count(register(0, 1)), 1);
        // What reaches past a register's end lies within none.
        assert_eq!(count(register(4, 8)), 0);
        assert_eq!(count(register(16, 8)), 0);
        // The same bytes of another space are no register at all.
        let elsewhere = Place {
            space: 3,
            ..register(0, 8)
        };
        assert_eq!(count(elsewhere), 0);
    }

    /// A function that reads the registers at `read` as its caller left
    /// them, and one more that it does nothing with, and returns `back` of
    /// what it read.
    fn reading(read: &[Place], back: &[usize]) -> Function {
        let mut build = Build::new(&[64]);
        let block = build.block(&[]);
        input(&mut build, block, register(8, 8));
        let values: Vec<ValueId> = read
            .iter()
            .map(|place| input(&mut build, block, *place))
            .collect();
        for value in &values {
            build.carrying(
                block,
                STORE,
                Carried::default(),
                &[*value, *value],
                &[],
                &[],
            );
        }
        let back: Vec<ValueId> = back.iter().map(|index| values[*index]).collect();
        ret(&mut build, block, &back);
        build.done()
    }

    #[test]
    fn the_parameters_are_counted_up_to_the_last_register_that_is_read() {
        let found = |read: &[Place]| {
            let mut function = reading(read, &[]);
            own_signature(&mut function, &conventions()).unwrap().params
        };
        // The second argument register is there, but nothing reads it.
        assert_eq!(found(&[]), 0);
        assert_eq!(found(&[register(0, 8)]), 1);
        assert_eq!(found(&[register(16, 8), register(8, 4)]), 2);
        assert_eq!(found(&[register(8, 8), register(0, 8)]), 2);
    }

    #[test]
    fn a_register_as_the_caller_left_it_is_handed_back_unless_it_is_the_result() {
        let conventions = conventions();
        let returns = |read: &[Place], back: &[usize]| {
            let mut function = reading(read, back);
            let found = own_signature(&mut function, &conventions).unwrap();
            (found.returns, text(&function).remove(0))
        };
        // The result register as the caller left it is no value of the function's.
        let (found, after) = returns(&[register(0, 8)], &[0]);
        assert!(!found);
        assert!(after.ends_with("store(v1, v1); return[@1009]()"), "{after}");
        // Another register is, and the return keeps it and only it.
        let (found, after) = returns(&[register(16, 8), register(0, 8)], &[0, 1]);
        assert!(found);
        assert!(after.ends_with("return[@1009](v1)"), "{after}");
        // A return of nothing hands nothing back.
        let (found, after) = returns(&[register(16, 8)], &[]);
        assert!(!found);
        assert!(after.ends_with("return[@1009]()"), "{after}");
    }

    #[test]
    fn a_value_nothing_is_known_of_is_not_handed_back_and_any_other_is() {
        // Two ways out: one returns what nothing is known of, and the other
        // what it was handed.
        let function = |handed: bool| {
            let mut build = Build::new(&[64]);
            let first = build.block(&[]);
            let second = build.block(&[QUAD]);
            let unknown = build.op(first, UNDEF, &[], QUAD);
            build.split(first, unknown, (second, &[unknown]), (second, &[unknown]));
            let argument = build.argument(second, 0);
            let made = build.op(second, INT_ADD, &[argument, argument], QUAD);
            let back = if handed { argument } else { unknown };
            ret(&mut build, second, &[back, made]);
            build.done()
        };
        let conventions = conventions();
        let mut unknown = function(false);
        let found = own_signature(&mut unknown, &conventions).unwrap();
        assert_eq!((found.params, found.returns), (0, false));
        assert!(text(&unknown)[1].ends_with("return[@1009]()"));

        let mut handed = function(true);
        let found = own_signature(&mut handed, &conventions).unwrap();
        assert!(found.returns);
        assert!(text(&handed)[1].ends_with("return[@1009](v0)"));
    }

    #[test]
    fn every_return_keeps_its_first_value_once_one_of_them_hands_one_back() {
        // Of two returns only the second hands a value of the function's own
        // back, and the first keeps what nothing is known of all the same.
        let mut build = Build::new(&[64]);
        let first = build.block(&[]);
        let (one, other) = (build.block(&[]), build.block(&[]));
        let unknown = build.op(first, UNDEF, &[], QUAD);
        let made = build.op(first, INT_ADD, &[unknown, unknown], QUAD);
        build.split(first, unknown, (one, &[]), (other, &[]));
        ret(&mut build, one, &[unknown, made]);
        ret(&mut build, other, &[made, unknown]);
        let mut function = build.done();

        let found = own_signature(&mut function, &conventions()).unwrap();
        assert_eq!((found.params, found.returns), (0, true));
        let after = text(&function);
        assert_eq!(after[1], "^1(): return[@1009](v0)");
        assert_eq!(after[2], "^2(): return[@1009](v1)");
    }
}

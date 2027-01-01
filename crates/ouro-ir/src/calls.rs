//! What each call passes.
//!
//! SSA form hands every call all the argument registers of the calling
//! convention. [`trim_calls`] cuts each call down to what its callee takes and
//! gives back: what the program knows of the callee ([`Calls`]) or, where it
//! knows nothing, what the caller set.

use std::collections::BTreeMap;
use std::iter::repeat_n;
use std::ops::Range;

use ouro_core::Opcode::{Copy, IntAdd};
use rustc_hash::{FxHashMap, FxHashSet};

use crate::Stop;
use crate::attribute::Name;
use crate::conventions::{Conventions, StackArguments};
use crate::frame::reaches::Reached;
use crate::function::{Def, Function, NewOp, OpId, Operands, TypeId, ValueId};
use crate::kinds::{High, Kind, Pcode, sorts};
use crate::make::{compute, constant_of, int_type};
use crate::pairs::{Gives, SECOND, arithmetic_of, empty_exit, is_leftover};
use crate::place::{Place, Runs};
use crate::reals::Passing;
use crate::restored::Restored;
use crate::ssa::Changes;
use crate::stack_parameters::LONG;
use crate::web::Stored;
use ouro_core::number::as_bits;

/// How the number of arguments a call passes is found.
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

    /// How many arguments the callee is stated to take.
    const fn stated(self) -> usize {
        match self {
            Self::Exactly(count)
            | Self::Formatted { fixed: count, .. }
            | Self::AtLeast(count)
            | Self::Mangled(count) => count as usize,
            Self::AsSet => 0,
        }
    }

    /// The same way of counting for all arguments but `others` of those stated.
    const fn without(self, others: usize) -> Self {
        let rest = self.stated().saturating_sub(others) as u32;
        match self {
            Self::Exactly(_) => Self::Exactly(rest),
            Self::Formatted { format, .. } => Self::Formatted {
                fixed: rest,
                format,
            },
            Self::AtLeast(_) => Self::AtLeast(rest),
            Self::Mangled(_) => Self::Mangled(rest),
            Self::AsSet => Self::AsSet,
        }
    }
}

/// What the program knows of where a call goes.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Called {
    /// The callee's name, when it has one. A call of a function with a name
    /// becomes a `high.call` of that name.
    pub name: Option<Name>,
    /// How the number of its arguments is found.
    pub count: Count,
    /// Which arguments are floating-point numbers, each with how many bytes
    /// wide it is.
    pub reals: Vec<(u32, u32)>,
    /// How many bytes wide the floating-point number is that it hands back,
    /// when it does.
    pub real_result: Option<u32>,
    /// Which registers it gives something back in.
    pub gives: Gives,
    /// Which arguments it does not read, while others after them are on the
    /// stack: a caller may have left their registers as they were.
    pub idle: Range<u32>,
}

impl Called {
    /// A callee of which only its name and how many arguments it takes are known.
    const fn taking(count: u32, name: Option<Name>) -> Self {
        Self {
            name,
            count: Count::Exactly(count),
            reals: Vec::new(),
            real_result: None,
            gives: Gives::Unknown,
            idle: 0..0,
        }
    }

    /// Whether a call of it may pass what a register for arguments holds.
    /// [`trim_calls`] has it pass nothing that is in another.
    pub(crate) fn may_take(&self, register: Place, conventions: &Conventions) -> bool {
        let Count::Exactly(count) = self.count else {
            // What the caller put into the registers says how many there are.
            return true;
        };
        let word = conventions.integer_result.map_or(0, |result| result.size);
        let mut name = self.name.iter();
        if name.any(|name| arithmetic_of(name, word).is_some()) {
            return true;
        }
        let (count, reals) = (count as usize, self.reals.len());
        let (whole, real) = if reals == 0 || conventions.reals.is_empty() {
            (count, 0)
        } else if conventions.by_place {
            (count, count)
        } else {
            (count.saturating_sub(reals), reals)
        };
        let by_kind = [(&conventions.integers, whole), (&conventions.reals, real)];
        let is_past = |(registers, count): &(&Vec<Place>, usize)| registers.len() < *count;
        let is_on_the_stack =
            self.reals.iter().any(|real| real.1 == LONG) || by_kind.iter().any(is_past);
        let taken = by_kind.into_iter();
        let mut taken = taken.flat_map(|(registers, count)| registers.iter().take(count));
        taken.any(|one| *one == register)
            || is_on_the_stack && register == conventions.pointer
            || self.gives == Gives::Kept && conventions.results.get(SECOND) == Some(&register)
    }
}

/// What these steps ask of the program.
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

    /// Whether the function at `target` is the one that reports an overwritten
    /// stack guard. The Python says so by the name that [`Calls::at`] gives.
    fn reports_the_guard(&self, _target: u64) -> bool {
        false
    }

    /// What the function at `target` uses of what argument `index` leads to.
    /// `None` where that is not known.
    fn reaches(&self, _target: u64, _index: u32) -> Option<Reached> {
        None
    }

    /// Which registers a call of the function at `target` may leave changed.
    /// `None` where that is not known.
    ///
    /// # Errors
    ///
    /// When the Python fails, or answers with what are no [`Runs`].
    fn overwrites(&mut self, target: u64) -> Result<Option<Runs>, Stop>;

    /// How many values the format text at `address` asks for. `None` when no
    /// text is there.
    ///
    /// # Errors
    ///
    /// When the Python fails, or answers with what is no count.
    fn conversions(&mut self, address: u64) -> Result<Option<u32>, Stop>;

    /// How many bits each value is read at that the format text at `address`
    /// asks for in a call of `name`, or [`REAL`] for a floating-point number.
    /// A word has `word` bytes and a `long` is as `windows` has it. `None`
    /// when that function takes no format, or the text does not say.
    ///
    /// # Errors
    ///
    /// When the Python fails, or answers with what are no widths.
    fn takes(
        &mut self,
        name: &Name,
        address: u64,
        word: u32,
        windows: bool,
    ) -> Result<Option<Vec<u32>>, Stop>;

    /// How far below where it was on entry the function's first block puts the
    /// stack pointer: a number below zero.
    ///
    /// # Errors
    ///
    /// When the Python fails, or answers with what 64 bits do not hold.
    fn depth(&mut self) -> Result<i64, Stop>;

    /// Whether a caller of the function takes a result of two registers from it.
    ///
    /// # Errors
    ///
    /// When the Python fails, or answers with something else.
    fn gives_pair(&mut self) -> Result<bool, Stop>;

    /// Whether a caller of the function may read a result that is not there on
    /// every way out. The Python asks the callers later, and takes away what
    /// none of them reads.
    fn is_result_read(&self) -> bool {
        true
    }

    /// How many arguments the callers of the function hand it at most: how
    /// many of the registers for whole numbers any of them sets, and how many
    /// of those for floating-point numbers. `None` when that is not known, as
    /// where not every caller is seen.
    ///
    /// # Errors
    ///
    /// When what answers fails.
    fn handed(&mut self) -> Result<Option<(usize, usize)>, Stop> {
        Ok(None)
    }

    /// The registers for whole numbers in which the function hands on what it was
    /// given itself by the call or jump at `address`, where they still hold that
    /// and nobody knows how many arguments it takes.
    fn handed_on(&self, _address: u64) -> Registers {
        0
    }

    /// The registers for whole numbers that were written for the call or jump at
    /// `address`, if nobody knows how many arguments it takes.
    fn written_for(&self, _address: u64) -> Option<Registers> {
        None
    }

    /// How many arguments of the function have a name, if any number may
    /// follow them and the first of those come in registers. `None` for any
    /// other function.
    fn named(&self) -> Option<usize> {
        None
    }

    /// Whether the function leaves at `address` by a jump to another one that
    /// comes back to the caller. `false` for a call that never comes back, and
    /// when that is not known.
    ///
    /// # Errors
    ///
    /// When what answers fails.
    fn jumps_out(&mut self, _address: u64) -> Result<bool, Stop> {
        Ok(false)
    }
}

/// What [`Calls::takes`] says of a floating-point number.
pub const REAL: u32 = 0;

/// Some of the registers for arguments that are whole numbers, one bit for each,
/// the lowest for the first.
pub type Registers = u8;

/// How many registers there are up to the last of these.
const fn up_to_last(registers: Registers) -> usize {
    (Registers::BITS - registers.leading_zeros()) as usize
}

/// How many arguments a C compiler lets a call have. A project file may name
/// any number.
const MOST: usize = 0xFFFF;

/// Whether a value an operation made is one the caller put in its register. A
/// register nothing is known of, or one as the caller of this function left
/// it, was not set here.
fn is_made(function: &Function, value: ValueId) -> bool {
    let maker = function.maker(value).map(|maker| &function[maker].kind);
    let is_empty = matches!(maker, Some(Kind::Pcode(Pcode::Undef | Pcode::Input { .. })));
    !is_empty && !is_leftover(function, value)
}

/// Whether something is so of a value. It is of one that arrives from several
/// places if it is of all that do.
fn is_always(
    function: &Function,
    value: ValueId,
    is_so: impl Fn(&Function, ValueId) -> bool,
) -> Result<bool, Stop> {
    let mut seen = FxHashSet::default();
    let mut pending = vec![value];
    while let Some(value) = pending.pop() {
        let coming = match function[value].def {
            // An argument met again is one this is inside of, or one looked into.
            Def::Argument { .. } if !seen.insert(value) => continue,
            Def::Argument { block, index } => function.arriving(block, index)?,
            Def::Result { .. } if is_so(function, value) => continue,
            Def::Result { .. } => return Ok(false),
        };
        // A block nothing leads to is handed nothing.
        if coming.is_empty() {
            return Ok(false);
        }
        pending.extend(coming);
    }
    Ok(true)
}

/// Whether the caller put this value in its register, as far as can be told.
fn is_set(function: &Function, value: ValueId) -> Result<bool, Stop> {
    is_always(function, value, is_made)
}

/// Whether a value is anything, set here or by who called the function.
fn is_something(function: &Function, value: ValueId) -> bool {
    let maker = function.maker(value).map(|maker| &function[maker].kind);
    !matches!(maker, Some(Kind::Pcode(Pcode::Undef))) && !is_leftover(function, value)
}

/// The registers up to the first that holds nothing, be it on one way alone. A
/// call passes nothing behind that: what is there is for something else.
fn up_to_empty<'a>(function: &Function, values: &'a [ValueId]) -> Result<&'a [ValueId], Stop> {
    for (index, value) in values.iter().enumerate() {
        if !is_always(function, *value, is_something)? {
            return Ok(&values[..index]);
        }
    }
    Ok(values)
}

/// How many of the registers count as set, which is all up to the last one
/// that was.
fn set_count(function: &Function, values: &[ValueId]) -> Result<usize, Stop> {
    let mut count = 0;
    for (index, value) in values.iter().enumerate() {
        if is_set(function, *value)? {
            count = index + 1;
        }
    }
    Ok(count)
}

/// The address a value is, when it is known. What 64 bits do not hold is
/// nowhere in a program.
fn address_of(function: &Function, value: ValueId) -> Option<u64> {
    u64::try_from(function.constant(value)?).ok()
}

/// How many of `values`, the argument registers in their order, a call passes.
/// Where nobody knows how many it takes, only the first `most` can count. One that
/// takes any number of them does not mind more than it asks for, but would read
/// anything in place of one that is missing. So all that were set count there.
fn argument_count(
    function: &Function,
    calls: &mut dyn Calls,
    count: Count,
    (values, most): (&[ValueId], usize),
) -> Result<usize, Stop> {
    let stated = count.stated();
    let here = &values[..most.min(values.len())];
    let counted = match count {
        Count::Exactly(_) => stated,
        Count::Formatted { format, .. } => match values.get(format as usize) {
            // The registers do not reach as far as the format.
            None => stated,
            Some(format) => {
                let text = address_of(function, *format);
                let asked = text.map(|text| calls.conversions(text)).transpose()?;
                match asked.flatten() {
                    Some(conversions) => stated + conversions as usize,
                    // Without the format's text, what was set is what there
                    // is to go by.
                    None => stated.max(set_count(function, values)?),
                }
            }
        },
        Count::AtLeast(_) => stated.max(set_count(function, values)?),
        Count::Mangled(_) => stated + usize::from(set_count(function, here)? > stated),
        Count::AsSet => set_count(function, up_to_empty(function, here)?)?,
    };
    Ok(counted.min(values.len()))
}

/// Where a value was read from.
fn read_at(function: &Function, value: ValueId) -> Option<ValueId> {
    let load = &function[function.maker(value)?];
    let address = load.operands.first().copied();
    address.filter(|_| load.kind == Pcode::Load)
}

/// The table that the function to call stands in. An object that the function belongs to
/// begins with the address of that.
fn table_of(function: &Function, callee: ValueId) -> Option<ValueId> {
    let slot = read_at(function, callee)?;
    let sum = function.maker(slot).map(|maker| &function[maker]);
    let sum = sum.filter(|sum| sum.kind == IntAdd);
    Some(sum.map_or(slot, |sum| sum.operands[0]))
}

/// A call that still reads all the registers of the convention.
struct Untrimmed {
    op: OpId,
    /// The call to make of it, which no longer says what registers it reads.
    kind: Pcode,
    /// The pointer a computed call goes to.
    callee: Option<ValueId>,
    /// The registers it reads, each with what is in it.
    held: Vec<(Place, ValueId)>,
    /// How many of those for whole numbers can hold something for it, where that
    /// was set. What is in the others was left from something else.
    most: usize,
}

impl Untrimmed {
    /// The call `op` is. None for one that does not say which registers it
    /// reads, and for what is no call.
    fn of(function: &Function, op: OpId) -> Result<Option<Self>, Stop> {
        let Kind::Pcode(kind) = &function[op].kind else {
            return Ok(None);
        };
        let mut kind = kind.clone();
        let (Pcode::Call { inputs, .. } | Pcode::CallInd { inputs, .. }) = &mut kind else {
            return Ok(None);
        };
        let Some(registers) = inputs.take() else {
            return Ok(None);
        };
        let mut values = function[op].operands.iter().copied();
        let is_computed = matches!(kind, Pcode::CallInd { .. });
        let callee = is_computed.then(|| values.next()).flatten();
        if values.len() != registers.len() || is_computed != callee.is_some() {
            return Err(Stop::Malformed(
                "a call that reads other than its registers",
            ));
        }
        Ok(Some(Self {
            op,
            kind,
            callee,
            held: registers.into_iter().zip(values).collect(),
            most: usize::MAX,
        }))
    }

    /// What is in those of `registers` it reads.
    fn held_in(&self, registers: &[Place]) -> Vec<ValueId> {
        let held = self.held.iter();
        let held = held.filter(|(register, _)| registers.contains(register));
        held.map(|(_, value)| *value).collect()
    }
}

/// Floating-point arguments by their places, each with how many bytes wide it is.
type Widths = BTreeMap<usize, u32>;

/// What a call is cut down to: its arguments, and the places of those that
/// are floating-point numbers.
#[derive(Default)]
struct Passed {
    values: Vec<ValueId>,
    reals: Vec<u32>,
}

/// Whether an operation gives the address where a program that stops here goes on: the
/// processor knows it, and is told nothing but numbers.
fn is_trap(function: &Function, op: OpId) -> bool {
    let op = &function[op];
    let mut reads = op.operands.iter();
    matches!(op.kind, Kind::Pcode(Pcode::CallOther { .. }))
        && reads.all(|read| function.constant(*read).is_some())
}

/// Cuts calls of a function down, one at a time.
struct Trimmer<'a> {
    function: &'a mut Function,
    conventions: &'a Conventions,
    calls: &'a mut dyn Calls,
    stored: Stored,
    restored: Restored,
}

impl Trimmer<'_> {
    /// What the program knows of where a call goes.
    fn called(&mut self, call: &Untrimmed) -> Result<Called, Stop> {
        if let Pcode::Call { target, .. } = call.kind {
            return self.calls.at(target);
        }
        let maker = call.callee.and_then(|callee| self.function.maker(callee));
        if maker.is_some_and(|maker| is_trap(self.function, maker)) {
            return Ok(Called::taking(0, None));
        }
        let load = maker.map(|maker| &self.function[maker]);
        let slot = load
            .filter(|load| load.kind == Pcode::Load)
            .and_then(|load| address_of(self.function, *load.operands.first()?));
        match slot {
            Some(slot) => self.calls.through(slot),
            None => self.calls.nobody(),
        }
    }

    /// How many bits each value is read at that the format of a call asks
    /// for. `whole` are the values in the registers of whole numbers.
    fn asked(
        &mut self,
        called: &Called,
        whole: &[ValueId],
        (word, windows): (u32, bool),
    ) -> Result<Option<Vec<u32>>, Stop> {
        let Count::Formatted { format, .. } = called.count else {
            return Ok(None);
        };
        let format = whole.get(format as usize);
        let Some(text) = format.and_then(|format| address_of(self.function, *format)) else {
            return Ok(None);
        };
        // One of the program's own functions may have no name.
        let name = called.name.clone().unwrap_or_default();
        self.calls.takes(&name, text, word, windows)
    }

    /// Which arguments of a call are floating-point numbers, and how many
    /// arguments there are in all. `whole` and `real` are the values in the
    /// registers of either kind.
    fn reals_passed(
        &mut self,
        call: &Untrimmed,
        called: &Called,
        whole: &[ValueId],
        real: &[ValueId],
    ) -> Result<(Widths, usize), Stop> {
        let stated = called.count.stated();
        let reals = called.reals.iter();
        let reals: Widths = reals
            .map(|(index, width)| (*index as usize, *width))
            .collect();
        if matches!(called.count, Count::Exactly(_)) {
            return Ok((reals, stated));
        }
        // Only a 64-bit convention passes such numbers in registers of their own.
        if let Some(read) = self.asked(called, whole, (8, false))? {
            let found = (stated..).zip(&read).filter(|(_, bits)| **bits == REAL);
            return Ok((
                found.map(|(index, _)| (index, 8)).collect(),
                stated + read.len(),
            ));
        }
        if matches!(called.count, Count::Mangled(_)) {
            self.reals_by_name(call, called, reals, whole)
        } else {
            self.reals_by_what_is_set(call, called, whole, real)
        }
    }

    /// The same for a callee whose C++ name says which they are, `reals`. The
    /// object a member function is called on comes before what the name states.
    fn reals_by_name(
        &mut self,
        call: &Untrimmed,
        called: &Called,
        reals: Widths,
        whole: &[ValueId],
    ) -> Result<(Widths, usize), Stop> {
        if reals.is_empty() {
            return Ok((reals, 0));
        }
        let others = called.count.without(reals.len());
        let whole = (whole, call.most);
        let count = argument_count(self.function, self.calls, others, whole)?;
        let object = usize::from(count > others.stated());
        let passed = count + reals.len();
        let moved = reals.into_iter();
        let moved = moved.map(|(index, width)| (index + object, width));
        Ok((moved.collect(), passed))
    }

    /// The same for a callee nothing says it of: those the caller set count.
    fn reals_by_what_is_set(
        &mut self,
        call: &Untrimmed,
        called: &Called,
        whole: &[ValueId],
        real: &[ValueId],
    ) -> Result<(Widths, usize), Stop> {
        let widths = self.widths_set(call.op, real)?;
        if widths.is_empty() {
            return Ok((widths, 0));
        }
        let others = called.count.without(called.reals.len());
        let whole = (whole, call.most);
        let count = argument_count(self.function, self.calls, others, whole)?;
        if self.conventions.by_place {
            return self.reals_by_place(widths, whole.0, count);
        }
        let found = widths.last_key_value().map_or(0, |(index, _)| index + 1);
        // The numbers come first, as in a signature of the program's own
        // functions, but for a function known to take other arguments before
        // any that vary.
        let first = if called.count == Count::AsSet {
            0
        } else {
            count
        };
        let width = |index| widths.get(&index).copied().unwrap_or(8);
        let reals = (0..found).map(|index| (first + index, width(index)));
        Ok((reals.collect(), count + found))
    }

    /// Which of the registers of floating-point numbers the caller set for a
    /// call, by their places, with how many bytes wide each number is.
    fn widths_set(&self, op: OpId, real: &[ValueId]) -> Result<Widths, Stop> {
        let passing = Passing {
            function: self.function,
            call: op,
            stored: &self.stored,
        };
        let mut widths = Widths::new();
        for (index, value) in real.iter().enumerate() {
            if is_set(self.function, *value)?
                && let Some(width) = passing.width(*value)?
            {
                widths.insert(index, width);
            }
        }
        Ok(widths)
    }

    /// Of `widths`, those at whose place no whole number was set, where a
    /// place is in one register of either kind, with how many arguments
    /// there are if the whole numbers alone make `count`.
    fn reals_by_place(
        &self,
        mut widths: Widths,
        whole: &[ValueId],
        count: usize,
    ) -> Result<(Widths, usize), Stop> {
        for (index, value) in whole.iter().enumerate() {
            if widths.contains_key(&index) && is_set(self.function, *value)? {
                widths.remove(&index);
            }
        }
        let last = widths.last_key_value().map_or(0, |(index, _)| index + 1);
        Ok((widths, count.max(last)))
    }

    /// Values of `widths` bits read, before the call, off the stack, a word
    /// each from where the convention puts the first value the registers do
    /// not hold. A `long double` takes two words, the first of them an even one.
    fn stack_words(
        &mut self,
        op: OpId,
        widths: impl IntoIterator<Item = u32>,
        (pointer, stack): (ValueId, StackArguments),
    ) -> Result<Vec<ValueId>, Stop> {
        let mut slot: u32 = 0;
        let mut words = Vec::new();
        for bits in widths {
            let room = if bits == 8 * LONG { 2 } else { 1 };
            slot = slot.next_multiple_of(room);
            let start = stack.first + i64::from(slot * stack.word);
            let place = (start, stack.word.into());
            words.push(self.stack_word(op, pointer, place, bits / 8)?);
            slot += room;
        }
        Ok(words)
    }

    /// A value of `bytes` bytes read, before the call, out of a word of the
    /// stack that starts `start` past the pointer. One narrower than the word
    /// is in the word's low bytes.
    fn stack_word(
        &mut self,
        op: OpId,
        pointer: ValueId,
        (start, word): (i64, i64),
        bytes: u32,
    ) -> Result<ValueId, Stop> {
        let size = self.conventions.pointer.size;
        let low = if self.conventions.memory_bigendian {
            word - i64::from(bytes)
        } else {
            0
        };
        let function = &mut *self.function;
        let offset = constant_of(function, as_bits(start + low), size)?;
        let inputs = [pointer, function.result(offset)];
        let address = compute(function, IntAdd, &inputs, size.into())?;
        let ty = int_type(function, bytes.into())?;
        let load = function.make(Pcode::Load, &[function.result(address)], ty);
        function.insert_all_before(&[offset, address, load], op)?;
        Ok(function.result(load))
    }
}

/// Putting the registers together with what is on the stack.
impl Trimmer<'_> {
    /// The stack pointer as the call is made, and where past it the
    /// convention passes what the registers do not hold, when it says.
    fn stack_of(&self, call: &Untrimmed) -> Option<(ValueId, StackArguments)> {
        let pointer = self.conventions.pointer;
        let mut held = call.held.iter();
        let (_, value) = held.find(|(register, _)| *register == pointer)?;
        Some((*value, self.conventions.stack?))
    }

    /// What the registers hold of the `count` arguments of a call. None for
    /// one past the registers, and for a `long double`, which has none.
    fn in_registers(
        &self,
        reals: &Widths,
        count: usize,
        whole: &[ValueId],
        real: &[ValueId],
    ) -> Vec<Option<ValueId>> {
        let is_real = |index| reals.contains_key(&index);
        if self.conventions.by_place {
            let held = |index| {
                if is_real(index) { real } else { whole }
                    .get(index)
                    .copied()
            };
            return (0..count).map(held).collect();
        }
        let (mut real, mut whole) = (real.iter().copied(), whole.iter().copied());
        (0..count)
            .map(|index| match reals.get(&index) {
                Some(&LONG) => None,
                Some(_) => real.next(),
                None => whole.next(),
            })
            .collect()
    }

    /// Read each argument of a call that no register holds, which are the
    /// None of `given`, off the stack.
    fn fill_from_the_stack(
        &mut self,
        op: OpId,
        called: &Called,
        whole: &[ValueId],
        given: &mut [Option<ValueId>],
        stack: (ValueId, StackArguments),
    ) -> Result<(), Stop> {
        let beyond = given.iter_mut().enumerate();
        let beyond: Vec<_> = beyond.filter(|(_, value)| value.is_none()).collect();
        if beyond.is_empty() {
            return Ok(());
        }
        let StackArguments { word, windows, .. } = stack.1;
        let read = self.asked(called, whole, (word, windows))?;
        let read = read.unwrap_or_default();
        let stated = called.count.stated();
        // What no format says the width of, and a floating-point number, is a
        // whole word.
        let bits = |index: usize| {
            if called.reals.contains(&(index as u32, LONG)) {
                return 8 * LONG;
            }
            let asked = index.checked_sub(stated).and_then(|index| read.get(index));
            let asked = asked.copied().filter(|bits| *bits != REAL);
            asked.unwrap_or(8 * word)
        };
        let widths: Vec<u32> = beyond.iter().map(|(index, _)| bits(*index)).collect();
        let words = self.stack_words(op, widths, stack)?;
        for ((_, value), word) in beyond.into_iter().zip(words) {
            *value = Some(word);
        }
        Ok(())
    }

    /// The arguments a call passes, each floating-point one cut to its width.
    /// None when it passes no such number.
    fn pass_reals(&mut self, call: &Untrimmed, called: &Called) -> Result<Option<Passed>, Stop> {
        let whole = call.held_in(&self.conventions.integers);
        let real = call.held_in(&self.conventions.reals);
        if real.is_empty() {
            return Ok(None);
        }
        let (reals, count) = self.reals_passed(call, called, &whole, &real)?;
        if reals.is_empty() {
            return Ok(None);
        }
        if count > MOST {
            return Err(Stop::Malformed("a call of more arguments than any has"));
        }
        let mut given = self.in_registers(&reals, count, &whole, &real);
        if let Some(stack) = self.stack_of(call) {
            self.fill_from_the_stack(call.op, called, &whole, &mut given, stack)?;
        }
        let mut passed = Passed::default();
        for (index, value) in given.into_iter().enumerate() {
            let Some(mut value) = value else {
                continue;
            };
            if let Some(width) = reals.get(&index) {
                value = self.function.before(call.op).low(value, *width)?;
                passed.reals.push(passed.values.len() as u32);
            }
            passed.values.push(value);
        }
        Ok(Some(passed))
    }

    /// The arguments a call passes when all are whole numbers: those in
    /// registers, then those on the stack.
    fn pass_whole(&mut self, call: &Untrimmed, called: &Called) -> Result<Passed, Stop> {
        let mut values = call.held_in(&self.conventions.integers);
        let (registers, stated) = (values.len(), called.count.stated());
        values.truncate(argument_count(
            self.function,
            self.calls,
            called.count,
            (&values, call.most),
        )?);
        if values.len() == registers
            && let Some(stack) = self.stack_of(call)
        {
            if stated > MOST {
                return Err(Stop::Malformed("a call of more arguments than any has"));
            }
            let StackArguments { word, windows, .. } = stack.1;
            let read = self.asked(called, &values, (word, windows))?;
            let read = read.filter(|read| !read.contains(&REAL));
            let asked = read.unwrap_or_default().into_iter();
            let asked = asked.skip(registers.saturating_sub(stated));
            let beyond = repeat_n(8 * word, stated.saturating_sub(registers));
            values.extend(self.stack_words(call.op, beyond.chain(asked), stack)?);
        }
        Ok(Passed {
            values,
            reals: Vec::new(),
        })
    }

    /// Pass nothing known as what the callee does not read, but where the
    /// caller set it. What it was called with itself is no argument here.
    fn leave_out_idle(
        &mut self,
        op: OpId,
        idle: &Range<u32>,
        values: &mut [ValueId],
    ) -> Result<(), Stop> {
        for value in values.iter_mut().skip(idle.start as usize).take(idle.len()) {
            if !is_set(self.function, *value)? {
                *value = self.function.before(op).lost(*value)?;
            }
        }
        Ok(())
    }

    /// Put in the place of a call one that is passed only `passed`, and that
    /// has its callee's name where one is known.
    fn with_arguments(
        &mut self,
        call: &Untrimmed,
        name: Option<Name>,
        passed: Passed,
    ) -> Result<OpId, Stop> {
        let function = &mut *self.function;
        let places = Some(passed.reals).filter(|places| !places.is_empty());
        let mut operands = Operands::new();
        let kind = if let Some(callee) = name {
            Kind::from(High::Call {
                callee,
                reals: places,
                returns_real: false,
            })
        } else {
            let mut kind = call.kind.clone();
            if let Pcode::Call { reals, .. } | Pcode::CallInd { reals, .. } = &mut kind {
                *reals = places;
            }
            operands.extend(call.callee);
            kind.into()
        };
        operands.extend(passed.values);
        let types = function.results(call.op).map(|result| function[result].ty);
        let types: Vec<TypeId> = types.collect();
        let new = NewOp::reading(kind, &operands).making(&types);
        let made = function.create(new.from(function[call.op].at));
        function.insert_before(made, call.op)?;
        for (old, new) in function.results(call.op).zip(function.results(made)) {
            function.replace_all_uses_with(old, new);
        }
        function.erase_op(call.op, true)?;
        Ok(made)
    }

    /// The arithmetic a call does on numbers of two words each, when it is a
    /// call of one of the compiler's own functions for that.
    fn arithmetic(&self, op: OpId, called: &Called) -> Result<Option<ouro_core::Opcode>, Stop> {
        let first = self.function.results(op).next();
        let second = self.function.results(op).nth(SECOND);
        match (&called.name, first, second) {
            (Some(name), Some(first), Some(_)) => {
                Ok(arithmetic_of(name, self.function.size_of(first)?))
            }
            _ => Ok(None),
        }
    }

    /// Have the function hand back nothing where it jumps to its callee and
    /// comes back from there with nothing.
    fn leave_with_nothing(&mut self, call: OpId) -> Result<(), Stop> {
        if let Some((exit, address)) = empty_exit(self.function, call)
            && self.calls.jumps_out(address)?
        {
            self.function.before(exit).replace_return(&[])?;
        }
        Ok(())
    }

    /// What the second result register holds as a call is made.
    fn second_before(&self, call: &Untrimmed) -> Option<ValueId> {
        let second = self.conventions.results.get(SECOND)?;
        let mut held = call.held.iter();
        let (_, value) = held.find(|(register, _)| register == second)?;
        Some(*value)
    }

    /// Whether somebody put a value into a register for this call. It may be
    /// what the function was handed itself, in another register or in this one,
    /// if an earlier call may have changed that or if this is `handed_on`.
    fn is_put(
        &self,
        call: OpId,
        (index, value): (usize, ValueId),
        handed_on: Registers,
    ) -> Result<bool, Stop> {
        let place = self.conventions.integers[index];
        let is_handed_on = handed_on.unbounded_shr(index as u32) & 1 != 0;
        let is_put_there = is_handed_on || self.restored.is_after_change(call, index);
        is_always(self.function, value, |function, value| {
            let maker = function.maker(value).map(|maker| &function[maker].kind);
            match maker {
                Some(Kind::Pcode(Pcode::Input { varnode })) => is_put_there || *varnode != place,
                _ => is_made(function, value),
            }
        })
    }

    /// The second register, if it has the object whose function is called. In the first
    /// is the place for what that gives back then.
    fn second_object(&self, call: &Untrimmed) -> Registers {
        let table = call.callee;
        let table = table.and_then(|callee| table_of(self.function, callee));
        let object = table.and_then(|table| read_at(self.function, table));
        let held = call.held_in(&self.conventions.integers);
        let is_second = matches!(held[..], [first, second, ..]
            if object == Some(second) && first != second);
        Registers::from(is_second) << 1
    }

    /// The second register, if one that comes behind it for arguments had nothing in it
    /// and has a lower number. Compilers take low numbers first for other work, so what is
    /// in the second is there for the call, even if the function looked at it. But that
    /// can be how it came to the function to call.
    fn second_chosen(&self, call: &Untrimmed) -> Result<Registers, Stop> {
        let registers = &self.conventions.integers;
        let held = call.held_in(registers);
        let ([_, second, others @ ..], [_, value, rest @ ..]) = (&registers[..], &held[..]) else {
            return Ok(0);
        };
        let table = call.callee;
        let table = table.and_then(|callee| table_of(self.function, callee));
        if [call.callee, table].contains(&Some(*value)) {
            return Ok(0);
        }
        let is_nothing = |function: &Function, value| !is_something(function, value);
        for (other, value) in others.iter().zip(rest) {
            if other.offset < second.offset && is_always(self.function, *value, is_nothing)? {
                return Ok(1 << 1);
            }
        }
        Ok(0)
    }

    /// The registers that count whatever else was done with them: the first, and an
    /// object, as who calls a function of that has looked at it to find the function.
    fn looked_at(&self, call: &Untrimmed) -> Result<Registers, Stop> {
        Ok(1 | self.second_object(call) | self.second_chosen(call)?)
    }

    /// Have a call read a copy of what was put into a register for it, where
    /// it may be as the function found it. Then it counts as set. What is behind
    /// the last of these, and of those that were written for the call, does not.
    fn copy_what_is_put(&mut self, call: &mut Untrimmed) -> Result<(), Stop> {
        let address = self.function[call.op].at;
        let handed_on = address.map_or(0, |address| self.calls.handed_on(address));
        let handed_on = handed_on | self.second_object(call);
        let written_for = address.and_then(|address| self.calls.written_for(address));
        let looked_at = self.looked_at(call)?;
        let meant = |written| up_to_last(written | looked_at);
        call.most = written_for.map_or(usize::MAX, meant);
        for (place, value) in &mut call.held {
            let mut registers = self.conventions.integers.iter();
            let index = registers.position(|register| register == place);
            if let Some(index) = index
                && !is_set(self.function, *value)?
                && self.is_put(call.op, (index, *value), handed_on)?
            {
                let copy = compute(self.function, Copy, &[*value], place.size.into())?;
                self.function.insert_before(copy, call.op)?;
                *value = self.function.result(copy);
                call.most = call.most.max(index + 1);
            }
        }
        Ok(())
    }

    /// Cut a call down to what it passes and gives. Gives the call as it then
    /// is, unless it was one of arithmetic.
    fn trim(&mut self, call: &mut Untrimmed) -> Result<Option<OpId>, Stop> {
        let mut called = self.called(call)?;
        if !matches!(called.count, Count::Exactly(_)) {
            self.copy_what_is_put(call)?;
        }
        let operation = self.arithmetic(call.op, &called)?;
        if operation.is_some() {
            // Each of the two numbers it reads is two words long.
            called = Called::taking(4, called.name);
        }
        let before = self.second_before(call);
        let mut passed = match self.pass_reals(call, &called)? {
            Some(passed) => passed,
            None => self.pass_whole(call, &called)?,
        };
        if let Some(operation) = operation
            && let Ok(words) = <[ValueId; 4]>::try_from(&passed.values[..])
        {
            self.function
                .before(call.op)
                .do_arithmetic(operation, words)?;
            return Ok(None);
        }
        if !matches!(called.count, Count::Exactly(_)) {
            self.function
                .before(call.op)
                .without_leftovers(&mut passed.values)?;
        }
        self.leave_out_idle(call.op, &called.idle, &mut passed.values)?;
        let made = self.with_arguments(call, called.name, passed)?;
        match called.real_result {
            Some(width) if self.function.results(made).nth(1).is_some() => {
                self.function.before(made).with_real_result(width)?;
            }
            _ => self.function.before(made).settle(called.gives, before)?,
        }
        if called.gives == Gives::Kept {
            // Whoever stored the second register may store a constant now, which was
            // there before the call.
            self.stored = Stored::beside(self.conventions.pointer);
        }
        self.leave_with_nothing(made)?;
        Ok(Some(made))
    }
}

/// Cut each call down to what it passes and gives. Says where those of a
/// known address go, by the call as it then is. `changes` is what each may
/// leave changed.
pub(crate) fn trim_calls(
    function: &mut Function,
    (conventions, changes): (&Conventions, &Changes),
    calls: &mut dyn Calls,
) -> Result<FxHashMap<OpId, u64>, Stop> {
    let mut targets = FxHashMap::default();
    let ops = function.all_of(sorts::CALLS);
    let restored = Restored::of(function, conventions, changes);
    let mut trimmer = Trimmer {
        function,
        conventions,
        calls,
        stored: Stored::beside(conventions.pointer),
        restored,
    };
    for op in ops {
        let Some(mut call) = Untrimmed::of(trimmer.function, op)? else {
            continue;
        };
        if let Some(made) = trimmer.trim(&mut call)?
            && let Pcode::Call { target, .. } = call.kind
        {
            targets.insert(made, target);
        }
    }
    Ok(targets)
}

#[cfg(test)]
mod tests;

//! The stack frame: which stack slots are plain variables and which are
//! objects in memory. `passes/pcode/frame.py`.
//!
//! Every stack address is the stack pointer on entry plus a constant. A slot
//! the function only ever loads from and stores to directly becomes a
//! variable, like a register: its loads and stores become reads and writes of
//! a place in the stack frame, and [`promote`] makes values of those. A slot
//! whose address is used any other way stays in memory, and so does
//! everything from it up to the next such slot, since whoever holds the
//! address may reach that far. What stays in memory is named by a `high.var`,
//! and an address further into such an object is that and an offset.

use std::collections::BTreeSet;

use rustc_hash::FxHashMap;

use crate::Stop;
use crate::carried::{Carried, More, Place};
use crate::dialect::{compute, constant_of, write_of};
use crate::frame_sums::{Steps, begun, both, filled, gather_constants, is_walked_down, steps_from};
use crate::function::{Function, NewOp, Use, ValueId};
use crate::kinds::opcode::{INT_ADD, INT_EQUAL, INT_LESS, INT_LESSEQUAL, INT_NOTEQUAL};
use crate::kinds::{HIGH_VAR, INPUT, LOAD, READ, STORE};
use crate::number::{Number, mask};
use crate::ssa::{Conventions, Variables, cover, promote};

/// Where an object above the return address is taken to end: `FAR`. Such an
/// object has no known end.
const FAR: i64 = 1 << 31;

/// How long a local array is that compilers begin at an address a register's
/// size divides: `ARRAY`.
const ARRAY: i64 = 16;
/// On x86-64, where the return address and an array of that length begin at
/// such addresses.
const CALLED: i64 = 8;
const BOUNDARY: i64 = 16;

/// The values that are stack addresses, each with how far it is from the
/// stack pointer on entry, in the order they were found: the dictionary
/// `stack_addresses` gives.
struct Addresses {
    found: Vec<(ValueId, i64)>,
    /// Where in `found` each value is.
    at: FxHashMap<ValueId, usize>,
}

impl Addresses {
    fn new() -> Self {
        Self {
            found: Vec::new(),
            at: FxHashMap::default(),
        }
    }

    /// `found[value] = offset`: a value found again keeps its place.
    fn set(&mut self, value: ValueId, offset: i64) {
        if let Some(at) = self.at.get(&value) {
            self.found[*at].1 = offset;
        } else {
            self.at.insert(value, self.found.len());
            self.found.push((value, offset));
        }
    }

    fn holds(&self, value: ValueId) -> bool {
        self.at.contains_key(&value)
    }
}

/// `_signed`: a constant added to the stack pointer, which is `size` bytes
/// wide, read as a number that may be below zero. One that 64 bits do not
/// hold is left to the Python, and so is one the pointer's own width does
/// not hold.
pub(crate) fn signed(step: Number, size: u32) -> Result<i64, Stop> {
    let stop = Stop::NotRepeated("a stack offset that 64 bits do not hold");
    // All ones, as wide as the pointer.
    let ones = mask(size)
        .filter(|ones| size > 0 && step <= *ones)
        .ok_or(stop.clone())?;
    // The top bit of the pointer's width says the step is below zero.
    if step > ones >> 1 {
        // It is then as far below zero as it is from all ones, and one more.
        let below = i64::try_from(ones - step).map_err(|_| stop)?;
        Ok(-1 - below)
    } else {
        i64::try_from(step).map_err(|_| stop)
    }
}

/// `stack_addresses`: every value that is the entry stack pointer plus a
/// constant, with the constant.
fn stack_addresses(function: &Function, conventions: &Conventions) -> Result<Addresses, Stop> {
    let pointer = conventions.pointer;
    let mut addresses = Addresses::new();
    for block in function.blocks_in_order() {
        for op in function.ops_of(block) {
            if function[op].kind != INPUT || function.carried(op)?.more != More::Place(pointer) {
                continue;
            }
            let entry = function.result(op);
            addresses.set(entry, 0);
            for reader in function.readers(entry) {
                let sum = &function[reader.op];
                if sum.kind != INT_ADD || sum.operands.first() != Some(&entry) {
                    continue;
                }
                let step = sum
                    .operands
                    .get(1)
                    .and_then(|step| function.constant(*step));
                if let Some(step) = step {
                    addresses.set(function.result(reader.op), signed(step, pointer.size)?);
                }
            }
        }
    }
    Ok(addresses)
}

/// `_is_kept`: whether a stored value is a register as the caller left it, or
/// the stack guard.
fn is_kept(function: &Function, value: ValueId, conventions: &Conventions) -> Result<bool, Stop> {
    let Some(maker) = function.maker(value) else {
        return Ok(false);
    };
    Ok(match function[maker].kind {
        INPUT => match function.carried(maker)?.more {
            More::Place(place) => {
                Some(place.space) == conventions.register && place != conventions.pointer
            }
            _ => return Err(Stop::Malformed("an input that names no place")),
        },
        // The guard is read through the thread pointer, as on x86 Linux: a
        // load from a register as the caller left it, plus something. What
        // another slot of the frame holds is no guard.
        LOAD => {
            let address = function[maker].operands.first();
            let sum = address
                .and_then(|address| function.maker(*address))
                .filter(|sum| function[*sum].kind == INT_ADD);
            let base = sum
                .and_then(|sum| function[sum].operands.first())
                .and_then(|base| function.maker(*base))
                .filter(|base| function[*base].kind == INPUT);
            match base {
                Some(base) => function.carried(base)?.more != More::Place(conventions.pointer),
                None => false,
            }
        }
        _ => false,
    })
}

/// `_keeps`: whether what the caller left in a register, or the stack guard,
/// is kept at an address.
pub(crate) fn keeps(
    function: &Function,
    address: ValueId,
    conventions: &Conventions,
) -> Result<bool, Stop> {
    for reader in function.readers(address) {
        let op = &function[reader.op];
        if op.kind == STORE && reader.index == 0 && is_kept(function, op.operands[1], conventions)?
        {
            return Ok(true);
        }
    }
    Ok(false)
}

/// How many bytes a reader of a stack address loads from it or stores to it.
/// None for a reader that does neither. The address is the first operand of
/// both.
fn direct_access(function: &Function, reader: Use) -> Result<Option<u32>, Stop> {
    if reader.index != 0 {
        return Ok(None);
    }
    let op = &function[reader.op];
    match op.kind {
        LOAD => function.size_of(function.result(reader.op)).map(Some),
        STORE => function.size_of(op.operands[1]).map(Some),
        _ => Ok(None),
    }
}

/// What the function does with its stack slots.
struct Slots {
    /// The offsets loaded from or stored to directly, with the widest access
    /// of each in bytes.
    direct: FxHashMap<i64, u32>,
    /// The offsets whose address is used some other way.
    escaped: BTreeSet<i64>,
    /// Those, and the offsets where the caller's registers and the stack
    /// guard are kept, in order. No object of the function's own reaches
    /// past the next of these: the compiler puts them above the locals.
    ordered: Vec<i64>,
    /// The offsets of what is kept.
    kept: BTreeSet<i64>,
    /// How many bytes an address is.
    word: i64,
    /// What the address of a long array is divided by, or one.
    boundary: i64,
}

impl Slots {
    fn of(
        function: &Function,
        addresses: &Addresses,
        conventions: &Conventions,
        mut kept: BTreeSet<i64>,
    ) -> Result<Self, Stop> {
        let mut direct: FxHashMap<i64, u32> = FxHashMap::default();
        let mut escaped = BTreeSet::new();
        let mut loaded = Vec::new();
        for (value, offset) in &addresses.found {
            if keeps(function, *value, conventions)? {
                kept.insert(*offset);
            }
            for reader in function.readers(*value) {
                let op = &function[reader.op];
                if let Some(size) = direct_access(function, reader)? {
                    let widest = direct.entry(*offset).or_insert(0);
                    *widest = size.max(*widest);
                    if op.kind == LOAD {
                        loaded.push((*offset, i64::from(size)));
                    }
                } else if matches!(op.kind, INT_EQUAL | INT_NOTEQUAL | INT_LESS | INT_LESSEQUAL) {
                    // `ended`: it may be where a loop over the object before it ends.
                    return Err(Stop::NotRepeated("a stack address that is compared"));
                } else if op.results == 0 || !addresses.holds(op.first_result) {
                    // Another stack address made from this one is no escape.
                    escaped.insert(*offset);
                }
            }
        }
        // `before_objects`: it may be right before the object after that number.
        let is_before = |at: &i64| {
            let mut numbers = loaded.iter();
            escaped.contains(&(at + 1))
                && !direct.contains_key(at)
                && numbers.any(|(start, size)| start < at && *at < start + size)
        };
        if escaped.iter().any(is_before) {
            return Err(Stop::NotRepeated("a stack address inside a number"));
        }
        let ordered = escaped.union(&kept).copied().collect();
        let called = conventions.extra_pop == CALLED && conventions.pointer.size == 8;
        Ok(Self {
            direct,
            escaped,
            ordered,
            kept,
            word: i64::from(conventions.pointer.size),
            boundary: if called { BOUNDARY } else { 1 },
        })
    }

    /// `reach`: where the object whose address escaped at `offset` may
    /// extend to.
    fn reach(&self, offset: i64) -> i64 {
        next_of(&self.ordered, offset)
    }

    /// `in_memory`: whether `size` bytes at `offset` lie within an object
    /// whose address escaped.
    fn in_memory(&self, offset: i64, size: u32) -> bool {
        let stop = i128::from(offset) + i128::from(size);
        self.escaped
            .iter()
            .any(|start| i128::from(*start) < stop && offset < self.reach(*start))
    }

    /// `whole_objects`: spans whose addresses are used, as where each starts
    /// and stops, those that are parts of one object made to reach into each
    /// other. `steps` says how an address at each start is moved on.
    /// What starts at one of `goes_on` is known to go on with the object
    /// before it.
    fn whole_objects(
        &self,
        spans: &mut [(i64, i64)],
        steps: &FxHashMap<i64, (i64, i64)>,
        goes_on: &BTreeSet<i64>,
    ) {
        let stops: FxHashMap<i64, i64> = spans.iter().copied().collect();
        let ends: BTreeSet<i64> = stops.values().copied().collect();
        // Where each inside of an object that was found stops. What comes
        // before one is of the same object, and as long as it.
        let mut within: FxHashMap<i64, i64> = FxHashMap::default();
        for (start, stop) in spans.iter_mut().rev() {
            *stop = within.get(stop).copied().unwrap_or(*stop);
            let mut least = 0;
            let mut beside = false;
            if let Some((low, high)) = steps.get(start) {
                least = *low;
                // An index is added: the object is two steps of it long at
                // the least, and goes on to where an array can begin.
                while let Some(next) = stops.get(stop) {
                    let short = stop.saturating_sub(*start) < high.saturating_mul(2);
                    if *stop % self.word == 0 && !short {
                        break;
                    }
                    *stop = *next;
                }
                // An array, where no long one begins.
                beside = (*start + CALLED) % self.boundary != 0
                    && stop.saturating_sub(*start) >= 2 * self.boundary;
            }
            let long = stop.saturating_sub(*start) >= ARRAY;
            let part = long && *start % self.word != 0;
            let inside = least < 0 || part || beside || goes_on.contains(start);
            if inside && ends.contains(start) {
                within.insert(*start, *stop);
                *start -= 1;
            }
        }
    }

    /// The objects left in memory, in order, each as where it starts and how
    /// many bytes it is: the slots whose address escaped, as far as each may
    /// reach, and those loaded from or stored to that lie within such an
    /// object. Where two overlap they are one: `joined`.
    /// `written` is how many bytes calls and loops may write from each start
    /// on, and `goes_on` is as [`Slots::whole_objects`] takes it.
    fn objects(
        &self,
        steps: &FxHashMap<i64, (i64, i64)>,
        written: &FxHashMap<i64, i64>,
        goes_on: &BTreeSet<i64>,
    ) -> Result<Vec<(i64, i64)>, Stop> {
        let too_far = Stop::NotRepeated("an object in the frame of too many bytes");
        // Each as where it starts and where it stops.
        let mut spans = Vec::with_capacity(self.escaped.len());
        for start in &self.escaped {
            let after = start.checked_add(1).ok_or(too_far.clone())?;
            // What a call or a loop may write is of one object, as far as to
            // what is kept for the caller.
            let far = start.saturating_add(known(written, *start));
            let end = far.min(next_of(&self.kept, *start));
            spans.push((*start, self.reach(*start).max(end).max(after)));
        }
        self.whole_objects(&mut spans, steps, goes_on);
        for (offset, size) in &self.direct {
            if self.in_memory(*offset, *size) {
                let stop = offset.checked_add(i64::from(*size));
                spans.push((*offset, stop.ok_or(too_far.clone())?));
            }
        }
        spans.sort_unstable();
        let mut joined: Vec<(i64, i64)> = Vec::with_capacity(spans.len());
        for (start, stop) in spans {
            match joined.last_mut() {
                Some((_, last)) if start < *last => *last = stop.max(*last),
                _ => joined.push((start, stop)),
            }
        }
        let sized = |(start, stop): (i64, i64)| Some((start, stop.checked_sub(start)?));
        joined
            .into_iter()
            .map(|span| sized(span).ok_or(too_far.clone()))
            .collect()
    }
}

/// `next_of`: the first of `offsets`, which are in order, after `offset`, or
/// where the frame's own part of the stack ends.
fn next_of<'a>(offsets: impl IntoIterator<Item = &'a i64>, offset: i64) -> i64 {
    let later = offsets.into_iter().find(|other| **other > offset);
    later.copied().unwrap_or(if offset < 0 { 0 } else { FAR })
}

/// `written`, `filled` and `begun`, for the addresses at each offset: how
/// many bytes from there on the calls they are given to say they may write,
/// or a loop does, or an index begins past.
fn written_from(
    function: &Function,
    addresses: &Addresses,
    conventions: &Conventions,
) -> Result<FxHashMap<i64, i64>, Stop> {
    let mut found: FxHashMap<i64, i64> = FxHashMap::default();
    for (value, offset) in &addresses.found {
        let least = filled(function, *value)?.max(begun(function, *value)?);
        found.insert(*offset, least.max(known(&found, *offset)));
        for reader in function.readers(*value) {
            let More::Named(name) = function.carried(reader.op)?.more else {
                continue;
            };
            let Some((_, address, size)) = conventions.writes.iter().find(|one| one.0 == name)
            else {
                continue;
            };
            let handed = &function[reader.op].operands;
            let size = handed.get(*size).and_then(|size| function.constant(*size));
            if let Some(size) = size.filter(|_| reader.index as usize == *address) {
                let size = i64::try_from(size).unwrap_or(i64::MAX);
                found.insert(*offset, size.max(known(&found, *offset)));
            }
        }
    }
    Ok(found)
}

/// How many bytes are known to be written from `offset` on.
fn known(written: &FxHashMap<i64, i64>, offset: i64) -> i64 {
    written.get(&offset).copied().unwrap_or(0)
}

/// `goes_on` of `objects_of`: where a loop fills memory from right after
/// zeros that were stored in what is left in memory. It goes on with
/// clearing the rest of one array.
fn cleared_on(
    function: &Function,
    addresses: &Addresses,
    slots: &Slots,
) -> Result<BTreeSet<i64>, Stop> {
    let mut cleared = BTreeSet::new();
    for (value, offset) in &addresses.found {
        let zeros = function.readers(*value).any(|reader| {
            let op = &function[reader.op];
            op.kind == STORE
                && reader.index == 0
                && function.constant(op.operands[1]) == Some(Number::ZERO)
        });
        let size = slots.direct.get(offset).copied().unwrap_or(0);
        if zeros && slots.in_memory(*offset, size) {
            cleared.insert(offset.saturating_add(i64::from(size)));
        }
    }
    let mut found = BTreeSet::new();
    for (value, offset) in &addresses.found {
        if cleared.contains(offset) && filled(function, *value)? > 0 {
            found.insert(*offset);
        }
    }
    Ok(found)
}

/// Slots nothing else can reach become variables: a load from one becomes a
/// read of its place in the frame, and a store to one a write of it.
fn into_variables(
    function: &mut Function,
    addresses: &Addresses,
    slots: &Slots,
) -> Result<(), Stop> {
    for (value, offset) in &addresses.found {
        let readers: Vec<Use> = function.readers(*value).collect();
        for reader in readers {
            let op = reader.op;
            if !function.is_in_a_block(op) {
                return Err(Stop::NotRepeated(
                    "a stack address read by what was taken out",
                ));
            }
            let Some(size) = direct_access(function, reader)? else {
                continue;
            };
            if slots.in_memory(*offset, size) {
                continue;
            }
            let place = Place::stack(*offset, size);
            if function[op].kind == LOAD {
                // The read makes a value of the type the load made.
                let loaded = function.result(op);
                let carried = function.records.id_of(Carried {
                    at: None,
                    more: More::Place(place),
                });
                let ty = function[loaded].ty;
                let read = NewOp::reading(READ, &[]).carrying(carried);
                let read = function.create(read.making(&[ty]));
                function.insert_before(read, op)?;
                function.replace_all_uses_with(loaded, function.result(read));
            } else {
                let write = write_of(function, place, function[op].operands[1]);
                function.insert_before(write, op)?;
            }
            function.erase_op(op, true)?;
        }
    }
    Ok(())
}

/// `added`: the address `delta` bytes into an object, worked out where
/// `value`, which it takes the place of, was.
fn added(
    function: &mut Function,
    object: ValueId,
    delta: i64,
    value: ValueId,
) -> Result<ValueId, Stop> {
    let maker = function
        .maker(value)
        .ok_or(Stop::Malformed("a stack address no operation makes"))?;
    let size = function.size_of(value)?;
    let offset = constant_of(function, Number::from(delta.unsigned_abs()), size)?;
    let inputs = [object, function.result(offset)];
    let total = compute(function, INT_ADD, &inputs, u64::from(size))?;
    function.insert_all_before(&[offset, total], maker)?;
    Ok(function.result(total))
}

/// By how much the addresses at each offset are moved on, the least and the
/// most, for those that are.
fn steps_of(
    function: &Function,
    addresses: &Addresses,
) -> Result<FxHashMap<i64, (i64, i64)>, Stop> {
    let mut found: FxHashMap<i64, (i64, i64)> = FxHashMap::default();
    for (value, offset) in &addresses.found {
        let known: Steps = found.get(offset).copied();
        if let Some(steps) = both(known, steps_from(function, *value)?) {
            found.insert(*offset, steps);
        }
    }
    Ok(found)
}

/// `name_frame`: what is left in memory gets a name: a `high.var` for each
/// object, put before everything else, which every stack address into the
/// object is then made from. Gives where each object starts and how many
/// bytes it is.
fn name_objects(
    function: &mut Function,
    addresses: &Addresses,
    slots: &Slots,
    conventions: &Conventions,
) -> Result<Vec<(i64, i64)>, Stop> {
    let nothing_first = Stop::NotRepeated("the first block holds nothing");
    let entry = function
        .entry()
        .ok_or(Stop::NotRepeated("a function of no blocks"))?;
    if function[entry].first_op.is_none() {
        return Err(nothing_first);
    }
    // An object's address is as wide as the stack addresses are.
    let ty = addresses
        .found
        .first()
        .map(|(value, _)| function[*value].ty);
    let written = written_from(function, addresses, conventions)?;
    let goes_on = cleared_on(function, addresses, slots)?;
    let frame = slots.objects(&steps_of(function, addresses)?, &written, &goes_on)?;
    // `from_their_starts`: where such an object begins is not said by what is
    // done with its address.
    for (value, offset) in &addresses.found {
        let begins = frame.iter().any(|(start, _)| start == offset);
        if begins && is_walked_down(function, *value)? {
            return Err(Stop::NotRepeated("an object filled from its end"));
        }
    }
    for (start, size) in frame.iter().copied() {
        let ty = ty.ok_or(Stop::Malformed("an object in a frame with no address"))?;
        let carried = function.records.id_of(Carried {
            at: None,
            more: More::Variable {
                offset: start,
                size,
            },
        });
        let named = NewOp::reading(HIGH_VAR, &[]).carrying(carried);
        let named = function.create(named.making(&[ty]));
        let first = function[entry].first_op.ok_or(nothing_first.clone())?;
        function.insert_before(named, first)?;
        let object = function.result(named);
        // Which addresses are read is asked before any of them is replaced.
        let inside: Vec<(ValueId, i64)> = addresses
            .found
            .iter()
            .filter(|(value, offset)| {
                let within = start < *offset && *offset < start + size;
                *offset == start || (within && function.is_read(*value))
            })
            .copied()
            .collect();
        for (value, offset) in inside {
            let address = match offset - start {
                0 => object,
                delta => added(function, object, delta, value)?,
            };
            function.replace_all_uses_with(value, address);
        }
    }
    Ok(frame)
}

/// What the function does with its slots, those nothing else can reach made
/// variables. `kept` is what is known to be kept already.
fn with_variables(
    function: &mut Function,
    conventions: &Conventions,
    kept: BTreeSet<i64>,
) -> Result<(Addresses, Slots), Stop> {
    let addresses = stack_addresses(function, conventions)?;
    let slots = Slots::of(function, &addresses, conventions, kept)?;
    into_variables(function, &addresses, &slots)?;
    let places = cover(function, Variables::stack(conventions))?;
    promote(function, conventions, &places)?;
    Ok((addresses, slots))
}

/// `recover_frame`: make variables of the stack slots nothing else can
/// reach, and name what is left in memory. Gives the frame: where each named
/// object starts, counted from the stack pointer on entry, and how many
/// bytes it is.
pub(crate) fn recover_frame(
    function: &mut Function,
    conventions: &Conventions,
    simplify: &mut dyn FnMut(&mut Function) -> Result<bool, Stop>,
) -> Result<Vec<(i64, i64)>, Stop> {
    if gather_constants(function, conventions)? {
        simplify(function)?;
    }
    let (mut addresses, mut slots) = with_variables(function, conventions, BTreeSet::new())?;
    // An address may have been kept in such a slot before the last was added
    // to it.
    if gather_constants(function, conventions)? {
        simplify(function)?;
        (addresses, slots) = with_variables(function, conventions, slots.kept)?;
    }
    name_objects(function, &addresses, &slots, conventions)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::{Build, text};
    use crate::function::{BlockId, OpId};
    use crate::kinds::opcode::INT_SUB;
    use crate::kinds::{HIGH_CALL, RETURN};
    use crate::number::ONE;
    use crate::testing::{WRITER, conventions, register};

    /// The types these functions have, each by its place: 64 bits and 32.
    const WIDTHS: &[i32] = &[64, 32];
    const QUAD: usize = 0;
    const HALF: usize = 1;

    /// The frame of a function nothing is left to simplify in.
    fn recovered(
        function: &mut Function,
        conventions: &Conventions,
    ) -> Result<Vec<(i64, i64)>, Stop> {
        recover_frame(function, conventions, &mut |_| Ok(false))
    }

    /// What a register held when the function was entered.
    fn input(build: &mut Build, block: BlockId, place: Place) -> ValueId {
        let carried = Carried {
            at: None,
            more: More::Place(place),
        };
        let op = build.carrying(block, INPUT, carried, &[], &[QUAD], &[]);
        build.result(op)
    }

    /// A function of one block that starts by reading the stack pointer.
    fn entered() -> (Build, BlockId, ValueId) {
        let mut build = Build::new(WIDTHS);
        let block = build.block(&[]);
        let pointer = input(&mut build, block, conventions().pointer);
        (build, block, pointer)
    }

    /// The stack address `offset` bytes from the pointer: a constant, and
    /// the sum.
    fn slot(build: &mut Build, block: BlockId, pointer: ValueId, offset: i64) -> ValueId {
        let step = build.constant(block, offset as u64, QUAD);
        build.op(block, INT_ADD, &[pointer, step], QUAD)
    }

    fn store(build: &mut Build, block: BlockId, address: ValueId, value: ValueId) -> OpId {
        build.carrying(
            block,
            STORE,
            Carried::default(),
            &[address, value],
            &[],
            &[],
        )
    }

    fn ret(build: &mut Build, block: BlockId, values: &[ValueId]) {
        build.carrying(block, RETURN, Carried::default(), values, &[], &[]);
    }

    #[test]
    fn a_step_from_the_stack_pointer_may_be_below_zero() {
        let stop = Stop::NotRepeated("a stack offset that 64 bits do not hold");
        let step = |step: u64, size| signed(Number::from(step), size);
        assert_eq!(step(8, 8), Ok(8));
        assert_eq!(step(u64::MAX - 7, 8), Ok(-8));
        assert_eq!(step(1 << 63, 8), Ok(i64::MIN));
        assert_eq!(step(0xffff_fff8, 4), Ok(-8));
        assert_eq!(step(0x7fff_ffff, 4), Ok(0x7fff_ffff));
        assert_eq!(step(0x80, 1), Ok(-128));
        assert_eq!(step(0x7f, 1), Ok(127));
        // A step the pointer's own width does not hold.
        assert_eq!(step(0x1_0000_0000, 4), Err(stop.clone()));
        assert_eq!(signed(ONE << 64, 8), Err(stop.clone()));
        // A pointer of no bytes, or of more than a number holds.
        assert_eq!(step(0, 0), Err(stop.clone()));
        assert_eq!(step(1, 65), Err(stop.clone()));
        // A pointer wider than a word: the step is cut to 64 bits only where
        // it is that near zero.
        let ones = mask(32).expect("a number holds 32 bytes");
        assert_eq!(step(1, 9), Ok(1));
        assert_eq!(signed(ones - Number::from(7), 32), Ok(-8));
        assert_eq!(signed(ones, 32), Ok(-1));
        assert_eq!(step(i64::MAX as u64, 32), Ok(i64::MAX));
        assert_eq!(signed(ONE << 63, 32), Err(stop.clone()));
        let lowest = ones - Number::from(i64::MAX as u64);
        assert_eq!(signed(lowest, 32), Ok(i64::MIN));
        assert_eq!(signed(lowest - ONE, 32), Err(stop));
    }

    #[test]
    fn a_stack_address_is_the_pointer_on_entry_plus_a_constant() {
        let (mut build, block, pointer) = entered();
        let other = input(&mut build, block, register(16, 8));
        let down = slot(&mut build, block, pointer, -8);
        let sixteen = build.constant(block, 16, QUAD);
        // The pointer must come first, be added to, and by a constant.
        build.op(block, INT_ADD, &[sixteen, pointer], QUAD);
        build.op(block, INT_SUB, &[pointer, sixteen], QUAD);
        build.op(block, INT_ADD, &[pointer, other], QUAD);
        // Another register plus a constant is no stack address.
        build.op(block, INT_ADD, &[other, sixteen], QUAD);
        let up = slot(&mut build, block, pointer, 24);
        ret(&mut build, block, &[]);
        let addresses = stack_addresses(&build.done(), &conventions()).unwrap();
        // The pointer itself, and then its readers from the newest on.
        assert_eq!(addresses.found, [(pointer, 0), (up, 24), (down, -8)]);
        assert!(addresses.holds(down) && !addresses.holds(other));
    }

    #[test]
    fn a_value_found_again_keeps_its_place() {
        let mut addresses = Addresses::new();
        let (first, second) = (ValueId::new(4), ValueId::new(2));
        addresses.set(first, 0);
        addresses.set(second, -8);
        addresses.set(first, 16);
        assert_eq!(addresses.found, [(first, 16), (second, -8)]);
    }

    #[test]
    fn what_is_kept_for_the_caller_is_a_register_as_it_was_or_the_guard() {
        let (mut build, block, pointer) = entered();
        let register_kept = input(&mut build, block, register(16, 8));
        let eight = build.constant(block, 8, QUAD);
        let through = build.op(block, INT_ADD, &[register_kept, eight], QUAD);
        let guard = build.op(block, LOAD, &[through], QUAD);
        let swapped = build.op(block, INT_ADD, &[eight, register_kept], QUAD);
        let not_through = build.op(block, LOAD, &[swapped], QUAD);
        let plain = build.op(block, LOAD, &[eight], QUAD);
        let elsewhere = Place {
            space: 3,
            ..register(16, 8)
        };
        let in_memory = input(&mut build, block, elsewhere);
        let another = slot(&mut build, block, pointer, -8);
        let from_a_slot = build.op(block, LOAD, &[another], QUAD);
        ret(&mut build, block, &[]);
        let function = build.done();
        let conventions = conventions();
        let kept = |value| is_kept(&function, value, &conventions);

        assert_eq!(kept(register_kept), Ok(true));
        // The stack pointer is no register kept for the caller, and neither
        // is what was in memory.
        assert_eq!(kept(pointer), Ok(false));
        assert_eq!(kept(in_memory), Ok(false));
        // The guard is loaded from a register as it was plus something.
        assert_eq!(kept(guard), Ok(true));
        assert_eq!(kept(not_through), Ok(false));
        assert_eq!(kept(plain), Ok(false));
        // What another slot of the frame holds is not the guard.
        assert_eq!(kept(from_a_slot), Ok(false));
        assert_eq!(kept(through), Ok(false));
    }

    #[test]
    fn an_object_reaches_to_the_next_slot_that_bounds_it_or_to_the_end() {
        let slots = |escaped: &[i64], ordered: &[i64]| Slots {
            direct: FxHashMap::default(),
            escaped: escaped.iter().copied().collect(),
            ordered: ordered.to_vec(),
            kept: BTreeSet::new(),
            word: 8,
            boundary: 1,
        };
        let bounded = slots(&[-16, 8], &[-16, -8, 8]);
        assert_eq!(bounded.reach(-16), -8);
        assert_eq!(bounded.reach(-8), 8);
        // Above the return address an object has no known end.
        assert_eq!(bounded.reach(8), FAR);
        // Below it, one ends where the return address is.
        let alone = slots(&[-16], &[-16]);
        assert_eq!(alone.reach(-16), 0);
        assert_eq!(alone.reach(-1), 0);
        assert_eq!(alone.reach(0), FAR);

        // Bytes are in memory when they lie within an object, from where it
        // starts to where it may reach.
        assert!(alone.in_memory(-16, 1) && alone.in_memory(-1, 1));
        assert!(alone.in_memory(-20, 8));
        assert!(!alone.in_memory(-24, 8) && !alone.in_memory(0, 8));
        assert!(bounded.in_memory(-12, 4) && !bounded.in_memory(-8, 8));
    }

    #[test]
    fn a_long_object_that_starts_at_no_word_is_the_inside_of_the_one_before() {
        let steps = FxHashMap::from_iter([(-88, (1, 54)), (-60, (-1, 1)), (-20, (1, 1))]);
        let objects = |escaped: &[i64], ordered: &[i64]| {
            let slots = Slots {
                direct: FxHashMap::default(),
                escaped: escaped.iter().copied().collect(),
                ordered: ordered.to_vec(),
                kept: BTreeSet::new(),
                word: 8,
                boundary: 1,
            };
            let nothing = (FxHashMap::default(), BTreeSet::new());
            slots.objects(&steps, &nothing.0, &nothing.1).unwrap()
        };
        assert_eq!(objects(&[-40, -39], &[-40, -39, -8]), [(-40, 32)]);
        // One at a word's start, and one too short to be placed at one.
        assert_eq!(objects(&[-40, -32], &[-40, -32, -8]), [(-40, 8), (-32, 24)]);
        assert_eq!(objects(&[-24, -23], &[-24, -23, -8]), [(-24, 1), (-23, 15)]);
        // One too short by itself, before one that is the inside as well.
        assert_eq!(objects(&[-56, -46, -37], &[-56, -46, -37, -8]), [(-56, 48)]);
        // What the caller left lies before it, which is no object.
        assert_eq!(objects(&[-39], &[-40, -39, -8]), [(-39, 31)]);
        // Two rows of 54 bytes, one that is counted down from, and one an
        // index is added to that another too short to be placed follows.
        assert_eq!(objects(&[-88, -80, -40], &[-88, -80, -40, 0]), [(-88, 88)]);
        assert_eq!(objects(&[-64, -60], &[-64, -60, -56]), [(-64, 8)]);
        assert_eq!(objects(&[-20, -15], &[-20, -15, -8]), [(-20, 12)]);
    }

    #[test]
    fn a_long_array_begins_at_a_boundary_of_the_calling_convention() {
        let steps = FxHashMap::from_iter([(-88, (4, 4)), (-80, (4, 4)), (-32, (4, 4))]);
        let objects = |escaped: &[i64], ordered: &[i64], steps| {
            let slots = Slots {
                direct: FxHashMap::default(),
                escaped: escaped.iter().copied().collect(),
                ordered: ordered.to_vec(),
                kept: BTreeSet::new(),
                word: 8,
                boundary: BOUNDARY,
            };
            let nothing = (FxHashMap::default(), BTreeSet::new());
            slots.objects(steps, &nothing.0, &nothing.1).unwrap()
        };
        let long = [-88, -80, -40];
        assert_eq!(objects(&long[..2], &long, &steps), [(-88, 48)]);
        // One that begins at a boundary, one that may be a short array, and
        // one no index is added to.
        let apart = [-104, -88, -40];
        assert_eq!(
            objects(&apart[..2], &apart, &steps),
            [(-104, 16), (-88, 48)]
        );
        let short = [-40, -32, -8];
        assert_eq!(objects(&short[..2], &short, &steps), [(-40, 8), (-32, 24)]);
        let unmoved = objects(&long[..2], &long, &FxHashMap::default());
        assert_eq!(unmoved, [(-88, 8), (-80, 40)]);
    }

    #[test]
    fn a_call_that_says_how_much_it_writes_says_what_is_one_object() {
        let objects = |size: u64, swapped: bool, name: u32| {
            let (mut build, block, pointer) = entered();
            let line = slot(&mut build, block, pointer, -96);
            let other = slot(&mut build, block, pointer, -64);
            let saved = slot(&mut build, block, pointer, -16);
            let kept = input(&mut build, block, register(16, 8));
            store(&mut build, block, saved, kept);
            build.op(block, INT_ADD, &[other, kept], QUAD);
            let size = build.constant(block, size, QUAD);
            let named = Carried {
                at: None,
                more: More::Named(name),
            };
            let handed = if swapped { [size, line] } else { [line, size] };
            build.carrying(block, HIGH_CALL, named, &handed, &[], &[]);
            ret(&mut build, block, &[kept]);
            recovered(&mut build.done(), &conventions()).unwrap()
        };
        let (apart, whole) = ([(-96, 32), (-64, 48)], [(-96, 80)]);
        assert_eq!(objects(40, false, WRITER), whole);
        assert_eq!(objects(32, false, WRITER), apart);
        // What is kept for the caller is in no object.
        assert_eq!(objects(u64::MAX, false, WRITER), whole);
        // The address is no place to write to, or nothing says how much.
        assert_eq!(objects(40, true, WRITER), apart);
        assert_eq!(objects(40, false, WRITER + 1), apart);
    }

    #[test]
    fn a_loop_that_fills_so_many_words_says_what_is_one_object() {
        let objects = |times: u64, stored: u64, down: i64| {
            let (mut build, block, pointer) = entered();
            let [line, last, rest, other, saved] =
                [-96, -88, -80, -48, -16].map(|at| slot(&mut build, block, pointer, at));
            let kept = input(&mut build, block, register(16, 8));
            store(&mut build, block, saved, kept);
            build.op(block, INT_ADD, &[line, kept], QUAD);
            build.op(block, INT_ADD, &[other, kept], QUAD);
            let stored = build.constant(block, stored, QUAD);
            store(&mut build, block, last, stored);
            let (times, eight) = (
                build.constant(block, times, QUAD),
                build.constant(block, 8, QUAD),
            );
            let down = build.constant(block, down as u64, QUAD);
            let (head, done) = (build.block(&[QUAD, QUAD]), build.block(&[]));
            build.branch(block, head, &[rest, times]);
            let (walk, count) = (build.argument(head, 0), build.argument(head, 1));
            store(&mut build, head, walk, kept);
            let next = build.op(head, INT_ADD, &[walk, eight], QUAD);
            let left = build.op(head, INT_ADD, &[count, down], QUAD);
            build.split(head, left, (head, &[next, left]), (done, &[]));
            ret(&mut build, done, &[kept]);
            recovered(&mut build.done(), &conventions()).unwrap()
        };
        // From after the zero on it clears the rest of what the zero is in.
        assert_eq!(objects(4, 0, -1), [(-96, 48), (-48, 32)]);
        let apart = [(-96, 16), (-80, 32), (-48, 32)];
        assert_eq!(objects(4, 1, -1), apart);
        // It reaches into the next object, or as far as nothing says.
        assert_eq!(objects(5, 0, -1), [(-96, 80)]);
        assert_eq!(objects(5, 1, -1), [(-96, 16), (-80, 64)]);
        assert_eq!(objects(5, 1, -2), apart);
    }

    #[test]
    fn a_slot_only_loaded_from_and_stored_to_becomes_a_variable() {
        let (mut build, block, pointer) = entered();
        let buffer = slot(&mut build, block, pointer, -16);
        let saved = slot(&mut build, block, pointer, -8);
        let kept = input(&mut build, block, register(16, 8));
        store(&mut build, block, saved, kept);
        // The buffer's address is worked with, so the buffer stays in memory.
        build.op(block, INT_ADD, &[buffer, kept], QUAD);
        let back = build.op(block, LOAD, &[saved], QUAD);
        ret(&mut build, block, &[back]);
        let mut function = build.done();

        let frame = recovered(&mut function, &conventions()).unwrap();
        // The buffer ends where the caller's register is kept.
        assert_eq!(frame, [(-16, 8)]);
        let expected = "^0(): v9 = high.var[frame:-16:8](); v0 = input[2:20:8](); \
                        v1 = const 18446744073709551600; v2 = INT_ADD(v0, v1); \
                        v3 = const 18446744073709551608; v4 = INT_ADD(v0, v3); \
                        v5 = input[2:10:8](); v6 = INT_ADD(v9, v5); return(v5)";
        assert_eq!(text(&function), [expected]);
    }

    /// A function that stores eight bytes at a slot and loads the four of
    /// them that are furthest from the stack pointer's end of it.
    fn loading_half() -> Function {
        let (mut build, block, pointer) = entered();
        let whole = slot(&mut build, block, pointer, -8);
        let upper = slot(&mut build, block, pointer, -4);
        let seven = build.constant(block, 7, QUAD);
        store(&mut build, block, whole, seven);
        let half = build.op(block, LOAD, &[upper], HALF);
        ret(&mut build, block, &[half]);
        build.done()
    }

    #[test]
    fn part_of_a_slot_is_read_out_of_all_of_it() {
        let after = |conventions: &Conventions| {
            let mut function = loading_half();
            assert_eq!(recovered(&mut function, conventions), Ok(Vec::new()));
            text(&function).remove(0)
        };
        let head = "^0(): v0 = input[2:20:8](); v1 = const 18446744073709551608; \
                    v2 = INT_ADD(v0, v1); v3 = const 18446744073709551612; \
                    v4 = INT_ADD(v0, v3); v5 = const 7; ";
        // With the least significant byte first, four bytes lie below the half.
        let little = conventions();
        let tail = "v9 = const 4; v10 = SUBPIECE(v5, v9); return(v10)";
        assert_eq!(after(&little), format!("{head}{tail}"));
        // How the bytes of a register are ordered says nothing of memory.
        let registers_big = Conventions {
            bigendian: true,
            ..conventions()
        };
        assert_eq!(after(&registers_big), format!("{head}{tail}"));
        let memory_big = Conventions {
            memory_bigendian: true,
            ..conventions()
        };
        let tail = "v9 = const 0; v10 = SUBPIECE(v5, v9); return(v10)";
        assert_eq!(after(&memory_big), format!("{head}{tail}"));
    }

    #[test]
    fn a_slot_read_before_it_is_written_holds_what_it_held_on_entry() {
        let (mut build, block, pointer) = entered();
        let local = slot(&mut build, block, pointer, -8);
        let back = build.op(block, LOAD, &[local], QUAD);
        ret(&mut build, block, &[back]);
        let mut function = build.done();
        assert_eq!(recovered(&mut function, &conventions()), Ok(Vec::new()));
        let expected = "^0(): v5 = input[stack:-8:8](); v0 = input[2:20:8](); \
                        v1 = const 18446744073709551608; v2 = INT_ADD(v0, v1); return(v5)";
        assert_eq!(text(&function), [expected]);
    }

    #[test]
    fn what_is_left_in_memory_is_named_from_where_it_starts_to_where_it_ends() {
        let (mut build, block, pointer) = entered();
        let low = slot(&mut build, block, pointer, -24);
        let middle = slot(&mut build, block, pointer, -12);
        let object = slot(&mut build, block, pointer, -8);
        let above = slot(&mut build, block, pointer, 8);
        let seven = build.constant(block, 7, QUAD);
        store(&mut build, block, low, seven);
        store(&mut build, block, middle, seven);
        let first = build.op(block, INT_ADD, &[object, seven], QUAD);
        let second = build.op(block, INT_ADD, &[above, seven], QUAD);
        ret(&mut build, block, &[first, second]);
        let mut function = build.done();

        let frame = recovered(&mut function, &conventions()).unwrap();
        // The slot in the middle is stored to as far as into the object
        // after it, so the two are one, which goes on to the next object.
        // The last has no known end.
        assert_eq!(frame, [(-12, 20), (8, FAR - 8)]);
        // The lowest slot became a variable nothing reads, and is gone. Each
        // object is named before all that was there, the last one first, and
        // an address into one is worked out where it was before.
        let expected = "^0(): v17 = high.var[frame:8:2147483640](); \
                        v12 = high.var[frame:-12:20](); v13 = const 12; \
                        v14 = INT_ADD(v12, v13); v0 = input[2:20:8](); \
                        v1 = const 18446744073709551592; v2 = INT_ADD(v14, v1); \
                        v3 = const 18446744073709551604; v4 = INT_ADD(v14, v3); \
                        v5 = const 18446744073709551608; v15 = const 4; \
                        v16 = INT_ADD(v12, v15); v6 = INT_ADD(v14, v5); v7 = const 8; \
                        v8 = INT_ADD(v14, v7); v9 = const 7; store(v12, v9); \
                        v10 = INT_ADD(v16, v9); v11 = INT_ADD(v17, v9); return(v10, v11)";
        assert_eq!(text(&function), [expected]);
    }

    #[test]
    fn an_object_that_starts_where_none_may_reach_is_one_byte() {
        let (mut build, block, pointer) = entered();
        let far = slot(&mut build, block, pointer, FAR);
        let seven = build.constant(block, 7, QUAD);
        build.op(block, INT_ADD, &[far, seven], QUAD);
        ret(&mut build, block, &[]);
        let mut function = build.done();
        assert_eq!(recovered(&mut function, &conventions()), Ok(vec![(FAR, 1)]));
    }

    #[test]
    fn a_stack_address_read_by_what_was_taken_out_is_left_to_the_python() {
        let (mut build, block, pointer) = entered();
        let far = slot(&mut build, block, pointer, FAR);
        // The address is stored at itself, where nothing counts as in memory.
        let stored = store(&mut build, block, far, far);
        ret(&mut build, block, &[]);
        let mut function = build.done();
        // The store reads the address to store to after the one it stores.
        function.set_operand(stored, 0, far);
        let found = recovered(&mut function, &conventions());
        let stop = Stop::NotRepeated("a stack address read by what was taken out");
        assert_eq!(found, Err(stop));
    }

    #[test]
    fn a_stack_address_that_is_compared_is_left_to_the_python() {
        for kind in [INT_EQUAL, INT_NOTEQUAL, INT_LESS, INT_LESSEQUAL] {
            let (mut build, block, pointer) = entered();
            let end = slot(&mut build, block, pointer, -8);
            let seven = build.constant(block, 7, QUAD);
            build.op(block, kind, &[seven, end], HALF);
            ret(&mut build, block, &[]);
            let found = recovered(&mut build.done(), &conventions());
            let stop = Stop::NotRepeated("a stack address that is compared");
            assert_eq!(found, Err(stop));
        }
    }

    #[test]
    fn a_stack_address_inside_a_number_is_left_to_the_python() {
        let taken_at = |offset, after| {
            let (mut build, block, pointer) = entered();
            let number = slot(&mut build, block, pointer, -16);
            let read = build.op(block, LOAD, &[number], QUAD);
            for one in [offset, after] {
                let address = slot(&mut build, block, pointer, one);
                store(&mut build, block, read, address);
            }
            ret(&mut build, block, &[]);
            recovered(&mut build.done(), &conventions())
        };
        let stop = Stop::NotRepeated("a stack address inside a number");
        assert_eq!(taken_at(-9, -8), Err(stop));
        // Nothing begins right after the first, and the second is that number's own.
        assert!(taken_at(-10, -8).is_ok() && taken_at(-16, -8).is_ok());
    }

    #[test]
    fn an_object_a_loop_fills_from_its_end_is_left_to_the_python() {
        let filled = |step: i64| {
            let (mut build, block, pointer) = entered();
            let end = slot(&mut build, block, pointer, -40);
            let by = build.constant(block, step as u64, QUAD);
            let head = build.block(&[QUAD]);
            build.branch(block, head, &[end]);
            let walk = build.argument(head, 0);
            let next = build.op(head, INT_ADD, &[walk, by], QUAD);
            store(&mut build, head, next, by);
            build.branch(head, head, &[next]);
            recovered(&mut build.done(), &conventions())
        };
        let stop = Stop::NotRepeated("an object filled from its end");
        assert_eq!(filled(-1), Err(stop));
        assert_eq!(filled(1), Ok(vec![(-40, 40)]));
    }

    #[test]
    fn a_function_whose_first_block_holds_nothing_is_left_to_the_python() {
        let mut build = Build::new(WIDTHS);
        build.block(&[]);
        let found = recovered(&mut build.done(), &conventions());
        assert!(matches!(found, Err(Stop::NotRepeated(_))), "{found:?}");
    }
}

//! The stack frame: which stack slots are plain variables and which are
//! objects in memory.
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
use crate::calls::Calls;
use crate::frame_sums::{
    Steps, begun, both, filled, gather_constants, is_walked_down, steps_from, walked_from,
};
use crate::function::{Function, Use, ValueId};
use crate::kinds::{High, Kind, Pcode};
use crate::make::{compute, constant_of, write_of};
use crate::place::Place;
use crate::rules::at;
use crate::ssa::{Conventions, Variables, cover, promote};
use ouro_core::Opcode::{IntAdd, IntEqual, IntLess, IntLessEqual, IntNotEqual};
use ouro_core::number::{self, Number};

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
pub(crate) struct Addresses {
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

    /// How far from the stack pointer on entry `value` is, when it is a stack
    /// address.
    pub(crate) fn offset(&self, value: ValueId) -> Option<i64> {
        self.at.get(&value).map(|at| self.found[*at].1)
    }
}

/// `_signed`: a constant added to the stack pointer, which is `size` bytes
/// wide, read as a number that may be below zero.
pub(crate) fn signed(step: Number, size: u32) -> Result<i64, Stop> {
    let stop = Stop::NotRepeated("a stack offset that 64 bits do not hold");
    number::signed(step, size).ok_or(stop)
}

/// `stack_addresses`: every value that is the entry stack pointer plus a
/// constant, with the constant.
fn stack_addresses(function: &Function, conventions: &Conventions) -> Result<Addresses, Stop> {
    let pointer = conventions.pointer;
    let mut addresses = Addresses::new();
    for block in function.blocks_in_order() {
        for op in function.ops_of(block) {
            if function[op].kind != (Pcode::Input { varnode: pointer }) {
                continue;
            }
            let entry = function.result(op);
            addresses.set(entry, 0);
            for reader in function.readers(entry) {
                let sum = &function[reader.op];
                if sum.kind != IntAdd || sum.operands.first() != Some(&entry) {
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
fn is_kept(function: &Function, value: ValueId, conventions: &Conventions) -> bool {
    let Some(maker) = function.maker(value) else {
        return false;
    };
    match function[maker].kind {
        Kind::Pcode(Pcode::Input { varnode }) => {
            Some(varnode.space) == conventions.register && varnode != conventions.pointer
        }
        // The guard is read through the thread pointer, as on x86 Linux: a
        // load from a register as the caller left it, plus something. What
        // another slot of the frame holds is no guard.
        Kind::Pcode(Pcode::Load) => {
            let address = function[maker].operands.first();
            let sum = address
                .and_then(|address| function.maker(*address))
                .filter(|sum| function[*sum].kind == IntAdd);
            let base = sum
                .and_then(|sum| function[sum].operands.first())
                .and_then(|base| function.maker(*base))
                .map(|base| &function[base].kind);
            let pointer = conventions.pointer;
            matches!(base, Some(Kind::Pcode(Pcode::Input { varnode })) if *varnode != pointer)
        }
        _ => false,
    }
}

/// `_keeps`: whether what the caller left in a register, or the stack guard,
/// is kept at an address.
pub(crate) fn keeps(function: &Function, address: ValueId, conventions: &Conventions) -> bool {
    function.readers(address).any(|reader| {
        let op = &function[reader.op];
        op.kind == Pcode::Store
            && reader.index == 0
            && is_kept(function, op.operands[1], conventions)
    })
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
        Kind::Pcode(Pcode::Load) => function.size_of(function.result(reader.op)).map(Some),
        Kind::Pcode(Pcode::Store) => function.size_of(op.operands[1]).map(Some),
        _ => Ok(None),
    }
}

/// A reader of a stack address that only says where a loop over the object
/// before it ends.
struct End {
    reader: Use,
    /// Where the address it reads is.
    offset: i64,
    /// Where the loop began.
    began: i64,
}

/// What is known of the slots from one look at them to the next.
#[derive(Default)]
struct Known {
    /// Where the caller's registers and the stack guard are kept.
    kept: BTreeSet<i64>,
    /// Where each slot ends that is loaded from or stored to directly, or was.
    used: BTreeSet<i64>,
}

/// What the function does with its stack slots.
struct Slots {
    /// The offsets loaded from or stored to directly, with the widest access
    /// of each in bytes.
    direct: FxHashMap<i64, u32>,
    /// The offsets whose address is used some other way.
    escaped: BTreeSet<i64>,
    /// Those, the offsets where the caller's registers and the stack guard
    /// are kept and those where loops end, in order. No object of the
    /// function's own reaches past the next of these: the compiler puts what
    /// it keeps above the locals.
    ordered: Vec<i64>,
    known: Known,
    /// How far the loops go that begin at an offset.
    walked: FxHashMap<i64, i64>,
    ends: Vec<End>,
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
        known: Known,
    ) -> Result<Self, Stop> {
        let called = conventions.extra_pop == CALLED && conventions.pointer.size == 8;
        let mut slots = Self {
            direct: FxHashMap::default(),
            escaped: BTreeSet::new(),
            ordered: Vec::new(),
            known,
            walked: FxHashMap::default(),
            ends: Vec::new(),
            word: i64::from(conventions.pointer.size),
            boundary: if called { BOUNDARY } else { 1 },
        };
        let mut taken = Vec::new();
        for (value, offset) in &addresses.found {
            if keeps(function, *value, conventions) {
                slots.known.kept.insert(*offset);
            }
            for reader in function.readers(*value) {
                if !slots.reads(function, addresses, reader, *offset)? {
                    taken.push((reader, *offset));
                }
            }
        }
        for (start, size) in &slots.direct {
            let stop = start.saturating_add(i64::from(*size));
            slots.known.used.insert(stop);
        }
        slots.before_objects(function, addresses, taken)?;
        let bounds = slots.escaped.union(&slots.known.kept).copied();
        slots.ordered = bounds.chain(slots.walked.values().copied()).collect();
        slots.ordered.sort_unstable();
        slots.ordered.dedup();
        Ok(slots)
    }

    /// Whether a reader of the address at `offset` takes that address for no
    /// purpose of its own: it loads from there or stores to it, asks whether a
    /// loop is there yet, or makes another stack address of it.
    fn reads(
        &mut self,
        function: &Function,
        addresses: &Addresses,
        reader: Use,
        offset: i64,
    ) -> Result<bool, Stop> {
        let op = &function[reader.op];
        if let Some(size) = direct_access(function, reader)? {
            let widest = self.direct.entry(offset).or_insert(0);
            *widest = size.max(*widest);
            return Ok(true);
        }
        if let Some(began) = ended(function, addresses, reader, offset)? {
            let far = self.walked.entry(began).or_insert(offset);
            *far = offset.max(*far);
            self.ends.push(End {
                reader,
                offset,
                began,
            });
            return Ok(true);
        }
        Ok(op.results > 0 && addresses.holds(op.first_result))
    }

    /// Where the objects are whose addresses are `taken`, and the readers of
    /// the address one byte before one: `p = line - 1`. It is of that object
    /// and not of the one it lies in, where that is a number, which is read
    /// whole.
    fn before_objects(
        &mut self,
        function: &Function,
        addresses: &Addresses,
        taken: Vec<(Use, i64)>,
    ) -> Result<(), Stop> {
        self.escaped = taken.iter().map(|(_, offset)| *offset).collect();
        let loaded = loads(function, addresses)?;
        let is_before = |at: &i64| {
            let next = at.checked_add(1);
            let mut numbers = loaded.iter();
            next.is_some_and(|next| self.escaped.contains(&next))
                && !self.direct.contains_key(at)
                && numbers.any(|(start, stop)| start < at && at < stop)
        };
        let before: BTreeSet<i64> = self.escaped.iter().copied().filter(is_before).collect();
        self.escaped.retain(|at| !before.contains(at));
        for (reader, offset) in taken {
            if before.contains(&offset) {
                self.ends.push(End {
                    reader,
                    offset,
                    began: offset + 1,
                });
            }
        }
        Ok(())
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
                beside = start.wrapping_add(CALLED) % self.boundary != 0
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
    ) -> Vec<(i64, i64)> {
        // Each as where it starts and where it stops.
        let mut spans = Vec::with_capacity(self.escaped.len());
        for start in &self.escaped {
            let after = start.saturating_add(1);
            // What a call or a loop may write is of one object, as far as to
            // what is kept for the caller.
            let walked = self.walked.get(start).copied().unwrap_or(*start);
            let far = start.saturating_add(known(written, *start)).max(walked);
            let end = far.min(next_of(&self.known.kept, *start));
            spans.push((*start, self.reach(*start).max(end).max(after)));
        }
        self.whole_objects(&mut spans, steps, goes_on);
        for (offset, size) in &self.direct {
            if self.in_memory(*offset, *size) {
                spans.push((*offset, offset.saturating_add(i64::from(*size))));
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
        // One at the last of all addresses is still one byte.
        let sized = |(start, stop): (i64, i64)| (start, stop.saturating_sub(start).max(1));
        joined.into_iter().map(sized).collect()
    }
}

/// Where each number starts and stops that is loaded from a stack address.
fn loads(function: &Function, addresses: &Addresses) -> Result<Vec<(i64, i64)>, Stop> {
    let mut found = Vec::new();
    for (value, offset) in &addresses.found {
        let loads = |reader: &Use| function[reader.op].kind == Pcode::Load;
        for reader in function.readers(*value).filter(loads) {
            let size = function.size_of(function.result(reader.op))?;
            found.push((*offset, offset.saturating_add(i64::from(size))));
        }
    }
    Ok(found)
}

/// Whether the function loads an argument from where its caller passes what no
/// register holds.
pub(crate) fn takes_from_the_stack(
    function: &Function,
    conventions: &Conventions,
) -> Result<bool, Stop> {
    let Some(stack) = conventions.stack else {
        return Ok(false);
    };
    let loaded = loads(function, &stack_addresses(function, conventions)?)?;
    Ok(loaded.iter().any(|(start, _)| *start >= stack.first))
}

/// `ended`: where a loop began that goes on until its pointer is the address
/// at `offset`, which `reader` reads. What is past the end of an array is the
/// address of nothing.
fn ended(
    function: &Function,
    addresses: &Addresses,
    reader: Use,
    offset: i64,
) -> Result<Option<i64>, Stop> {
    let op = &function[reader.op];
    if !matches!(
        op.kind,
        Kind::Compute(IntEqual | IntNotEqual | IntLess | IntLessEqual)
    ) {
        return Ok(None);
    }
    let other = at(&op.operands, usize::from(reader.index == 0))?;
    let began = walked_from(function, other, addresses)?;
    Ok(began.filter(|began| *began < offset))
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
            let Kind::High(High::Call { callee, .. }) = &function[reader.op].kind else {
                continue;
            };
            let Some((_, address, size)) = conventions.writes.iter().find(|one| one.0 == *callee)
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
            op.kind == Pcode::Store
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
            // A store of an address at that address reads it twice, and was
            // seen to the first time.
            if !function.is_in_a_block(op) {
                continue;
            }
            let Some(size) = direct_access(function, reader)? else {
                continue;
            };
            if slots.in_memory(*offset, size) {
                continue;
            }
            let place = Place::stack(*offset, size);
            if function[op].kind == Pcode::Load {
                // The read makes a value of the type the load made.
                let loaded = function.result(op);
                let ty = function[loaded].ty;
                let read = function.make(Pcode::Read { varnode: place }, &[], ty);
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
/// `value`, which it takes the place of, was. It may be the byte before the
/// object.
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
    if size > 8 {
        return Err(Stop::NotRepeated("a stack address wider than 64 bits"));
    }
    // One below zero is written as its own width writes it.
    let offset = constant_of(function, Number::from(delta as u64), size)?;
    let inputs = [object, function.result(offset)];
    let total = compute(function, IntAdd, &inputs, u64::from(size))?;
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

/// `from_their_starts`: an object that a loop fills from its end is as long
/// as there is room for before that: nothing else says where `text` begins in
/// `p = text + 80`.
fn from_their_starts(
    function: &Function,
    addresses: &Addresses,
    slots: &Slots,
    frame: &mut [(i64, i64)],
    calls: &mut dyn Calls,
) -> Result<(), Stop> {
    for (start, size) in frame {
        let mut down = false;
        for (value, offset) in &addresses.found {
            down |= offset == start && is_walked_down(function, *value)?;
        }
        if !down {
            continue;
        }
        let first = match slots.known.used.range(..=*start).next_back() {
            Some(end) => *end,
            None => calls.depth()?.min(*start),
        };
        *size = size.saturating_add(start.saturating_sub(first));
        *start = first;
    }
    Ok(())
}

/// A `high.var` for each object of the frame, put before everything else.
fn variables_of(
    function: &mut Function,
    addresses: &Addresses,
    frame: &[(i64, i64)],
) -> Result<Vec<ValueId>, Stop> {
    let nothing_first = Stop::NotRepeated("the first block holds nothing");
    let entry = function
        .entry()
        .ok_or(Stop::NotRepeated("a function of no blocks"))?;
    if function[entry].first_op.is_none() {
        return Err(nothing_first);
    }
    let mut named = Vec::with_capacity(frame.len());
    for (offset, size) in frame.iter().copied() {
        // An object's address is as wide as the stack addresses are.
        let (address, _) = addresses
            .found
            .first()
            .ok_or(Stop::Malformed("an object in a frame with no address"))?;
        let ty = function[*address].ty;
        let made = function.make(High::Var { offset, size }, &[], ty);
        let first = function[entry].first_op.ok_or(nothing_first.clone())?;
        function.insert_before(made, first)?;
        named.push(function.result(made));
    }
    Ok(named)
}

/// Make what reads `end` count that address from the object it belongs to,
/// which it is `delta` bytes away from.
fn count_from(
    function: &mut Function,
    addresses: &Addresses,
    end: &End,
    (object, delta): (ValueId, i64),
) -> Result<(), Stop> {
    let (reader, index) = (end.reader.op, end.reader.index as usize);
    let past = function[reader].operands[index];
    if function.is_in_a_block(reader) {
        let new = added(function, object, delta, past)?;
        function.set_operand(reader, index, new);
    } else if end.began > end.offset && function.is_read(past) {
        // It kept the address right before an object in a slot, and that is a
        // variable now: what loaded the address from there reads it itself.
        let new = added(function, object, delta, past)?;
        function.replace_uses_with_if(past, new, |function, reader| {
            let op = &function[reader.op];
            op.results == 0 || !addresses.holds(op.first_result)
        });
    }
    Ok(())
}

/// `name_frame`: what is left in memory gets a name, which every stack address
/// into the object is then made from, and where a loop over it ends.
fn name_objects(
    function: &mut Function,
    addresses: &Addresses,
    slots: &Slots,
    frame: &[(i64, i64)],
) -> Result<(), Stop> {
    let named = variables_of(function, addresses, frame)?;
    let objects = || frame.iter().copied().zip(named.iter().copied());
    // An address that is counted from one object may lie in another.
    for ((start, size), object) in objects() {
        let began = |end: &&End| start <= end.began && end.began < start.saturating_add(size);
        for end in slots.ends.iter().filter(began) {
            let delta = end.offset.wrapping_sub(start);
            count_from(function, addresses, end, (object, delta))?;
        }
    }
    for ((start, size), object) in objects() {
        // Which addresses are read is asked before any of them is replaced.
        let inside: Vec<(ValueId, i64)> = addresses
            .found
            .iter()
            .filter(|(value, offset)| {
                let within = start < *offset && *offset < start.saturating_add(size);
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
    Ok(())
}

/// What the function does with its slots, those nothing else can reach made
/// variables. `known` is what an earlier look at them found.
fn with_variables(
    function: &mut Function,
    conventions: &Conventions,
    known: Known,
) -> Result<(Addresses, Slots), Stop> {
    let addresses = stack_addresses(function, conventions)?;
    let slots = Slots::of(function, &addresses, conventions, known)?;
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
    calls: &mut dyn Calls,
    simplify: &mut dyn FnMut(&mut Function) -> Result<bool, Stop>,
) -> Result<Vec<(i64, i64)>, Stop> {
    if gather_constants(function, conventions)? {
        simplify(function)?;
    }
    let (mut addresses, mut slots) = with_variables(function, conventions, Known::default())?;
    // An address may have been kept in such a slot before the last was added
    // to it.
    if gather_constants(function, conventions)? {
        simplify(function)?;
        (addresses, slots) = with_variables(function, conventions, slots.known)?;
    }
    let written = written_from(function, &addresses, conventions)?;
    let goes_on = cleared_on(function, &addresses, &slots)?;
    let mut frame = slots.objects(&steps_of(function, &addresses)?, &written, &goes_on);
    from_their_starts(function, &addresses, &slots, &mut frame, calls)?;
    name_objects(function, &addresses, &slots, &frame)?;
    Ok(frame)
}

#[cfg(test)]
mod shapes;
#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::{Build, text};
    use crate::function::{BlockId, NewOp, OpId};
    use crate::testing::{Callees, WRITER, conventions, register};
    use ouro_core::Opcode::{self, IntSub};

    /// The types these functions have, each by its place: 64 bits and 32.
    const WIDTHS: &[i32] = &[64, 32];
    const QUAD: usize = 0;
    const HALF: usize = 1;

    /// Where these functions first put the stack pointer.
    const DEPTH: i64 = -160;

    /// The frame of a function nothing is left to simplify in.
    fn recovered(
        function: &mut Function,
        conventions: &Conventions,
    ) -> Result<Vec<(i64, i64)>, Stop> {
        let mut calls = Callees {
            depth: DEPTH,
            ..Callees::default()
        };
        recover_frame(function, conventions, &mut calls, &mut |_| Ok(false))
    }

    /// Slots whose address is taken at `escaped`, with what bounds them.
    fn slots_at(escaped: &[i64], ordered: &[i64], boundary: i64) -> Slots {
        Slots {
            direct: FxHashMap::default(),
            escaped: escaped.iter().copied().collect(),
            ordered: ordered.to_vec(),
            known: Known::default(),
            walked: FxHashMap::default(),
            ends: Vec::new(),
            word: 8,
            boundary,
        }
    }

    /// What a register held when the function was entered.
    fn input(build: &mut Build, block: BlockId, varnode: Place) -> ValueId {
        build.op(block, Pcode::Input { varnode }, &[], QUAD)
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
        build.op(block, IntAdd, &[pointer, step], QUAD)
    }

    fn store(build: &mut Build, block: BlockId, address: ValueId, value: ValueId) -> OpId {
        build.append(block, NewOp::reading(Pcode::Store, &[address, value]))
    }

    fn ret(build: &mut Build, block: BlockId, values: &[ValueId]) {
        build.append(block, NewOp::reading(Pcode::RETURN, values));
    }

    #[test]
    fn a_stack_address_is_the_pointer_on_entry_plus_a_constant() {
        let (mut build, block, pointer) = entered();
        let other = input(&mut build, block, register(16, 8));
        let down = slot(&mut build, block, pointer, -8);
        let sixteen = build.constant(block, 16, QUAD);
        // The pointer must come first, be added to, and by a constant.
        build.op(block, IntAdd, &[sixteen, pointer], QUAD);
        build.op(block, IntSub, &[pointer, sixteen], QUAD);
        build.op(block, IntAdd, &[pointer, other], QUAD);
        // Another register plus a constant is no stack address.
        build.op(block, IntAdd, &[other, sixteen], QUAD);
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
        let through = build.op(block, IntAdd, &[register_kept, eight], QUAD);
        let guard = build.op(block, Pcode::Load, &[through], QUAD);
        let swapped = build.op(block, IntAdd, &[eight, register_kept], QUAD);
        let not_through = build.op(block, Pcode::Load, &[swapped], QUAD);
        let plain = build.op(block, Pcode::Load, &[eight], QUAD);
        let elsewhere = Place {
            space: 3,
            ..register(16, 8)
        };
        let in_memory = input(&mut build, block, elsewhere);
        let another = slot(&mut build, block, pointer, -8);
        let from_a_slot = build.op(block, Pcode::Load, &[another], QUAD);
        ret(&mut build, block, &[]);
        let function = build.done();
        let conventions = conventions();
        let kept = |value| is_kept(&function, value, &conventions);

        assert!(kept(register_kept));
        // The stack pointer is no register kept for the caller, and neither
        // is what was in memory.
        assert!(!kept(pointer));
        assert!(!kept(in_memory));
        // The guard is loaded from a register as it was plus something.
        assert!(kept(guard));
        assert!(!kept(not_through));
        assert!(!kept(plain));
        // What another slot of the frame holds is not the guard.
        assert!(!kept(from_a_slot));
        assert!(!kept(through));
    }

    #[test]
    fn an_object_reaches_to_the_next_slot_that_bounds_it_or_to_the_end() {
        let slots = |escaped: &[i64], ordered: &[i64]| slots_at(escaped, ordered, 1);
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
            let slots = slots_at(escaped, ordered, 1);
            let nothing = (FxHashMap::default(), BTreeSet::new());
            slots.objects(&steps, &nothing.0, &nothing.1)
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
    fn an_object_an_index_is_added_to_holds_two_steps_of_it() {
        let rows = |step| {
            let slots = slots_at(&[-88, -80, -40], &[-88, -80, -40, 0], 1);
            let steps = FxHashMap::from_iter([(-88, (step, step))]);
            slots.objects(&steps, &FxHashMap::default(), &BTreeSet::new())
        };
        assert_eq!(rows(24), [(-88, 48), (-40, 40)]);
        assert_eq!(rows(25), [(-88, 88)]);
        assert_eq!(rows(4), [(-88, 8), (-80, 40), (-40, 40)]);
    }

    #[test]
    fn a_long_array_begins_at_a_boundary_of_the_calling_convention() {
        let steps = FxHashMap::from_iter([(-88, (4, 4)), (-80, (4, 4)), (-32, (4, 4))]);
        let objects = |escaped: &[i64], ordered: &[i64], steps| {
            let slots = slots_at(escaped, ordered, BOUNDARY);
            let nothing = (FxHashMap::default(), BTreeSet::new());
            slots.objects(steps, &nothing.0, &nothing.1)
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
        let objects = |size: u64, swapped: bool, name: &str| {
            let (mut build, block, pointer) = entered();
            let line = slot(&mut build, block, pointer, -96);
            let other = slot(&mut build, block, pointer, -64);
            let saved = slot(&mut build, block, pointer, -16);
            let kept = input(&mut build, block, register(16, 8));
            store(&mut build, block, saved, kept);
            build.op(block, IntAdd, &[other, kept], QUAD);
            let size = build.constant(block, size, QUAD);
            let handed = if swapped { [size, line] } else { [line, size] };
            build.append(block, NewOp::reading(High::call(name.into()), &handed));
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
        assert_eq!(objects(40, false, "puts"), apart);
    }

    #[test]
    fn a_loop_that_fills_so_many_words_says_what_is_one_object() {
        let objects = |times: u64, stored: u64, down: i64| {
            let (mut build, block, pointer) = entered();
            let [line, last, rest, other, saved] =
                [-96, -88, -80, -48, -16].map(|at| slot(&mut build, block, pointer, at));
            let kept = input(&mut build, block, register(16, 8));
            store(&mut build, block, saved, kept);
            build.op(block, IntAdd, &[line, kept], QUAD);
            build.op(block, IntAdd, &[other, kept], QUAD);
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
            let next = build.op(head, IntAdd, &[walk, eight], QUAD);
            let left = build.op(head, IntAdd, &[count, down], QUAD);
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
        build.op(block, IntAdd, &[buffer, kept], QUAD);
        let back = build.op(block, Pcode::Load, &[saved], QUAD);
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
        let half = build.op(block, Pcode::Load, &[upper], HALF);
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
        let back = build.op(block, Pcode::Load, &[local], QUAD);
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
        let first = build.op(block, IntAdd, &[object, seven], QUAD);
        let second = build.op(block, IntAdd, &[above, seven], QUAD);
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
        let expected = "^0(): v13 = high.var[frame:8:2147483640](); \
                        v12 = high.var[frame:-12:20](); v14 = const 12; \
                        v15 = INT_ADD(v12, v14); v0 = input[2:20:8](); \
                        v1 = const 18446744073709551592; v2 = INT_ADD(v15, v1); \
                        v3 = const 18446744073709551604; v4 = INT_ADD(v15, v3); \
                        v5 = const 18446744073709551608; v16 = const 4; \
                        v17 = INT_ADD(v12, v16); v6 = INT_ADD(v15, v5); v7 = const 8; \
                        v8 = INT_ADD(v15, v7); v9 = const 7; store(v12, v9); \
                        v10 = INT_ADD(v17, v9); v11 = INT_ADD(v13, v9); return(v10, v11)";
        assert_eq!(text(&function), [expected]);
    }

    #[test]
    fn an_object_that_starts_where_none_may_reach_is_one_byte() {
        let (mut build, block, pointer) = entered();
        let far = slot(&mut build, block, pointer, FAR);
        let seven = build.constant(block, 7, QUAD);
        build.op(block, IntAdd, &[far, seven], QUAD);
        ret(&mut build, block, &[]);
        let mut function = build.done();
        assert_eq!(recovered(&mut function, &conventions()), Ok(vec![(FAR, 1)]));
    }

    #[test]
    fn an_object_at_either_end_of_all_addresses_is_an_object() {
        for (offset, size) in [(i64::MAX, 1), (i64::MIN, i64::MAX)] {
            let (mut build, block, pointer) = entered();
            let far = slot(&mut build, block, pointer, offset);
            let seven = build.constant(block, 7, QUAD);
            let into = build.op(block, IntAdd, &[far, seven], QUAD);
            ret(&mut build, block, &[into]);
            let frame = recovered(&mut build.done(), &conventions());
            assert_eq!(frame, Ok(vec![(offset, size)]));
        }
    }

    #[test]
    fn an_address_stored_at_itself_is_written_once() {
        let (mut build, block, pointer) = entered();
        let far = slot(&mut build, block, pointer, FAR);
        // The address is stored at itself, where nothing counts as in memory.
        let stored = store(&mut build, block, far, far);
        ret(&mut build, block, &[]);
        let mut function = build.done();
        // The store reads the address to store to after the one it stores.
        function.set_operand(stored, 0, far);
        assert_eq!(recovered(&mut function, &conventions()), Ok(vec![(FAR, 1)]));
    }

    /// A loop that moves on by 8 from `begun` and asks by `kind` whether it
    /// is at `end` yet, with its question.
    fn walking(opcode: Opcode, begun: i64, end: i64) -> (Function, OpId) {
        let (mut build, block, pointer) = entered();
        let line = slot(&mut build, block, pointer, begun);
        let past = slot(&mut build, block, pointer, end);
        let (head, next) = moving(&mut build, block, line, 8);
        let asked = build.op(head, opcode, &[next, past], HALF);
        build.branch(head, head, &[next]);
        let function = build.done();
        let asked = function.maker(asked).unwrap();
        (function, asked)
    }

    /// The block of a loop that starts at `begun` and stores after each
    /// `step`, with where it goes on.
    fn moving(build: &mut Build, block: BlockId, begun: ValueId, step: i64) -> (BlockId, ValueId) {
        let step = build.constant(block, step as u64, QUAD);
        let head = build.block(&[QUAD]);
        build.branch(block, head, &[begun]);
        let walk = build.argument(head, 0);
        let next = build.op(head, IntAdd, &[walk, step], QUAD);
        store(build, head, next, step);
        (head, next)
    }

    /// The object an address is counted from, by where that starts, and how
    /// far from it the address is.
    fn counted_from(function: &Function, address: ValueId) -> Option<(i64, Number)> {
        let sum = function.maker(address)?;
        let [object, away] = function[sum].operands[..] else {
            return None;
        };
        let Kind::High(High::Var { offset, .. }) = function[function.maker(object)?].kind else {
            return None;
        };
        Some((offset, function.constant(away)?))
    }

    #[test]
    fn a_loop_ends_at_an_address_of_the_object_it_goes_along() {
        for opcode in [IntEqual, IntNotEqual, IntLess, IntLessEqual] {
            let (mut function, asked) = walking(opcode, -48, -16);
            // The object is as long as the loop goes, and no other begins
            // where it ends.
            let frame = recovered(&mut function, &conventions());
            assert_eq!(frame, Ok(vec![(-48, 32)]));
            let past = counted_from(&function, function[asked].operands[1]);
            assert_eq!(past, Some((-48, Number::from(32u64))));
        }
        // A pointer that began after the address does not end there.
        let (mut function, _) = walking(IntEqual, -16, -48);
        let frame = recovered(&mut function, &conventions());
        assert_eq!(frame, Ok(vec![(-48, 32), (-16, 16)]));
    }

    #[test]
    fn the_address_right_before_an_object_may_be_kept_in_a_slot() {
        let (mut build, block, pointer) = entered();
        let [number, object, before, kept] =
            [-16, -8, -9, -32].map(|offset| slot(&mut build, block, pointer, offset));
        let read = build.op(block, Pcode::Load, &[number], QUAD);
        store(&mut build, block, read, object);
        store(&mut build, block, kept, before);
        let before = build.op(block, Pcode::Load, &[kept], QUAD);
        let last = store(&mut build, block, read, before);
        ret(&mut build, block, &[]);
        let mut build = build.done();
        assert_eq!(recovered(&mut build, &conventions()), Ok(vec![(-8, 8)]));
        // Not from the number at -16.
        let away = Number::from(u64::MAX);
        assert_eq!(
            counted_from(&build, build[last].operands[1]),
            Some((-8, away))
        );
    }

    #[test]
    fn what_a_stack_address_is_compared_with_may_be_no_pointer_that_began_there() {
        let (mut build, block, pointer) = entered();
        let end = slot(&mut build, block, pointer, -8);
        let seven = build.constant(block, 7, QUAD);
        build.op(block, IntEqual, &[seven, end], HALF);
        ret(&mut build, block, &[]);
        let frame = recovered(&mut build.done(), &conventions());
        assert_eq!(frame, Ok(vec![(-8, 8)]));
    }

    #[test]
    fn the_address_right_before_an_object_is_no_object_of_its_own() {
        let taken_at = |offset, after| {
            let (mut build, block, pointer) = entered();
            let number = slot(&mut build, block, pointer, -16);
            let read = build.op(block, Pcode::Load, &[number], QUAD);
            for one in [offset, after] {
                let address = slot(&mut build, block, pointer, one);
                store(&mut build, block, read, address);
            }
            ret(&mut build, block, &[]);
            recovered(&mut build.done(), &conventions()).unwrap()
        };
        // The number at -16 is read whole, so the byte at -9 is right before
        // what begins at -8.
        assert_eq!(taken_at(-9, -8), [(-8, 8)]);
        // Nothing begins right after the first, and the second is that
        // number's own.
        assert_eq!(taken_at(-10, -8), [(-16, 8), (-8, 8)]);
        assert_eq!(taken_at(-16, -8), [(-16, 8), (-8, 8)]);
    }

    #[test]
    fn the_address_right_before_an_object_is_counted_back_from_it() {
        let (mut build, block, pointer) = entered();
        let number = slot(&mut build, block, pointer, -16);
        let read = build.op(block, Pcode::Load, &[number], QUAD);
        let before = slot(&mut build, block, pointer, -9);
        let object = slot(&mut build, block, pointer, -8);
        let sum = build.op(block, IntAdd, &[before, read], QUAD);
        build.op(block, IntAdd, &[object, read], QUAD);
        ret(&mut build, block, &[sum]);
        let mut function = build.done();
        recovered(&mut function, &conventions()).unwrap();
        let expected = "^0(): v12 = high.var[frame:-8:8](); v11 = input[stack:-16:8](); \
                        v0 = input[2:20:8](); v1 = const 18446744073709551600; \
                        v2 = INT_ADD(v0, v1); v4 = const 18446744073709551607; \
                        v13 = const 18446744073709551615; v14 = INT_ADD(v12, v13); \
                        v5 = INT_ADD(v0, v4); v6 = const 18446744073709551608; \
                        v7 = INT_ADD(v0, v6); v8 = INT_ADD(v14, v11); \
                        v9 = INT_ADD(v12, v11); return(v8)";
        assert_eq!(text(&function), [expected]);
    }

    #[test]
    fn an_object_a_loop_fills_from_its_end_begins_where_there_is_room() {
        let filled = |step: i64, used: Option<i64>| {
            let (mut build, block, pointer) = entered();
            let end = slot(&mut build, block, pointer, -40);
            if let Some(offset) = used {
                let number = slot(&mut build, block, pointer, offset);
                let seven = build.constant(block, 7, QUAD);
                store(&mut build, block, number, seven);
            }
            let (head, next) = moving(&mut build, block, end, step);
            build.branch(head, head, &[next]);
            recovered(&mut build.done(), &conventions()).unwrap()
        };
        assert_eq!(filled(1, None), [(-40, 40)]);
        // Down to where the stack pointer is put, or to the slot before it.
        assert_eq!(filled(-1, None), [(DEPTH, -DEPTH)]);
        assert_eq!(filled(-1, Some(-72)), [(-64, 64)]);
        assert_eq!(filled(-1, Some(-32)), [(DEPTH, -DEPTH)]);
    }

    #[test]
    fn a_function_whose_first_block_holds_nothing_is_an_error() {
        let mut build = Build::new(WIDTHS);
        build.block(&[]);
        let found = recovered(&mut build.done(), &conventions());
        assert!(matches!(found, Err(Stop::NotRepeated(_))), "{found:?}");
    }
}

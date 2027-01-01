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

use std::collections::{BTreeMap, BTreeSet};
use std::ops::Bound::{Excluded, Unbounded};

use rustc_hash::FxHashMap;

use crate::Stop;
use crate::calls::Calls;
use crate::conventions::Conventions;
use crate::frame_sums::{
    Steps, before, begun, both, came_from, filled, gather_constants, moved_on, pointers,
    steps_from, walked_down,
};
use crate::function::{Function, OpId, Use, ValueId};
use crate::inputs::{apart, at, inputs_of};
use crate::kinds::{High, Kind, Pcode};
use crate::make::{Before, write_of};
use crate::place::Place;
use crate::ssa::{Variables, cover, promote};
use ouro_core::Opcode::{IntAdd, IntEqual, IntLess, IntLessEqual, IntNotEqual};
use ouro_core::number::{self, Number};

use began::Beginnings;
use reaches::Reached;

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
#[derive(Default)]
pub(crate) struct Addresses {
    found: Vec<(ValueId, i64)>,
    /// Where in `found` each value is.
    at: FxHashMap<ValueId, usize>,
}

impl Addresses {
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

    /// Whether an operation makes one of them.
    fn is_made_by(&self, function: &Function, op: OpId) -> bool {
        let op = &function[op];
        op.results > 0 && self.holds(op.first_result)
    }

    /// How far from the stack pointer on entry `value` is, when it is a stack
    /// address.
    fn offset(&self, value: ValueId) -> Option<i64> {
        self.at.get(&value).map(|at| self.found[*at].1)
    }

    /// Add a pointer, and every value that is a constant more.
    fn add(&mut self, function: &Function, pointer: ValueId) -> Result<(), Stop> {
        self.set(pointer, 0);
        let size = function.size_of(pointer)?;
        let is_sum = |reader: &Use| function[reader.op].kind == IntAdd;
        for sum in function.readers(pointer).filter(is_sum) {
            let total = function.result(sum.op);
            let (base, step) = apart(function, total)?;
            if base == pointer {
                self.set(total, signed(step, size)?);
            }
        }
        Ok(())
    }

    /// Whether there is a sum with one of them that is none of them. Only in such a one
    /// may constants stand apart.
    fn are_in_longer_sums(&self, function: &Function) -> bool {
        let mut sums = self.reads(function).map(|read| read.by.op);
        sums.any(|op| function[op].kind == IntAdd && !self.is_made_by(function, op))
    }

    /// Everything that reads one of them.
    fn reads(&self, function: &Function) -> impl Iterator<Item = Read> {
        self.found.iter().flat_map(|(value, offset)| {
            let offset = *offset;
            let readers = function.readers(*value);
            readers.map(move |by| Read { by, offset })
        })
    }
}

/// A constant added to the stack pointer, which is `size` bytes wide, read as
/// a number that may be below zero.
pub(crate) fn signed(step: Number, size: u32) -> Result<i64, Stop> {
    let stop = Stop::NotRepeated("a stack offset that 64 bits do not hold");
    number::signed(step, size).ok_or(stop)
}

/// Every value that is the entry stack pointer plus a constant, with the
/// constant.
fn stack_addresses(function: &Function, conventions: &Conventions) -> Result<Addresses, Stop> {
    let mut addresses = Addresses::default();
    for pointer in pointers(function, conventions) {
        addresses.add(function, pointer)?;
    }
    Ok(addresses)
}

/// A function, and by which conventions its caller left it what is in the
/// registers.
#[derive(Clone, Copy)]
pub(crate) struct Entered<'f> {
    pub function: &'f Function,
    pub conventions: &'f Conventions,
}

impl Entered<'_> {
    /// Whether a stored value is a register as the caller left it, or the
    /// stack guard.
    fn is_kept(self, value: ValueId) -> bool {
        let Some(maker) = self.function.maker(value) else {
            return false;
        };
        let made = &self.function[maker];
        match made.kind {
            Kind::Pcode(Pcode::Input { varnode }) => {
                let conventions = self.conventions;
                Some(varnode.space) == conventions.register && varnode != conventions.pointer
            }
            Kind::Pcode(Pcode::Load) => made
                .operands
                .first()
                .is_some_and(|address| self.is_guard_at(*address)),
            _ => false,
        }
    }

    /// Whether an address is that of the stack guard, which is read through
    /// the thread pointer, as on x86 Linux: a register as the caller left it,
    /// plus something. What another slot of the frame holds is no guard, and
    /// neither is a field of what an argument is the address of.
    fn is_guard_at(self, address: ValueId) -> bool {
        let sum = inputs_of(self.function, address, IntAdd);
        let base = sum.and_then(|sum| self.function.maker(*sum.first()?));
        let base = base.map(|base| &self.function[base].kind);
        let Conventions {
            pointer, arguments, ..
        } = self.conventions;
        matches!(base, Some(Kind::Pcode(Pcode::Input { varnode }))
            if varnode != pointer && !arguments.contains(varnode))
    }

    /// Whether what the caller left in a register, or the stack guard, is kept
    /// at an address.
    pub(crate) fn keeps(self, address: ValueId) -> bool {
        self.function.readers(address).any(|reader| {
            let op = &self.function[reader.op];
            op.kind == Pcode::Store && reader.index == 0 && self.is_kept(op.operands[1])
        })
    }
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

/// A place where a stack address is read.
#[derive(Clone, Copy)]
struct Read {
    by: Use,
    /// Where that address is, counted from the stack pointer on entry.
    offset: i64,
}

/// Where something in the frame starts, and where it stops.
type Span = (i64, i64);

/// By how much the addresses at an offset are moved on, the least and the most,
/// for those that are.
type Moved = FxHashMap<i64, (i64, i64)>;

/// A function with its stack addresses.
struct Look<'f> {
    function: &'f Function,
    conventions: &'f Conventions,
    addresses: &'f Addresses,
}

impl Look<'_> {
    fn reads(&self) -> impl Iterator<Item = Read> {
        self.addresses.reads(self.function)
    }

    /// Where the caller's registers and the stack guard are kept, and where the
    /// arguments are that the function keeps for itself. One that nobody loads
    /// again is not such a one: whoever is given the address of what lies
    /// before it reads it there. Neither is one that is sure to be a part of
    /// that.
    fn kept(&self, calls: &dyn Calls) -> Result<[Vec<i64>; 2], Stop> {
        let entered = Entered {
            function: self.function,
            conventions: self.conventions,
        };
        let loads = self.loads()?;
        let is_loaded = |start: i64, size: u32| {
            let stop = start.saturating_add(i64::from(size));
            loads.iter().any(|(from, to)| *from < stop && start < *to)
        };
        let (mut saved, mut arguments) = (Vec::new(), Vec::new());
        for (value, offset) in &self.addresses.found {
            let size = self.argument_at(*value);
            if size.is_none() && entered.keeps(*value) {
                saved.push(*offset);
            }
            let size = size.filter(|size| is_loaded(*offset, *size));
            if size.is_some() && !self.is_inside(*offset, calls)? {
                arguments.push(*offset);
            }
        }
        Ok([saved, arguments])
    }

    /// Whether a place is sure to be in an object that begins before it: a loop
    /// or a call fills that as far as there, or a function that is given its
    /// address uses the very word.
    fn is_inside(&self, place: i64, calls: &dyn Calls) -> Result<bool, Stop> {
        let word = i64::from(self.conventions.pointer.size);
        for (value, start) in &self.addresses.found {
            if *start < place && place.saturating_sub(*start) < filled(self.function, *value)? {
                return Ok(true);
            }
        }
        let mut before = self.reads().filter(|read| read.offset < place);
        Ok(before.any(|read| {
            let past = place.saturating_sub(read.offset);
            let uses = |reached: Reached| {
                past % word == 0 && reached.uses(past / word) && !self.is_given(read.by.op, past)
            };
            self.told_by(read.by, calls).is_some_and(|size| past < size)
                || self.reached_by(read.by, calls).is_some_and(uses)
        }))
    }

    /// Whether a call gets a number. In `hash(&x, 8)` that says where `x` ends,
    /// whatever else the function does with a longer one.
    fn is_given(&self, call: OpId, number: i64) -> bool {
        let given = self.function[call].operands.iter();
        let mut numbers = given.filter_map(|one| self.function.constant(*one));
        numbers.any(|one| i64::try_from(one) == Ok(number))
    }

    /// How many bytes the argument of the function has that is stored at an
    /// address, if one is.
    fn argument_at(&self, address: ValueId) -> Option<u32> {
        let arguments = &self.conventions.arguments;
        let size = |value: ValueId| match &self.function[self.function.maker(value)?].kind {
            Kind::Pcode(Pcode::Input { varnode }) if arguments.contains(varnode) => {
                Some(varnode.size)
            }
            _ => None,
        };
        self.function.readers(address).find_map(|reader| {
            let op = &self.function[reader.op];
            let is_store = op.kind == Pcode::Store && reader.index == 0;
            is_store.then(|| size(op.operands[1])).flatten()
        })
    }

    /// Where each number starts and stops that is loaded from a stack address.
    fn loads(&self) -> Result<Vec<Span>, Stop> {
        let mut found = Vec::new();
        for Read { by, offset } in self.reads() {
            if self.function[by.op].kind == Pcode::Load {
                let size = self.function.size_of(self.function.result(by.op))?;
                found.push((offset, offset.saturating_add(i64::from(size))));
            }
        }
        Ok(found)
    }

    /// Where a loop began that goes on until its pointer is the address that
    /// is read. What is past the end of an array is the address of nothing.
    fn ended(&self, read: Read, began: &mut Beginnings) -> Result<Option<i64>, Stop> {
        let op = &self.function[read.by.op];
        let Kind::Compute(IntEqual | IntNotEqual | IntLess | IntLessEqual) = op.kind else {
            return Ok(None);
        };
        let other = at(&op.operands, usize::from(read.by.index == 0))?;
        let began = self.walked_from(other, began)?;
        Ok(began.filter(|began| *began < read.offset))
    }

    /// Where in the frame a pointer began that a loop moves on by constants. `began`
    /// keeps what is found, for the other readers.
    fn walked_from(&self, value: ValueId, began: &mut Beginnings) -> Result<Option<i64>, Stop> {
        let at = |value| self.addresses.offset(value);
        began.of(value, at, |value| came_from(self.function, value))
    }

    /// Those of the addresses that are asked for from which others are worked out, or
    /// which are handed on. No other one says by itself how far an object goes.
    fn leading_on(&self, is_asked_for: impl Fn(&i64) -> bool) -> Vec<(ValueId, i64)> {
        let asked = |(value, offset): &(ValueId, i64)| {
            is_asked_for(offset) && self.function.leads_to_others(*value)
        };
        let found = self.addresses.found.iter().copied();
        found.filter(asked).collect()
    }

    /// How many bytes from each offset on a loop fills, or an index begins past. Only
    /// the addresses that are `leading_on` tell.
    fn filled(&self, leading_on: &[(ValueId, i64)]) -> Result<FxHashMap<i64, i64>, Stop> {
        let mut found = FxHashMap::default();
        for (value, offset) in leading_on {
            let most = found.entry(*offset).or_insert(0);
            *most = filled(self.function, *value)?.max(*most);
            let is_known = |total| self.addresses.holds(total);
            *most = begun(self.function, *value, is_known)?.max(*most);
        }
        Ok(found)
    }

    /// The same, and how many bytes the calls may use or are told that there
    /// are, which an address there is given to.
    fn written(
        &self,
        leading_on: &[(ValueId, i64)],
        calls: &dyn Calls,
    ) -> Result<FxHashMap<i64, i64>, Stop> {
        let mut found = self.filled(leading_on)?;
        for read in self.reads() {
            let reached = self.reached_by(read.by, calls);
            let size = reached.map(|reached| reached.bytes.into());
            if let Some(size) = size.max(self.told_by(read.by, calls)) {
                let most = found.entry(read.offset).or_insert(0);
                *most = size.max(*most);
            }
        }
        Ok(found)
    }

    /// How many bytes a call may use from the address on that it is given. None
    /// for one that says nothing of that, and for what is no call.
    ///
    /// What a function of the program is told says that only to who calls it:
    /// it may be the most that there is at a time of something long.
    fn written_by(&self, reader: Use, calls: &dyn Calls) -> Option<i64> {
        let reached = self.reached_by(reader, calls);
        let reached = reached.map(|reached| reached.bytes.into());
        reached.or_else(|| self.told_by(reader, calls))
    }

    /// What a function of the program uses of what an address leads to that it
    /// is given.
    fn reached_by(&self, reader: Use, calls: &dyn Calls) -> Option<Reached> {
        match self.function[reader.op].kind {
            Kind::Pcode(Pcode::Call { target, .. }) => calls.reaches(target, reader.index),
            _ => None,
        }
    }

    /// How many bytes a call is told that there are from the address on that it is
    /// given. Where it is told more than one number, there is room for each.
    fn told_by(&self, reader: Use, calls: &dyn Calls) -> Option<i64> {
        let each = self.each_of(reader, calls).into_iter();
        let sizes = each.zip(&self.function[reader.op].operands);
        let sizes = sizes.filter(|(each, _)| *each > 0);
        let sizes = sizes.filter_map(|(each, size)| {
            let count = self.size_in(*size)?;
            Some(count.saturating_mul(each.into()))
        });
        sizes.max()
    }

    /// How many bytes an argument says there are, when it is a number. `-1`
    /// says that nobody knows.
    fn size_in(&self, argument: ValueId) -> Option<i64> {
        let width = self.function.size_of(argument).ok()?;
        let size = number::signed(self.function.constant(argument)?, width)?;
        (size >= 0).then_some(size)
    }

    fn steps(&self, leading_on: &[(ValueId, i64)]) -> Result<Moved, Stop> {
        let mut found = Moved::default();
        for (value, offset) in leading_on {
            let known: Steps = found.get(offset).copied();
            if let Some(steps) = both(known, steps_from(self.function, *value)?) {
                found.insert(*offset, steps);
            }
        }
        Ok(found)
    }

    /// Where the loops begin that only ever move back from there, each with by how
    /// much at a time.
    fn walked_down(&self) -> Result<Vec<(i64, i64)>, Stop> {
        let mut found = Vec::new();
        for (value, offset) in &self.addresses.found {
            let step = walked_down(self.function, *value)?;
            found.extend(step.map(|step| (*offset, step)));
        }
        Ok(found)
    }

    /// Whether zeros are stored where an address is.
    fn is_cleared(&self, reader: Use) -> bool {
        let op = &self.function[reader.op];
        op.kind == Pcode::Store
            && reader.index == 0
            && self.function.constant(op.operands[1]) == Some(Number::ZERO)
    }
}

/// A reader of a stack address that is counted from another object than the one
/// that begins there: it says where a loop over the object before it ends, or is
/// only held against others, or an index is added to it that leads into the object
/// after it.
struct End {
    read: Read,
    /// Where the loop or the object before it began, or the object after it does.
    began: i64,
}

/// What is known of the slots from one look at them to the next.
#[derive(Default)]
struct Known {
    /// Where the caller's registers and the stack guard are kept.
    saved: BTreeSet<i64>,
    /// Those, and where the arguments are that the function keeps for itself.
    kept: BTreeSet<i64>,
    /// Where each slot ends that is loaded from or stored to directly, or was.
    used: BTreeSet<i64>,
}

/// What the function does with its stack slots.
#[derive(Default)]
struct Slots {
    /// The offsets loaded from or stored to directly, with the widest access
    /// of each in bytes.
    direct: FxHashMap<i64, u32>,
    /// The offsets whose address is used some other way.
    escaped: BTreeSet<i64>,
    /// Those, the offsets where the caller's registers and the stack guard
    /// are kept and those where loops end. No object of the function's own
    /// reaches past the next of these: the compiler puts what it keeps above
    /// the locals.
    bounds: BTreeSet<i64>,
    /// The parts of the frame that others can reach, in order.
    memory: Vec<Span>,
    known: Known,
    /// How far the loops go that begin at an offset.
    walked: FxHashMap<i64, i64>,
    began: Beginnings,
    ends: Vec<End>,
    /// How many bytes an address is.
    word: i64,
    /// What the address of a long array is divided by, or one.
    boundary: i64,
}

impl Slots {
    /// No slots yet, but for what an earlier look at them found.
    fn new(conventions: &Conventions, known: Known) -> Self {
        let called = conventions.extra_pop == CALLED && conventions.pointer.size == 8;
        Self {
            known,
            word: i64::from(conventions.pointer.size),
            boundary: if called { BOUNDARY } else { 1 },
            ..Self::default()
        }
    }

    fn of(look: &Look<'_>, known: Known, calls: &dyn Calls) -> Result<Self, Stop> {
        let mut slots = Self::new(look.conventions, known);
        let mut taken = Vec::new();
        for read in look.reads() {
            if !slots.sees(look, read)? {
                taken.push(read);
            }
        }
        if taken.is_empty() {
            // Nobody gets an address, so there is nothing that could be an object.
            return Ok(slots);
        }
        let [saved, arguments] = look.kept(calls)?;
        slots.known.kept.extend(saved.iter().chain(&arguments));
        slots.known.saved.extend(saved);
        let used = slots.direct.iter();
        let used = used.map(|(start, size)| start.saturating_add(i64::from(*size)));
        slots.known.used.extend(used);
        slots.escape(look, taken)?;
        let bounds = slots.escaped.union(&slots.known.kept);
        slots.bounds = bounds.chain(slots.walked.values()).copied().collect();
        slots.memory = slots.reached();
        Ok(slots)
    }

    /// Whether a reader of a stack address takes that for no purpose of its
    /// own: it loads from there or stores to it, asks whether a loop is there
    /// yet, or makes another stack address of it.
    fn sees(&mut self, look: &Look<'_>, read: Read) -> Result<bool, Stop> {
        if let Some(size) = direct_access(look.function, read.by)? {
            let widest = self.direct.entry(read.offset).or_insert(0);
            *widest = size.max(*widest);
        } else if let Some(began) = look.ended(read, &mut self.began)? {
            let far = self.walked.entry(began).or_insert(read.offset);
            *far = read.offset.max(*far);
            self.ends.push(End { read, began });
        } else {
            return Ok(look.addresses.is_made_by(look.function, read.by.op));
        }
        Ok(true)
    }

    /// Where the objects are whose addresses are `taken`, and the readers of
    /// the address one byte before one: `p = line - 1`. It is of that object
    /// and not of the one it lies in.
    fn escape(&mut self, look: &Look<'_>, taken: Vec<Read>) -> Result<(), Stop> {
        let taken = self.indexed_ahead(look, taken)?;
        let taken = self.without_ends(look, taken)?;
        self.escaped.extend(taken.iter().map(|read| read.offset));
        let numbers = look.loads()?;
        let offsets = self.escaped.iter().copied();
        let is_before = |at: &i64| self.is_right_before_one(*at, &numbers);
        let before: BTreeSet<i64> = offsets.filter(is_before).collect();
        self.escaped.retain(|at| !before.contains(at));
        for read in taken {
            if before.contains(&read.offset) {
                let began = read.offset + 1;
                self.ends.push(End { read, began });
            }
        }
        Ok(())
    }

    /// Those of the readers of addresses that don't write the end of an object by
    /// how long it is. What does so is counted from where that begins.
    fn indexed_ahead(&mut self, look: &Look<'_>, taken: Vec<Read>) -> Result<Vec<Read>, Stop> {
        let (mut ahead, mut others) = (Vec::new(), Vec::with_capacity(taken.len()));
        for read in taken {
            match look.begins_after(read)? {
                Some(began) => ahead.push(End { read, began }),
                None => others.push(read),
            }
        }
        let used: BTreeSet<i64> = others.iter().map(|read| read.offset).collect();
        let is_used = |at: &i64| used.contains(at) || self.direct.contains_key(at);
        for end in ahead {
            if used.contains(&end.began) && !is_used(&end.read.offset) {
                self.ends.push(end);
            } else {
                others.push(end.read);
            }
        }
        Ok(others)
    }

    /// Those of the readers of addresses where an object begins. None does where
    /// something is kept for the caller, and none at an address that is only held
    /// against others. That is of the object before: where it ends, or in the
    /// middle of it. So that goes on from there as far as it may.
    fn without_ends(&mut self, look: &Look<'_>, taken: Vec<Read>) -> Result<Vec<Read>, Stop> {
        let mut places = BTreeMap::<i64, Vec<Read>>::new();
        for read in taken {
            places.entry(read.offset).or_default().push(read);
        }
        let stops = self.known.kept.iter().chain(self.walked.values());
        let stops = stops.copied().collect();
        let (mut others, mut before) = (Vec::new(), None);
        for (offset, reads) in places {
            let began = before.filter(|began| next_of(&stops, *began) >= offset);
            let is_none = self.known.saved.contains(&offset)
                || look.is_held_against(&reads, &mut self.began)?;
            let Some(began) = began.filter(|_| is_none) else {
                before = Some(offset);
                others.extend(reads);
                continue;
            };
            let ends = reads.into_iter().map(|read| End { read, began });
            self.ends.extend(ends);
        }
        Ok(others)
    }

    /// Whether an object begins right after an address, and that lies in a
    /// number, which is read whole.
    fn is_right_before_one(&self, at: i64, numbers: &[Span]) -> bool {
        let next = at.checked_add(1);
        next.is_some_and(|next| self.escaped.contains(&next))
            && !self.direct.contains_key(&at)
            && numbers
                .iter()
                .any(|(start, stop)| *start < at && at < *stop)
    }

    /// Where the object whose address escaped at `offset` may extend to.
    fn reach(&self, offset: i64) -> i64 {
        next_of(&self.bounds, offset)
    }

    /// Where the objects are whose addresses escaped, each as far as it may
    /// reach. What is loaded or stored across a border of one is a part of it,
    /// and so is all that shares a byte with that.
    fn reached(&self) -> Vec<Span> {
        let escaped = self.escaped.iter();
        let escaped = escaped.map(|start| (*start, self.reach(*start)));
        let direct = self.direct.iter();
        let direct = direct.map(|(start, size)| (*start, start.saturating_add(i64::from(*size))));
        let spans = escaped.chain(direct);
        let mut spans: Vec<Span> = spans.filter(|(start, stop)| start < stop).collect();
        spans.sort_unstable();
        let mut spans = as_one(spans);
        spans.retain(|(start, stop)| self.escaped.range(start..stop).next().is_some());
        spans
    }

    /// Whether some of `size` bytes at `offset` are in memory.
    fn in_memory(&self, offset: i64, size: u32) -> bool {
        let stop = offset.saturating_add(i64::from(size));
        let next = self.memory.partition_point(|(_, end)| *end <= offset);
        let next = self.memory.get(next);
        next.is_some_and(|(start, _)| *start < stop)
    }

    /// Where zeros end that are stored in what is left in memory.
    fn cleared(&self, look: &Look<'_>) -> BTreeSet<i64> {
        let mut found = BTreeSet::new();
        for read in look.reads().filter(|read| look.is_cleared(read.by)) {
            let size = self.direct.get(&read.offset).copied().unwrap_or(0);
            if self.in_memory(read.offset, size) {
                found.insert(read.offset.saturating_add(i64::from(size)));
            }
        }
        found
    }

    /// Where a loop fills memory from right after such zeros. It goes on with
    /// clearing the rest of one array.
    fn cleared_on(
        &self,
        look: &Look<'_>,
        leading_on: &[(ValueId, i64)],
    ) -> Result<BTreeSet<i64>, Stop> {
        let cleared = self.cleared(look);
        let mut found = BTreeSet::new();
        for (value, offset) in leading_on {
            if cleared.contains(offset) && filled(look.function, *value)? > 0 {
                found.insert(*offset);
            }
        }
        Ok(found)
    }

    /// Where what starts is only read through its address. Somebody wrote it
    /// who was given the address of what is before it.
    fn read_on(&self, look: &Look<'_>) -> BTreeSet<i64> {
        let stores = look
            .reads()
            .filter(|read| look.function[read.by.op].kind == Pcode::Store);
        let stored: BTreeSet<i64> = stores.map(|read| read.offset).collect();
        let is_stored_to = |start: i64| stored.range(start..self.reach(start)).next().is_some();
        let starts = self.escaped.iter().copied();
        let mut found: BTreeSet<i64> = starts.filter(|start| !is_stored_to(*start)).collect();
        for (value, offset) in &look.addresses.found {
            if found.contains(offset) && !look.function.is_only_read(*value) {
                found.remove(offset);
            }
        }
        found
    }

    /// The objects left in memory, once the function is looked through for
    /// what it says of them.
    fn frame(&self, look: &Look<'_>, calls: &mut dyn Calls) -> Result<Vec<(i64, i64)>, Stop> {
        if self.escaped.is_empty() {
            return Ok(Vec::new());
        }
        let leading_on = look.leading_on(|offset| self.escaped.contains(offset));
        let mut goes_on = self.cleared_on(look, &leading_on)?;
        goes_on.append(&mut self.read_on(look));
        let objects = self.objects(&Signs {
            written: look.written(&leading_on, calls)?,
            goes_on,
            steps: look.steps(&leading_on)?,
        });
        let walked_down = look.walked_down()?;
        let mut spans = Vec::with_capacity(objects.len());
        for (start, size) in objects {
            let stop = start.saturating_add(size);
            // There is room in it for no more than one step of a loop that goes back
            // from there, or from where it ends and no other begins.
            let is_short = |(begun, step): &(i64, i64)| {
                let room = begun.saturating_sub(start);
                let size = size + i64::from(!self.escaped.contains(begun));
                (0..size).contains(&room) && room <= *step
            };
            if walked_down.iter().any(is_short) {
                spans.push((self.room_before(start, calls)?, stop));
            } else {
                spans.push((start, stop));
            }
        }
        Ok(as_objects(spans))
    }

    /// From where on there is room for an object that a loop fills from its
    /// end: nothing else says where `text` begins in `p = text + 80`.
    fn room_before(&self, end: i64, calls: &mut dyn Calls) -> Result<i64, Stop> {
        match self.known.used.range(..=end).next_back() {
            Some(used) => Ok(*used),
            None => Ok(calls.depth()?.min(end)),
        }
    }

    /// The objects left in memory, in order, each as where it starts and how
    /// many bytes it is: the slots whose address escaped, as far as each may
    /// reach, and those loaded from or stored to that lie within such an
    /// object. Where two overlap they are one.
    fn objects(&self, signs: &Signs) -> Vec<(i64, i64)> {
        let starts = self.escaped.iter().copied();
        let mut spans: Vec<Span> = starts
            .map(|start| (start, self.stop_of(start, signs)))
            .collect();
        self.join(&mut spans, signs);
        for (offset, size) in &self.direct {
            if self.in_memory(*offset, *size) {
                spans.push((*offset, offset.saturating_add(i64::from(*size))));
            }
        }
        as_objects(spans)
    }

    /// Where the object stops that an address used at `start` is of. What a
    /// call or a loop may write is of one object, as far as to what is kept
    /// for the caller.
    fn stop_of(&self, start: i64, signs: &Signs) -> i64 {
        let written = signs.written.get(&start).copied().unwrap_or(0);
        let walked = self.walked.get(&start).copied().unwrap_or(start);
        let far = start.saturating_add(written).max(walked);
        let far = far.min(next_of(&self.known.kept, start));
        self.reach(start).max(far).max(start.saturating_add(1))
    }

    /// Have those of the spans that are parts of one object reach into each
    /// other.
    fn join(&self, spans: &mut [Span], signs: &Signs) {
        let stops: FxHashMap<i64, i64> = spans.iter().copied().collect();
        let ends: BTreeSet<i64> = stops.values().copied().collect();
        let slots = self;
        let parts = Parts {
            slots,
            signs,
            stops,
        };
        // Where each inside of an object that was found stops. What comes
        // before one is of the same object, and as long as it.
        let mut within = FxHashMap::default();
        for (start, stop) in spans.iter_mut().rev() {
            *stop = within.get(stop).copied().unwrap_or(*stop);
            *stop = parts.stop_of((*start, *stop));
            if ends.contains(start) && parts.is_inside((*start, *stop)) {
                within.insert(*start, *stop);
                *start -= 1;
            }
        }
    }
}

/// Have what loads the address that the function returns to ask for that by
/// name: it lies in the frame of nobody. Where the function writes there, it
/// may be another one later.
fn name_return_address(
    function: &mut Function,
    conventions: &Conventions,
    addresses: &Addresses,
) -> Result<(), Stop> {
    let size = conventions.pointer.size;
    if conventions.extra_pop != i64::from(size) {
        return Ok(());
    }
    let reads = addresses.reads(function).filter(|read| read.offset == 0);
    let mut loads = Vec::new();
    for Read { by, .. } in reads {
        match direct_access(function, by)? {
            Some(_) if function[by.op].kind == Pcode::Store => return Ok(()),
            Some(width) if width == size => loads.push(by.op),
            _ => {}
        }
    }
    for load in loads {
        let userop = "return_address".into();
        function.becomes(load, Pcode::CallOther { userop }.into());
        function.set_operands(load, &[]);
    }
    Ok(())
}

/// The first of `offsets` after `offset`, or where the frame's own part of the
/// stack ends. Never before `offset`, however far away that is.
fn next_of(offsets: &BTreeSet<i64>, offset: i64) -> i64 {
    let later = offsets.range((Excluded(offset), Unbounded)).next();
    let end = if offset < 0 { 0 } else { FAR.max(offset) };
    later.copied().unwrap_or(end)
}

/// A variable in the frame: a slot, and all others that it shares bytes with or that
/// share some with one of those.
struct Variable {
    /// The first of them.
    slot: Place,
    /// Where the last byte of them all ends.
    stop: u128,
    /// Whether any is loaded from.
    is_loaded: bool,
    /// Whether any has other bytes than the first.
    has_parts: bool,
}

impl Variable {
    /// Whether it needs a value. What is stored in a part of it is put together with
    /// the rest of it, which reads that.
    fn is_needed(&self) -> bool {
        self.is_loaded || self.has_parts
    }
}

/// The variables that these loads and stores are of, in order.
fn variables_of(function: &Function, mut found: Vec<(OpId, Place)>) -> Vec<Variable> {
    found.sort_unstable_by_key(|(_, slot)| (slot.offset, slot.size));
    let mut variables: Vec<Variable> = Vec::new();
    for (op, slot) in found {
        let (stop, is_loaded) = (slot.end(), function[op].kind == Pcode::Load);
        match variables.last_mut() {
            Some(last) if u128::from(slot.offset) < last.stop => {
                last.stop = stop.max(last.stop);
                last.is_loaded |= is_loaded;
                last.has_parts |= slot != last.slot;
            }
            _ => variables.push(Variable {
                slot,
                stop,
                is_loaded,
                has_parts: false,
            }),
        }
    }
    variables
}

/// The objects that spans are, in order, each as where it starts and how many
/// bytes it is. Where two overlap they are one.
fn as_objects(mut spans: Vec<Span>) -> Vec<(i64, i64)> {
    spans.sort_unstable();
    // One at the last of all addresses is still one byte.
    let sized = |(start, stop): Span| (start, stop.saturating_sub(start).max(1));
    as_one(spans).into_iter().map(sized).collect()
}

/// Spans in their order, those that overlap made one.
fn as_one(spans: Vec<Span>) -> Vec<Span> {
    let mut joined: Vec<Span> = Vec::with_capacity(spans.len());
    for (start, stop) in spans {
        match joined.last_mut() {
            Some((_, last)) if start < *last => *last = stop.max(*last),
            _ => joined.push((start, stop)),
        }
    }
    joined
}

/// What the function says of how far an object goes.
#[derive(Default)]
struct Signs {
    /// How many bytes calls and loops may write from each offset on.
    written: FxHashMap<i64, i64>,
    /// Where what starts is known to go on with the object before it.
    goes_on: BTreeSet<i64>,
    steps: Moved,
}

/// What tells that spans are parts of one object.
struct Parts<'s> {
    slots: &'s Slots,
    signs: &'s Signs,
    /// Where each span stops by itself.
    stops: FxHashMap<i64, i64>,
}

impl Parts<'_> {
    /// Where a span stops that an index may be added to the start of. It is
    /// two steps of that long at the least then, and goes on to where an array
    /// can begin.
    fn stop_of(&self, (start, mut stop): Span) -> i64 {
        let Some((_, step)) = self.signs.steps.get(&start) else {
            return stop;
        };
        while let Some(next) = self.stops.get(&stop) {
            let short = stop.saturating_sub(start) < step.saturating_mul(2);
            if stop % self.slots.word == 0 && !short {
                break;
            }
            stop = *next;
        }
        stop
    }

    /// Whether a span is the inside of the object before it.
    fn is_inside(&self, span: Span) -> bool {
        let (start, stop) = span;
        let long = stop.saturating_sub(start) >= ARRAY;
        let part = long && start % self.slots.word != 0;
        part || self.is_inside_of_array(span) || self.signs.goes_on.contains(&start)
    }

    /// The same of one that an index is added to the start of: that is counted
    /// back from, or it is a long array where none begins.
    fn is_inside_of_array(&self, (start, stop): Span) -> bool {
        let Some((least, _)) = self.signs.steps.get(&start) else {
            return false;
        };
        let boundary = self.slots.boundary;
        let beside = start.wrapping_add(CALLED) % boundary != 0;
        *least < 0 || (beside && stop.saturating_sub(start) >= 2 * boundary)
    }
}

/// An object of the frame, and the value that is its address.
struct Object {
    start: i64,
    size: i64,
    address: ValueId,
}

impl Object {
    fn holds(&self, offset: i64) -> bool {
        self.start <= offset && offset < self.start.saturating_add(self.size)
    }
}

/// A function that gets names for what is in its stack frame.
struct Naming<'f> {
    function: &'f mut Function,
    addresses: &'f Addresses,
}

impl Naming<'_> {
    /// Slots nothing else can reach become variables: a load from one becomes a
    /// read of its place in the frame, and a store to one a write of it. What is
    /// stored in one that nobody loads from is for nobody, and goes. Gives the
    /// variables that are left.
    fn name_variables(&mut self, slots: &Slots) -> Result<Vec<Variable>, Stop> {
        let mut found = Vec::new();
        for read in self.addresses.reads(self.function) {
            if let Some(place) = self.variable_at(read, slots)? {
                found.push((read.by.op, place));
            }
        }
        let mut variables = variables_of(self.function, found.clone());
        for (op, place) in found {
            let at = variables.partition_point(|one| one.stop <= place.offset.into());
            if variables[at].is_needed() {
                self.name_variable(op, place)?;
            } else {
                self.function.erase_op(op, true)?;
            }
        }
        variables.retain(Variable::is_needed);
        Ok(variables)
    }

    /// What a load or a store reads or writes, where nothing else can reach
    /// that.
    fn variable_at(&self, read: Read, slots: &Slots) -> Result<Option<Place>, Stop> {
        let size = direct_access(self.function, read.by)?;
        let size = size.filter(|size| !slots.in_memory(read.offset, *size));
        Ok(size.map(|size| Place::stack(read.offset, size)))
    }

    fn name_variable(&mut self, op: OpId, place: Place) -> Result<(), Stop> {
        let function = &mut *self.function;
        if function[op].kind != Pcode::Load {
            let write = write_of(function, place, function[op].operands[1]);
            function.insert_before(write, op)?;
            return function.erase_op(op, true);
        }
        // The read makes a value of the type the load made.
        let ty = function[function.result(op)].ty;
        let read = function.make(Pcode::Read { varnode: place }, &[], ty);
        let value = function.result(read);
        let mut before = Before { function, op };
        before.put(read)?;
        before.replace(value)
    }

    /// What is left in memory gets a name, which every stack address into the
    /// object is then made from, and where a loop over it ends.
    fn name_objects(&mut self, slots: &Slots, frame: &[(i64, i64)]) -> Result<(), Stop> {
        // There has to be something to put the names before, were it no name.
        self.first_op()?;
        let mut named = Vec::with_capacity(frame.len());
        for (start, size) in frame {
            named.push(self.name_object(*start, *size)?);
        }
        // An address that is counted from one object may lie in another.
        for object in &named {
            for end in slots.ends.iter().filter(|end| object.holds(end.began)) {
                self.count_from(object, end)?;
            }
        }
        named.iter().try_for_each(|object| self.name_inside(object))
    }

    /// What everything else comes after.
    fn first_op(&self) -> Result<OpId, Stop> {
        let entry = self.function.entry();
        let entry = entry.ok_or(Stop::NotRepeated("a function of no blocks"))?;
        let first = self.function[entry].first_op;
        first.ok_or(Stop::NotRepeated("the first block holds nothing"))
    }

    /// A `high.var` for an object, put before everything else.
    fn name_object(&mut self, offset: i64, size: i64) -> Result<Object, Stop> {
        // An object's address is as wide as the stack addresses are.
        let address = self.addresses.found.first();
        let (address, _) =
            address.ok_or(Stop::Malformed("an object in a frame with no address"))?;
        let ty = self.function[*address].ty;
        let made = self.function.make(High::Var { offset, size }, &[], ty);
        self.function.insert_before(made, self.first_op()?)?;
        Ok(Object {
            start: offset,
            size,
            address: self.function.result(made),
        })
    }

    /// Make what reads the address where a loop over an object ends count that
    /// from the object.
    fn count_from(&mut self, object: &Object, end: &End) -> Result<(), Stop> {
        let Use { op, index, .. } = end.read.by;
        let past = self.function[op].operands[index as usize];
        let is_there = self.function.is_in_a_block(op);
        if is_there {
            let new = self.inside(object, end.read.offset, past)?;
            self.function.set_operand(op, index as usize, new);
        } else if self.function.is_read(past) {
            // It kept the address in a slot, and that is a variable now: what
            // loaded the address from there reads it itself.
            let new = self.inside(object, end.read.offset, past)?;
            let addresses = self.addresses;
            self.function
                .replace_uses_with_if(past, new, |function, reader| {
                    !addresses.is_made_by(function, reader.op)
                });
        }
        Ok(())
    }

    /// The address at `offset`, which is in an object or right before it,
    /// worked out from that where `value`, which it takes the place of, was.
    fn inside(&mut self, object: &Object, offset: i64, value: ValueId) -> Result<ValueId, Stop> {
        let step = offset.wrapping_sub(object.start);
        moved_on(&mut before(self.function, value)?, (object.address, step))
    }

    /// Work every stack address into an object out from its name.
    fn name_inside(&mut self, object: &Object) -> Result<(), Stop> {
        // Which addresses are read is asked before any of them is replaced.
        let is_named = |(value, offset): &&(ValueId, i64)| {
            *offset == object.start || (object.holds(*offset) && self.function.is_read(*value))
        };
        let found = self.addresses.found.iter().filter(is_named);
        for (value, offset) in found.copied().collect::<Vec<_>>() {
            let address = if offset == object.start {
                object.address
            } else {
                self.inside(object, offset, value)?
            };
            self.function.replace_all_uses_with(value, address);
        }
        Ok(())
    }
}

/// What the function does with its slots, those nothing else can reach made
/// variables. `known` is what an earlier look at them found.
fn with_variables(
    function: &mut Function,
    conventions: &Conventions,
    calls: &dyn Calls,
    (addresses, known): (&Addresses, Known),
) -> Result<Slots, Stop> {
    let look = Look {
        function,
        conventions,
        addresses,
    };
    let slots = Slots::of(&look, known, calls)?;
    let mut naming = Naming {
        function,
        addresses,
    };
    let variables = naming.name_variables(&slots)?;
    let places = if variables.iter().any(|one| one.has_parts) {
        cover(function, Variables::stack(conventions))?
    } else {
        variables.iter().map(|one| one.slot).collect()
    };
    if !places.is_empty() {
        promote(function, conventions, &places)?;
    }
    Ok(slots)
}

/// Whether a register carries nothing as a function is entered: it is for
/// results, and no argument comes in it.
fn is_empty_on_entry(register: Place, conventions: &Conventions) -> bool {
    let mut arguments = conventions.arguments.iter();
    conventions.results.contains(&register) && !arguments.any(|one| one.overlaps(register))
}

/// Take out what stores such a register in the frame. It keeps nothing:
/// `push rax` is a short way to make room for a variable.
fn forget_empty_stores(function: &mut Function, conventions: &Conventions) -> Result<(), Stop> {
    let mut stores = Vec::new();
    for (op, place) in function.inputs() {
        if is_empty_on_entry(place, conventions) {
            let readers = function.readers(function.result(op));
            let is_store =
                |reader: &Use| reader.index == 1 && function[reader.op].kind == Pcode::Store;
            stores.extend(readers.filter(is_store).map(|reader| reader.op));
        }
    }
    for store in stores {
        let (base, _) = apart(function, at(&function[store].operands, 0)?)?;
        let varnode = conventions.pointer;
        let maker = function.maker(base);
        if maker.is_some_and(|maker| function[maker].kind == Pcode::Input { varnode }) {
            function.erase_op(store, true)?;
        }
    }
    Ok(())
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
    forget_empty_stores(function, conventions)?;
    let mut addresses = stack_addresses(function, conventions)?;
    name_return_address(function, conventions, &addresses)?;
    if addresses.are_in_longer_sums(function) && gather_constants(function, conventions)? {
        simplify(function)?;
        addresses = stack_addresses(function, conventions)?;
    }
    let known = Known::default();
    let mut slots = with_variables(function, conventions, calls, (&addresses, known))?;
    // An address may have been kept in such a slot before the last was added
    // to it.
    if addresses.are_in_longer_sums(function) && gather_constants(function, conventions)? {
        simplify(function)?;
        addresses = stack_addresses(function, conventions)?;
        let known = slots.known;
        slots = with_variables(function, conventions, calls, (&addresses, known))?;
    }
    let look = Look {
        function,
        conventions,
        addresses: &addresses,
    };
    let frame = slots.frame(&look, calls)?;
    let mut naming = Naming {
        function,
        addresses: &addresses,
    };
    naming.name_objects(&slots, &frame)?;
    Ok(frame)
}

mod began;
mod borders;
#[cfg(test)]
mod chances;
pub(crate) mod reaches;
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
    fn slots_at(escaped: &[i64], bounds: &[i64], boundary: i64) -> Slots {
        let mut slots = Slots {
            escaped: escaped.iter().copied().collect(),
            bounds: bounds.iter().copied().collect(),
            word: 8,
            boundary,
            ..Slots::default()
        };
        slots.memory = slots.reached();
        slots
    }

    /// Signs that say by how much addresses are moved on, and no more.
    fn moved(steps: &[(i64, (i64, i64))]) -> Signs {
        Signs {
            steps: steps.iter().copied().collect(),
            ..Signs::default()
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
        let mut addresses = Addresses::default();
        let (first, second) = (ValueId::new(4), ValueId::new(2));
        addresses.set(first, 0);
        addresses.set(second, -8);
        addresses.set(first, 16);
        assert_eq!(addresses.found, [(first, 16), (second, -8)]);
    }

    fn is_kept(function: &Function, value: ValueId) -> bool {
        let conventions = &conventions();
        let entered = Entered {
            function,
            conventions,
        };
        entered.is_kept(value)
    }

    #[test]
    fn the_address_a_function_returns_to_is_asked_for_by_name() {
        let asks = |extra_pop: i64, (at, width): (i64, usize), is_stored: bool| {
            let (mut build, block, pointer) = entered();
            let address = slot(&mut build, block, pointer, at);
            let loaded = build.op(block, Pcode::Load, &[address], width);
            if is_stored {
                store(&mut build, block, address, loaded);
            }
            ret(&mut build, block, &[loaded]);
            let mut function = build.done();
            let conventions = Conventions {
                extra_pop,
                ..conventions()
            };
            recovered(&mut function, &conventions).unwrap();
            text(&function).concat().contains("return_address")
        };
        assert!(asks(8, (0, QUAD), false));
        assert!(!asks(8, (8, QUAD), false));
        // Only a part of it is loaded, or it is written over.
        assert!(!asks(8, (0, HALF), false));
        assert!(!asks(8, (0, QUAD), true));
        // The processor keeps it in a register.
        assert!(!asks(0, (0, QUAD), false));
    }

    #[test]
    fn what_is_kept_for_the_caller_is_a_register_as_it_was() {
        let (mut build, block, pointer) = entered();
        let kept = input(&mut build, block, register(16, 8));
        let elsewhere = Place {
            space: 3,
            ..register(16, 8)
        };
        let in_memory = input(&mut build, block, elsewhere);
        ret(&mut build, block, &[]);
        let function = build.done();
        assert!(is_kept(&function, kept));
        // The stack pointer is no register kept for the caller, and neither
        // is what was in memory.
        assert!(!is_kept(&function, pointer));
        assert!(!is_kept(&function, in_memory));
    }

    #[test]
    fn the_guard_is_loaded_from_a_register_as_it_was_plus_something() {
        let (mut build, block, pointer) = entered();
        let left = input(&mut build, block, register(16, 8));
        let eight = build.constant(block, 8, QUAD);
        let through = build.op(block, IntAdd, &[left, eight], QUAD);
        let swapped = build.op(block, IntAdd, &[eight, left], QUAD);
        // What another slot of the frame holds is not the guard.
        let another = slot(&mut build, block, pointer, -8);
        let loaded = [through, swapped, eight, another]
            .map(|address| build.op(block, Pcode::Load, &[address], QUAD));
        ret(&mut build, block, &[]);
        let function = build.done();
        assert!(is_kept(&function, loaded[0]));
        assert!(!loaded[1..].iter().any(|value| is_kept(&function, *value)));
        assert!(!is_kept(&function, through));
    }

    #[test]
    fn a_field_of_what_an_argument_points_to_is_no_guard() {
        let is_guard = |base: u64| {
            let (mut build, block, _) = entered();
            let base = input(&mut build, block, register(base, 8));
            let step = build.constant(block, 40, QUAD);
            let address = build.op(block, IntAdd, &[base, step], QUAD);
            let loaded = build.op(block, Pcode::Load, &[address], QUAD);
            ret(&mut build, block, &[]);
            is_kept(&build.done(), loaded)
        };
        let argument = conventions().arguments[1].offset;
        assert!(is_guard(72) && !is_guard(argument));
    }

    #[test]
    fn a_register_that_carries_nothing_is_not_kept_in_the_frame() {
        let stores = |stored: Place, outside: bool| {
            let (mut build, block, pointer) = entered();
            let value = input(&mut build, block, stored);
            let other = input(&mut build, block, register(16, 8));
            let down = slot(&mut build, block, pointer, -8);
            store(&mut build, block, if outside { other } else { down }, value);
            // Somebody else is given the address, so the store would stay.
            build.append(block, NewOp::reading(High::call("f".into()), &[down]));
            ret(&mut build, block, &[]);
            let mut function = build.done();
            let conventions = Conventions {
                results: vec![register(0, 8), register(48, 8)],
                ..conventions()
            };
            recovered(&mut function, &conventions).unwrap();
            let mut ops = function.every_op();
            ops.any(|op| function[op].kind == Pcode::Store)
        };
        assert!(!stores(register(48, 8), false));
        // Memory that others see, an argument, and one kept for the caller.
        assert!(stores(register(48, 8), true));
        assert!(stores(register(0, 8), false) && stores(register(16, 8), false));
    }

    #[test]
    fn an_object_reaches_to_the_next_slot_that_bounds_it_or_to_the_end() {
        let slots = |escaped: &[i64], bounds: &[i64]| slots_at(escaped, bounds, 1);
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
        let signs = moved(&[(-88, (1, 54)), (-60, (-1, 1)), (-20, (1, 1))]);
        let objects =
            |escaped: &[i64], bounds: &[i64]| slots_at(escaped, bounds, 1).objects(&signs);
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
            slots.objects(&moved(&[(-88, (step, step))]))
        };
        assert_eq!(rows(24), [(-88, 48), (-40, 40)]);
        assert_eq!(rows(25), [(-88, 88)]);
        assert_eq!(rows(4), [(-88, 8), (-80, 40), (-40, 40)]);
    }

    #[test]
    fn a_long_array_begins_at_a_boundary_of_the_calling_convention() {
        let steps = moved(&[(-88, (4, 4)), (-80, (4, 4)), (-32, (4, 4))]);
        let objects = |escaped: &[i64], bounds: &[i64], signs| {
            slots_at(escaped, bounds, BOUNDARY).objects(signs)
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
        let unmoved = objects(&long[..2], &long, &Signs::default());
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
        // What is kept for the caller is in no object, and -1 says nothing.
        assert_eq!(objects(u64::MAX >> 1, false, WRITER), whole);
        assert_eq!(objects(u64::MAX, false, WRITER), apart);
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
    fn an_argument_that_is_stored_and_never_loaded_is_in_the_object_before_it() {
        let objects = |came_in: u64, loaded: Option<(i64, usize)>| {
            let (mut build, block, pointer) = entered();
            let buffer = slot(&mut build, block, pointer, -32);
            let next = slot(&mut build, block, pointer, -24);
            let given = input(&mut build, block, register(came_in, 8));
            store(&mut build, block, next, given);
            build.op(block, IntAdd, &[buffer, given], QUAD);
            if let Some((at, width)) = loaded {
                let from = slot(&mut build, block, pointer, at);
                build.op(block, Pcode::Load, &[from], width);
            }
            ret(&mut build, block, &[]);
            recovered(&mut build.done(), &conventions()).unwrap()
        };
        assert_eq!(objects(8, None), [(-32, 32)]);
        assert_eq!(objects(8, Some((-24, QUAD))), [(-32, 8)]);
        // Only its upper half is loaded, or only what lies beside it.
        assert_eq!(objects(8, Some((-20, HALF))), [(-32, 8)]);
        assert_eq!(objects(8, Some((-28, HALF))), [(-32, 32)]);
        assert_eq!(objects(8, Some((-16, QUAD))), [(-32, 32)]);
        // What another register held is kept for the caller.
        assert_eq!(objects(16, None), [(-32, 8)]);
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

    #[test]
    fn what_is_loaded_across_the_border_of_an_object_is_in_memory() {
        let (mut build, block, pointer) = entered();
        let first = slot(&mut build, block, pointer, -16);
        let second = slot(&mut build, block, pointer, -12);
        // `struct { int a, b; } both; both.a = 7; f(&both.b); return both;`
        let seven = build.constant(block, 7, HALF);
        store(&mut build, block, first, seven);
        build.append(block, NewOp::reading(High::call("f".into()), &[second]));
        let both = build.op(block, Pcode::Load, &[first], QUAD);
        ret(&mut build, block, &[both]);
        let mut function = build.done();
        assert_eq!(
            recovered(&mut function, &conventions()),
            Ok(vec![(-16, 16)])
        );
        let mut ops = function.every_op();
        assert!(ops.any(|op| function[op].kind == Pcode::Store));

        // What shares a byte with that is of the object as well.
        let mut slots = slots_at(&[-16], &[], 1);
        slots.direct = [(-20, 8), (-24, 8), (-40, 8)].into_iter().collect();
        slots.memory = slots.reached();
        assert!(slots.in_memory(-24, 1) && !slots.in_memory(-32, 8));
        assert!(!slots.in_memory(-40, 8));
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
    fn an_address_stored_at_itself_is_of_an_object_of_that_size() {
        // The second one lies past where any may reach.
        for offset in [FAR, FAR + 8] {
            let (mut build, block, pointer) = entered();
            let far = slot(&mut build, block, pointer, offset);
            let stored = store(&mut build, block, far, far);
            ret(&mut build, block, &[]);
            let mut function = build.done();
            // The store reads the address to store to after the one it stores.
            function.set_operand(stored, 0, far);
            let frame = recovered(&mut function, &conventions());
            assert_eq!(frame, Ok(vec![(offset, 8)]));
        }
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

    /// A block that is handed the address of the last digit or of the one before
    /// it, and a call that gets the address `digits` begins at, where one is
    /// given.
    fn meeting(digits: Option<i64>) -> (Build, BlockId) {
        let (mut build, block, pointer) = entered();
        let [end, before] = [-40, -41].map(|at| slot(&mut build, block, pointer, at));
        if let Some(digits) = digits {
            let digits = slot(&mut build, block, pointer, digits);
            build.append(block, NewOp::reading(High::call("f".into()), &[digits]));
        }
        // How wide the test is matters to nobody here.
        let test = build.constant(block, 1, HALF);
        let meet = build.block(&[QUAD]);
        build.split(block, test, (meet, &[end]), (meet, &[before]));
        (build, meet)
    }

    #[test]
    fn a_loop_moves_back_from_where_two_addresses_meet() {
        // `p = digits + 9; if (n == 0) *--p = '0'; while (n) *--p = ...;`
        let objects = |step: i64, digits: Option<i64>| {
            let (mut build, meet) = meeting(digits);
            let begun = build.argument(meet, 0);
            let (head, next) = moving(&mut build, meet, begun, step);
            build.branch(head, head, &[next]);
            recovered(&mut build.done(), &conventions()).unwrap()
        };
        let room = [(DEPTH, -DEPTH)];
        assert_eq!(objects(-1, None), room);
        assert_eq!(objects(1, None), [(-41, 41)]);
        // Where `digits` begins leaves room for one step, or for more.
        assert_eq!(objects(-1, Some(-42)), room);
        assert_eq!(objects(-1, Some(-43)), [(-43, 43)]);
        assert_eq!(objects(-8, Some(-49)), room);
        assert_eq!(objects(-8, Some(-50)), [(-50, 50)]);
    }

    #[test]
    fn a_loop_moves_back_over_the_object_it_begins_in_or_right_after() {
        let objects = |is_kept: bool| {
            let (mut build, block, pointer) = entered();
            let [known, end] = [-80, -40].map(|at| slot(&mut build, block, pointer, at));
            build.append(block, NewOp::reading(High::call("f".into()), &[known]));
            if is_kept {
                let left = input(&mut build, block, register(16, 8));
                let place = slot(&mut build, block, pointer, -48);
                store(&mut build, block, place, left);
            }
            let (head, next) = moving(&mut build, block, end, -64);
            build.branch(head, head, &[next]);
            recovered(&mut build.done(), &conventions()).unwrap()
        };
        // What the call gets is a part of what the loop goes over.
        assert_eq!(objects(false), [(DEPTH, -DEPTH)]);
        // A register of the caller lies between the two.
        assert_eq!(objects(true), [(-80, 32), (-40, 40)]);
    }

    /// Half a register of the caller is kept 44 bytes down, and a number lies across where
    /// that begins.
    fn keep_half(build: &mut Build, block: BlockId, pointer: ValueId) {
        let [number, kept] = [-48, -44].map(|at| slot(build, block, pointer, at));
        let varnode = register(16, 4);
        let half = build.op(block, Pcode::Input { varnode }, &[], HALF);
        store(build, block, kept, half);
        let seven = build.constant(block, 7, QUAD);
        store(build, block, number, seven);
    }

    #[test]
    fn a_loop_that_moves_back_goes_over_no_object_beside_the_one_it_begins_in() {
        let objects = |begun: i64, other: i64, is_kept: bool| {
            let (mut build, block, pointer) = entered();
            let [begun, other] = [begun, other].map(|at| slot(&mut build, block, pointer, at));
            build.append(block, NewOp::reading(High::call("f".into()), &[other]));
            if is_kept {
                keep_half(&mut build, block, pointer);
            }
            let (head, next) = moving(&mut build, block, begun, -64);
            build.branch(head, head, &[next]);
            recovered(&mut build.done(), &conventions()).unwrap()
        };
        assert_eq!(objects(-80, -40, false), [(DEPTH, 120), (-40, 40)]);
        // The one before ends where the half is kept, but for the number, which goes on to
        // where the loop begins.
        assert_eq!(objects(-40, -80, true), [(-80, 40), (-40, 40)]);
    }

    #[test]
    fn a_function_whose_first_block_holds_nothing_is_an_error() {
        let mut build = Build::new(WIDTHS);
        build.block(&[]);
        let found = recovered(&mut build.done(), &conventions());
        assert!(matches!(found, Err(Stop::NotRepeated(_))), "{found:?}");
    }
}

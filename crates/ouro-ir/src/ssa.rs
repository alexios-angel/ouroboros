//! The steps that put a function into SSA form.
//!
//! A function comes in as decoded: every operation reads its inputs from
//! registers and temporaries with `pcode.read` and puts its output back with
//! `pcode.write`. Five steps, in the order `heritage` runs them, leave values
//! that flow from operation to operation and blocks that take arguments:
//!
//! | Step             | What it does                                           |
//! |------------------|--------------------------------------------------------|
//! | [`to_cf`]        | the decoded branches become ones that can hand values on |
//! | [`call_effects`] | a call is given the registers it reads and sets        |
//! | [`cover`]        | a read or write of part of a place becomes one of all of it |
//! | [`clobber`]      | after a call, the registers a callee may overwrite hold nothing known |
//! | [`promote`]      | reads and writes become values and block arguments     |
//!
//! The order each makes its operations in counts: a value keeps its readers in
//! the order they came, and the passes after go by that.
//!
//! [`cover`] and [`promote`] run a second time, on the slots of the stack
//! frame, when `frame` makes values of those: [`Variables`] says which places
//! a run of them is for.

use std::collections::BTreeSet;
use std::rc::Rc;

use rustc_hash::{FxHashMap, FxHashSet};

use crate::Stop;
use crate::attribute::Name;
use crate::calls::Calls;
use crate::dominance::DominatorTree;
use crate::function::{BlockId, Edge, Function, NewOp, OpId, Operands, ValueId};
use crate::kinds::{Cf, Kind, NO_PCODE, Pcode};
use crate::make::{compute, constant_of, int_type, read_of, write_of};
use crate::place::Place;
use crate::regions::erase_unreachable_blocks;
use ouro_core::Opcode::{IntAdd, Piece, SubPiece};
use ouro_core::number::{Number, as_bits};

/// What the language and the calling convention say, for these steps.
#[derive(Clone, Debug)]
pub struct Conventions {
    /// Whether the most significant byte of a register comes first.
    pub bigendian: bool,
    /// The space named `register`, when the language has one.
    pub register: Option<u32>,
    /// The space named `unique`, where temporaries are.
    pub unique: Option<u32>,
    /// For each space of the language, where its name stands among all their
    /// names put in order. Places are sorted by the name of their space.
    pub ranks: Vec<u32>,
    /// The registers a call reads its arguments from.
    pub arguments: Vec<Place>,
    /// The registers a call leaves its results in, which a return reads.
    pub results: Vec<Place>,
    /// The registers a callee promises to keep.
    pub unaffected: Vec<Place>,
    /// The stack pointer.
    pub pointer: Place,
    /// How many bytes a callee takes off the stack again as it returns.
    pub extra_pop: i64,
    /// The registers a call passes whole numbers and addresses in, in their
    /// order. The arguments a call is cut down to are counted among these.
    pub integers: Vec<Place>,
    /// The register a whole number comes back in, when there is one.
    pub integer_result: Option<Place>,
    /// The registers a call passes floating-point numbers in, in their order.
    pub reals: Vec<Place>,
    /// Whether an argument's place decides its register, as on 64-bit
    /// Windows, where the second argument is in the second register of either
    /// kind.
    pub by_place: bool,
    /// Where a call is passed what its registers do not hold, when the
    /// convention says.
    pub stack: Option<StackArguments>,
    /// `GUARD_FAILURES`: the functions a compiler calls when its stack guard
    /// was overwritten.
    pub guards: Vec<Name>,
    /// `WRITES` of `abi/prototypes.py`: the functions that are told how many
    /// bytes they may write, each by its name, which argument says where to,
    /// and which says how many.
    pub writes: Vec<(Name, usize, usize)>,
    /// Whether the most significant byte comes first in memory, which is
    /// where the stack frame is.
    pub memory_bigendian: bool,
    /// The registers known to hold a number wherever a function starts, as
    /// the direction flag of x86 is 0, each with the number.
    pub entered: Vec<(Place, u64)>,
}

/// Where a call is passed what its registers do not hold: a word each, one
/// after the other.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct StackArguments {
    /// How far past the stack pointer the first of them is as the call is made.
    pub first: i64,
    /// How many bytes a word has.
    pub word: u32,
    /// Whether a C `long` has 32 bits, as on Windows.
    pub windows: bool,
}

impl Conventions {
    /// What a place is sorted by: the name of its space, its offset and its
    /// size. Slots of the stack frame are only ever sorted among
    /// themselves, so their space needs no place among the others.
    pub(crate) fn sort_key(&self, place: Place) -> Result<(u32, u64, u32), Stop> {
        if place.space == Place::STACK {
            return Ok((u32::MAX, place.offset, place.size));
        }
        let rank = self
            .ranks
            .get(place.space as usize)
            .ok_or(Stop::Malformed("a place in a space the language has not"))?;
        Ok((*rank, place.offset, place.size))
    }

    /// Whether a callee promises to keep all of a place.
    pub(crate) fn keeps(&self, place: Place) -> bool {
        self.unaffected.iter().any(|kept| {
            place.space == kept.space && kept.offset <= place.offset && place.end() <= kept.end()
        })
    }
}

/// Which places a run of [`cover`] takes for variables, and how their bytes
/// are ordered.
#[derive(Clone, Copy, Debug)]
pub(crate) struct Variables {
    /// The spaces whose places are variables.
    spaces: [Option<u32>; 2],
    /// Whether the most significant byte of a place comes first.
    bigendian: bool,
}

impl Variables {
    /// The registers and the temporaries, which `into_ssa` makes values of.
    pub(crate) fn registers(conventions: &Conventions) -> Self {
        Self {
            spaces: [conventions.register, conventions.unique],
            bigendian: conventions.bigendian,
        }
    }

    /// The slots of the stack frame, which `recover_frame` makes values of.
    pub(crate) fn stack(conventions: &Conventions) -> Self {
        Self {
            spaces: [Some(Place::STACK), None],
            bigendian: conventions.memory_bigendian,
        }
    }

    /// Whether the places of a space are variables.
    fn holds(self, space: u32) -> bool {
        self.spaces.contains(&Some(space))
    }
}

/// The place a read or a write is of. None for any other operation.
fn place_of(kind: &Kind) -> Option<Place> {
    match kind {
        Kind::Pcode(Pcode::Read { varnode } | Pcode::Write { varnode }) => Some(*varnode),
        _ => None,
    }
}

/// The operations of a block as they stand now: `tuple(block.ops)`. What a
/// step puts into the block while it goes over these is not gone over.
fn ops_now(function: &Function, block: BlockId) -> Vec<OpId> {
    function.ops_of(block).collect()
}

/// `to_cf`: swap the decoded branches for the `cf` dialect's, which can
/// carry values.
pub(crate) fn to_cf(function: &mut Function) -> Result<(), Stop> {
    let blocks: Vec<BlockId> = function.blocks_in_order().collect();
    for block in blocks {
        let Some(last) = function[block].last_op else {
            continue;
        };
        let at = function[last].at;
        // The branch keeps the address of the one it stands in for.
        let made = match function[last].kind {
            Kind::Pcode(Pcode::Branch) => {
                let dest = function[last].successors[0];
                function.create(NewOp::reading(Cf::Branch, &[]).leading_to(&[dest]).from(at))
            }
            Kind::Pcode(Pcode::CBranch) => split_by_one_bit(function, last)?,
            Kind::Pcode(Pcode::BranchInd { .. }) => {
                through_blocks_of_their_own(function, block, last)?;
                continue;
            }
            _ => continue,
        };
        function.insert_before(made, last)?;
        function.erase_op(last, true)?;
    }
    Ok(())
}

/// The branch two ways that stands in for `branch`. It goes by one bit,
/// which is made of the flag that `branch` goes by.
fn split_by_one_bit(function: &mut Function, branch: OpId) -> Result<OpId, Stop> {
    let condition = function[branch].operands[0];
    let bit = function.type_of_width(1);
    let flag = function.make(Pcode::Bool, &[condition], bit);
    function.insert_before(flag, branch)?;
    let reads = [function.result(flag)];
    let ways = function[branch].successors.clone();
    let split = NewOp::reading(Cf::CondBranch { handed: [0, 0] }, &reads);
    Ok(function.create(split.leading_to(&ways).from(function[branch].at)))
}

/// A computed jump cannot hand values on, so each way out of it goes through
/// a block of its own that can.
pub(crate) fn through_blocks_of_their_own(
    function: &mut Function,
    block: BlockId,
    jump: OpId,
) -> Result<(), Stop> {
    let dests = function[jump].successors.clone();
    for (index, dest) in dests.iter().enumerate() {
        let go = function.create(NewOp::reading(Cf::Branch, &[]).leading_to(&[*dest]));
        let hop = function.new_block();
        function.add_last(hop, go);
        function.insert_block_after(hop, block)?;
        function.set_successor(jump, index, hop);
    }
    Ok(())
}

/// Bytes of one space: where each run of them starts and where it ends.
pub type Runs = Vec<(u64, u64)>;

/// What a call of each function may leave changed, by where the function
/// starts. `None` where that is not known: then it is every register the
/// convention does not have it keep.
pub(crate) type Changes = FxHashMap<u64, Option<Runs>>;

/// The finding of what a call of a function may leave changed: what it
/// writes, and what those it calls do.
pub(crate) struct Overwriting {
    /// Where the function starts.
    entry: u64,
    /// The space the registers are in.
    register: Option<u32>,
    changes: Changes,
    /// The bytes known to be written.
    told: BTreeSet<(u64, u64)>,
    /// Whether all it writes is known.
    pub whole: bool,
}

impl Overwriting {
    /// For the function that starts at `entry`.
    pub(crate) fn of(conventions: &Conventions, entry: u64) -> Self {
        Self {
            entry,
            register: conventions.register,
            changes: Changes::default(),
            told: BTreeSet::new(),
            whole: true,
        }
    }

    /// The function writes a place.
    pub(crate) fn write(&mut self, place: Place) -> Result<(), Stop> {
        if Some(place.space) == self.register {
            self.told.insert((place.offset, stop_of(place)?));
        }
        Ok(())
    }

    /// The function calls another, which is asked for what it leaves changed
    /// the first time.
    pub(crate) fn call(&mut self, target: u64, calls: &mut dyn Calls) -> Result<(), Stop> {
        if target != self.entry && !self.changes.contains_key(&target) {
            let runs = calls.overwrites(target)?;
            self.whole &= runs.is_some();
            self.told.extend(runs.iter().flatten());
            self.changes.insert(target, runs);
        }
        Ok(())
    }

    /// What a call of each function may leave changed, this one among them.
    pub(crate) fn done(mut self) -> Changes {
        let runs = self.whole.then(|| joined(self.told, true));
        self.changes.insert(self.entry, runs);
        self.changes
    }
}

/// What a call of each function this one calls may leave changed, as `calls`
/// tells it, and what a call of this one may, which starts at `entry`.
pub(crate) fn overwritten(
    function: &Function,
    conventions: &Conventions,
    entry: u64,
    calls: &mut dyn Calls,
) -> Result<Changes, Stop> {
    let mut found = Overwriting::of(conventions, entry);
    let ops = function
        .blocks_in_order()
        .flat_map(|block| function.ops_of(block));
    for op in ops {
        match &function[op].kind {
            Kind::Pcode(Pcode::Write { varnode }) => found.write(*varnode)?,
            Kind::Pcode(Pcode::Call { target, .. }) => found.call(*target, calls)?,
            Kind::Pcode(Pcode::CallInd { .. }) => found.whole = false,
            Kind::Pcode(Pcode::BranchInd { .. }) => {
                found.whole &= !function[op].successors.is_empty();
            }
            Kind::Pcode(Pcode::CallOther { userop }) => found.whole &= &**userop != NO_PCODE,
            _ => {}
        }
    }
    Ok(found.done())
}

/// Where a call goes, when that is known.
fn target_of(call: &Kind) -> Option<u64> {
    match call {
        Kind::Pcode(Pcode::Call { target, .. }) => Some(*target),
        _ => None,
    }
}

/// `_leaves`: whether a register is known to be after a call of `target` what
/// it was before.
pub(crate) fn leaves(target: Option<u64>, place: Place, changes: &Changes) -> bool {
    let runs = target.and_then(|target| changes.get(&target)?.as_ref());
    runs.is_some_and(|runs| {
        runs.iter()
            .all(|(start, stop)| u128::from(*start) >= place.end() || place.offset >= *stop)
    })
}

/// `call_effects`: give every call the registers it reads and sets, and
/// every return the result. A result the callee is known not to set is not
/// taken from it.
pub(crate) fn call_effects(
    function: &mut Function,
    conventions: &Conventions,
    changes: &Changes,
) -> Result<(), Stop> {
    let blocks: Vec<BlockId> = function.blocks_in_order().collect();
    for block in blocks {
        for op in ops_now(function, block) {
            match function[op].kind {
                Kind::Pcode(Pcode::Call { .. } | Pcode::CallInd { .. }) => {
                    give_registers(function, conventions, op, changes)?;
                }
                Kind::Pcode(Pcode::Return { .. }) if function[op].operands.is_empty() => {
                    give_result(function, conventions, op)?;
                }
                _ => {}
            }
        }
    }
    Ok(())
}

/// A read of each of `places`, put before `op`, and the values read.
fn reads_before(function: &mut Function, places: &[Place], op: OpId) -> Result<Operands, Stop> {
    let reads = places
        .iter()
        .map(|place| read_of(function, *place))
        .collect::<Result<Vec<_>, _>>()?;
    function.insert_all_before(&reads, op)?;
    Ok(reads.iter().map(|read| function.result(*read)).collect())
}

/// A call in place of `call`, which reads the argument registers and makes a
/// value for each result register, with the writes of those after it that the
/// callee may set.
fn give_registers(
    function: &mut Function,
    conventions: &Conventions,
    call: OpId,
    changes: &Changes,
) -> Result<(), Stop> {
    let Kind::Pcode(kind) = function[call].kind.clone() else {
        return Ok(());
    };
    let kind = kind.with_registers(&conventions.arguments, &conventions.results);
    let read = reads_before(function, &conventions.arguments, call)?;
    let mut operands = Operands::new();
    if matches!(kind, Pcode::CallInd { .. }) {
        operands.push(function[call].operands[0]);
    }
    operands.extend(read);
    let result_types = conventions
        .results
        .iter()
        .map(|place| int_type(function, u64::from(place.size)))
        .collect::<Result<Vec<_>, _>>()?;
    let new = NewOp::reading(kind, &operands).making(&result_types);
    let made = function.create(new.from(function[call].at));
    function.insert_before(made, call)?;
    function.erase_op(call, true)?;

    let results: Vec<ValueId> = function.results(made).collect();
    let mut after = Vec::new();
    for (place, value) in conventions.results.iter().zip(results) {
        if !leaves(target_of(&function[made].kind), *place, changes) {
            after.push(write_of(function, *place, value));
        }
    }
    if conventions.extra_pop != 0 {
        // The callee takes the return address off the stack again.
        let pointer = conventions.pointer;
        let old = read_of(function, pointer)?;
        let step = constant_of(function, as_bits(conventions.extra_pop), pointer.size)?;
        let inputs = [function.result(old), function.result(step)];
        let moved = compute(function, IntAdd, &inputs, u64::from(pointer.size))?;
        let write = write_of(function, pointer, function.result(moved));
        after.extend([old, step, moved, write]);
    }
    function.insert_all_after(&after, made)
}

/// A return in place of `ret`, which hands back what the result registers hold.
fn give_result(function: &mut Function, conventions: &Conventions, ret: OpId) -> Result<(), Stop> {
    let values = reads_before(function, &conventions.results, ret)?;
    let (kind, at) = (function[ret].kind.clone(), function[ret].at);
    let made = function.create(NewOp::reading(kind, &values).from(at));
    function.insert_before(made, ret)?;
    function.erase_op(ret, true)
}

/// Where a place ends, when that is an offset.
fn stop_of(place: Place) -> Result<u64, Stop> {
    place
        .stop()
        .ok_or(Stop::NotRepeated("a place that ends past the last offset"))
}

/// `_joined`: the same bytes in runs that do not overlap, in order, and with
/// `touching` none next to another.
fn joined(runs: BTreeSet<(u64, u64)>, touching: bool) -> Runs {
    let mut out: Runs = Vec::new();
    for (start, stop) in runs {
        match out.last_mut() {
            Some(last) if start < last.1 || (touching && start == last.1) => {
                last.1 = stop.max(last.1);
            }
            _ => out.push((start, stop)),
        }
    }
    out
}

/// `_places`: the whole places the function touches, per space in the order
/// the spaces are first met.
fn whole_places(function: &Function, variables: Variables) -> Result<Vec<(u32, Runs)>, Stop> {
    let mut touched: Vec<(u32, BTreeSet<(u64, u64)>)> = Vec::new();
    for block in function.blocks_in_order() {
        for op in function.ops_of(block) {
            let Some(place) = place_of(&function[op].kind) else {
                continue;
            };
            if !variables.holds(place.space) {
                continue;
            }
            let stop = stop_of(place)?;
            let at = touched.iter().position(|(space, _)| *space == place.space);
            let at = at.unwrap_or_else(|| {
                touched.push((place.space, BTreeSet::new()));
                touched.len() - 1
            });
            touched[at].1.insert((place.offset, stop));
        }
    }
    Ok(touched
        .into_iter()
        .map(|(space, runs)| (space, joined(runs, false)))
        .collect())
}

/// `cover`: rewrite reads and writes of part of a place as reads and writes
/// of all of it. Gives the whole places, which are the variables to promote.
pub(crate) fn cover(function: &mut Function, variables: Variables) -> Result<Vec<Place>, Stop> {
    let places = whole_places(function, variables)?;
    for op in function.ops_in_order() {
        let place = place_of(&function[op].kind);
        let Some(part) = place.filter(|part| variables.holds(part.space)) else {
            continue;
        };
        let whole = whole_of(&places, part)?;
        if whole.size != part.size {
            widen(function, op, (part, whole), variables.bigendian)?;
        }
    }
    Ok(places
        .iter()
        .flat_map(|(space, runs)| {
            runs.iter().map(|(start, stop)| Place {
                space: *space,
                offset: *start,
                // Each run was a place above, or is no wider than one.
                size: (stop - start) as u32,
            })
        })
        .collect())
}

/// The one of the whole places that a place is in.
fn whole_of(places: &[(u32, Runs)], part: Place) -> Result<Place, Stop> {
    let (_, runs) = places
        .iter()
        .find(|(space, _)| *space == part.space)
        .ok_or(Stop::NotRepeated("a place in a space nothing touches"))?;
    let (start, stop) = runs
        .iter()
        .find(|run| run.0 <= part.offset && part.offset < run.1)
        .ok_or(Stop::NotRepeated("a place of no bytes"))?;
    let size = u32::try_from(stop - start);
    Ok(Place {
        space: part.space,
        offset: *start,
        size: size.map_err(|_| Stop::NotRepeated("a place of too many bytes"))?,
    })
}

/// Have `op`, which reads or writes a part of a place, do so with the whole.
fn widen(
    function: &mut Function,
    op: OpId,
    (part, whole): (Place, Place),
    bigendian: bool,
) -> Result<(), Stop> {
    let (size, total) = (u64::from(part.size), u64::from(whole.size));
    // How many bytes of the whole are less significant than the part.
    let mut below = part.offset - whole.offset;
    if bigendian {
        below = total - below - size;
    }
    let read = read_of(function, whole)?;
    let old = function.result(read);
    let mut new = vec![read];
    if matches!(function[op].kind, Kind::Pcode(Pcode::Read { .. })) {
        let part = read_part(function, old, (below, size), &mut new)?;
        function.insert_all_before(&new, op)?;
        function.replace_all_uses_with(function.result(op), part);
    } else {
        let values = (old, function[op].operands[0]);
        let value = write_part(function, values, (below, size, total), &mut new)?;
        new.push(write_of(function, whole, value));
        function.insert_all_before(&new, op)?;
    }
    function.erase_op(op, true)
}

/// The `size` bytes of a whole place that lie above its lowest `below` bytes.
/// `whole` is what it holds. The operations made are added to `new`.
pub(crate) fn read_part(
    function: &mut Function,
    whole: ValueId,
    (below, size): (u64, u64),
    new: &mut Vec<OpId>,
) -> Result<ValueId, Stop> {
    let shift = constant_of(function, Number::from(below), 4)?;
    let inputs = [whole, function.result(shift)];
    let part = compute(function, SubPiece, &inputs, size)?;
    new.extend([shift, part]);
    Ok(function.result(part))
}

/// The whole place as it is once `value` is written over `size` of its
/// `total` bytes, above the lowest `below`: the bytes of `old` on either side
/// joined to it. The operations made are added to `new`.
pub(crate) fn write_part(
    function: &mut Function,
    (old, mut value): (ValueId, ValueId),
    (below, size, total): (u64, u64, u64),
    new: &mut Vec<OpId>,
) -> Result<ValueId, Stop> {
    let above = total - below - size;
    if below != 0 {
        let zero = constant_of(function, Number::ZERO, 4)?;
        let low = compute(function, SubPiece, &[old, function.result(zero)], below)?;
        let joined = compute(
            function,
            Piece,
            &[value, function.result(low)],
            below + size,
        )?;
        new.extend([zero, low, joined]);
        value = function.result(joined);
    }
    if above != 0 {
        let shift = constant_of(function, Number::from(below + size), 4)?;
        let high = compute(function, SubPiece, &[old, function.result(shift)], above)?;
        let joined = compute(function, Piece, &[function.result(high), value], total)?;
        new.extend([shift, high, joined]);
        value = function.result(joined);
    }
    Ok(value)
}

/// `clobber`: after each call, forget the registers the callee is free to
/// overwrite, but for those it is known to leave alone. One that holds a
/// number wherever a function starts holds it again when a call returns.
pub(crate) fn clobber(
    function: &mut Function,
    conventions: &Conventions,
    places: &[Place],
    changes: &Changes,
) -> Result<(), Stop> {
    let lost: Vec<Place> = places
        .iter()
        .copied()
        .filter(|place| Some(place.space) == conventions.register && !conventions.keeps(*place))
        .collect();
    let blocks: Vec<BlockId> = function.blocks_in_order().collect();
    for block in blocks {
        for op in ops_now(function, block) {
            let Kind::Pcode(Pcode::Call { outputs, .. } | Pcode::CallInd { outputs, .. }) =
                &function[op].kind
            else {
                continue;
            };
            let outputs = outputs.clone().unwrap_or_default();
            let mut after = Vec::new();
            for place in &lost {
                // A place that holds a result is written by the lines after
                // the call. One that only overlaps a result keeps its other
                // bytes unknown, which is what the callee leaves there.
                if outputs.contains(place) || outputs.iter().any(|out| place.overlaps(*out)) {
                    continue;
                }
                if leaves(target_of(&function[op].kind), *place, changes) {
                    continue;
                }
                let made = known_or(function, (*place, Pcode::Undef), &conventions.entered)?;
                let write = write_of(function, *place, function.result(made));
                after.extend([made, write]);
            }
            function.insert_all_after(&after, op)?;
        }
    }
    Ok(())
}

/// `frontiers`: the dominance frontier of every block, where its dominance
/// ends. By the block's number; a block nothing reaches has none.
pub(crate) fn frontiers(
    function: &Function,
    tree: &DominatorTree,
    entry: BlockId,
) -> Vec<Vec<BlockId>> {
    let count = function.blocks.len();
    let mut parent: Vec<Option<BlockId>> = vec![None; count];
    // Every block of the tree, each before the blocks under it.
    let mut downward = vec![entry];
    let mut at = 0;
    while let Some(block) = downward.get(at).copied() {
        for child in tree.children(block) {
            parent[child.index()] = Some(block);
            downward.push(*child);
        }
        at += 1;
    }
    let mut frontier: Vec<Vec<BlockId>> = vec![Vec::new(); count];
    for block in downward.into_iter().rev() {
        let mut found: Vec<BlockId> = Vec::new();
        let mut add = |far: BlockId| {
            if parent[far.index()] != Some(block) && !found.contains(&far) {
                found.push(far);
            }
        };
        function
            .successors(block)
            .iter()
            .copied()
            .for_each(&mut add);
        for child in tree.children(block) {
            frontier[child.index()].iter().copied().for_each(&mut add);
        }
        frontier[block.index()] = found;
    }
    frontier
}

/// What a variable holds when a function is entered or a call returns: the
/// number it is known to be then, or what `otherwise` makes. It is put in no
/// block yet.
pub(crate) fn known_or(
    function: &mut Function,
    (variable, otherwise): (Place, Pcode),
    entered: &[(Place, u64)],
) -> Result<OpId, Stop> {
    let known = entered.iter().find(|it| it.0 == variable);
    if let Some((_, held)) = known {
        return constant_of(function, Number::from(*held), variable.size);
    }
    let ty = int_type(function, u64::from(variable.size))?;
    Ok(function.make(otherwise, &[], ty))
}

/// The value each variable has at some point of the function.
type Reaching = FxHashMap<Place, ValueId>;

/// What [`promote`] keeps as it walks the function.
struct Promotion<'a> {
    wanted: FxHashSet<Place>,
    entry: BlockId,
    /// What each variable read before anything wrote it held on entry.
    inputs: FxHashMap<Place, ValueId>,
    /// The variables each block takes an argument for, by the block's number.
    joins: Vec<Vec<Place>>,
    /// The variables known to hold a number on entry, each with the number.
    entered: &'a [(Place, u64)],
}

impl Promotion<'_> {
    /// The variable a read or a write is of, when it is one to promote.
    fn variable(&self, kind: &Kind) -> Option<Place> {
        place_of(kind).filter(|place| self.wanted.contains(place))
    }

    /// `on_entry`: what a variable held when the function was entered, a
    /// `pcode.input` or the number it is known to be, put before everything
    /// else in the first block.
    fn on_entry(&mut self, function: &mut Function, key: Place) -> Result<ValueId, Stop> {
        if let Some(found) = self.inputs.get(&key) {
            return Ok(*found);
        }
        let input = Pcode::Input { varnode: key };
        let made = known_or(function, (key, input), self.entered)?;
        let first = function[self.entry]
            .first_op
            .ok_or(Stop::NotRepeated("the first block holds nothing"))?;
        function.insert_before(made, first)?;
        let value = function.result(made);
        self.inputs.insert(key, value);
        Ok(value)
    }

    /// The value a variable has, by what reaches this point.
    fn value(
        &mut self,
        function: &mut Function,
        current: &Reaching,
        key: Place,
    ) -> Result<ValueId, Stop> {
        match current.get(&key) {
            Some(value) => Ok(*value),
            None => self.on_entry(function, key),
        }
    }

    /// Where values of one variable meet, the block takes an argument for it:
    /// the blocks on the dominance frontier of a block that writes it, and on
    /// theirs in turn. A block takes them in the order of `variables`.
    fn place_joins(&mut self, function: &Function, frontier: &[Vec<BlockId>], variables: &[Place]) {
        let mut writers: FxHashMap<Place, Vec<BlockId>> = FxHashMap::default();
        // Variables some block reads before writing: only these can need an argument.
        let mut exposed: FxHashSet<Place> = FxHashSet::default();
        for block in function.blocks_in_order() {
            let mut written: FxHashSet<Place> = FxHashSet::default();
            for op in function.ops_of(block) {
                let Some(key) = self.variable(&function[op].kind) else {
                    continue;
                };
                if matches!(function[op].kind, Kind::Pcode(Pcode::Read { .. })) {
                    if !written.contains(&key) {
                        exposed.insert(key);
                    }
                } else if written.insert(key) {
                    writers.entry(key).or_default().push(block);
                }
            }
        }
        for key in variables.iter().filter(|key| exposed.contains(key)) {
            let mut work = writers.remove(key).unwrap_or_default();
            let mut placed = vec![false; function.blocks.len()];
            while let Some(block) = work.pop() {
                for far in &frontier[block.index()] {
                    if !std::mem::replace(&mut placed[far.index()], true) {
                        self.joins[far.index()].push(*key);
                        work.push(*far);
                    }
                }
            }
        }
    }

    /// Give each block the arguments it takes. Gives them by the block's
    /// number, each with its variable.
    fn take_arguments(&self, function: &mut Function) -> Result<Vec<Vec<(Place, ValueId)>>, Stop> {
        let mut arguments = vec![Vec::new(); function.blocks.len()];
        for block in function.blocks_in_order().collect::<Vec<_>>() {
            for key in &self.joins[block.index()] {
                let ty = int_type(function, u64::from(key.size))?;
                let argument = function.add_arg(block, ty);
                arguments[block.index()].push((*key, argument));
            }
        }
        Ok(arguments)
    }

    /// Take the reads and writes of variables out of a block. `current` has
    /// the value of each variable where the block begins, and in the end the
    /// value each has where it ends.
    fn run_through(
        &mut self,
        function: &mut Function,
        block: BlockId,
        current: &mut Reaching,
    ) -> Result<(), Stop> {
        for op in ops_now(function, block) {
            let Some(key) = self.variable(&function[op].kind) else {
                continue;
            };
            if matches!(function[op].kind, Kind::Pcode(Pcode::Read { .. })) {
                let value = self.value(function, current, key)?;
                function.replace_all_uses_with(function.result(op), value);
            } else {
                current.insert(key, function[op].operands[0]);
            }
            function.erase_op(op, true)?;
        }
        Ok(())
    }

    /// Hand each block that `block` leads to the values it takes arguments for.
    fn hand_on(
        &mut self,
        function: &mut Function,
        block: BlockId,
        current: &Reaching,
    ) -> Result<(), Stop> {
        for index in 0..function.successors(block).len() {
            let edge = Edge {
                source: block,
                index,
            };
            let keys = self.joins[function.successor(edge)?.index()].clone();
            if keys.is_empty() {
                continue;
            }
            let mut handed = function.edge_operands(edge)?;
            for key in keys {
                handed.push(self.value(function, current, key)?);
            }
            function.assign(edge, &handed)?;
        }
        Ok(())
    }
}

/// `promote`: replace the reads and writes of `variables` with values and
/// block arguments.
///
/// Every read and write must name a whole variable. A variable read before
/// anything wrote it holds what it held on entry: a `pcode.input`.
pub(crate) fn promote(
    function: &mut Function,
    conventions: &Conventions,
    variables: &[Place],
) -> Result<(), Stop> {
    let by_name = |place: &Place| conventions.sort_key(*place).map(|by| (by, *place));
    let mut ordered = variables
        .iter()
        .map(by_name)
        .collect::<Result<Vec<_>, _>>()?;
    ordered.sort_unstable_by_key(|(by, _)| *by);
    let ordered: Vec<Place> = ordered.into_iter().map(|(_, place)| place).collect();
    make_values(function, &ordered, &conventions.entered)
}

/// Make values of every variable the function reads or writes by its place.
/// One that is read before anything wrote it is 0.
pub(crate) fn promote_all(function: &mut Function) -> Result<(), Stop> {
    let ops = function.ops_in_order().into_iter();
    let mut variables: Vec<Place> = ops.filter_map(|op| place_of(&function[op].kind)).collect();
    variables.sort_unstable_by_key(|place| (place.space, place.offset, place.size));
    variables.dedup();
    let entered: Vec<_> = variables.iter().map(|place| (*place, 0)).collect();
    make_values(function, &variables, &entered)
}

/// Make values of `variables`, whose order is the one a block takes its
/// arguments in. `entered` has those known to hold a number on entry.
fn make_values(
    function: &mut Function,
    variables: &[Place],
    entered: &[(Place, u64)],
) -> Result<(), Stop> {
    erase_unreachable_blocks(function)?;
    let entry = function
        .entry()
        .ok_or(Stop::NotRepeated("a function of no blocks"))?;
    let tree = DominatorTree::of(function, entry)?;
    let mut promotion = Promotion {
        wanted: variables.iter().copied().collect(),
        entry,
        inputs: FxHashMap::default(),
        joins: vec![Vec::new(); function.blocks.len()],
        entered,
    };
    promotion.place_joins(function, &frontiers(function, &tree, entry), variables);
    let arguments = promotion.take_arguments(function)?;

    // Walk the dominator tree, carrying the value each variable has.
    let mut walk: Vec<(BlockId, Rc<Reaching>)> = vec![(entry, Rc::default())];
    while let Some((block, reaching)) = walk.pop() {
        let mut current = Reaching::clone(&reaching);
        current.extend(arguments[block.index()].iter().copied());
        promotion.run_through(function, block, &mut current)?;
        promotion.hand_on(function, block, &current)?;
        let current = Rc::new(current);
        for child in tree.children(block) {
            walk.push((*child, Rc::clone(&current)));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::{Build, readers, text};
    use crate::testing::{Callees, MEMORY, Question, REGISTER, TEMPORARY, conventions, register};

    /// The types these functions start with, and each by its place.
    const WIDTHS: &[i32] = &[64, 8, 16, 1];
    const QUAD: usize = 0;
    const BYTE: usize = 1;
    const WORD: usize = 2;
    const BIT: usize = 3;
    /// A temporary one byte wide.
    const KEPT: Place = Place {
        space: TEMPORARY,
        offset: 0x100,
        size: 1,
    };

    /// A read of a place, put last in a block. Gives the value read.
    fn read(build: &mut Build, block: BlockId, place: Place, ty: usize) -> ValueId {
        build.op(block, Pcode::Read { varnode: place }, &[], ty)
    }

    fn write(build: &mut Build, block: BlockId, place: Place, value: ValueId) {
        build.append(
            block,
            NewOp::reading(Pcode::Write { varnode: place }, &[value]),
        );
    }

    fn leave(build: &mut Build, block: BlockId, values: &[ValueId]) {
        build.append(block, NewOp::reading(Pcode::RETURN, values));
    }

    /// A call of the function at 0x2000 from the instruction at 0x1000.
    fn call(build: &mut Build, block: BlockId) {
        build.noted(block, (Pcode::call(0x2000), Some(0x1000)), &[], &[], &[]);
    }

    /// How many bits wide a value is.
    fn width(function: &Function, value: ValueId) -> i32 {
        function.widths[function[value].ty.index()]
    }

    #[test]
    fn decoded_branches_become_ones_that_hand_values_on() {
        let mut build = Build::new(WIDTHS);
        let (entry, straight, computed) = (build.block(&[]), build.block(&[]), build.block(&[]));
        let flag = read(&mut build, entry, register(0, 1), BYTE);
        let split = (Pcode::CBranch, Some(0x1004));
        build.noted(entry, split, &[flag], &[], &[straight, computed]);
        build.noted(
            straight,
            (Pcode::Branch, Some(0x1008)),
            &[],
            &[],
            &[computed],
        );
        let to = read(&mut build, computed, register(8, 8), QUAD);
        let targets = vec![0x1000, 0x1008];
        let jump = (Pcode::BranchInd { targets }, Some(0x100c));
        build.noted(computed, jump, &[to], &[], &[entry, straight]);
        let mut function = build.done();

        to_cf(&mut function).unwrap();
        assert_eq!(
            text(&function),
            [
                // The flag is made one bit for the branch, which keeps the
                // address of the one it stands in for.
                "^0(): v0 = read[2:0:1](); v2 = bool(v0); cond_br[@1004](v2) -> ^1 ^2",
                "^1(): br[@1008]() -> ^2",
                // A computed jump stays, and each way out of it goes through a
                // block of its own. Each was put right after the jump's block,
                // so the last made comes first.
                "^2(): v1 = read[2:8:8](); branchind[->1000,1008 @100c](v1) -> ^3 ^4",
                "^4(): br() -> ^1",
                "^3(): br() -> ^0",
            ]
        );
        // The flag a branch two ways asks is one bit, whatever was decoded.
        assert_eq!(width(&function, ValueId::new(2)), 1);
    }

    #[test]
    fn a_call_reads_its_arguments_and_sets_its_result() {
        let mut build = Build::new(WIDTHS);
        let block = build.block(&[]);
        call(&mut build, block);
        let callee = read(&mut build, block, register(24, 8), QUAD);
        let computed = (Pcode::computed_call(), Some(0x1005));
        build.noted(block, computed, &[callee], &[], &[]);
        build.noted(block, (Pcode::RETURN, Some(0x100a)), &[], &[], &[]);
        let mut function = build.done();

        call_effects(&mut function, &conventions(), &Changes::default()).unwrap();
        assert_eq!(
            text(&function),
            [concat!(
                "^0(): v1 = read[2:0:8](); v2 = read[2:8:8](); ",
                "v3 = call[->2000 in(2:0:8 2:8:8) out(2:0:8) @1000](v1, v2); write[2:0:8](v3); ",
                // The address a computed call goes to stays its first operand.
                "v0 = read[2:18:8](); v4 = read[2:0:8](); v5 = read[2:8:8](); ",
                "v6 = callind[in(2:0:8 2:8:8) out(2:0:8) @1005](v0, v4, v5); write[2:0:8](v6); ",
                // A return hands back what the result register holds.
                "v7 = read[2:0:8](); return[@100a](v7)",
            )]
        );
        // A call is given its registers once. Its results are read by then,
        // so another cannot take its place.
        let why = "a value that is still read is erased";
        let again = call_effects(&mut function, &conventions(), &Changes::default());
        assert_eq!(again, Err(Stop::NotRepeated(why)));
    }

    /// An instruction of which there is only a name.
    fn named(build: &mut Build, block: BlockId, name: &str) {
        let userop = name.into();
        build.append(block, NewOp::reading(Pcode::CallOther { userop }, &[]));
    }

    /// A function at 0x1000 that writes the first eight bytes of the registers
    /// in two halves, and a temporary, and calls the function at 0x2000 twice
    /// and itself. `last` puts one more thing in it. Gives what a call of
    /// each may leave changed and what the program was asked, where the
    /// program knows of 0x2000 what `known` says.
    fn changed(
        known: Option<Runs>,
        last: fn(&mut Build, BlockId),
    ) -> (Option<Runs>, Vec<Question>) {
        let mut build = Build::new(WIDTHS);
        let block = build.block(&[]);
        let half = build.constant(block, 1, WORD);
        for place in [register(4, 4), register(0, 4), KEPT] {
            write(&mut build, block, place, half);
        }
        for target in [0x2000, 0x1000, 0x2000] {
            build.append(block, NewOp::reading(Pcode::call(target), &[]));
        }
        last(&mut build, block);
        let function = build.done();
        let mut calls = Callees::default();
        calls.overwrites.extend(known.map(|runs| (0x2000, runs)));
        let changes = overwritten(&function, &conventions(), 0x1000, &mut calls).unwrap();
        assert_eq!(changes[&0x2000], calls.overwrites.get(&0x2000).cloned());
        (changes[&0x1000].clone(), calls.asked)
    }

    #[test]
    fn a_function_overwrites_what_it_writes_and_what_those_it_calls_do() {
        let nothing = |_: &mut Build, _: BlockId| ();
        let once = vec![Question::Overwrites(0x2000)];
        // Runs that touch are one, and what is no register is left out.
        let known = Some(vec![(8, 10), (40, 41)]);
        let (found, asked) = changed(known.clone(), nothing);
        assert_eq!(
            (found, asked),
            (Some(vec![(0, 10), (40, 41)]), once.clone())
        );
        // Nothing is known of it where nothing is of one of those it calls,
        assert_eq!(changed(None, nothing), (None, once));
        // nor where it calls or goes to what is not known,
        let computed: [fn(&mut Build, BlockId); 3] = [
            |build, block| {
                let callee = read(build, block, register(24, 8), QUAD);
                build.append(block, NewOp::reading(Pcode::computed_call(), &[callee]));
            },
            |build, block| {
                let to = read(build, block, register(24, 8), QUAD);
                build.computed_jump(block, to, &[]);
            },
            // or holds an instruction of which only the name is.
            |build, block| named(build, block, NO_PCODE),
        ];
        for last in computed {
            assert_eq!(changed(known.clone(), last).0, None);
        }
        // Where the ways out of a computed jump are known, all of it is.
        let (found, _) = changed(known.clone(), |build, block| {
            let to = read(build, block, register(24, 8), QUAD);
            build.computed_jump(block, to, &[block]);
        });
        assert!(found.is_some());
        // Any other instruction with a name says itself what it sets.
        let (found, _) = changed(known, |build, block| named(build, block, "cpuid"));
        assert!(found.is_some());
    }

    #[test]
    fn a_result_the_callee_leaves_alone_is_not_taken_from_it() {
        // The result is the first eight bytes. The callee sets the byte after
        // them, or one of them, first or last, or none is known of it.
        let cases = [
            (Some(vec![]), false),
            (Some(vec![(8, 9)]), false),
            (Some(vec![(0, 1)]), true),
            (Some(vec![(7, 9)]), true),
            (None, true),
        ];
        for (runs, taken) in cases {
            let mut build = Build::new(WIDTHS);
            let block = build.block(&[]);
            call(&mut build, block);
            let mut function = build.done();
            let changes = Changes::from_iter([(0x2000, runs)]);
            call_effects(&mut function, &conventions(), &changes).unwrap();
            let written = text(&function)[0].contains("write[2:0:8]");
            assert_eq!(written, taken, "{changes:?}");
        }
    }

    #[test]
    fn a_return_that_hands_something_back_is_left_as_it_is() {
        let mut build = Build::new(WIDTHS);
        let block = build.block(&[QUAD]);
        let given = build.argument(block, 0);
        leave(&mut build, block, &[given]);
        let mut function = build.done();
        call_effects(&mut function, &conventions(), &Changes::default()).unwrap();
        assert_eq!(text(&function), ["^0(v0): return(v0)"]);
    }

    /// A call and a return, where a callee moves the stack pointer by
    /// `extra_pop` and nothing is passed in registers.
    fn popping(extra_pop: i64, pointer: Place) -> Vec<String> {
        let mut build = Build::new(WIDTHS);
        let block = build.block(&[]);
        call(&mut build, block);
        leave(&mut build, block, &[]);
        let mut function = build.done();
        let conventions = Conventions {
            extra_pop,
            pointer,
            arguments: Vec::new(),
            results: Vec::new(),
            ..conventions()
        };
        call_effects(&mut function, &conventions, &Changes::default()).unwrap();
        text(&function)
    }

    #[test]
    fn a_callee_that_takes_its_return_address_off_moves_the_stack_pointer() {
        assert_eq!(
            popping(8, register(32, 8)),
            [concat!(
                "^0(): call[->2000 in() out() @1000](); v0 = read[2:20:8](); v1 = const 8; ",
                "v2 = INT_ADD(v0, v1); write[2:20:8](v2); return()",
            )]
        );
        assert_eq!(
            popping(0, register(32, 8)),
            ["^0(): call[->2000 in() out() @1000](); return()"]
        );
        // A step the other way is a number as wide as the pointer, whatever
        // that width: here 2 to the 128th, less 8.
        let pushing = popping(-8, register(32, 16));
        let step = "v1 = const 340282366920938463463374607431768211448;";
        assert!(pushing[0].contains(step), "{pushing:?}");
        assert_eq!(as_bits(-1), Number::MAX);
        assert_eq!(as_bits(i64::MIN), Number::MAX << 63);
        assert_eq!(as_bits(i64::MAX), Number::from(i64::MAX as u64));
    }

    /// A read of the two bytes at 0 of a register, a read of all eight, and a
    /// write of the two bytes at 6; a temporary; and memory, which is no
    /// variable. Gives the function once covered, and the places `cover` gave.
    fn parts(bigendian: bool) -> (Vec<String>, Vec<Place>) {
        let mut build = Build::new(WIDTHS);
        let block = build.block(&[]);
        let kept = read(&mut build, block, KEPT, BYTE);
        let low = read(&mut build, block, register(0, 2), WORD);
        read(&mut build, block, register(0, 8), QUAD);
        write(&mut build, block, register(6, 2), low);
        let memory = Place {
            space: MEMORY,
            offset: 0x4000,
            size: 1,
        };
        let held = read(&mut build, block, memory, BYTE);
        leave(&mut build, block, &[kept, held]);
        let mut function = build.done();
        let conventions = Conventions {
            bigendian,
            ..conventions()
        };
        let places = cover(&mut function, Variables::registers(&conventions)).unwrap();
        (text(&function), places)
    }

    #[test]
    fn a_part_of_a_place_is_read_and_written_through_the_whole_of_it() {
        let (little, places) = parts(false);
        assert_eq!(
            little,
            [concat!(
                "^0(): v0 = read[1:100:1](); ",
                // The two bytes at 0 are the lowest: the ones above no others.
                "v4 = read[2:0:8](); v5 = const 0; v6 = SUBPIECE(v4, v5); ",
                "v2 = read[2:0:8](); ",
                // The two at 6 are the highest, put above the six that stay.
                "v7 = read[2:0:8](); v8 = const 0; v9 = SUBPIECE(v7, v8); ",
                "v10 = PIECE(v6, v9); write[2:0:8](v10); ",
                "v3 = read[3:4000:1](); return(v0, v3)",
            )]
        );
        // The places are given space by space, the spaces as they were met.
        assert_eq!(places, [KEPT, register(0, 8)]);

        // With the most significant byte first, the two bytes at 0 are the
        // highest, above six others, and the two at 6 go below the rest.
        let (big, places) = parts(true);
        assert_eq!(
            big,
            [concat!(
                "^0(): v0 = read[1:100:1](); ",
                "v4 = read[2:0:8](); v5 = const 6; v6 = SUBPIECE(v4, v5); ",
                "v2 = read[2:0:8](); ",
                "v7 = read[2:0:8](); v8 = const 2; v9 = SUBPIECE(v7, v8); ",
                "v10 = PIECE(v9, v6); write[2:0:8](v10); ",
                "v3 = read[3:4000:1](); return(v0, v3)",
            )]
        );
        assert_eq!(places, [KEPT, register(0, 8)]);
    }

    #[test]
    fn a_write_in_the_middle_keeps_the_bytes_on_both_sides() {
        let mut build = Build::new(WIDTHS);
        let block = build.block(&[]);
        let all = read(&mut build, block, register(0, 8), QUAD);
        let byte = build.constant(block, 0x5a, BYTE);
        write(&mut build, block, register(2, 1), byte);
        leave(&mut build, block, &[all]);
        let mut function = build.done();
        cover(&mut function, Variables::registers(&conventions())).unwrap();
        assert_eq!(
            text(&function),
            [concat!(
                "^0(): v0 = read[2:0:8](); v1 = const 90; v2 = read[2:0:8](); ",
                // The two bytes below, then the five from the third on.
                "v3 = const 0; v4 = SUBPIECE(v2, v3); v5 = PIECE(v1, v4); ",
                "v6 = const 3; v7 = SUBPIECE(v2, v6); v8 = PIECE(v7, v5); ",
                "write[2:0:8](v8); return(v0)",
            )]
        );
    }

    #[test]
    fn places_that_share_a_byte_are_one_place() {
        let mut build = Build::new(WIDTHS);
        let block = build.block(&[]);
        let mut held = build.constant(block, 0, QUAD);
        for (offset, size) in [(4, 4), (0, 2), (2, 4), (16, 1), (8, 8)] {
            held = read(&mut build, block, register(offset, size), QUAD);
        }
        // A place that is only written is a place as well.
        write(&mut build, block, register(24, 2), held);
        let mut function = build.done();
        // Bytes 2 to 6 and 4 to 8 share two. Places that only touch stay apart.
        assert_eq!(
            whole_places(&function, Variables::registers(&conventions())).unwrap(),
            [(REGISTER, vec![(0, 2), (2, 8), (8, 16), (16, 17), (24, 26)])]
        );
        // `cover` gives them as places, in the order of where they start.
        assert_eq!(
            cover(&mut function, Variables::registers(&conventions())).unwrap(),
            [
                register(0, 2),
                register(2, 6),
                register(8, 8),
                register(16, 1),
                register(24, 2)
            ]
        );
    }

    #[test]
    fn where_a_part_lies_is_said_in_four_bytes() {
        let mut build = Build::new(WIDTHS);
        let block = build.block(&[]);
        let all = read(&mut build, block, register(0, 8), QUAD);
        let part = read(&mut build, block, register(2, 2), WORD);
        write(&mut build, block, register(4, 2), part);
        leave(&mut build, block, &[all]);
        let mut function = build.done();
        cover(&mut function, Variables::registers(&conventions())).unwrap();
        let shifts: Vec<i32> = function
            .ops_of(block)
            .filter(|op| matches!(function[*op].kind, Kind::Pcode(Pcode::Const { .. })))
            .map(|op| width(&function, function.result(op)))
            .collect();
        // One for the read, and one for each side of the write.
        assert_eq!(shifts, [32, 32, 32]);
    }

    /// A call of the function at 0x2000 and a computed one, once `clobber`
    /// has been told what those it knows may leave changed.
    fn lost(changes: &Changes) -> String {
        let mut build = Build::new(WIDTHS);
        let block = build.block(&[]);
        let called = Pcode::call(0x2000).with_registers(&[], &[register(0, 8)]);
        let known = build.noted(block, (called, Some(0x1000)), &[], &[QUAD], &[]);
        let callee = build.result(known);
        let computed = Pcode::computed_call().with_registers(&[], &[]);
        build.noted(block, (computed, Some(0x1005)), &[callee], &[], &[]);
        leave(&mut build, block, &[]);
        let mut function = build.done();
        let places = [
            // A temporary is no register.
            KEPT,
            // The result comes back in this one, and in a part of this one,
            register(0, 8),
            register(4, 8),
            // but in no byte of this one, which starts where the result ends.
            register(8, 4),
            // A callee keeps the register these two are inside, the second
            // up to its last byte,
            register(16, 4),
            register(20, 4),
            // but not all of this one, which reaches past it.
            register(16, 16),
            register(40, 1),
        ];
        clobber(&mut function, &conventions(), &places, changes).unwrap();
        text(&function).remove(0)
    }

    #[test]
    fn after_a_call_what_a_callee_may_overwrite_holds_nothing_known() {
        assert_eq!(
            lost(&Changes::default()),
            concat!(
                "^0(): v0 = call[->2000 in() out(2:0:8) @1000](); ",
                "v1 = undef(); write[2:8:4](v1); v2 = undef(); write[2:10:16](v2); ",
                "v3 = undef(); write[2:28:1](v3); ",
                // A computed call loses the same, and here it has no result.
                "callind[in() out() @1005](v0); ",
                "v4 = undef(); write[2:0:8](v4); v5 = undef(); write[2:4:8](v5); ",
                "v6 = undef(); write[2:8:4](v6); v7 = undef(); write[2:10:16](v7); ",
                "v8 = undef(); write[2:28:1](v8); return()",
            )
        );
        // A callee known to change the byte after the result and the one at 40
        // leaves the register between them alone.
        let known = Changes::from_iter([(0x2000, Some(vec![(0, 9), (40, 41)]))]);
        let after = concat!(
            "^0(): v0 = call[->2000 in() out(2:0:8) @1000](); ",
            "v1 = undef(); write[2:8:4](v1); v2 = undef(); write[2:28:1](v2); ",
            "callind[in() out() @1005](v0); ",
        );
        assert!(lost(&known).starts_with(after));
        // Bytes right before a register and right after it are not its own,
        // and its last one is.
        let around = Changes::from_iter([(0x2000, Some(vec![(4, 8), (12, 40), (41, 42)]))]);
        let nothing = concat!(
            "^0(): v0 = call[->2000 in() out(2:0:8) @1000](); ",
            "v1 = undef(); write[2:10:16](v1); ",
            "callind[in() out() @1005](v0); ",
        );
        assert!(lost(&around).starts_with(nothing), "{}", lost(&around));
        let last = Changes::from_iter([(0x2000, Some(vec![(11, 12)]))]);
        assert!(lost(&last).contains("@1000](); v1 = undef(); write[2:8:4](v1); callind"));
    }

    #[test]
    fn a_register_known_on_entry_is_its_number_after_a_call() {
        let mut build = Build::new(WIDTHS);
        let block = build.block(&[]);
        let called = Pcode::call(0x2000).with_registers(&[], &[]);
        build.noted(block, (called, Some(0x1000)), &[], &[], &[]);
        leave(&mut build, block, &[]);
        let mut function = build.done();
        let known = Conventions {
            entered: vec![(register(40, 1), 0)],
            ..conventions()
        };
        let places = [register(40, 1), register(41, 1)];
        clobber(&mut function, &known, &places, &Changes::default()).unwrap();
        assert_eq!(
            text(&function),
            [concat!(
                "^0(): call[->2000 in() out() @1000](); v0 = const 0; write[2:28:1](v0); ",
                "v1 = undef(); write[2:29:1](v1); return()",
            )]
        );
    }

    #[test]
    fn reads_and_writes_become_values_and_arguments() {
        let mut build = Build::new(WIDTHS);
        let (entry, side, after) = (build.block(&[]), build.block(&[]), build.block(&[]));
        let flag = read(&mut build, entry, register(8, 8), QUAD);
        let bit = build.op(entry, Pcode::Bool, &[flag], BIT);
        let split = build.split(entry, bit, (side, &[]), (after, &[]));
        let one = build.constant(side, 1, QUAD);
        write(&mut build, side, register(0, 8), one);
        let seven = build.constant(side, 7, BYTE);
        write(&mut build, side, KEPT, seven);
        build.branch(side, after, &[]);
        let result = read(&mut build, after, register(0, 8), QUAD);
        let kept = read(&mut build, after, KEPT, BYTE);
        leave(&mut build, after, &[result, kept]);
        let mut function = build.done();

        let variables = [KEPT, register(0, 8), register(8, 8)];
        promote(&mut function, &conventions(), &variables).unwrap();
        assert_eq!(
            text(&function),
            [
                // What a variable held on entry is an input, each put before
                // the ones asked for earlier.
                concat!(
                    "^0(): v10 = input[1:100:1](); v9 = input[2:0:8](); v8 = input[2:8:8](); ",
                    "v1 = bool(v8); cond_br(v1, v9, v10) -> ^1 ^2",
                ),
                "^1(): v2 = const 1; v3 = const 7; br(v2, v3) -> ^2",
                // Where two ways meet, the block takes an argument for each
                // variable written on one of them. They are in the order of
                // the names of their spaces: `register` before `unique`.
                "^2(v6, v7): return(v6, v7)",
            ]
        );
        assert_eq!(function[split].kind, Cf::CondBranch { handed: [0, 2] });
        assert_eq!(readers(&function, ValueId::new(9)), [(split.0, 1)]);
    }

    #[test]
    fn a_register_known_on_entry_is_its_number() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[]);
        let first = read(&mut build, entry, KEPT, BYTE);
        let second = read(&mut build, entry, KEPT, BYTE);
        leave(&mut build, entry, &[first, second]);
        let mut function = build.done();
        let known = Conventions {
            entered: vec![(KEPT, 1)],
            ..conventions()
        };
        promote(&mut function, &known, &[KEPT]).unwrap();
        assert_eq!(text(&function), ["^0(): v2 = const 1; return(v2, v2)"]);
    }

    #[test]
    fn every_variable_is_what_was_last_written_to_it_and_0_before_that() {
        let mut build = Build::new(WIDTHS);
        let (entry, side, after) = (build.block(&[]), build.block(&[]), build.block(&[]));
        let bit = build.constant(entry, 1, BIT);
        build.split(entry, bit, (side, &[]), (after, &[]));
        for (offset, number) in [(-8, 1), (-16, 2)] {
            let value = build.constant(side, number, QUAD);
            write(&mut build, side, Place::stack(offset, 8), value);
        }
        build.branch(side, after, &[]);
        let values = [-8, -16, -32, -32]
            .map(|offset| read(&mut build, after, Place::stack(offset, 8), QUAD));
        leave(&mut build, after, &values);
        let mut function = build.done();
        promote_all(&mut function).unwrap();
        assert_eq!(
            text(&function),
            [
                concat!(
                    "^0(): v11 = const 0; v10 = const 0; v9 = const 0; ",
                    "v0 = const 1; cond_br(v0, v9, v10) -> ^1 ^2",
                ),
                "^1(): v1 = const 1; v2 = const 2; br(v2, v1) -> ^2",
                "^2(v7, v8): return(v8, v7, v11, v11)",
            ]
        );
    }

    #[test]
    fn a_loop_hands_its_head_what_it_wrote() {
        let mut build = Build::new(WIDTHS);
        let (entry, head, out) = (build.block(&[]), build.block(&[]), build.block(&[]));
        let zero = build.constant(entry, 0, QUAD);
        write(&mut build, entry, register(0, 8), zero);
        build.branch(entry, head, &[]);
        let count = read(&mut build, head, register(0, 8), QUAD);
        let more = build.op(head, IntAdd, &[count, count], QUAD);
        write(&mut build, head, register(0, 8), more);
        let bit = build.op(head, Pcode::Bool, &[more], BIT);
        build.split(head, bit, (head, &[]), (out, &[]));
        leave(&mut build, out, &[]);
        let mut function = build.done();
        promote(&mut function, &conventions(), &[register(0, 8)]).unwrap();
        assert_eq!(
            text(&function),
            [
                "^0(): v0 = const 0; br(v0) -> ^1",
                "^1(v4): v2 = INT_ADD(v4, v4); v3 = bool(v2); cond_br(v3, v2) -> ^1 ^2",
                "^2(): return()",
            ]
        );
    }

    #[test]
    fn a_loop_hands_its_head_what_a_block_deep_in_it_wrote() {
        let mut build = Build::new(WIDTHS);
        let blocks: Vec<BlockId> = (0..5).map(|_| build.block(&[])).collect();
        let [entry, head, body, tail, out] = blocks[..] else {
            unreachable!()
        };
        let zero = build.constant(entry, 0, QUAD);
        write(&mut build, entry, register(0, 8), zero);
        build.branch(entry, head, &[]);
        let count = read(&mut build, head, register(0, 8), QUAD);
        build.branch(head, body, &[]);
        let more = build.op(body, IntAdd, &[count, count], QUAD);
        write(&mut build, body, register(0, 8), more);
        build.branch(body, tail, &[]);
        let bit = build.op(tail, Pcode::Bool, &[more], BIT);
        build.split(tail, bit, (head, &[]), (out, &[]));
        // Read twice and never written: what it held on entry, asked once.
        let first = read(&mut build, out, register(8, 8), QUAD);
        let second = read(&mut build, out, register(8, 8), QUAD);
        leave(&mut build, out, &[first, second]);
        let mut function = build.done();
        let variables = [register(0, 8), register(8, 8)];
        promote(&mut function, &conventions(), &variables).unwrap();
        assert_eq!(
            text(&function),
            [
                "^0(): v7 = input[2:8:8](); v0 = const 0; br(v0) -> ^1",
                // The head's dominance ends at itself, because that of the
                // blocks under it does: the way back is out of the last one.
                "^1(v6): br() -> ^2",
                "^2(): v2 = INT_ADD(v6, v6); br() -> ^3",
                "^3(): v3 = bool(v2); cond_br(v3, v2) -> ^1 ^4",
                "^4(): return(v7, v7)",
            ]
        );
    }

    #[test]
    fn variables_take_arguments_in_their_order_and_only_where_they_must() {
        let mut build = Build::new(WIDTHS);
        let (entry, side, after) = (build.block(&[]), build.block(&[]), build.block(&[]));
        let bit = build.constant(entry, 1, BIT);
        build.split(entry, bit, (side, &[]), (after, &[]));
        let one = build.constant(side, 1, QUAD);
        // Written in another order than they are sorted in: by size they
        // would come the other way round.
        write(&mut build, side, register(40, 4), one);
        write(&mut build, side, register(0, 8), one);
        // Written and then read in one block, and read nowhere else: no
        // block has to be handed it.
        write(&mut build, side, register(24, 8), one);
        let again = read(&mut build, side, register(24, 8), QUAD);
        // Each side reads a register nothing wrote: what it held on entry.
        let left = read(&mut build, side, register(48, 8), QUAD);
        // Memory is no variable, so these two writes stay to show the values.
        let memory = |offset| Place {
            space: MEMORY,
            offset,
            size: 8,
        };
        write(&mut build, side, memory(0x4000), again);
        write(&mut build, side, memory(0x4008), left);
        build.branch(side, after, &[]);
        let low = read(&mut build, after, register(0, 8), QUAD);
        let high = read(&mut build, after, register(40, 4), QUAD);
        let right = read(&mut build, after, register(56, 8), QUAD);
        leave(&mut build, after, &[low, high, right]);
        let mut function = build.done();

        let variables = [
            register(0, 8),
            register(24, 8),
            register(40, 4),
            register(48, 8),
            register(56, 8),
        ];
        promote(&mut function, &conventions(), &variables).unwrap();
        assert_eq!(
            text(&function),
            [
                // The inputs the two sides ask for are put first as they are
                // asked, so the side walked last comes first. Of the blocks
                // under one, the last is walked first.
                concat!(
                    "^0(): v12 = input[2:30:8](); v11 = input[2:38:8](); ",
                    "v10 = input[2:28:4](); v9 = input[2:0:8](); ",
                    "v0 = const 1; cond_br(v0, v9, v10) -> ^1 ^2",
                ),
                // What was written and read again here is the value written.
                "^1(): v1 = const 1; write[3:4000:8](v1); write[3:4008:8](v12); br(v1, v1) -> ^2",
                // By where they start, and not by how wide they are.
                "^2(v7, v8): return(v7, v8, v11)",
            ]
        );
    }
}

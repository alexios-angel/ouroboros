//! The clean-ups that run after the rules: [`narrow_arguments`],
//! [`merge_repeats`] and [`drop_unused_loads`].

use std::hash::Hasher;

use hashbrown::HashTable;
use rustc_hash::FxHasher;
use smallvec::SmallVec;

use crate::Stop;
use crate::dominance::DominatorTree;
use crate::function::{BlockId, Function, OpId, Use, ValueId};
use crate::kinds::{Kind, Pcode, is_commutative};
use ouro_core::Opcode::SubPiece;
use ouro_core::number::ZERO;

/// Make a block's argument as narrow as the widest part of it anyone reads.
/// True if one was narrowed.
///
/// A 32 bit variable kept in a 64 bit register arrives widened and is read
/// through its low half; this gives it its own width back.
pub(crate) fn narrow_arguments(function: &mut Function) -> Result<bool, Stop> {
    let mut changed = false;
    if !std::mem::take(&mut function.due.narrow) {
        return Ok(false);
    }
    let blocks: Vec<BlockId> = function.blocks_in_order().skip(1).collect();
    for block in blocks {
        // A narrowed argument takes the place of the wide one, so the places
        // of the arguments after it stay as they were.
        for index in 0..function[block].args.len() {
            let argument = function[block].args[index];
            let Some(width) = widest_part_read(function, argument)? else {
                continue;
            };
            if width >= function.size_of(argument)? {
                continue;
            }
            narrow(function, block, index, argument, width)?;
            changed = true;
        }
    }
    Ok(changed)
}

/// How many bytes the widest reader of `argument` takes, if every reader
/// takes only its low bytes and there is one at all.
fn widest_part_read(function: &Function, argument: ValueId) -> Result<Option<u32>, Stop> {
    let mut widest = None;
    for reader in function.readers(argument) {
        let user = &function[reader.op];
        let skip = user.operands.get(1);
        let is_low_part = user.kind == SubPiece
            && reader.index == 0
            && skip.is_some_and(|skip| function.constant(*skip) == Some(ZERO));
        if !is_low_part {
            return Ok(None);
        }
        let width = function.size_of(function.result(reader.op))?;
        widest = widest.max(Some(width));
    }
    Ok(widest)
}

/// Give `block` an argument `width` bytes wide in the place of `argument`.
/// Every edge into the block cuts the value it hands over down to that width,
/// and the readers of the old argument read the new one.
fn narrow(
    function: &mut Function,
    block: BlockId,
    index: usize,
    argument: ValueId,
    width: u32,
) -> Result<(), Stop> {
    let narrow_type = function.int_type(width);
    let narrow = function.insert_arg(block, narrow_type, index);
    for edge in function.predecessors(block)? {
        // The edge still hands over the old, wide value at this place.
        let mut values = function.edge_operands(edge)?;
        let shift_type = function.int_type(4);
        let zero = function.make_constant(shift_type, ZERO);
        let wide = *values.get(index).ok_or(Stop::NotRepeated(
            "an edge hands on fewer values than its block takes",
        ))?;
        let cut = function.make(SubPiece, &[wide, function.result(zero)], narrow_type);
        let last = function[edge.source]
            .last_op
            .ok_or(Stop::NotRepeated("an edge out of an empty block"))?;
        function.insert_before(zero, last)?;
        function.insert_before(cut, last)?;
        values[index] = function.result(cut);
        function.assign(edge, &values)?;
    }
    let readers: SmallVec<[Use; 8]> = function.readers(argument).collect();
    for reader in readers {
        let user = reader.op;
        let part = function.result(user);
        if function.size_of(part)? == width {
            // The reader took just what the new argument is.
            function.replace_all_uses_with(part, narrow);
            function.erase_op(user, true)?;
        } else {
            function.set_operand(user, 0, narrow);
        }
    }
    function.erase_arg(argument, true)
}

/// A number that a computation and every repeat of it share, and few others do.
/// None for an operation that no other can stand in for.
fn hash_of(function: &Function, op: OpId) -> Option<u64> {
    let held = &function[op];
    let mut hasher = FxHasher::default();
    match &held.kind {
        // A small number is there in many widths. Two that differ only further
        // up are told apart by `is_repeat`.
        Kind::Pcode(Pcode::Const { value }) => {
            hasher.write_u64(value.as_limbs()[0]);
            hasher.write_u32(function[function.result(op)].ty.0);
        }
        Kind::Pcode(Pcode::Bool) => {}
        Kind::Compute(opcode) => hasher.write_u32(opcode.number()),
        _ => return None,
    }
    match held.operands[..] {
        [one, other] if held.kind.opcode().is_some_and(is_commutative) => {
            hasher.write_u32(one.min(other).0);
            hasher.write_u32(one.max(other).0);
        }
        ref inputs => inputs.iter().for_each(|input| hasher.write_u32(input.0)),
    }
    Some(hasher.finish())
}

impl Function {
    /// Whether one computation is a repeat of another: it is the same and reads
    /// the same, or the same two the other way round where that is as good.
    fn is_repeat(&self, one: OpId, other: OpId) -> bool {
        let (ours, theirs) = (&self[one], &self[other]);
        let [our_type, their_type] = [one, other].map(|op| self[self.result(op)].ty);
        let turned = || {
            ours.kind.opcode().is_some_and(is_commutative)
                && ours.operands.iter().eq(theirs.operands.iter().rev())
        };
        ours.kind == theirs.kind
            && our_type == their_type
            && (ours.operands == theirs.operands || turned())
    }
}

/// One step of the walk `merge_repeats` takes over the dominator tree.
enum Visit {
    /// Look at a block's operations.
    Enter(BlockId),
    /// Everything under a block has been looked at: forget what was made
    /// from this point of the list on.
    Leave(usize),
}

/// The computations made on the way to the block at hand. A block's own are
/// taken out again when the walk leaves it.
#[derive(Default)]
struct Seen {
    /// Each with its hash, so that nothing has to be worked out twice.
    table: HashTable<(u64, OpId)>,
    /// The same, in the order they were met.
    made: Vec<(u64, OpId)>,
}

impl Seen {
    /// The computation that `op` is a repeat of. With none, `op` is one to be
    /// repeated from now on.
    fn first_of(&mut self, function: &Function, hash: u64, op: OpId) -> Option<OpId> {
        let same = |held: &(u64, OpId)| held.0 == hash && function.is_repeat(held.1, op);
        let found = self.table.find(hash, same).map(|held| held.1);
        if found.is_none() {
            self.table.insert_unique(hash, (hash, op), |held| held.0);
            self.made.push((hash, op));
        }
        found
    }

    /// Forget what was met from this point of the list on.
    fn forget(&mut self, from: usize) {
        for met in self.made.drain(from..) {
            if let Ok(found) = self.table.find_entry(met.0, |held| *held == met) {
                found.remove();
            }
        }
    }
}

/// Where one computation is made twice, the second where the first is in
/// reach, keep the first. True if one went.
pub(crate) fn merge_repeats(function: &mut Function) -> Result<bool, Stop> {
    let Some(entry) = function.entry().filter(|_| function.due.repeats) else {
        return Ok(false);
    };
    let tree = DominatorTree::of(function, entry)?;
    let mut changed = false;
    let mut seen = Seen::default();
    let mut walk = vec![Visit::Enter(entry)];
    while let Some(visit) = walk.pop() {
        let block = match visit {
            Visit::Enter(block) => block,
            Visit::Leave(from) => {
                seen.forget(from);
                continue;
            }
        };
        // The last child is looked at first, as it is the last put on.
        walk.push(Visit::Leave(seen.made.len()));
        let children = tree.children(block).iter();
        walk.extend(children.map(|child| Visit::Enter(*child)));
        changed |= function.keep_first_of_each(block, &mut seen)?;
    }
    // What reads the first now was looked at after it, so no repeat is left.
    function.due.repeats = false;
    Ok(changed)
}

impl Function {
    /// The same in one block, for what was met on the way to it.
    fn keep_first_of_each(&mut self, block: BlockId, seen: &mut Seen) -> Result<bool, Stop> {
        let mut changed = false;
        let mut at = self[block].first_op;
        while let Some(op) = at {
            at = self[op].next;
            let Some(hash) = hash_of(self, op) else {
                continue;
            };
            if let Some(first) = seen.first_of(self, hash, op) {
                self.replace_all_uses_with(self.result(op), self.result(first));
                self.erase_op(op, true)?;
                changed = true;
            }
        }
        Ok(changed)
    }
}

/// A read of memory nobody reads the result of goes. True if one went.
pub(crate) fn drop_unused_loads(function: &mut Function) -> Result<bool, Stop> {
    if !std::mem::take(&mut function.due.loads) {
        return Ok(false);
    }
    let mut loads = Vec::new();
    for block in function.blocks_in_order() {
        loads.extend(
            function
                .ops_of(block)
                .filter(|op| function[*op].kind == Pcode::Load),
        );
    }
    let mut changed = false;
    for load in loads {
        // Asked when its turn comes: a load dropped before it may have been
        // its only reader.
        if !function.is_read(function.result(load)) {
            function.erase_op(load, true)?;
            changed = true;
        }
    }
    Ok(changed)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::{Build, text};
    use ouro_core::Opcode::{IntAdd, IntEqual, IntSub};
    use ouro_core::number::{Number, ONE};

    #[test]
    fn a_repeat_gives_way_to_the_first_in_reach() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0, 0]);
        let (x, y) = (build.argument(entry, 0), build.argument(entry, 1));
        let next = build.block(&[]);
        let side = build.block(&[]);
        let first = build.op(entry, IntAdd, &[x, y], 0);
        build.branch(entry, next, &[]);
        // The same sum with its inputs the other way round, and a difference,
        // where the two ways round are not the same.
        let again = build.op(next, IntAdd, &[y, x], 0);
        let other = build.op(next, IntSub, &[y, x], 0);
        let used = build.op(next, IntAdd, &[again, other], 0);
        build.other(next, &[used], &[side]);
        build.other(side, &[first], &[]);
        let mut function = build.done();

        assert_eq!(merge_repeats(&mut function), Ok(true));
        assert_eq!(
            text(&function),
            [
                "^0(v0, v1): v2 = INT_ADD(v0, v1); br() -> ^1",
                "^1(): v4 = INT_SUB(v1, v0); v5 = INT_ADD(v2, v4); other0(v5) -> ^2",
                "^2(): other0(v2)",
            ]
        );
        assert_eq!(merge_repeats(&mut function), Ok(false));
    }

    #[test]
    fn a_repeat_does_and_reads_the_same_and_makes_as_much_of_it() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 0]);
        for (opcode, reads, ty) in [
            (IntSub, [0, 1], 0),
            (IntSub, [0, 1], 0),
            (IntAdd, [0, 1], 0),
            (IntSub, [0, 0], 0),
            (IntSub, [1, 0], 0),
            (IntSub, [0, 1], 1),
        ] {
            let reads = reads.map(|index| build.argument(entry, index));
            build.op(entry, opcode, &reads, ty);
        }
        let function = build.done();
        let ops = function.ops_in_order();
        let repeats = ops.iter().map(|op| function.is_repeat(ops[0], *op));
        assert!(repeats.eq([true, true, false, false, false, false]));
    }

    #[test]
    fn a_number_is_repeated_by_the_same_number_as_wide() {
        let mut build = Build::new(&[128, 64]);
        let entry = build.block(&[]);
        let mut number = |value, ty| build.op(entry, Pcode::Const { value }, &[], ty);
        let five = Number::from(5_u32);
        // The lowest word of the second is that of the first.
        let numbers = [five, five | (ONE << 64), five, five].map(|value| (value, 0));
        let mut made = numbers.map(|(value, ty)| number(value, ty)).to_vec();
        made.extend([number(five, 1), number(five, 1)]);
        build.other(entry, &made, &[]);
        let mut function = build.done();

        assert_eq!(merge_repeats(&mut function), Ok(true));
        assert_eq!(
            text(&function),
            [concat!(
                "^0(): v0 = const 5; v1 = const 18446744073709551621; v4 = const 5; ",
                "other0(v0, v1, v0, v0, v4, v4)"
            )]
        );
    }

    #[test]
    fn a_repeat_out_of_reach_stays() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 1]);
        let (x, flag) = (build.argument(entry, 0), build.argument(entry, 1));
        let left = build.block(&[]);
        let right = build.block(&[]);
        build.split(entry, flag, (left, &[]), (right, &[]));
        let one = build.op(left, IntAdd, &[x, x], 0);
        build.other(left, &[one], &[]);
        let two = build.op(right, IntAdd, &[x, x], 0);
        build.other(right, &[two], &[]);
        let mut function = build.done();

        assert_eq!(merge_repeats(&mut function), Ok(false));
    }

    #[test]
    fn a_repeat_comes_into_reach_where_a_branch_leads_elsewhere() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 1]);
        let (x, flag) = (build.argument(entry, 0), build.argument(entry, 1));
        let (left, right) = (build.block(&[]), build.block(&[]));
        build.split(entry, flag, (left, &[]), (right, &[]));
        build.op(left, IntAdd, &[x, x], 0);
        build.branch(left, right, &[]);
        let two = build.op(right, IntAdd, &[x, x], 0);
        build.other(right, &[two], &[]);
        let mut function = build.done();
        assert_eq!(merge_repeats(&mut function), Ok(false));

        // Now the only way to the right is through the left.
        let edge = function.successor_edges(entry).nth(1).unwrap();
        function.redirect(edge, left).unwrap();
        assert_eq!(merge_repeats(&mut function), Ok(true));
    }

    #[test]
    fn a_load_nobody_reads_goes_and_the_next_round_takes_what_it_read() {
        let mut build = Build::new(&[64]);
        let entry = build.block(&[0]);
        let pointer = build.argument(entry, 0);
        let first = build.op(entry, Pcode::Load, &[pointer], 0);
        build.op(entry, Pcode::Load, &[first], 0);
        build.other(entry, &[], &[]);
        let mut function = build.done();

        // The first is still read by the second when its turn comes.
        assert_eq!(drop_unused_loads(&mut function), Ok(true));
        assert_eq!(text(&function), ["^0(v0): v1 = load(v0); other0()"]);
        assert_eq!(drop_unused_loads(&mut function), Ok(true));
        assert_eq!(text(&function), ["^0(v0): other0()"]);
        assert_eq!(drop_unused_loads(&mut function), Ok(false));
    }

    #[test]
    fn an_argument_read_through_its_low_half_is_made_that_wide() {
        let mut build = Build::new(&[64, 32]);
        let entry = build.block(&[0]);
        let wide = build.argument(entry, 0);
        let join = build.block(&[0]);
        let taken = build.argument(join, 0);
        build.branch(entry, join, &[wide]);
        let zero = build.constant(join, 0, 1);
        let low = build.op(join, SubPiece, &[taken, zero], 1);
        build.other(join, &[low], &[]);
        let mut function = build.done();

        assert_eq!(narrow_arguments(&mut function), Ok(true));
        assert_eq!(
            text(&function),
            [
                "^0(v0): v5 = const 0; v6 = SUBPIECE(v0, v5); br(v6) -> ^1",
                "^1(v4): v2 = const 0; other0(v4)",
            ]
        );
        assert_eq!(narrow_arguments(&mut function), Ok(false));
    }

    #[test]
    fn a_new_argument_is_made_as_wide_as_it_is_read() {
        let mut build = Build::new(&[64, 32]);
        let entry = build.block(&[0]);
        let next = build.block(&[]);
        build.branch(entry, next, &[]);
        let zero = build.constant(next, 0, 1);
        let end = build.other(next, &[zero], &[]);
        let (wide, mut function) = (build.argument(entry, 0), build.done());
        assert_eq!(narrow_arguments(&mut function), Ok(false));

        let taken = function.add_arg(next, function[wide].ty);
        let edge = function.successor_edges(entry).next().unwrap();
        function.append(edge, &[wide]).unwrap();
        let low = function.make(SubPiece, &[taken, zero], function[zero].ty);
        function.insert_before(low, end).unwrap();
        assert_eq!(narrow_arguments(&mut function), Ok(true));
    }

    /// A function whose second block reads the high half of what it takes, and the
    /// whole of it. With it, the two that read it.
    fn read_twice() -> (Function, [OpId; 2]) {
        let mut build = Build::new(&[64, 32]);
        let (entry, join) = (build.block(&[0]), build.block(&[0]));
        build.branch(entry, join, &[build.argument(entry, 0)]);
        let taken = build.argument(join, 0);
        let four = build.constant(join, 4, 1);
        let part = build.op(join, SubPiece, &[taken, four], 1);
        let whole = build.op(join, IntAdd, &[taken, taken], 0);
        build.other(join, &[part], &[]);
        let function = build.done();
        let readers = [part, whole].map(|value| function.maker(value).unwrap());
        (function, readers)
    }

    /// Have the part of a value begin with its first byte.
    fn begin_at_the_start(function: &mut Function, part: OpId) {
        let skipped = function[part].operands[1];
        let zero = function.make_constant(function[skipped].ty, ZERO);
        function.insert_before(zero, part).unwrap();
        function.set_operand(part, 1, function.result(zero));
    }

    #[test]
    fn an_argument_is_made_narrow_when_nothing_reads_the_whole_any_more() {
        let (mut function, [part, whole]) = read_twice();
        begin_at_the_start(&mut function, part);
        assert_eq!(narrow_arguments(&mut function), Ok(false));
        function.erase_op(whole, true).unwrap();
        assert_eq!(narrow_arguments(&mut function), Ok(true));
    }

    #[test]
    fn an_argument_is_made_narrow_when_its_high_half_is_read_no_more() {
        let (mut function, [part, whole]) = read_twice();
        function.erase_op(whole, true).unwrap();
        assert_eq!(narrow_arguments(&mut function), Ok(false));
        begin_at_the_start(&mut function, part);
        assert_eq!(narrow_arguments(&mut function), Ok(true));
    }

    #[test]
    fn an_argument_read_whole_keeps_its_width() {
        let mut build = Build::new(&[64, 32]);
        let entry = build.block(&[0]);
        let wide = build.argument(entry, 0);
        let join = build.block(&[0]);
        let taken = build.argument(join, 0);
        build.branch(entry, join, &[wide]);
        let zero = build.constant(join, 0, 1);
        let low = build.op(join, SubPiece, &[taken, zero], 1);
        build.other(join, &[low, taken], &[]);
        let mut function = build.done();

        assert_eq!(narrow_arguments(&mut function), Ok(false));
    }

    #[test]
    fn an_argument_keeps_its_width_for_a_reader_of_no_low_half() {
        // The high half, and a computation that only has a zero in the same place.
        for (opcode, second) in [(SubPiece, 4), (IntEqual, 0)] {
            let mut build = Build::new(&[64, 32]);
            let entry = build.block(&[0]);
            let wide = build.argument(entry, 0);
            let join = build.block(&[0]);
            let taken = build.argument(join, 0);
            build.branch(entry, join, &[wide]);
            let second = build.constant(join, second, 1);
            let read = build.op(join, opcode, &[taken, second], 1);
            build.other(join, &[read], &[]);
            let mut function = build.done();

            assert_eq!(narrow_arguments(&mut function), Ok(false), "{opcode:?}");
        }
    }
}

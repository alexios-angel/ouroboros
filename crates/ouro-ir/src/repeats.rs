//! Where one computation is made twice, the second where the first is in
//! reach, the first is kept.

use std::hash::Hasher;

use hashbrown::HashTable;
use rustc_hash::FxHasher;

use crate::Stop;
use crate::dominance::DominatorTree;
use crate::function::{BlockId, Function, OpId};
use crate::kinds::{Kind, Pcode, is_commutative};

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

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::{Build, text};
    use ouro_core::Opcode::{IntAdd, IntSub};
    use ouro_core::number::{Number, ONE};

    #[test]
    fn a_repeat_gives_way_to_the_first_in_reach() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0, 0]);
        let given = [0, 1].map(|index| build.argument(entry, index));
        let next = build.block(&[]);
        let side = build.block(&[]);
        let first = build.op(entry, IntAdd, &given, 0);
        build.branch(entry, next, &[]);
        // The same sum with its inputs the other way round, and a difference,
        // where the two ways round are not the same.
        let again = build.op(next, IntAdd, &[given[1], given[0]], 0);
        let other = build.op(next, IntSub, &[given[1], given[0]], 0);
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
}

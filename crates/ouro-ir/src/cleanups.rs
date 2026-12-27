//! The three clean-ups `simplify` runs after the rules: `narrow_arguments`,
//! `merge_repeats` and `drop_unused_loads` of `passes/pcode/simplify.py`.

use rustc_hash::FxHashMap;
use smallvec::SmallVec;

use crate::Stop;
use crate::dominance::DominatorTree;
use crate::function::{BlockId, Function, OpId, Operands, TypeId, Use, ValueId};
use crate::kinds::opcode::SUBPIECE;
use crate::kinds::{BOOL, CONST, Kind, LOAD, is_commutative, is_computation};
use crate::number::{Number, ZERO};

/// `narrow_arguments`: make a block's argument as narrow as the widest part
/// of it anyone reads. True if one was narrowed.
///
/// A 32 bit variable kept in a 64 bit register arrives widened and is read
/// through its low half; this gives it its own width back.
pub(crate) fn narrow_arguments(function: &mut Function) -> Result<bool, Stop> {
    let mut changed = false;
    let blocks: Vec<BlockId> = function.blocks_in_order().skip(1).collect();
    for block in blocks {
        // A narrowed argument takes the place of the wide one, so the places
        // of the arguments after it stay as they were.
        let arguments = function[block].args.clone();
        for (index, argument) in arguments.into_iter().enumerate() {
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
    let mut all_take_low_bytes = true;
    // Every reader is asked, as the Python asks every one before it decides.
    for reader in function.readers(argument) {
        let user = &function[reader.op];
        if user.results == 0 {
            all_take_low_bytes = false;
            continue;
        }
        let is_low_part = user.kind == SUBPIECE && reader.index == 0 && {
            let skip = user.operands.get(1).ok_or(Stop::NotRepeated(
                "a part is taken without saying from where",
            ))?;
            function.constant(*skip) == Some(ZERO)
        };
        if is_low_part {
            let width = function.size_of(function.result(reader.op))?;
            widest = widest.max(Some(width));
        } else {
            all_take_low_bytes = false;
        }
    }
    Ok(if all_take_low_bytes { widest } else { None })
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
        let cut = function.make(SUBPIECE, &[wide, function.result(zero)], narrow_type);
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
        if function[user].results == 0 {
            return Err(Stop::NotRepeated(
                "an argument being narrowed is read by a branch",
            ));
        }
        let part = function.result(user);
        if function.size_of(part)? == width {
            // The reader took just what the new argument is.
            if !function.is_in_a_block(user) {
                return Err(Stop::NotRepeated(
                    "an operation in no block reads an argument",
                ));
            }
            function.replace_all_uses_with(part, narrow);
            function.erase_op(user, true)?;
        } else {
            function.set_operand(user, 0, narrow);
        }
    }
    function.erase_arg(argument, true)
}

/// What two operations share when the second is a repeat of the first: `_key`.
#[derive(Clone, PartialEq, Eq, Hash)]
struct Key {
    kind: Kind,
    /// The type of the result. A flag is one bit whatever it is asked of.
    ty: Option<TypeId>,
    /// For a constant, its number.
    number: Number,
    /// What is read. Where the inputs may change places they are put in one
    /// order, so that both ways round are one key.
    inputs: Operands,
}

fn key_of(function: &Function, op: OpId) -> Option<Key> {
    let held = &function[op];
    // Asked only of what makes a value: an ending has no result to ask.
    let ty = || Some(function[function.result(op)].ty);
    match held.kind {
        CONST => Some(Key {
            kind: CONST,
            ty: ty(),
            number: held.number,
            inputs: Operands::new(),
        }),
        BOOL => Some(Key {
            kind: BOOL,
            ty: None,
            number: ZERO,
            inputs: held.operands.clone(),
        }),
        kind if is_computation(kind) => {
            let mut inputs = held.operands.clone();
            if is_commutative(kind) {
                inputs.sort_unstable();
            }
            Some(Key {
                kind,
                ty: ty(),
                number: ZERO,
                inputs,
            })
        }
        _ => None,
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

/// `merge_repeats`: where one computation is made twice, the second where the
/// first is in reach, keep the first. True if one went.
pub(crate) fn merge_repeats(function: &mut Function) -> Result<bool, Stop> {
    let Some(entry) = function.entry() else {
        return Ok(false);
    };
    let tree = DominatorTree::of(function, entry)?;
    let mut changed = false;
    // What has been made on the way to the block at hand, and the value it
    // made. The Python copies this for every block; here a block's own are
    // taken out again when the walk leaves it, which comes to the same.
    let mut seen: FxHashMap<Key, ValueId> = FxHashMap::default();
    let mut made: Vec<Key> = Vec::new();
    let mut walk = vec![Visit::Enter(entry)];
    while let Some(visit) = walk.pop() {
        let block = match visit {
            Visit::Enter(block) => block,
            Visit::Leave(from) => {
                for key in made.drain(from..) {
                    seen.remove(&key);
                }
                continue;
            }
        };
        let from = made.len();
        let ops: Vec<OpId> = function.ops_of(block).collect();
        for op in ops {
            let Some(key) = key_of(function, op) else {
                continue;
            };
            if let Some(first) = seen.get(&key) {
                function.replace_all_uses_with(function.result(op), *first);
                function.erase_op(op, true)?;
                changed = true;
            } else {
                seen.insert(key.clone(), function.result(op));
                made.push(key);
            }
        }
        // The last child is looked at first, as it is the last put on.
        walk.push(Visit::Leave(from));
        walk.extend(
            tree.children(block)
                .iter()
                .map(|child| Visit::Enter(*child)),
        );
    }
    Ok(changed)
}

/// `drop_unused_loads`: a read of memory nobody reads the result of goes.
/// True if one went.
pub(crate) fn drop_unused_loads(function: &mut Function) -> Result<bool, Stop> {
    let mut loads = Vec::new();
    for block in function.blocks_in_order() {
        loads.extend(
            function
                .ops_of(block)
                .filter(|op| function[*op].kind == LOAD),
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
    use crate::kinds::opcode::{INT_ADD, INT_SUB};

    #[test]
    fn a_repeat_gives_way_to_the_first_in_reach() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0, 0]);
        let (x, y) = (build.argument(entry, 0), build.argument(entry, 1));
        let next = build.block(&[]);
        let side = build.block(&[]);
        let first = build.op(entry, INT_ADD, &[x, y], 0);
        build.branch(entry, next, &[]);
        // The same sum with its inputs the other way round, and a difference,
        // where the two ways round are not the same.
        let again = build.op(next, INT_ADD, &[y, x], 0);
        let other = build.op(next, INT_SUB, &[y, x], 0);
        let used = build.op(next, INT_ADD, &[again, other], 0);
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
    fn a_repeat_out_of_reach_stays() {
        let mut build = Build::new(&[32, 8]);
        let entry = build.block(&[0, 1]);
        let (x, flag) = (build.argument(entry, 0), build.argument(entry, 1));
        let left = build.block(&[]);
        let right = build.block(&[]);
        build.split(entry, flag, (left, &[]), (right, &[]));
        let one = build.op(left, INT_ADD, &[x, x], 0);
        build.other(left, &[one], &[]);
        let two = build.op(right, INT_ADD, &[x, x], 0);
        build.other(right, &[two], &[]);
        let mut function = build.done();

        assert_eq!(merge_repeats(&mut function), Ok(false));
    }

    #[test]
    fn a_load_nobody_reads_goes_and_the_next_round_takes_what_it_read() {
        let mut build = Build::new(&[64]);
        let entry = build.block(&[0]);
        let pointer = build.argument(entry, 0);
        let first = build.op(entry, LOAD, &[pointer], 0);
        build.op(entry, LOAD, &[first], 0);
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
        let low = build.op(join, SUBPIECE, &[taken, zero], 1);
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
    fn an_argument_read_whole_keeps_its_width() {
        let mut build = Build::new(&[64, 32]);
        let entry = build.block(&[0]);
        let wide = build.argument(entry, 0);
        let join = build.block(&[0]);
        let taken = build.argument(join, 0);
        build.branch(entry, join, &[wide]);
        let zero = build.constant(join, 0, 1);
        let low = build.op(join, SUBPIECE, &[taken, zero], 1);
        build.other(join, &[low, taken], &[]);
        let mut function = build.done();

        assert_eq!(narrow_arguments(&mut function), Ok(false));
    }
}

//! Two of the clean-ups that run after the rules: [`narrow_arguments`] and
//! [`drop_unused_loads`].

use smallvec::SmallVec;

use crate::Stop;
use crate::function::{BlockId, Function, OpId, Use, ValueId};
use crate::kinds::Pcode;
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

/// A read of memory nobody reads the result of goes. True if one went.
pub(crate) fn drop_unused_loads(function: &mut Function) -> Result<bool, Stop> {
    let noted = function.due.loads.replace(Vec::new());
    let is_unused =
        |load: &OpId| function.is_in_a_block(*load) && !function.is_read(function.result(*load));
    if noted.is_some_and(|noted| !noted.iter().any(is_unused)) {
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
    use ouro_core::Opcode::{IntAdd, IntEqual};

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
        // One that is put in later goes as well.
        let ending = function[entry].last_op.unwrap();
        let new = function.make(Pcode::Load, &[pointer], function[pointer].ty);
        function.insert_before(new, ending).unwrap();
        assert_eq!(drop_unused_loads(&mut function), Ok(true));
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

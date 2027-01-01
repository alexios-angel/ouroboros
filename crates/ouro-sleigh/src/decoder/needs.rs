//! Which operations of an instruction are only there for its flags.
//!
//! Most instructions that work with numbers set every flag, and nearly always the next one
//! sets them again before anybody reads them. A quarter of all operations of a program does
//! nothing but that. So a form tells for each of its operations which flags it helps to
//! make, and those for flags that nobody reads are never filled in.

use std::{array, mem};

use ouro_core::Opcode;
use smallvec::SmallVec;

use crate::pcode::{Op, Ops, Varnode};

/// Some of the flags of a processor, a bit for each.
pub type Flags = u32;

/// All flags.
pub const ALL_FLAGS: Flags = Flags::MAX;

/// Stands for all else that an operation is there for. That is always wanted.
const MORE: Flags = 1 << MOST_FLAGS;

/// How many flags of a processor are told apart.
pub(super) const MOST_FLAGS: usize = 31;

/// What an instruction does with the flags.
#[derive(PartialEq, Eq, Debug)]
pub(super) struct Needs {
    /// For each of its operations the flags that it helps to make, as they are after the
    /// instruction. Without any when it is always made as a whole.
    pub of_ops: SmallVec<[Flags; 8]>,
    /// Those that it sets, whatever they were.
    sets: Flags,
    /// Those that it reads.
    reads: Flags,
}

/// What is known of the places that the operations further on read.
struct Ahead<'a> {
    flags: &'a [Varnode],
    unique: i64,
    /// For each flag what it is read for. At the end of the instruction that is the flag.
    flag_for: [Flags; MOST_FLAGS],
    /// The temporaries that are read, each with what for.
    temporaries: Vec<(Varnode, Flags)>,
}

impl Ahead<'_> {
    /// Note the operation before those that are known. Gives what it is there for.
    fn note(&mut self, op: Op<'_>) -> Flags {
        let made_for = op.output.map_or(MORE, |output| self.made_for(output));
        for input in op.inputs {
            self.read(input, made_for);
        }
        made_for
    }

    /// What something is made for.
    fn made_for(&mut self, output: &Varnode) -> Flags {
        if let Some(flag) = self.flags.iter().position(|flag| flag == output) {
            return mem::take(&mut self.flag_for[flag]);
        }
        if i64::from(output.space) != self.unique {
            return MORE;
        }
        let read = self.temporaries.iter();
        let read = read.filter(|(temporary, _)| temporary.overlaps(output));
        read.fold(0, |all, (_, read_for)| all | read_for)
    }

    fn read(&mut self, input: &Varnode, read_for: Flags) {
        if i64::from(input.space) == self.unique {
            self.temporaries.push((*input, read_for));
        }
        let flags = self.flags.iter().zip(&mut self.flag_for);
        for (_, flag_for) in flags.filter(|(flag, _)| flag.overlaps(input)) {
            *flag_for |= read_for;
        }
    }

    /// The flags for which something holds, by what they are read for and by their own bit.
    fn flags_that(&self, holds: impl Fn(Flags, Flags) -> bool) -> Flags {
        let all = self.flag_for.iter().enumerate();
        let bits = all.map(|(flag, flag_for)| (1 << flag, *flag_for));
        let found = bits.filter(|(bit, flag_for)| holds(*flag_for, *bit));
        found.fold(0, |all, (bit, _)| all | bit)
    }
}

/// Whether an operation goes on to the next one for sure, and says all that it does.
const fn is_plain(opcode: Opcode) -> bool {
    opcode.is_computation() || matches!(opcode, Opcode::Load | Opcode::Store)
}

/// Whether an operation may have anything read every flag: control leaves the function or
/// goes where nobody follows it here, or only the language knows what is done.
///
/// A call does not. No function is handed a flag, and the flags that are wanted after a call
/// are wanted before it too, for the callee may leave them as they are.
const fn may_read_all(opcode: Opcode) -> bool {
    use Opcode::{Branch, CBranch, Call, CallInd};
    !is_plain(opcode) && !matches!(opcode, Branch | CBranch | Call | CallInd)
}

impl Needs {
    /// What an instruction needs of which that is not known: it may read every flag.
    pub fn everything() -> Self {
        Self {
            of_ops: SmallVec::new(),
            sets: 0,
            reads: ALL_FLAGS,
        }
    }

    /// Those of an instruction that is always made as a whole, with these operations. `flags`
    /// are the registers that are flags.
    fn whole(ops: Ops<'_>, flags: &[Varnode]) -> Self {
        if ops.opcodes().any(may_read_all) {
            return Self::everything();
        }
        let is_read = |flag: &Varnode| {
            let mut inputs = ops.iter().flat_map(|op| op.inputs);
            inputs.any(|input| input.overlaps(flag))
        };
        let read = flags.iter().enumerate().filter(|(_, flag)| is_read(flag));
        Self {
            reads: read.fold(0, |all, (flag, _)| all | 1 << flag),
            ..Self::everything()
        }
    }

    /// Those of an instruction with these operations. Temporaries are in the space `unique`.
    pub fn of(ops: Ops<'_>, flags: &[Varnode], unique: i64) -> Self {
        if !ops.opcodes().all(is_plain) {
            return Self::whole(ops, flags);
        }
        let mut ahead = Ahead {
            flags,
            unique,
            flag_for: array::from_fn(|flag| 1 << flag),
            temporaries: Vec::new(),
        };
        let mut of_ops: SmallVec<_> = ops.iter().rev().map(|op| ahead.note(op)).collect();
        of_ops.reverse();
        Self {
            of_ops,
            sets: ahead.flags_that(|read_for, own| read_for & own == 0),
            reads: ahead.flags_that(|read_for, own| read_for & !own != 0),
        }
    }

    /// Whether the p-code of the instruction can wait until it is known which flags are wanted
    /// after it.
    pub fn can_wait(&self) -> bool {
        !self.of_ops.is_empty()
    }

    /// The flags that are wanted before the instruction, if these are wanted after it.
    pub const fn before(&self, after: Flags) -> Flags {
        after & !self.sets | self.reads
    }

    /// Whether all of its operations are needed, if these flags are wanted after it.
    pub const fn are_all_needed(&self, wanted: Flags) -> bool {
        self.sets & !wanted == 0
    }

    /// For each operation whether it is needed then.
    pub fn needed(&self, wanted: Flags) -> impl Iterator<Item = bool> {
        let of_ops = self.of_ops.iter();
        of_ops.map(move |made_for| made_for & (wanted | MORE) != 0)
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{BoolNot, Copy, IntAdd, IntCarry, IntEqual, Load, Store};

    use super::*;
    use crate::pcode::{Pcode, PcodeOp};

    const fn varnode(space: u32, offset: u64, size: u32) -> Varnode {
        Varnode {
            space,
            size,
            offset,
        }
    }

    const UNIQUE: i64 = 2;
    const CARRY: Varnode = varnode(1, 0x200, 1);
    const ZERO: Varnode = varnode(1, 0x206, 1);
    const SUM: Varnode = varnode(1, 0, 8);
    const OTHER: Varnode = varnode(1, 8, 8);
    const PART: Varnode = varnode(2, 0x104, 4);
    const WHOLE: Varnode = varnode(2, 0x100, 8);

    fn op(opcode: Opcode, output: Option<Varnode>, inputs: &[Varnode]) -> PcodeOp {
        PcodeOp {
            opcode,
            output,
            inputs: inputs.iter().copied().collect(),
        }
    }

    fn needs(ops: &[PcodeOp]) -> Needs {
        let ops: Pcode = ops.iter().collect();
        Needs::of(ops.all(), &[CARRY, ZERO], UNIQUE)
    }

    fn needed(needs: &Needs, wanted: Flags) -> Vec<bool> {
        needs.needed(wanted).collect()
    }

    #[test]
    fn what_only_makes_a_flag_is_needed_for_that_flag() {
        let add = needs(&[
            op(Load, Some(WHOLE), &[OTHER]),
            op(IntCarry, Some(CARRY), &[SUM, WHOLE]),
            op(IntAdd, Some(SUM), &[SUM, WHOLE]),
            op(Copy, Some(varnode(2, 0x200, 8)), &[SUM]),
            op(IntEqual, Some(ZERO), &[varnode(2, 0x200, 8), SUM]),
        ]);
        assert_eq!(needed(&add, 0), [true, false, true, false, false]);
        assert_eq!(needed(&add, 0b01), [true, true, true, false, false]);
        assert_eq!(needed(&add, 0b10), [true, false, true, true, true]);
        assert!(add.are_all_needed(0b11) && !add.are_all_needed(0b01));
        assert_eq!(add.before(ALL_FLAGS), !0b11);
    }

    #[test]
    fn a_temporary_is_needed_for_all_that_read_a_part_of_it() {
        let compare = needs(&[
            op(Load, Some(WHOLE), &[OTHER]),
            op(IntEqual, Some(ZERO), &[PART, PART]),
        ]);
        assert_eq!(needed(&compare, 0), [false, false]);
        assert_eq!(needed(&compare, 0b10), [true, true]);
        let store = needs(&[
            op(Copy, Some(WHOLE), &[OTHER]),
            op(Store, None, &[SUM, PART]),
        ]);
        assert_eq!(needed(&store, 0), [true, true]);
    }

    #[test]
    fn a_flag_that_is_read_is_wanted_before() {
        let add = needs(&[
            op(IntAdd, Some(SUM), &[SUM, CARRY]),
            op(Copy, Some(CARRY), &[ZERO]),
        ]);
        assert_eq!((add.before(0), add.before(0b01)), (0b11, 0b11));
        // It is wanted only if it is wanted afterwards.
        let not = needs(&[op(BoolNot, Some(CARRY), &[CARRY])]);
        assert_eq!((not.before(0), not.before(0b11)), (0, 0b11));
        // A place that is larger than a flag may hold it.
        let wide = varnode(1, 0x1FF, 4);
        let wide = needs(&[op(Copy, Some(wide), &[OTHER]), op(Copy, Some(SUM), &[wide])]);
        assert_eq!((wide.before(0), wide.before(0b11)), (0b01, 0b11));
    }

    #[test]
    fn a_jump_is_made_as_a_whole_and_reads_what_it_depends_on() {
        let jump = needs(&[
            op(Copy, Some(varnode(2, 0, 1)), &[ZERO]),
            op(Opcode::CBranch, None, &[SUM, varnode(2, 0, 1)]),
        ]);
        assert!(!jump.can_wait() && jump.are_all_needed(0));
        assert_eq!((jump.before(0), jump.before(0b101)), (0b10, 0b111));
    }

    #[test]
    fn a_call_reads_no_flag_and_may_leave_them_all() {
        let call = needs(&[
            op(Store, None, &[SUM, OTHER]),
            op(Opcode::Call, None, &[OTHER]),
        ]);
        assert!(!call.can_wait());
        assert_eq!((call.before(0), call.before(0b10)), (0, 0b10));
    }

    #[test]
    fn where_nobody_follows_every_flag_is_read() {
        for opcode in [Opcode::Return, Opcode::CallOther, Opcode::BranchInd] {
            let goes = needs(&[op(Copy, Some(CARRY), &[ZERO]), op(opcode, None, &[SUM])]);
            assert_eq!(goes, Needs::everything());
            assert!(!goes.can_wait() && goes.before(0) == ALL_FLAGS);
        }
    }
}

//! What is left for the folds of `settle` to find in a function. Nothing is
//! folded here.
//!
//! `settle` of `passes/pcode/known_bits.py` runs four folds after `simplify`:
//! `fold_loads`, `recover_switches` and `fold_branches` of that file, and
//! `propagate_constants` of `passes/pcode/dataflow.py`. Each looks the whole
//! function over and changes it where it finds what it is after, and most
//! functions hold nothing for any of them. [`nothing_for`] says which of the
//! four would find nothing in a function as it stands, and `settle` leaves
//! those out.
//!
//! A fold is said to find nothing only where that is sure. Where it is not
//! (a block left by an operation this crate knows nothing more of, a constant
//! of a type that is no plain integer, a computation the Python does not
//! answer for), nothing is said, and the fold looks for itself.

use crate::Host;
use crate::constants::Constants;
use crate::function::{Function, ValueId};
use crate::kinds::{Cf, Kind, Pcode};

/// `fold_loads` would find nothing.
const LOADS: i64 = 1 << 1;
/// `recover_switches` would find nothing.
const SWITCHES: i64 = 1 << 2;
/// `fold_branches` would find nothing.
const BRANCHES: i64 = 1 << 3;
/// `propagate_constants` would find nothing.
const CONSTANTS: i64 = 1 << 4;

/// The folds of `settle` by the Python's names for them, each with the bit
/// that says it would find nothing. The lowest bit of the same number is
/// `simplify`'s own answer. A test on the Python side holds these against
/// `passes/pcode/known_bits.py`.
pub const FOLDS: &[(&str, i64)] = &[
    ("fold_loads", LOADS),
    ("recover_switches", SWITCHES),
    ("fold_branches", BRANCHES),
    ("propagate_constants", CONSTANTS),
];

/// Which folds of `settle` would find nothing in `function`, as the bits of
/// [`FOLDS`].
pub(crate) fn nothing_for(function: &Function, host: &mut dyn Host) -> i64 {
    // A function with an operand that reads what was erased is never handed
    // back, and is nothing to judge.
    if function.erased_reads != 0 {
        return 0;
    }
    let mut nothing = 0;
    if !loads_from_a_constant(function) {
        nothing |= LOADS;
    }
    if !ends_in_a_computed_jump(function) {
        nothing |= SWITCHES;
    }
    if !tests_a_constant(function) {
        nothing |= BRANCHES;
    }
    // A stop says only that it is not known here what the fold would find.
    if matches!(Constants::of(function, host), Ok(found) if !found.would_be_written()) {
        nothing |= CONSTANTS;
    }
    nothing
}

/// Whether `fold_loads` has anything to look up: a load whose address is a
/// constant. What is stored there is the program's to say.
fn loads_from_a_constant(function: &Function) -> bool {
    function.blocks_in_order().any(|block| {
        function.ops_of(block).any(|op| {
            let held = &function[op];
            held.kind == Pcode::Load && is_constant(function, held.operands.first())
        })
    })
}

/// Whether `recover_switches` has a jump to look at: a block that ends in a
/// computed one.
fn ends_in_a_computed_jump(function: &Function) -> bool {
    function
        .blocks_in_order()
        .filter_map(|block| function[block].last_op)
        .any(|last| matches!(function[last].kind, Kind::Pcode(Pcode::BranchInd { .. })))
}

/// Whether `fold_branches` has a branch to fold: one two ways whose
/// condition is the flag of a constant.
fn tests_a_constant(function: &Function) -> bool {
    function
        .blocks_in_order()
        .filter_map(|block| function[block].last_op)
        .filter(|last| matches!(function[*last].kind, Kind::Cf(Cf::CondBranch { .. })))
        .filter_map(|last| function.maker(*function[last].operands.first()?))
        .any(|flag| {
            function[flag].kind == Pcode::Bool
                && is_constant(function, function[flag].operands.first())
        })
}

/// Whether an operand is there and reads what a constant made.
fn is_constant(function: &Function, operand: Option<&ValueId>) -> bool {
    operand.is_some_and(|value| function.constant(*value).is_some())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::BlockId;
    use crate::function::testing::Build;
    use crate::testing::Arithmetic;
    use ouro_core::Opcode::IntMult;

    /// The types of these tests, by their place: a word and a flag.
    const WIDTHS: &[i32] = &[32, 1];
    const WORD: usize = 0;
    const FLAG: usize = 1;
    const EVERY: i64 = LOADS | SWITCHES | BRANCHES | CONSTANTS;

    fn nothing(function: &Function) -> i64 {
        nothing_for(function, &mut Arithmetic)
    }

    #[test]
    fn a_function_that_only_computes_holds_nothing_for_any_fold() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let x = build.argument(entry, 0);
        let two = build.constant(entry, 2, WORD);
        let twice = build.op(entry, IntMult, &[x, two], WORD);
        build.other(entry, &[twice], &[]);
        assert_eq!(nothing(&build.done()), EVERY);
    }

    #[test]
    fn every_fold_has_a_bit_of_its_own_above_the_one_of_simplify() {
        let bits: Vec<i64> = FOLDS.iter().map(|(_, bit)| *bit).collect();
        assert_eq!(bits, [2, 4, 8, 16]);
        assert_eq!(bits.iter().sum::<i64>(), EVERY);
    }

    #[test]
    fn a_load_is_looked_up_only_when_its_address_is_a_constant() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let pointer = build.argument(entry, 0);
        let loaded = build.op(entry, Pcode::Load, &[pointer], WORD);
        build.other(entry, &[loaded], &[]);
        assert_eq!(nothing(&build.done()), EVERY);

        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[]);
        let address = build.constant(entry, 0x1000, WORD);
        let loaded = build.op(entry, Pcode::Load, &[address], WORD);
        build.other(entry, &[loaded], &[]);
        // What the load reads is no constant to anybody until it is looked up.
        assert_eq!(nothing(&build.done()), EVERY & !LOADS);
    }

    #[test]
    fn a_load_that_reads_nothing_is_not_looked_up() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[]);
        let loaded = build.op(entry, Pcode::Load, &[], WORD);
        build.other(entry, &[loaded], &[]);
        assert_eq!(nothing(&build.done()), EVERY);
    }

    #[test]
    fn a_computed_jump_is_for_the_switches_to_look_at() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let after = build.block(&[]);
        let target = build.argument(entry, 0);
        build.computed_jump(entry, target, &[after]);
        build.other(after, &[], &[]);
        assert_eq!(nothing(&build.done()), EVERY & !SWITCHES);
    }

    /// End `entry` in a test of `flag` that goes on to one of two blocks.
    fn tested(build: &mut Build, flag: ValueId, entry: BlockId) {
        let (then, other) = (build.block(&[]), build.block(&[]));
        build.split(entry, flag, (then, &[]), (other, &[]));
        build.other(then, &[], &[]);
        build.other(other, &[], &[]);
    }

    #[test]
    fn a_branch_on_the_flag_of_a_constant_is_for_two_folds() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[]);
        let one = build.constant(entry, 1, WORD);
        let flag = build.op(entry, Pcode::Bool, &[one], FLAG);
        tested(&mut build, flag, entry);
        // The flag is one number, so to constant propagation the branch goes
        // one way too.
        assert_eq!(nothing(&build.done()), LOADS | SWITCHES);
    }

    #[test]
    fn a_branch_on_a_flag_nobody_knows_is_for_neither() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let x = build.argument(entry, 0);
        let flag = build.op(entry, Pcode::Bool, &[x], FLAG);
        tested(&mut build, flag, entry);
        assert_eq!(nothing(&build.done()), EVERY);
    }

    #[test]
    fn only_a_flag_of_a_constant_is_a_condition_to_fold() {
        // The condition is made from a constant, but by no flag.
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let x = build.argument(entry, 0);
        let one = build.constant(entry, 1, WORD);
        let product = build.op(entry, IntMult, &[one, x], FLAG);
        tested(&mut build, product, entry);
        assert_eq!(nothing(&build.done()), EVERY);
    }

    #[test]
    fn only_a_branch_two_ways_is_one_to_fold() {
        // The block ends in an operation that reads the flag of a constant
        // and leads nowhere.
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[]);
        let one = build.constant(entry, 1, WORD);
        let flag = build.op(entry, Pcode::Bool, &[one], FLAG);
        build.other(entry, &[flag], &[]);
        assert_eq!(nothing(&build.done()), EVERY);
    }

    #[test]
    fn a_branch_on_a_constant_that_is_no_flag_is_left_to_the_constants() {
        // `fold_branches` only looks through a flag. A condition that is a
        // constant itself is constant propagation's to settle.
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[]);
        let one = build.constant(entry, 1, FLAG);
        tested(&mut build, one, entry);
        assert_eq!(nothing(&build.done()), EVERY & !CONSTANTS);
    }

    #[test]
    fn where_constant_propagation_stops_its_fold_is_left_to_look() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[]);
        let after = build.block(&[]);
        build.other(entry, &[], &[after]);
        build.other(after, &[], &[]);
        assert_eq!(nothing(&build.done()), EVERY & !CONSTANTS);
    }

    #[test]
    fn a_function_that_reads_what_was_erased_is_not_judged() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[]);
        build.other(entry, &[], &[]);
        let mut function = build.done();
        function.erased_reads = 1;
        assert_eq!(nothing(&function), 0);
    }
}

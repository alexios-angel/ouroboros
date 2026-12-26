//! The rounds of `simplify`: `simplify` of `passes/pcode/simplify.py`.

use crate::cleanups::{drop_unused_loads, merge_repeats, narrow_arguments};
use crate::function::Function;
use crate::regions::clean_regions;
use crate::rewrite::{Apply, run_rules};
use crate::{Host, Stop};

/// How many rounds are run at most before the function is said not to have
/// come to rest.
const ROUNDS: usize = 64;

/// Run the rules of the groups asked and the clean-ups until the function
/// stops changing.
///
/// True when the function came to rest: in the last round every rule was
/// asked of every computation and had nothing to say, and no clean-up touched
/// anything.
pub(crate) fn simplify(
    function: &mut Function,
    host: &mut dyn Host,
    apply: &mut Apply,
) -> Result<bool, Stop> {
    for _ in 0..ROUNDS {
        let mut changed = run_rules(function, host, apply)?;
        changed |= narrow_arguments(function)?;
        changed |= merge_repeats(function)?;
        changed |= drop_unused_loads(function)?;
        let cleaned = clean_regions(function, host)?;
        if !(changed || cleaned.changed) {
            // An argument nobody read may have gone without counting as a
            // change. The rounds end here all the same, but the rules have
            // not seen the function as it now is.
            return Ok(!cleaned.uncounted);
        }
    }
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Group;
    use crate::function::testing::{Build, text};
    use crate::kinds::opcode::{COPY, INT_ADD, INT_AND, INT_MULT, INT_XOR};
    use crate::testing::Arithmetic;

    #[test]
    fn rules_and_clean_ups_take_turns_until_nothing_changes() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let two = build.constant(entry, 2, 0);
        let three = build.constant(entry, 3, 0);
        let five = build.op(entry, INT_ADD, &[two, three], 0);
        let copy = build.op(entry, COPY, &[x], 0);
        let sum = build.op(entry, INT_ADD, &[five, copy], 0);
        build.other(entry, &[sum], &[]);
        let mut function = build.done();

        // 2 + 3 is folded, the copy is its input, the constant goes right,
        // and the constants that are left over are dead.
        let mut apply = Apply::new(&[Group::Simplify]);
        assert_eq!(
            simplify(&mut function, &mut Arithmetic, &mut apply),
            Ok(true)
        );
        assert_eq!(
            text(&function),
            ["^0(v0): v6 = const 5; v7 = INT_ADD(v0, v6); other0(v7)"]
        );
        assert_eq!(
            simplify(&mut function, &mut Arithmetic, &mut apply),
            Ok(true)
        );
    }

    /// (x ^ y) + 2 * (x & y), which is x + y.
    fn hidden_sum() -> Function {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0, 0]);
        let (x, y) = (build.argument(entry, 0), build.argument(entry, 1));
        let two = build.constant(entry, 2, 0);
        let either = build.op(entry, INT_XOR, &[x, y], 0);
        let both = build.op(entry, INT_AND, &[x, y], 0);
        let twice = build.op(entry, INT_MULT, &[both, two], 0);
        let sum = build.op(entry, INT_ADD, &[either, twice], 0);
        build.other(entry, &[sum], &[]);
        build.done()
    }

    #[test]
    fn only_the_rules_of_the_groups_asked_are_asked() {
        // The groups before `mba` have nothing to say of the sum.
        let mut function = hidden_sum();
        let before = text(&function);
        let mut apply = Apply::new(&[Group::Simplify, Group::KnownBits]);
        assert_eq!(
            simplify(&mut function, &mut Arithmetic, &mut apply),
            Ok(true)
        );
        assert_eq!(text(&function), before);

        // With it the sum is found, and the clean-ups take away what hid it.
        let groups = [
            Group::Simplify,
            Group::KnownBits,
            Group::Mba { variables: 3 },
        ];
        assert_eq!(
            simplify(&mut function, &mut Arithmetic, &mut Apply::new(&groups)),
            Ok(true)
        );
        assert_eq!(
            text(&function),
            ["^0(v0, v1): v7 = INT_ADD(v0, v1); other0(v7)"]
        );
    }
}

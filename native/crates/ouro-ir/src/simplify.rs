//! The rounds of `simplify`: `simplify` of `passes/simplify.py`.

use crate::cleanups::{drop_unused_loads, merge_repeats, narrow_arguments};
use crate::function::Function;
use crate::regions::clean_regions;
use crate::rewrite::run_rules;
use crate::{Host, Stop};

/// How many rounds are run at most before the function is said not to have
/// come to rest.
const ROUNDS: usize = 64;

/// Run the rules and the clean-ups until the function stops changing.
///
/// True when the function came to rest: in the last round every rule was
/// asked of every computation and had nothing to say, and no clean-up touched
/// anything.
pub(crate) fn simplify(function: &mut Function, host: &mut dyn Host) -> Result<bool, Stop> {
    for _ in 0..ROUNDS {
        let mut changed = run_rules(function, host)?;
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
    use crate::function::testing::{Build, text};
    use crate::kinds::opcode::{COPY, INT_ADD};
    use crate::number::{Number, ZERO, mask};

    /// A host that can add, which is all these tests fold.
    struct Adds;

    impl Host for Adds {
        fn evaluate(
            &mut self,
            opcode: u32,
            values: &[Number],
            _: &[u32],
            size: u32,
        ) -> Result<Option<Number>, Stop> {
            let mask = mask(size).ok_or(Stop::NotRepeated("too wide for this test"))?;
            Ok((opcode == INT_ADD).then(|| {
                values
                    .iter()
                    .fold(ZERO, |sum, value| sum.wrapping_add(*value))
                    & mask
            }))
        }

        fn extras(&mut self, _: u32) -> Result<u32, Stop> {
            Ok(0)
        }
    }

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
        assert_eq!(simplify(&mut function, &mut Adds), Ok(true));
        assert_eq!(
            text(&function),
            ["^0(v0): v6 = const 5; v7 = INT_ADD(v0, v6); other0(v7)"]
        );
        assert_eq!(simplify(&mut function, &mut Adds), Ok(true));
    }
}

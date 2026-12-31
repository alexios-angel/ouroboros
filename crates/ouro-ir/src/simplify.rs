//! The rules and the clean-ups, round after round.

use crate::Stop;
use crate::cleanups::{drop_unused_loads, narrow_arguments};
use crate::function::Function;
use crate::regions::clean_regions;
use crate::repeats::merge_repeats;
use crate::rewrite::{Apply, run_rules};

/// How many rounds are run at most before the function is said not to have
/// come to rest.
const ROUNDS: usize = 64;

/// Run the rules of the groups asked and the clean-ups until the function
/// stops changing.
///
/// True when the function came to rest: in the last round every rule was
/// asked of every computation and had nothing to say, and no clean-up touched
/// anything.
pub(crate) fn simplify(function: &mut Function, apply: &mut Apply) -> Result<bool, Stop> {
    for _ in 0..ROUNDS {
        let mut changed = run_rules(function, apply)?;
        changed |= narrow_arguments(function)?;
        changed |= merge_repeats(function)?;
        changed |= drop_unused_loads(function)?;
        let cleaned = clean_regions(function)?;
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
mod again;

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Group;
    use crate::function::testing::{Build, text};
    use crate::function::{BlockId, ValueId};
    use ouro_core::Opcode::{
        Copy, IntAdd, IntAnd, IntEqual, IntMult, IntSub, IntXor, IntZExt, Piece, SubPiece,
    };

    #[test]
    fn rules_and_clean_ups_take_turns_until_nothing_changes() {
        let mut build = Build::new(&[32]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let two = build.constant(entry, 2, 0);
        let three = build.constant(entry, 3, 0);
        let five = build.op(entry, IntAdd, &[two, three], 0);
        let copy = build.op(entry, Copy, &[x], 0);
        let sum = build.op(entry, IntAdd, &[five, copy], 0);
        build.other(entry, &[sum], &[]);
        let mut function = build.done();

        // 2 + 3 is folded, the copy is its input, the constant goes right,
        // and the constants that are left over are dead.
        let mut apply = Apply::new(&[Group::Simplify]);
        assert_eq!(simplify(&mut function, &mut apply), Ok(true));
        assert_eq!(
            text(&function),
            ["^0(v0): v6 = const 5; v7 = INT_ADD(v0, v6); other0(v7)"]
        );
        assert_eq!(simplify(&mut function, &mut apply), Ok(true));
    }

    #[test]
    fn what_a_clean_up_does_is_for_the_rules_to_look_at() {
        // Two ways hand on a number they widened, of which only the low word is
        // read. So each hands on that word of it, and no rule had a say in that.
        let mut build = Build::new(&[32, 64, 8]);
        let entry = build.block(&[0, 0]);
        let ways = [(); 2].map(|()| build.block(&[]));
        let meet = build.block(&[1]);
        build.split(
            entry,
            build.argument(entry, 0),
            (ways[0], &[]),
            (ways[1], &[]),
        );
        for (index, way) in ways.into_iter().enumerate() {
            let wide = build.op(way, IntZExt, &[build.argument(entry, index)], 1);
            build.branch(way, meet, &[wide]);
        }
        let none = build.constant(meet, 0, 2);
        let low = build.op(meet, SubPiece, &[build.argument(meet, 0), none], 0);
        build.other(meet, &[low, none], &[]);
        let mut function = build.done();
        assert_eq!(simplify(&mut function, &mut Apply::new(&EVERY)), Ok(true));
        assert_eq!(
            text(&function),
            [
                "^0(v0, v1): cond_br(v0, v0, v1) -> ^1 ^1",
                "^1(v12): br() -> ^3",
                "^3(): v5 = const 0; other0(v12, v5)"
            ]
        );
    }

    /// Every rule there is.
    pub(super) const EVERY: [Group; 4] = [
        Group::Simplify,
        Group::KnownBits,
        Group::Mba { variables: 3 },
        Group::DoublePrec,
    ];

    /// What every rule there is makes of a value of so many bits and what is
    /// computed of it.
    fn made_of(width: i32, compute: fn(&mut Build, BlockId, ValueId) -> Vec<ValueId>) -> String {
        let mut build = Build::new(&[width, 8]);
        let entry = build.block(&[0]);
        let x = build.argument(entry, 0);
        let read = compute(&mut build, entry, x);
        build.other(entry, &read, &[]);
        let mut function = build.done();
        assert_eq!(simplify(&mut function, &mut Apply::new(&EVERY)), Ok(true));
        text(&function).concat()
    }

    #[test]
    fn constants_of_values_wider_than_a_number_are_joined() {
        let made = made_of(1024, |build, entry, x| {
            let [three, five] = [3, 5].map(|number| build.constant(entry, number, 0));
            let nothing = build.op(entry, IntXor, &[x, x], 0);
            let more = build.op(entry, IntAdd, &[x, three], 0);
            let most = build.op(entry, IntAdd, &[more, five], 0);
            let is_two = build.op(entry, IntEqual, &[more, five], 1);
            vec![nothing, most, is_two]
        });
        assert_eq!(
            made,
            "^0(v0): v7 = const 0; v8 = const 8; v9 = INT_ADD(v0, v8); v10 = const 2; \
             v11 = INT_EQUAL(v0, v10); other0(v7, v9, v11)"
        );
    }

    #[test]
    fn no_constant_below_zero_is_wider_than_a_number() {
        let below_zero = |build: &mut Build, entry, x| {
            let [two, three] = [2, 3].map(|number| build.constant(entry, number, 0));
            let less = build.op(entry, IntSub, &[x, three], 0);
            let more = build.op(entry, IntAdd, &[x, three], 0);
            let is_below = build.op(entry, IntEqual, &[more, two], 1);
            vec![less, is_below]
        };
        assert_eq!(
            made_of(64, below_zero),
            "^0(v0): v6 = const 18446744073709551613; v7 = INT_ADD(v0, v6); \
             v8 = const 18446744073709551615; v9 = INT_EQUAL(v0, v8); other0(v7, v9)"
        );
        assert_eq!(
            made_of(1024, below_zero),
            "^0(v0): v1 = const 2; v2 = const 3; v3 = INT_SUB(v0, v2); v4 = INT_ADD(v0, v2); \
             v5 = INT_EQUAL(v4, v1); other0(v3, v5)"
        );
    }

    #[test]
    fn nothing_is_known_of_the_bits_of_a_value_wider_than_a_number() {
        let mut build = Build::new(&[1024, 512, 32]);
        let entry = build.block(&[1, 1]);
        let (high, low) = (build.argument(entry, 0), build.argument(entry, 1));
        let half = build.constant(entry, 64, 2);
        let whole = build.op(entry, Piece, &[high, low], 0);
        let top = build.op(entry, SubPiece, &[whole, half], 1);
        let masked = build.op(entry, IntAnd, &[whole, whole], 0);
        build.other(entry, &[top, masked], &[]);
        let mut function = build.done();

        assert_eq!(simplify(&mut function, &mut Apply::new(&EVERY)), Ok(true));
        // The parts of it are found all the same.
        assert_eq!(
            text(&function),
            ["^0(v0, v1): v3 = PIECE(v0, v1); other0(v0, v3)"]
        );
    }

    /// (x ^ y) + 2 * (x & y), which is x + y, of numbers so many bits wide.
    fn hidden_sum(width: i32) -> Function {
        let mut build = Build::new(&[width]);
        let entry = build.block(&[0, 0]);
        let (x, y) = (build.argument(entry, 0), build.argument(entry, 1));
        let two = build.constant(entry, 2, 0);
        let either = build.op(entry, IntXor, &[x, y], 0);
        let both = build.op(entry, IntAnd, &[x, y], 0);
        let twice = build.op(entry, IntMult, &[both, two], 0);
        let sum = build.op(entry, IntAdd, &[either, twice], 0);
        build.other(entry, &[sum], &[]);
        build.done()
    }

    #[test]
    fn only_the_rules_of_the_groups_asked_are_asked() {
        // The groups before `mba` have nothing to say of the sum.
        let mut function = hidden_sum(32);
        let before = text(&function);
        let mut apply = Apply::new(&[Group::Simplify, Group::KnownBits]);
        assert_eq!(simplify(&mut function, &mut apply), Ok(true));
        assert_eq!(text(&function), before);

        // With it the sum is found, and the clean-ups take away what hid it.
        assert_eq!(simplify(&mut function, &mut Apply::new(&EVERY)), Ok(true));
        assert_eq!(
            text(&function),
            ["^0(v0, v1): v7 = INT_ADD(v0, v1); other0(v7)"]
        );

        // One wider than a number is left as it is.
        let mut function = hidden_sum(520);
        let before = text(&function);
        assert_eq!(simplify(&mut function, &mut Apply::new(&EVERY)), Ok(true));
        assert_eq!(text(&function), before);
    }
}

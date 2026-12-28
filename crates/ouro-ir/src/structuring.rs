//! A function's blocks and branches raised to structured control flow:
//! `Structuring.apply` of `passes/pcode/structuring.py`.

use crate::function::Function;
use crate::kinds::{Kind, Pcode};
use crate::{Stop, cfg_to_scf, loop_guards, nested, regions, tidy_scf, wire};

/// How far to take a function through `Structuring.apply`. The stops exist
/// so that a test can hold each step against the Python's alone; `ouro`
/// itself only asks for the last.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub enum Until {
    /// `simplify_regions`: the one pass of clean-ups the pass begins with.
    Cleaned,
    /// `lift` of `passes/graph/cfg_to_scf.py`.
    Lifted,
    /// `recover_loop_guards` of `passes/graph/loop_guards.py`.
    Guarded,
    /// `tidy` of `passes/pcode/tidy_scf.py`, which is the last the pass does to
    /// a function.
    Tidied,
}

impl Until {
    /// The stop the Python names by this number.
    #[must_use]
    pub const fn from_number(number: u32) -> Option<Self> {
        Some(match number {
            0 => Self::Cleaned,
            1 => Self::Lifted,
            2 => Self::Guarded,
            3 => Self::Tidied,
            _ => return None,
        })
    }
}

/// Take a function through the pass as far as `until` says, and describe
/// what is left of it: as blocks of one region after the clean-ups, and
/// region by region from the lifting on.
pub(crate) fn apply(function: &mut Function, until: Until) -> Result<Vec<i64>, Stop> {
    regions::clean_regions(function)?;
    if until == Until::Cleaned {
        return wire::write(function, 0);
    }
    let computed_jump = function
        .blocks_in_order()
        .flat_map(|block| function.ops_of(block))
        .any(|op| matches!(function[op].kind, Kind::Pcode(Pcode::BranchInd { .. })));
    if computed_jump {
        return Err(Stop::NotRepeated("a computed jump is not resolved"));
    }
    cfg_to_scf::lift(function)?;
    if until == Until::Lifted {
        nested::check_lifted(function)?;
        return wire::write(function, 0);
    }
    // The steps from here on take the function to be as the lifting leaves
    // one, and keep it so.
    nested::check_lifted(function)?;
    loop_guards::recover_loop_guards(function)?;
    if until == Until::Tidied {
        tidy_scf::tidy(function)?;
    }
    wire::write(function, 0)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::Build;
    use crate::kinds::Described;
    use crate::nested::testing::structured;
    use ouro_core::number::ZERO;

    fn taken(mut function: Function, until: Until) -> Result<Vec<i64>, Stop> {
        apply(&mut function, until)
    }

    #[test]
    fn the_stops_are_the_numbers_the_python_names_them_by() {
        assert_eq!(Until::from_number(0), Some(Until::Cleaned));
        assert_eq!(Until::from_number(1), Some(Until::Lifted));
        assert_eq!(Until::from_number(2), Some(Until::Guarded));
        assert_eq!(Until::from_number(3), Some(Until::Tidied));
        assert_eq!(Until::from_number(4), None);
    }

    /// A first block that leads to a second, and a third that nothing
    /// reaches.
    fn with_a_block_nothing_reaches() -> Function {
        let mut build = Build::new(&[32]);
        let (entry, after, orphan) = (build.block(&[]), build.block(&[]), build.block(&[]));
        build.branch(entry, after, &[]);
        build.other(after, &[], &[]);
        build.branch(orphan, after, &[]);
        build.done()
    }

    #[test]
    fn a_function_is_cleaned_and_then_lifted() {
        // The lifting alone refuses a block that nothing reaches.
        let mut function = with_a_block_nothing_reaches();
        assert!(cfg_to_scf::lift(&mut function).is_err());

        // Cleaned, it has the two blocks that can run.
        let cleaned = taken(with_a_block_nothing_reaches(), Until::Cleaned).unwrap();
        assert_eq!(cleaned[4..8], [0, 1, -1, 2]);
        // Lifted, the two blocks that are left are one. No type is new. One
        // operation is: the constant the way out was first led to by, of the
        // type that was written, which makes the one new value. The one
        // region has block 0, which holds the constant and the second
        // operation that was written. Neither reads, and nobody reads the
        // constant.
        let lifted = taken(with_a_block_nothing_reaches(), Until::Lifted).unwrap();
        let (place, _) = Described::of(&structured(ZERO)).unwrap();
        let constant = 200 + place as i64;
        #[rustfmt::skip]
        let expected = [
            0,
            0,
            1, constant, 0, 1, 1, 8, 0, 1, 0,
            1, 0, 3, 0,
            0, 1,
            -1, 1, 0, 0, 2, 3, 1,
            0, 0, 0, 0,
            0,
            0,
        ];
        assert_eq!(lifted, expected);
    }

    #[test]
    fn a_computed_jump_is_left_to_the_python() {
        let jumping = || {
            let mut build = Build::new(&[32]);
            let (entry, after) = (build.block(&[0]), build.block(&[]));
            let target = build.argument(entry, 0);
            build.computed_jump(entry, target, &[after]);
            build.other(after, &[], &[]);
            build.done()
        };
        // The clean-ups have nothing against it.
        assert!(taken(jumping(), Until::Cleaned).is_ok());
        assert_eq!(
            taken(jumping(), Until::Lifted),
            Err(Stop::NotRepeated("a computed jump is not resolved"))
        );
    }
}

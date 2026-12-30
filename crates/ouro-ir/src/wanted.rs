//! Whether something with an effect depends on every argument of a block, told
//! without a look at the whole function.
//!
//! [`crate::liveness`] goes from all that has an effect back to what it reads.
//! This goes the other way, from an argument to its readers, and mostly gets to
//! something with an effect after a few of them.

use smallvec::{SmallVec, smallvec};

use crate::function::{Function, Use, ValueId};
use crate::kinds::Does;

/// Whether something with an effect depends on each argument of a block after
/// the first, in a function that holds no regions. A yes is always right. A no
/// may also mean that it takes too long to tell.
pub(crate) fn is_every_argument_wanted(function: &Function) -> bool {
    let mut search = Search {
        function,
        wanted: vec![false; function.values.len()],
        looks: function.ops.len(),
    };
    let blocks = function.blocks_in_order().skip(1);
    let mut asked: Vec<ValueId> = blocks
        .flat_map(|block| &function[block].args)
        .copied()
        .collect();
    // What an argument is handed to is mostly further down.
    asked.reverse();
    while !asked.is_empty() {
        let before = asked.len();
        asked.retain(|argument| !search.finds_an_effect(*argument));
        if asked.len() == before {
            return false;
        }
    }
    true
}

/// Values that wait to be asked who reads them.
type Values = SmallVec<[ValueId; 16]>;

/// What is known of the arguments while they are asked.
struct Search<'a> {
    function: &'a Function,
    /// Whether an argument is known to be wanted, by the number of the value.
    wanted: Vec<bool>,
    /// How many more readers are looked at before the search is given up.
    looks: usize,
}

impl Search<'_> {
    /// Whether an argument, or what is computed from it, is read by something
    /// with an effect or handed to an argument that is known to be wanted.
    fn finds_an_effect(&mut self, argument: ValueId) -> bool {
        let mut waiting = smallvec![argument];
        while self.looks > 0
            && let Some(value) = waiting.pop()
        {
            if self.is_read_for_an_effect(value, &mut waiting) {
                self.wanted[argument.index()] = true;
                return true;
            }
        }
        false
    }

    /// The same of a value and what reads it itself. What is computed from it is
    /// added to what waits to be asked.
    fn is_read_for_an_effect(&mut self, value: ValueId, waiting: &mut Values) -> bool {
        let function = self.function;
        for reader in function.readers(value) {
            self.looks = self.looks.saturating_sub(1);
            if function[reader.op].kind.does() == Does::Computes {
                waiting.extend(function.results(reader.op));
            } else if self.has_a_use_for_it(reader) {
                return true;
            }
        }
        false
    }

    /// Whether what does more than compute has a use for what it reads. A branch
    /// has none for what it hands to an argument that nothing wants.
    fn has_a_use_for_it(&self, reader: Use) -> bool {
        let function = self.function;
        // A switch reads all of it, as `Function::handed` says.
        let is_branch = function.is_branch(Some(reader.op));
        let taken = is_branch.then(|| function.handed_on_as(reader)).flatten();
        taken.is_none_or(|argument| self.wanted[argument.index()])
    }
}

#[cfg(test)]
mod tests {
    use proptest::prelude::*;

    use super::*;
    use crate::function::testing::Build;
    use crate::liveness::{Liveness, delete_dead};
    use crate::regions::erase_unreachable_blocks;
    use crate::testing::made_up::{chances, made_up};
    use ouro_core::Opcode::IntAdd;

    proptest! {
        #[test]
        fn an_argument_that_is_wanted_is_live(chances in chances()) {
            let mut function = made_up(&chances);
            erase_unreachable_blocks(&mut function).unwrap();
            let every = is_every_argument_wanted(&function);
            let live = Liveness::of(&function).unwrap();
            prop_assert!(!every || !delete_dead(&mut function, &live).unwrap().dropped);
        }
    }

    /// A loop that adds to a number on each way round, and leaves with it if
    /// `it_leaves`.
    fn a_loop(it_leaves: bool) -> Function {
        let mut build = Build::new(&[32, 8]);
        let first = build.block(&[0, 1]);
        let [x, flag] = [0, 1].map(|index| build.argument(first, index));
        let [head, after] = [&[0][..], &[]].map(|types| build.block(types));
        build.branch(first, head, &[x]);
        let taken = build.argument(head, 0);
        let sum = build.op(head, IntAdd, &[taken, x], 0);
        build.split(head, flag, (head, &[sum]), (after, &[]));
        build.other(after, &[sum][usize::from(!it_leaves)..], &[]);
        build.done()
    }

    #[test]
    fn what_only_goes_round_in_a_circle_is_not_wanted() {
        assert!(is_every_argument_wanted(&a_loop(true)));
        assert!(!is_every_argument_wanted(&a_loop(false)));
    }
}

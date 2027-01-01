//! What something with an effect still depends on, told from where a function changed.
//!
//! [`crate::liveness`] goes from all that has an effect back to what it reads, and so
//! through the whole function. Once it took away what was dead, every value leads on to
//! something with an effect. One that no longer does leads on to an argument that nothing
//! reads, or round in a circle that holds an argument. If none there is new, something in
//! the circle led out of it before, and lost a reader or is handed on elsewhere since. So
//! this asks only those and the new arguments, no number, and nothing else that was made
//! since. It mostly gets from each to something with an effect after a few readers. What
//! does not is dead, and then what it read is asked as well.

use smallvec::SmallVec;

use crate::function::{BlockId, Def, Function, ValueId};
use crate::kinds::Does;
use crate::liveness::Liveness;

/// What is still live in a function that holds no regions. All of it was, until
/// something changed for these values. None if that takes longer to tell than a look at
/// the whole function.
pub(crate) fn still_live(function: &Function, changed: Vec<ValueId>) -> Option<Liveness> {
    if changed.is_empty() {
        return Some(Liveness::default());
    }
    Search::of(function, changed).live()
}

/// The values met from one that is asked, each with the place in this list of the one it
/// was met from.
type Way = SmallVec<[(ValueId, usize); 16]>;

/// The search for what is dead.
struct Search<'a> {
    function: &'a Function,
    /// The values that are still to be asked.
    asked: Vec<ValueId>,
    /// Whether a value is known to be live, by its number.
    wanted: Vec<bool>,
    /// Whether a value was met from the one that is asked now, or is dead.
    met: Vec<bool>,
    live: Liveness,
    /// How many more readers are looked at before the search is given up.
    looks: usize,
}

impl<'a> Search<'a> {
    fn of(function: &'a Function, asked: Vec<ValueId>) -> Self {
        Self {
            function,
            asked,
            wanted: vec![false; function.values.len()],
            met: vec![false; function.values.len()],
            live: Liveness::default(),
            looks: function.ops.len(),
        }
    }

    fn live(mut self) -> Option<Liveness> {
        while let Some(value) = self.asked.pop() {
            let is_known = self.wanted[value.index()] || self.met[value.index()];
            if !is_known && self.could_go(value) {
                self.ask(value)?;
            }
        }
        Some(self.live)
    }

    /// Whether a value is there, and goes if nothing with an effect depends on it.
    fn could_go(&self, value: ValueId) -> bool {
        let function = self.function;
        match function[value].def {
            Def::Result { op, .. } => {
                function.is_in_a_block(op) && function[op].kind.does() == Does::Computes
            }
            Def::Argument { block, index } => {
                let held = &function[block];
                // A function keeps what it is given.
                held.region.is_some()
                    && function.entry() != Some(block)
                    && held.args.get(index as usize) == Some(&value)
            }
        }
    }

    /// Tell whether something with an effect depends on a value. If nothing does, all
    /// that is met from it is dead.
    fn ask(&mut self, value: ValueId) -> Option<()> {
        let mut way = Way::new();
        self.meet(value, 0, &mut way);
        let mut at = 0;
        while at < way.len() {
            if self.is_wanted(at, &mut way)? {
                self.know_of(&way, at);
                return Some(());
            }
            at += 1;
        }
        let is_always_read = |(value, _): &(ValueId, usize)| self.is_always_read(*value);
        let Some(at) = way.iter().position(is_always_read) else {
            return way.into_iter().try_for_each(|(value, _)| self.lose(value));
        };
        self.know_of(&way, at);
        Some(())
    }

    /// Come to a value, and with it to all that the same operation makes. True if it is
    /// known to be live.
    fn meet(&mut self, value: ValueId, from: usize, way: &mut Way) -> bool {
        let mut meet = |value: ValueId| {
            if !self.wanted[value.index()] && !std::mem::replace(&mut self.met[value.index()], true)
            {
                way.push((value, from));
            }
            self.wanted[value.index()]
        };
        match self.function.maker(value) {
            Some(op) => self.function.results(op).any(meet),
            None => meet(value),
        }
    }

    /// Whether something with an effect reads a value that was met, or what is computed
    /// from it or what it is handed on as is known to be live. If not, all those are met.
    fn is_wanted(&mut self, at: usize, way: &mut Way) -> Option<bool> {
        let function = self.function;
        for reader in function.readers(way[at].0) {
            self.looks = self.looks.checked_sub(1)?;
            let next = if function[reader.op].kind.does() == Does::Computes {
                function.results(reader.op).next()
            } else if function.is_branch(Some(reader.op)) {
                function.handed_on_as(reader)
            } else {
                None
            };
            if next.is_none_or(|next| self.meet(next, at, way)) {
                return Some(true);
            }
        }
        Some(false)
    }

    /// Whether an ending leads to the block of an argument that is no branch: such a one
    /// is taken to read all it hands on, and all that is taken there.
    fn is_always_read(&self, value: ValueId) -> bool {
        let Def::Argument { block, .. } = self.function[value].def else {
            return false;
        };
        let mut endings = self.function.branches_to(block);
        endings.any(|ending| !self.function.is_branch(Some(ending.op)))
    }

    /// A value that was met is live, and so is each on the way to it. Of the others
    /// nothing is known.
    fn know_of(&mut self, way: &Way, mut at: usize) {
        for (value, _) in way {
            self.met[value.index()] = false;
        }
        // The first was met from itself.
        while !std::mem::replace(&mut self.wanted[way[at].0.index()], true) {
            at = way[at].1;
        }
    }

    /// A value is dead. What it was computed from may be as well, or what was handed on
    /// as it.
    fn lose(&mut self, value: ValueId) -> Option<()> {
        let function = self.function;
        let mut blocks: SmallVec<[BlockId; 4]> = function.home(value).into_iter().collect();
        match function[value].def {
            Def::Result { op, .. } => self.asked.extend(&function[op].operands),
            Def::Argument { block, index } => {
                for branch in function.branches_to(block) {
                    let (first, _) = *function.handed(branch.op)?.get(branch.index as usize)?;
                    let handed = function[branch.op].operands.get(first + index as usize)?;
                    self.asked.push(*handed);
                    blocks.extend(function[branch.op].block);
                }
            }
        }
        self.live.lose(function, value, &blocks);
        Some(())
    }
}

#[cfg(test)]
mod tests {
    use proptest::prelude::*;

    use super::*;
    use crate::function::testing::Build;
    use crate::liveness::delete_dead;
    use crate::regions::erase_unreachable_blocks;
    use crate::testing::made_up::{chances, made_up};
    use crate::wire::write_whole;
    use ouro_core::Opcode::IntAdd;

    /// What is live in a function, told by asking every value.
    fn told(function: &Function) -> Liveness {
        let every = (0..function.values.len()).map(ValueId::new).collect();
        let mut search = Search::of(function, every);
        search.looks = usize::MAX;
        search.live().unwrap()
    }

    proptest! {
        #[test]
        fn what_is_dead_is_what_a_look_at_the_whole_function_finds(chances in chances()) {
            let mut function = made_up(&chances);
            // What no way leads to says nothing about the rest.
            let before = Liveness::of(&function).unwrap();
            erase_unreachable_blocks(&mut function).unwrap();
            let after = Liveness::of(&function).unwrap();
            let [told, before, after] = [told(&function), before, after].map(|live| {
                let mut function = function.clone();
                delete_dead(&mut function, &live).unwrap();
                write_whole(&function).unwrap()
            });
            prop_assert_eq!(&told, &before);
            prop_assert_eq!(&told, &after);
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
    fn what_a_switch_hands_on_is_told_to_be_wanted() {
        let mut build = Build::new(&[32]);
        let first = build.block(&[0]);
        let next = build.block(&[0]);
        let x = build.argument(first, 0);
        build.switch(first, x, (next, &[x]), &[]);
        build.other(next, &[], &[]);
        let mut function = build.done();
        // `told` is not content with a search that is given up.
        let live = told(&function);
        let deleted = delete_dead(&mut function, &live).unwrap();
        assert!(!deleted.dropped);
    }

    #[test]
    fn what_only_goes_round_in_a_circle_is_not_wanted() {
        for it_leaves in [true, false] {
            let mut function = a_loop(it_leaves);
            let live = told(&function);
            let deleted = delete_dead(&mut function, &live).unwrap();
            assert_eq!((deleted.erased, deleted.dropped), (!it_leaves, !it_leaves));
        }
    }
}

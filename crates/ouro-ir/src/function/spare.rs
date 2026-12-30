//! The long lists of a function that is done, for the next one.
//!
//! A thread works on one function after another. The lists of the last one have grown to
//! what a function needs, and are in the cache of the processor.

use std::cell::Cell;
use std::mem::take;

use super::{Block, Function, Op, Use, Value};

/// A function with room for more operations than this gives its lists back, so that no
/// thread keeps much for long after a very large one.
const MOST_KEPT: usize = 1 << 14;

/// The lists that grow with a function, with nothing in them.
pub(super) struct Lists {
    pub ops: Vec<Op>,
    pub values: Vec<Value>,
    pub blocks: Vec<Block>,
    pub uses: Vec<Use>,
}

thread_local! {
    /// Those of the function that this thread let go of last.
    static SPARE: Cell<Lists> = const { Cell::new(Lists::NONE) };
}

impl Default for Lists {
    fn default() -> Self {
        Self::NONE
    }
}

impl Lists {
    const NONE: Self = Self {
        ops: Vec::new(),
        values: Vec::new(),
        blocks: Vec::new(),
        uses: Vec::new(),
    };

    /// Lists for a new function.
    pub(super) fn spare() -> Self {
        SPARE.take()
    }
}

impl Drop for Function {
    fn drop(&mut self) {
        let mut lists = Lists {
            ops: take(&mut self.ops),
            values: take(&mut self.values),
            blocks: take(&mut self.blocks),
            uses: take(&mut self.uses),
        };
        if lists.ops.capacity() > MOST_KEPT {
            return;
        }
        lists.ops.clear();
        lists.values.clear();
        lists.blocks.clear();
        lists.uses.clear();
        // A thread that ends may have dropped its own already.
        let _ = SPARE.try_with(|spare| spare.set(lists));
    }
}

#[cfg(test)]
mod tests {
    use super::{Lists, MOST_KEPT};
    use crate::function::testing::{Build, text};
    use ouro_core::Opcode::IntAdd;

    #[test]
    fn a_function_takes_the_lists_of_the_last_one_with_nothing_in_them() {
        let made = || {
            let mut build = Build::new(&[32]);
            let entry = build.block(&[0]);
            let x = build.argument(entry, 0);
            let sum = build.op(entry, IntAdd, &[x, x], 0);
            build.other(entry, &[sum], &[]);
            build.done()
        };
        let mut first = made();
        first.ops.reserve(100);
        let (shown, room) = (text(&first), first.ops.capacity());
        // The room for operations goes on to the next one, and nothing else.
        drop(first);
        let second = made();
        assert_eq!(second.ops.capacity(), room);
        assert_eq!(text(&second), shown);
        // With two at once, each has its own.
        assert!(made().ops.capacity() < room);
    }

    #[test]
    fn a_very_large_function_gives_its_lists_back() {
        let mut large = Build::new(&[32]).done();
        large.ops.reserve(MOST_KEPT + 1);
        drop(large);
        assert!(Lists::spare().ops.capacity() <= MOST_KEPT);
    }
}

//! What there is still to do in a function, and what of it others know.

use super::BlockId;

/// How much of a function was written by the Python. What comes after in each
/// list was made here.
#[derive(Clone, Copy, Default, Debug)]
pub(crate) struct Written {
    pub types: usize,
    pub ops: usize,
    pub values: usize,
    pub blocks: usize,
}

/// Which clean-ups may find something in a function. Every change says whom it
/// concerns, and a clean-up that nothing concerned since it last ran has
/// nothing to find. `drop_unwanted` has two lists of its own instead:
/// [`maybe_dead`](super::Function::maybe_dead) and
/// [`maybe_unwanted`](super::Function::maybe_unwanted).
#[derive(Clone, Debug)]
#[expect(clippy::struct_excessive_bools, reason = "each is of another clean-up")]
pub(crate) struct Due {
    /// `narrow_arguments`: an argument has other readers.
    pub narrow: bool,
    /// `merge_repeats`: a block leads elsewhere. Which computations it has not
    /// seen as they are is told by [`searched`](super::Function::searched).
    pub repeats: bool,
    /// `drop_unused_loads`: a load has no readers.
    pub loads: bool,
    /// `erase_unreachable_blocks`: a block leads elsewhere.
    pub ways: bool,
    /// `merge_identical_blocks`: a block leads elsewhere.
    pub ends: bool,
    /// `drop_redundant_arguments`: the blocks that are handed something else, or on
    /// other ways. None as long as it never ran, and has to look at all.
    pub handed: Option<Vec<BlockId>>,
}

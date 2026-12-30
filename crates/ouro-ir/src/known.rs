//! What the passes that tell results, names and widths go by besides the
//! function, and what they ask of the program.

use crate::ssa::Conventions;

/// What a pass goes by besides the function it works on.
#[derive(Clone, Copy)]
pub struct Context<'a> {
    /// The program the function is in.
    pub known: &'a dyn Known,
    /// How a call passes its arguments and its result.
    pub conventions: &'a Conventions,
    /// Where the function is entered.
    pub entry: u64,
}

/// What is known of the program a function is in.
///
/// The passes ask often, and many functions are worked on at once. So an
/// answer is looked up in a table, and borrowed from it.
pub trait Known {
    /// The name of the function entered at `address`, when the program has
    /// one there.
    fn function_at(&self, address: u64) -> Option<&str>;

    /// Where the program's function of this name is entered. None for a
    /// function of a library.
    fn function_named(&self, name: &str) -> Option<u64>;

    /// Whether the function entered at `entry` was found to give no result:
    /// [`Signature::gives_nothing`](crate::Signature::gives_nothing).
    fn gives_nothing(&self, entry: u64) -> bool;

    /// Whether some caller was seen to read the result of the function entered
    /// at `entry`.
    fn is_result_read(&self, entry: u64) -> bool;

    /// Whether the function entered at `entry` is reached by calls and jumps
    /// alone. No code takes its address and no data holds it, so each of its
    /// callers can be seen.
    fn is_only_called(&self, entry: u64) -> bool;
}

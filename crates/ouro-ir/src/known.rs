//! What the passes that tell results, names and widths go by besides the
//! function, and what they ask of the program.

use crate::addresses::{Addresses, Role};
use crate::conventions::Conventions;
use crate::objects::Objects;
use crate::prototype::Signature;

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

impl Context<'_> {
    /// The text at an address that some data holds, where there is one. It is
    /// told in the same way as for an address that the code hands on.
    #[must_use]
    pub fn text_at(&self, address: u64) -> Option<String> {
        Addresses::of(self).text(address, Role::Value)
    }
}

/// What is known of the program a function is in.
///
/// The passes ask often, and many functions are worked on at once. So an
/// answer is looked up in a table, and borrowed from it.
pub trait Known {
    /// The name of the function entered at `address`, when the program has
    /// one there. It is empty where nobody gave it a name.
    fn function_at(&self, address: u64) -> Option<&str>;

    /// Where the program's function of this name is entered. None for a
    /// function of a library.
    fn function_named(&self, name: &str) -> Option<u64>;

    /// What the function entered at `entry` was found to take and give. None
    /// where nobody looked yet.
    fn signature_at(&self, _entry: u64) -> Option<&Signature> {
        None
    }

    /// Whether the function entered at `entry` was found to give no result:
    /// [`Signature::gives_nothing`](crate::Signature::gives_nothing).
    fn gives_nothing(&self, entry: u64) -> bool {
        let found = self.signature_at(entry);
        found.is_some_and(|signature| signature.gives_nothing)
    }

    /// Whether some caller was seen to read the result of the function entered
    /// at `entry`.
    fn is_result_read(&self, entry: u64) -> bool;

    /// Whether the function entered at `entry` is reached by calls and jumps
    /// alone. No code takes its address and no data holds it, so each of its
    /// callers can be seen.
    fn is_only_called(&self, entry: u64) -> bool;

    /// The memory of the program, and the objects its data is laid out in.
    fn objects(&self) -> &Objects<'_>;

    /// The text that was found at `address`, when one was.
    fn text_at(&self, address: u64) -> Option<&str>;

    /// Whether some data may be a pointer to `address`, which is in memory
    /// that is only read.
    fn is_held(&self, address: u64) -> bool;

    /// What the instructions of the function entered at `entry` refer to.
    fn referred_by(&self, entry: u64) -> Referred<'_>;

    /// What the function of this name takes and gives: as it was found for one
    /// of the program's own, or as a library's header says it.
    fn signature_of(&self, name: &str) -> Option<&Signature>;

    /// Whether the header of a library says that argument `index` of its
    /// function of this name is a text the function reads.
    fn takes_text(&self, name: &str, index: usize) -> bool;
}

/// What the instructions of one function refer to.
#[derive(Clone, Copy, Default, Debug)]
pub struct Referred<'a> {
    /// The addresses of data, each with whether some instruction that refers
    /// to it has it written in itself, as it has any other number.
    pub data: &'a [(u64, bool)],
    /// The pages an instruction makes the address of, for another to add to.
    pub pages: &'a [u64],
}

#[cfg(test)]
mod tests {
    use super::Context;
    use crate::testing::x86;
    use crate::told::{ENTRY, TEXTS, program};

    #[test]
    fn the_text_that_data_holds_is_surely_one() {
        let context = Context {
            known: &program(&[]),
            conventions: &x86(),
            entry: ENTRY,
        };
        assert_eq!(context.text_at(TEXTS + 9).as_deref(), Some("no items"));
        // A letter that a number follows may be a number too.
        assert_eq!(context.text_at(TEXTS + 22), None);
    }
}

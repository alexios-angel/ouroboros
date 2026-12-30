//! Which function says the name of which source file.

use std::iter::Peekable;
use std::slice::Iter;

use crate::Facts;
use crate::data::Use;
use crate::links::{Found, OTHER_NAME, SAME_NAME};
use crate::pointers::{Pointers, number};
use crate::source_name::source_name;

/// The place of a function, and the name of a source file that it uses.
pub(crate) type Said<'a> = (u32, &'a str);

/// Take the names of source files out of what the functions use. They come in
/// the order of the functions that say them.
pub(crate) fn said<'a>(
    facts: &Facts<'a>,
    pointers: &Pointers<'_>,
    uses: &mut Vec<Use>,
) -> Vec<Said<'a>> {
    let mut reader = Reader {
        facts,
        word: pointers.word,
        pointers: pointers.list.iter().peekable(),
    };
    let mut said = Vec::new();
    let mut last = (0, None);
    uses.retain(|(address, place)| {
        if *address != last.0 {
            last = (*address, reader.name_at(*address));
        }
        said.extend(last.1.map(|name| (*place, name)));
        last.1.is_none()
    });
    said.sort_by_key(|(place, _)| *place);
    said
}

/// Link each function that says a name to the one before it that does.
pub(crate) fn join(said: &[Said<'_>], found: &mut Found) {
    let mut first = said.to_vec();
    first.dedup_by_key(|(place, _)| *place);
    for two in first.windows(2) {
        let is_same = two[0].1 == two[1].1;
        let row = if is_same { SAME_NAME } else { OTHER_NAME };
        found.join(row, two[0].0, two[1].0);
    }
}

/// Reads names at addresses that rise.
struct Reader<'f, 'a> {
    facts: &'f Facts<'a>,
    word: usize,
    pointers: Peekable<Iter<'f, (u64, u64)>>,
}

impl<'a> Reader<'_, 'a> {
    /// The name at an address, or the one that a pointer there leads to.
    fn name_at(&mut self, address: u64) -> Option<&'a str> {
        let bytes = self.facts.program.bytes_at(address);
        source_name(bytes, None).or_else(|| {
            let text = self.facts.program.bytes_at(self.pointer_at(address)?);
            // Rust writes the length of a text behind the pointer to it, and
            // no zero at its end.
            let length = bytes.get(self.word..2 * self.word)?;
            source_name(text, Some(number(length) as usize)).or_else(|| source_name(text, None))
        })
    }

    fn pointer_at(&mut self, address: u64) -> Option<u64> {
        let pointers = &mut self.pointers;
        while pointers.next_if(|(slot, _)| *slot < address).is_some() {}
        let pointer = pointers.next_if(|(slot, _)| *slot == address);
        pointer.map(|(_, target)| *target)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::{CODE, CONSTANTS, made};
    use ouro_program::Program;

    /// Four pointers and three texts. The first pointer leads to no name, and
    /// so does the last. The second has the length of the name, as Rust has it,
    /// and the third the number of a line, as C has it.
    fn constants() -> Vec<u8> {
        let texts = b"src/lib.rs, a/b.cc\0some text";
        let words = [83, 0, 64, 10, 76, 7, 83, 10].map(|word| match word {
            64.. => CONSTANTS + word,
            _ => word,
        });
        [&words.map(u64::to_le_bytes).concat()[..], texts].concat()
    }

    #[test]
    fn a_name_is_said_itself_or_by_a_pointer() {
        let bytes = made(1, &constants());
        let facts = Facts {
            program: &Program::read(&bytes).unwrap(),
            starts: &[CODE],
            calls: &[],
            refers: &[],
        };
        let used = |(at, place)| (CONSTANTS + at, place);
        let mut uses = [
            (16, 9),
            (16, 2),
            (24, 7),
            (32, 4),
            (48, 3),
            (76, 2),
            (76, 5),
        ]
        .map(used)
        .to_vec();
        let said = said(&facts, &Pointers::of(&facts), &mut uses);
        let wanted = "2 src/lib.rs, 2 a/b.cc, 4 a/b.cc, 5 a/b.cc, 9 src/lib.rs";
        let said = said.iter().map(|(place, name)| format!("{place} {name}"));
        assert_eq!(said.collect::<Vec<_>>().join(", "), wanted);
        assert_eq!(uses, [(24, 7), (48, 3)].map(used));
    }

    #[test]
    fn functions_are_linked_by_the_first_name_that_each_says() {
        let said = [(1, "a.c"), (3, "a.c"), (3, "b.c"), (12, "b.c"), (15, "b.c")];
        let mut found = Found::new(16);
        join(&said, &mut found);
        let wanted = [(1, 3, SAME_NAME), (3, 12, OTHER_NAME), (12, 15, SAME_NAME)];
        assert_eq!(found.told(), wanted);
        assert_eq!(found.few, [0.0; 16]);
    }
}

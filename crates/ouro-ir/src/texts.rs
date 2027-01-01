//! The text at an address, where that is what is there.
//!
//! What a call may be handed, or memory made to point at. Text that can be
//! written over is an object like any other.

use crate::addresses::{Addresses, Role};
use crate::objects::Segment;

/// Bytes that read as text of at least so many letters are no number in a
/// table.
const SURELY_TEXT: usize = 4;
/// No text longer than this is looked for.
const LONGEST: usize = 1 << 14;

/// Whether bytes read as text: all of it printable, but for line breaks and
/// tabs.
fn is_readable(bytes: &[u8]) -> bool {
    bytes
        .iter()
        .all(|byte| matches!(byte, b' '..=b'~' | b'\n' | b'\t'))
}

impl Addresses<'_> {
    /// The text at an address. Where nothing but text can be, it is read as
    /// far as to the zero that ends it.
    pub(crate) fn text(&self, address: u64, role: Role) -> Option<String> {
        let segment = self.objects.facts.segment_at(address);
        let segment = segment.filter(|one| role != Role::Address && !one.is_writable)?;
        let found = self.known.text_at(address);
        let text = match found {
            Some(text) => text,
            None => self.unnamed(segment, address).filter(|text| {
                role == Role::Text || (!text.is_empty() && self.is_whole(address, text.len()))
            })?,
        };
        Some(match role {
            Role::Text => text.to_owned(),
            _ => self.all_of(address, text),
        })
    }

    /// Bytes that nothing names and nobody runs are taken for a text where they
    /// read as one.
    fn unnamed<'b>(&self, segment: &Segment<'b>, address: u64) -> Option<&'b str> {
        let text = segment.text_at(address)?;
        let is_text = !segment.is_executable
            && self.name_at(address).is_none()
            && text.len() < LONGEST
            && is_readable(text);
        std::str::from_utf8(text).ok().filter(|_| is_text)
    }

    /// What the object at an address holds from there on. Zeros may follow.
    fn held(&self, address: u64) -> &[u8] {
        let facts = &self.objects.facts;
        let whole = self.objects.object_at(address);
        let (Some(whole), Some(segment)) = (whole, facts.segment_at(address)) else {
            return &[];
        };
        let rest = segment.rest(address);
        let size = usize::try_from(whole.stop() - address).unwrap_or(rest.len());
        &rest[..size.min(rest.len())]
    }

    /// Whether nothing but more text follows a text of so many letters, so that
    /// it is not the start of a table: a small number reads as text of a letter
    /// or two.
    fn is_whole(&self, address: u64, letters: usize) -> bool {
        if letters >= SURELY_TEXT {
            return true;
        }
        let rest = self.held(address).get(letters + 1..).unwrap_or_default();
        let following = rest.split(|byte| *byte == 0).next().unwrap_or_default();
        if following.is_empty() {
            return rest.iter().all(|byte| *byte == 0);
        }
        is_readable(following)
    }

    /// The text at an address and those that follow it in its object, a zero
    /// after each, up to the first thing something refers to: a program that
    /// has a use for a text nothing refers to reaches it from the one before.
    fn all_of(&self, address: u64, text: &str) -> String {
        let mut all = text.to_owned();
        let mut texts = self.held(address).split(|byte| *byte == 0);
        if !self.objects.facts.is_in_one_piece || texts.next() != Some(text.as_bytes()) {
            return all;
        }
        for letters in texts {
            let at = address + all.len() as u64 + 1;
            let is_next = !letters.is_empty() && is_readable(letters) && !self.is_referred_to(at);
            let Some(next) = std::str::from_utf8(letters).ok().filter(|_| is_next) else {
                break;
            };
            all.push('\0');
            all.push_str(next);
        }
        all
    }

    /// Whether code refers to an address, or some data may be a pointer to it.
    fn is_referred_to(&self, address: u64) -> bool {
        self.objects.facts.is_referred_to(address) || self.known.is_held(address)
    }
}

#[cfg(test)]
mod tests {
    use crate::addresses::{Addresses, Role};
    use crate::known::Context;
    use crate::objects::{Facts, Reference, Segment, Symbol};
    use crate::testing::x86;
    use crate::told::{ENTRY, FACTS, TABLE, TEXTS, Told, WRITABLE, laid_out, program, symbol};

    fn text(known: &Told<'_>, address: u64, role: Role) -> Option<String> {
        let context = Context {
            known,
            conventions: &x86(),
            entry: ENTRY,
        };
        Addresses::of(&context).text(address, role)
    }

    #[test]
    fn bytes_that_read_as_a_text_are_one() {
        let known = program(&[]);
        let at = |by, role| text(&known, TEXTS + by, role);
        assert_eq!(at(9, Role::Value).as_deref(), Some("no items"));
        assert_eq!(at(9, Role::Address), None);
        // The number 7, and one letter that a number follows.
        assert_eq!(at(18, Role::Text), None);
        assert_eq!(at(22, Role::Value), None);
        assert_eq!(at(22, Role::Text).as_deref(), Some("A"));
        assert_eq!(text(&known, TABLE, Role::Text), None);
    }

    /// Memory at [`TEXTS`] that is only read, and only as data.
    const FIXED: Segment<'_> = Segment {
        start: TEXTS,
        stop: TEXTS + 0x1_0000,
        is_writable: false,
        ..WRITABLE
    };

    /// The text a piece of memory begins with.
    fn begins(memory: Segment<'_>, symbols: &[Symbol<'_>]) -> Option<String> {
        let facts = Facts {
            segments: &[memory],
            symbols,
            ..FACTS
        };
        text(&laid_out(facts, &[]), TEXTS, Role::Value)
    }

    #[test]
    fn a_letter_or_two_may_be_a_number_in_a_table() {
        for (bytes, wanted) in [
            // Four letters are a text whatever follows, and three are not.
            (&b"four\0\x07\0"[..], Some("four")),
            (b"six\0\x07\0", None),
            // More text may follow, and zeros.
            (b"no\0item\0", Some("no\0item")),
            (b"no\0\0\0", Some("no")),
            (b"no\0\0\x01\0", None),
            (b"word\0\0\0word\0", Some("word")),
            (b"a\tb\n\0", Some("a\tb\n")),
            // The zero that ends a text is none.
            (b"\0word\0", None),
        ] {
            let found = begins(Segment { bytes, ..FIXED }, &[]);
            assert_eq!(found.as_deref(), wanted, "{bytes:?}");
        }
    }

    #[test]
    fn a_text_is_not_as_long_as_that() {
        let read = |letters| {
            let mut bytes = vec![b'a'; letters];
            bytes.push(0);
            let bytes = &bytes[..];
            begins(Segment { bytes, ..FIXED }, &[]).map(|text| text.len())
        };
        assert_eq!([0x3FFF, 0x4000].map(read), [Some(0x3FFF), None]);
    }

    #[test]
    fn a_text_has_no_name_and_is_neither_run_nor_written_over() {
        let bytes = b"word\0";
        let fixed = Segment { bytes, ..FIXED };
        assert_eq!(begins(fixed, &[]).as_deref(), Some("word"));
        assert_eq!(begins(fixed, &[symbol(TEXTS, 5, "word")]), None);
        let is_executable = true;
        assert_eq!(
            begins(
                Segment {
                    is_executable,
                    ..fixed
                },
                &[]
            ),
            None
        );
        let is_writable = true;
        assert_eq!(
            begins(
                Segment {
                    is_writable,
                    ..fixed
                },
                &[]
            ),
            None
        );
    }

    #[test]
    fn what_the_program_knows_as_a_text_is_one() {
        let mut known = program(&[]);
        known.texts = vec![(TEXTS, "%d"), (TEXTS + 22, "A")];
        let at = |by| text(&known, TEXTS + by, Role::Value);
        assert_eq!(at(22).as_deref(), Some("A"));
        // Memory holds more letters there, so nothing says what follows.
        assert_eq!(at(0).as_deref(), Some("%d"));
    }

    #[test]
    fn a_text_goes_on_with_those_that_nothing_refers_to() {
        let mut known = program(&[]);
        let both = Some("%d items\0no items");
        assert_eq!(text(&known, TEXTS, Role::Value).as_deref(), both);
        assert_eq!(text(&known, TEXTS, Role::Text).as_deref(), Some("%d items"));
        known.held = vec![TEXTS + 9];
        let first = Some("%d items");
        assert_eq!(text(&known, TEXTS, Role::Value).as_deref(), first);
        // Code reads the next one, or it is another object.
        let references =
            &[(TEXTS, true), (TEXTS + 9, false)].map(|(address, is_taken)| Reference {
                address,
                is_taken,
                is_reached: !is_taken,
                written: 0,
            });
        let symbols = &[symbol(TEXTS + 9, 9, "next")];
        // Elsewhere an instruction may only have a part of the address.
        let is_in_one_piece = false;
        for facts in [
            Facts {
                references,
                ..FACTS
            },
            Facts { symbols, ..FACTS },
            Facts {
                is_in_one_piece,
                ..FACTS
            },
        ] {
            let found = text(&laid_out(facts, &[]), TEXTS, Role::Value);
            assert_eq!(found.as_deref(), first, "{facts:?}");
        }
    }
}

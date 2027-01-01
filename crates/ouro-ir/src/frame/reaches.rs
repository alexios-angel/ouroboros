//! How far a function reaches behind the pointers it is given.
//!
//! Who hands on the address of something in its frame may use the addresses
//! of parts of that too, and nothing in its own code says then that they are
//! parts of one object. The function that is given the address says so.

use super::{Addresses, Look, direct_access};
use crate::Stop;
use crate::calls::Calls;
use crate::conventions::Conventions;
use crate::function::{Function, ValueId};
use crate::kinds::{Kind, Pcode};
use crate::prototype::Signature;

/// What a function uses of what a pointer leads to.
#[derive(Clone, Copy, PartialEq, Eq, Default, Debug)]
pub struct Reached {
    /// How many bytes from there on it may read or write.
    pub bytes: u32,
    /// In which words it reads or writes something at a distance that its code
    /// names: one bit for each of the first 32.
    pub words: u32,
}

impl Reached {
    /// Whether it uses the word with a number. Of those far away nobody tells.
    pub(super) fn uses(self, word: i64) -> bool {
        u32::try_from(word).is_ok_and(|word| self.words.unbounded_shr(word) & 1 == 1)
    }
}

/// Who tells how far a function reaches: by which conventions it is called,
/// and what is known of those it calls.
pub struct Reach<'a> {
    /// The calling convention.
    pub conventions: &'a Conventions,
    /// The functions it calls.
    pub calls: &'a dyn Calls,
}

impl Look<'_> {
    /// How many bytes from the first of the addresses on are read or written,
    /// here or by who is given one of them. What nobody says more of is a byte
    /// at least, if it is not where an array ends.
    fn used(&self, calls: &dyn Calls) -> Result<i64, Stop> {
        let filled = self.written(calls)?;
        let mut most = 0;
        for read in self.reads() {
            let size = match direct_access(self.function, read.by)? {
                Some(size) => size.into(),
                None => match self.written_by(read.by, calls) {
                    Some(size) => size,
                    None => i64::from(self.ended(read)?.is_none()),
                },
            };
            let size = filled.get(&read.offset).copied().unwrap_or(0).max(size);
            most = read.offset.saturating_add(size).max(most);
        }
        Ok(most)
    }

    /// In which words from the first of the addresses on something is read or
    /// written, here or by who is given one of them.
    fn words(&self, calls: &dyn Calls) -> Result<u32, Stop> {
        let word = self.conventions.pointer.size;
        let mut all = 0;
        for read in self.reads() {
            let Ok(place) = u32::try_from(read.offset) else {
                continue;
            };
            let words = match direct_access(self.function, read.by)? {
                Some(size) => {
                    let last = (place % word + size.saturating_sub(1)) / word;
                    u32::MAX.unbounded_shr(31_u32.saturating_sub(last))
                }
                None if place % word == 0 => {
                    let reached = self.reached_by(read.by, calls);
                    reached.map_or(0, |reached| reached.words)
                }
                None => 0,
            };
            all |= words.unbounded_shl(place / word);
        }
        Ok(all)
    }
}

impl Reach<'_> {
    /// What the function uses of what each parameter of `signature` leads to,
    /// or says that others do.
    ///
    /// # Errors
    ///
    /// A [`Stop`], when an address is farther away than 64 bits hold.
    pub fn of(&self, function: &Function, signature: &Signature) -> Result<Vec<Reached>, Stop> {
        let mut found = vec![Reached::default(); signature.params as usize];
        for op in function
            .entry()
            .into_iter()
            .flat_map(|entry| function.ops_of(entry))
        {
            let Kind::Pcode(Pcode::Input { varnode }) = function[op].kind else {
                continue;
            };
            let index = signature.parameter_in(varnode);
            let most = index.and_then(|index| found.get_mut(index as usize));
            if let Some(most) = most.filter(|_| varnode.size == self.conventions.pointer.size) {
                *most = self.behind(function, function.result(op))?;
            }
        }
        Ok(found)
    }

    /// The same from where one value leads.
    fn behind(&self, function: &Function, pointer: ValueId) -> Result<Reached, Stop> {
        let mut addresses = Addresses::default();
        addresses.add(function, pointer)?;
        let look = Look {
            function,
            conventions: self.conventions,
            addresses: &addresses,
        };
        Ok(Reached {
            bytes: look.used(self.calls)?.try_into().unwrap_or(u32::MAX),
            words: look.words(self.calls)?,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::place::Place;
    use crate::testing::{Callees, RDI, RSI, XMM0, back, x86, x86_function};
    use crate::told::{load, number, store, sum};

    /// What a function uses behind what these registers hold. That at 0x1000,
    /// which it may call, reaches 40 bytes behind its second argument, and uses
    /// the first word there and the last.
    fn used_behind(registers: [Place; 2], body: &str) -> Vec<Reached> {
        let function = x86_function(&(body.to_owned() + &back(&["eight"])));
        let signature = Signature {
            params: 2,
            registers: registers.into(),
            ..Signature::default()
        };
        let (bytes, words) = (40, 0b10001);
        let second = Reached { bytes, words };
        let calls = Callees {
            reaches: [(4096, vec![Reached::default(), second])]
                .into_iter()
                .collect(),
            ..Callees::default()
        };
        let (conventions, calls) = (&x86(), &calls);
        let reach = Reach { conventions, calls };
        reach.of(&function, &signature).unwrap()
    }

    /// How far a function reaches behind what these registers hold.
    fn reached_behind(registers: [Place; 2], body: &str) -> Vec<u32> {
        let used = used_behind(registers, body).into_iter();
        used.map(|one| one.bytes).collect()
    }

    fn reached(body: &str) -> Vec<u32> {
        reached_behind([RDI, RSI], body)
    }

    /// The call of a function at an address.
    fn call(target: u64, given: &str) -> String {
        format!(
            "\"pcode.call\"({given}) <{{target = {target} : ui64, inputs = []}}> : \
             (i64, i64) -> ()\n"
        )
    }

    /// The address so many bytes behind the first argument.
    fn field(name: &str, by: u64) -> String {
        number("by", by, 64) + &sum(name, "int_add", ["rdi", "by"])
    }

    #[test]
    fn what_is_read_or_written_behind_an_argument_is_reached() {
        assert_eq!(reached(""), [0, 0]);
        assert_eq!(reached(&load("v", "rsi", 32)), [0, 4]);
        let last = field("last", 16);
        assert_eq!(reached(&(last.clone() + &load("v", "last", 64))), [24, 0]);
        let store = store("last", "eight", 32);
        assert_eq!(
            reached(&(last + &store.replace("%eight", "%zero"))),
            [20, 0]
        );
        // What lies before it says nothing of how far that goes.
        let before = field("before", u64::MAX - 7) + &load("v", "before", 64);
        assert_eq!(reached(&before), [1, 0]);
    }

    #[test]
    fn what_is_wider_than_a_pointer_is_none() {
        let wide = Place { size: 16, ..XMM0 };
        let more = number("more", 1, 128).replace("value = 1", "value = 18446744073709551616");
        let sum = "%sum = \"pcode.int_add\"(%xmm0, %more) : (i128, i128) -> i128\n";
        let used = more + sum + "\"pcode.store\"(%rsi, %sum) : (i64, i128) -> ()\n";
        assert_eq!(reached_behind([RSI, wide], &used), [16, 0]);
    }

    #[test]
    fn what_is_handed_on_is_reached_as_far_as_others_do() {
        let hands = |target, given| reached(&(field("last", 16) + &call(target, given)));
        assert_eq!(hands(4096, "%rsi, %last"), [56, 0]);
        // It is known to use nothing there, or nobody knows: then there is a
        // byte at least.
        assert_eq!(hands(4096, "%last, %rsi"), [16, 40]);
        assert_eq!(hands(8192, "%last, %rsi"), [17, 1]);
        assert_eq!(
            reached(&(field("last", 16) + &store("rsi", "last", 64))),
            [17, 8]
        );
    }

    #[test]
    fn a_word_is_used_where_something_in_it_is() {
        let words = |place, more: &str| {
            let used = used_behind([RDI, RSI], &(field("there", place) + more));
            used[0].words
        };
        let read = |place, bits| words(place, &load("v", "there", bits));
        assert_eq!([(16, 64), (20, 32)].map(|one| read(one.0, one.1)), [4, 4]);
        // Two at once, and one that begins in the word before.
        assert_eq!([(8, 128), (12, 64)].map(|one| read(one.0, one.1)), [6, 6]);
        // Of what lies before it or far behind nobody tells.
        let before = u64::MAX - 7;
        let last = [248, 256, before].map(|place| read(place, 64));
        assert_eq!(last, [1 << 31, 0, 0]);
        // Who is given an address there uses these words from there on.
        let hands = |place, given| words(place, &call(4096, given));
        assert_eq!(hands(16, "%rsi, %there"), 0b100_0100);
        assert_eq!(hands(16, "%there, %rsi"), 0);
        assert_eq!(hands(12, "%rsi, %there"), 0);
        assert_eq!(hands(232, "%rsi, %there"), 1 << 29);
    }

    #[test]
    fn where_an_array_ends_no_byte_is_reached() {
        let walk = |body: &str| {
            let head = "cf.br ^head(%rdi : i64)\n^head(%p : i64):\n";
            let next = sum("next", "int_add", ["p", "eight"]);
            let on = "%more = \"pcode.int_notequal\"(%next, %end) : (i64, i64) -> i1\n\
                      cf.cond_br %more, ^head(%next : i64), ^done\n^done:\n";
            reached(&(field("end", 64) + head + body + &next + on))
        };
        assert_eq!(walk(&load("v", "p", 64)), [64, 0]);
        assert_eq!(walk(&store("rsi", "end", 64)), [65, 8]);
    }
}

//! How far a function reaches behind the pointers it is given.
//!
//! Who hands on the address of something in its frame may use the addresses
//! of parts of that too, and nothing in its own code says then that they are
//! parts of one object. The function that is given the address says so.

use super::{Addresses, Beginnings, Look, direct_access};
use crate::Stop;
use crate::calls::Calls;
use crate::conventions::Conventions;
use crate::frame_sums::times_of;
use crate::function::{Function, Use, ValueId};
use crate::kinds::{High, Kind, Pcode};
use crate::prototype::Signature;
use crate::web::low_part;

/// How many bytes there are at least for each one more of each of the first
/// arguments: one for the size of a buffer, eight for a number of words. Nought
/// for an argument that says nothing of that.
pub type Each = [u16; 6];

/// From how many parts of itself a value is looked for, one in the other.
const PARTS: usize = 4;

/// What a function uses of what a pointer leads to.
#[derive(Clone, Copy, PartialEq, Eq, Default, Debug)]
pub struct Reached {
    /// How many bytes from there on it may read or write.
    pub bytes: u32,
    /// In which words it reads or writes something at a distance that its code
    /// names: one bit for each of the first 32.
    pub words: u32,
    /// What its arguments say of how many bytes there are.
    pub each: Each,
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
    /// What the program calls it, if it says so. That may be a function of a
    /// library that the program brings along.
    pub name: &'a str,
}

/// What a service of the kernel is called, or what else the processor is asked
/// to do. The function of a library with that name takes the same arguments.
fn service(asked: &str) -> &str {
    asked.strip_prefix("sys_").unwrap_or(asked)
}

/// What the arguments of a function with a name say of how many bytes there are
/// where one of them leads to.
fn each_by_name(conventions: &Conventions, name: &str, address: u32) -> Each {
    let mut found = Each::default();
    for (known, at, size) in &conventions.writes {
        let is_it = *at == address as usize && **known == *name;
        if let Some(each) = found.get_mut(*size).filter(|_| is_it) {
            *each = 1;
        }
    }
    found
}

/// For each argument the larger of what was said of it twice.
fn most(one: Each, other: Each) -> Each {
    std::array::from_fn(|index| one[index].max(other[index]))
}

impl Look<'_> {
    /// What the arguments of a call say of how many bytes there are from the
    /// address on that it is given as one of them.
    pub(super) fn each_of(&self, reader: Use, calls: &dyn Calls) -> Each {
        let name = match &self.function[reader.op].kind {
            Kind::High(High::Call { callee, .. }) => callee,
            Kind::Pcode(Pcode::CallOther { userop }) => service(userop),
            _ => return self.reached_by(reader, calls).unwrap_or_default().each,
        };
        each_by_name(self.conventions, name, reader.index)
    }

    /// The same of the arguments of the function itself, from the first of the
    /// addresses on: it hands one of them on to a call that says so.
    fn each(&self, calls: &dyn Calls, signature: &Signature) -> Result<Each, Stop> {
        let mut found = Each::default();
        for read in self.reads().filter(|read| read.offset >= 0) {
            let each = self.each_of(read.by, calls).into_iter();
            let sizes = each.zip(&self.function[read.by.op].operands);
            for (each, size) in sizes.filter(|(each, _)| *each > 0) {
                found = most(found, self.said(each, *size, signature)?);
            }
        }
        Ok(found)
    }

    /// What `each` bytes for each one more of a size say of the arguments of the
    /// function, one of which the size is so many times.
    fn said(&self, each: u16, size: ValueId, signature: &Signature) -> Result<Each, Stop> {
        let mut said = Each::default();
        let Some((count, times)) = times_of(self.function, size)? else {
            return Ok(said);
        };
        let index = self.argument_in(count, signature);
        if let Some(one) = index.and_then(|index| said.get_mut(index as usize)) {
            *one = each.saturating_mul(u16::try_from(times).unwrap_or(u16::MAX));
        }
        Ok(said)
    }

    /// Which argument of the function a value is, as wide as it came or not.
    fn argument_in(&self, value: ValueId, signature: &Signature) -> Option<u32> {
        let parts = std::iter::successors(Some(value), |one| low_part(self.function, *one));
        parts
            .take(PARTS)
            .find_map(|one| match self.function[self.function.maker(one)?].kind {
                Kind::Pcode(Pcode::Input { varnode }) => signature.parameter_in(varnode),
                _ => None,
            })
    }

    /// How many bytes from the first of the addresses on are read or written,
    /// here or by who is given one of them. What nobody says more of is a byte
    /// at least, if it is not where an array ends.
    fn used(&self, calls: &dyn Calls) -> Result<i64, Stop> {
        let filled = self.filled(&self.leading_on(|_| true))?;
        let (mut most, mut began) = (0, Beginnings::default());
        for read in self.reads() {
            let size = match direct_access(self.function, read.by)? {
                Some(size) => size.into(),
                None => match self.written_by(read.by, calls) {
                    Some(size) => size,
                    None => i64::from(self.ended(read, &mut began)?.is_none()),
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
        for (op, place) in function.inputs() {
            let index = signature.parameter_in(place);
            let most = index.and_then(|index| found.get_mut(index as usize));
            if let Some(most) = most.filter(|_| place.size == self.conventions.pointer.size) {
                *most = self.behind(function, function.result(op), signature)?;
            }
        }
        for (address, reached) in (0..).zip(&mut found) {
            let named = each_by_name(self.conventions, self.name, address);
            reached.each = most(reached.each, named);
        }
        Ok(found)
    }

    /// The same from where one value leads.
    fn behind(
        &self,
        function: &Function,
        pointer: ValueId,
        signature: &Signature,
    ) -> Result<Reached, Stop> {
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
            each: look.each(self.calls, signature)?,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::place::Place;
    use crate::testing::{Callees, RDI, RSI, WRITER, XMM0, back, x86, x86_function};
    use crate::told::{cut, load, number, store, sum};

    /// What a function uses behind what these registers hold. That at 0x1000,
    /// which it may call, reaches 40 bytes behind its second argument, and uses
    /// the first word there and the last. Its first says how many pairs of bytes
    /// are there.
    fn used_behind(registers: [Place; 2], body: &str) -> Vec<Reached> {
        used_by("", registers, body)
    }

    /// The same of one that the program has a name for.
    fn used_by(name: &str, registers: [Place; 2], body: &str) -> Vec<Reached> {
        let function = x86_function(&(body.to_owned() + &back(&["eight"])));
        let signature = Signature {
            params: 2,
            registers: registers.into(),
            ..Signature::default()
        };
        let second = Reached {
            bytes: 40,
            words: 0b10001,
            each: [2, 0, 0, 0, 0, 0],
        };
        let calls = Callees {
            reaches: [(4096, vec![Reached::default(), second])]
                .into_iter()
                .collect(),
            ..Callees::default()
        };
        let (conventions, calls) = (&x86(), &calls);
        let reach = Reach {
            conventions,
            calls,
            name,
        };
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
        let named = sized("rdi", "eight").replace(WRITER, "puts");
        assert_eq!(reached(&named), [1, 0]);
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

    /// What the two arguments say of how many bytes are behind the first.
    fn said(body: &str) -> [u16; 2] {
        let each = used_behind([RDI, RSI], body)[0].each;
        [each[0], each[1]]
    }

    /// The call of a function that is told how many bytes there are.
    fn sized(address: &str, size: &str) -> String {
        let types = "(i64, i64) -> ()";
        format!("\"high.call\"(%{address}, %{size}) <{{callee = \"{WRITER}\"}}> : {types}\n")
    }

    #[test]
    fn an_argument_that_is_handed_on_says_how_many_bytes_there_are() {
        assert_eq!(said(&sized("rdi", "rsi")), [0, 1]);
        assert_eq!(said(&sized("rsi", "rdi")), [0, 0]);
        // One of the program is told so as well, and the kernel.
        assert_eq!(said(&call(4096, "%rsi, %rdi")), [0, 2]);
        assert_eq!(said(&call(4096, "%rdi, %rsi")), [0, 0]);
        // Of two that say it the larger one counts.
        let [pairs, bytes] = [call(4096, "%rsi, %rdi"), sized("rdi", "rsi")];
        let both = [pairs.clone() + &bytes, bytes + &pairs];
        assert_eq!(both.map(|both| said(&both)), [[0, 2]; 2]);
        let asked = |name| {
            let call = sized("rdi", "rsi").replace("high.call", "pcode.callother");
            let named = format!("userop = \"{name}");
            said(&call.replace(&format!("callee = \"{WRITER}"), &named))[1]
        };
        assert_eq!(["sys_snprintf", "sys_puts", "cpuid"].map(asked), [1, 0, 0]);
        // What is there begins where the address is, or before it.
        let from = |by| said(&(field("place", by) + &sized("place", "rsi")))[1];
        assert_eq!([0, 8, u64::MAX].map(from), [1, 1, 0]);
    }

    #[test]
    fn a_size_may_be_a_part_of_an_argument_or_so_many_times_one() {
        let size = |made: &str| said(&(made.to_owned() + &sized("rdi", "size")))[1];
        let low = |from, how| {
            let low = number("from", from, 32) + &cut("low", ["rsi", "from"], 32);
            let wide = format!("%size = \"pcode.{how}\"(%low) : (i32) -> i64\n");
            size(&(low + &wide))
        };
        assert_eq!(
            [low(0, "int_sext"), low(0, "int_zext"), low(4, "int_zext")],
            [1, 1, 0]
        );

        let with =
            |how, number_| size(&(number("n", number_, 64) + &sum("size", how, ["rsi", "n"])));
        assert_eq!(
            [with("int_mult", 8), with("int_mult", 1 << 20)],
            [8, u16::MAX]
        );
        // There may be more than that, but not less.
        let less = u64::MAX - 7;
        assert_eq!([with("int_add", 8), with("int_add", less)], [1, 0]);
        assert_eq!(size(&sum("size", "int_sub", ["eight", "rsi"])), 0);
        // Nobody knows the other number.
        assert_eq!(size(&sum("size", "int_add", ["rsi", "rax"])), 0);
        // So many pairs, eight times.
        let pairs = sum("size", "int_mult", ["rsi", "eight"]) + &call(4096, "%size, %rdi");
        assert_eq!(said(&pairs), [0, 16]);
    }

    #[test]
    fn a_name_says_what_the_arguments_of_a_function_are() {
        let said = |name| {
            used_by(name, [RDI, RSI], "")
                .into_iter()
                .map(|one| one.each[1])
        };
        assert!(said(WRITER).eq([1, 0]));
        assert!(said("puts").eq([0, 0]));
    }

    #[test]
    fn what_a_function_says_to_another_of_the_program_says_nothing_to_who_calls_it() {
        // `while (left >= MOST) write_part(from, MOST);` has no end for short ones.
        let much = number("much", 4096, 64);
        assert_eq!(
            reached(&(much.clone() + &call(4096, "%much, %rdi"))),
            [40, 0]
        );
        assert_eq!(reached(&(much + &sized("rdi", "much"))), [4096, 0]);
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

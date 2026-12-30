//! What a function takes from the stack.
//!
//! A caller puts what its registers do not hold on the stack, a word each. So a
//! function that reads such a word has a parameter there, after those that come
//! in registers.

use std::ops::Range;

use ouro_core::Opcode::{IntZExt, SubPiece};
use ouro_core::number::ZERO;

use crate::Stop;
use crate::conventions::{Conventions, StackArguments};
use crate::function::{Function, OpId, ValueId};
use crate::kinds::{Kind, Pcode};
use crate::make::{Before, compute, int_type};
use crate::place::Place;
use crate::prototype::Signature;

/// How many words on the stack may be arguments: as many as C asks of every
/// compiler. What is farther away is in the frame of some caller.
const MOST: u32 = 127;

/// How many bytes a `long double` of x86-64 has, which no register is passed
/// in, and how many it takes on the stack. It begins at a multiple of those.
pub(crate) const LONG: u32 = 10;
const ROOM: u32 = 16;

impl StackArguments {
    /// One of the words a caller passes, as the function finds it.
    fn word_at(self, index: u32) -> Place {
        Place::stack(self.first + i64::from(index * self.word), self.word)
    }

    /// Which of the words a place has bytes of. None for a place elsewhere.
    fn words_of(self, place: Place) -> Option<Range<u32>> {
        let start = place.stack_offset()?.checked_sub(self.first)?;
        let start = u32::try_from(start).ok()?;
        let stop = start.checked_add(place.size)?.div_ceil(self.word);
        (stop <= MOST).then_some(start / self.word..stop)
    }
}

/// What the caller left at a place, read before some operation.
fn input(before: &mut Before<'_>, varnode: Place) -> Result<ValueId, Stop> {
    let ty = int_type(before.function, varnode.size.into())?;
    let made = before.function.make(Pcode::Input { varnode }, &[], ty);
    before.put(made)?;
    Ok(before.function.result(made))
}

/// Finds what a function takes from the stack.
struct Taken<'a> {
    function: &'a mut Function,
    stack: StackArguments,
    /// How many words there are, up to the last that is read.
    count: u32,
    /// Those at which a `long double` begins.
    longs: Vec<u32>,
}

impl Taken<'_> {
    /// Whether what is read at once at `place`, where two words begin, is a
    /// `long double`. Its last bytes may be read once more, by themselves.
    fn is_long(&self, read: ValueId, place: Place) -> Result<bool, Stop> {
        let function = &*self.function;
        let mut is_long = place.size == LONG;
        for reader in function.readers(read) {
            let op = &function[reader.op];
            is_long |= op.kind == SubPiece
                && function.constant(op.operands[1]) == Some(ZERO)
                && function.size_of(op.first_result)? == LONG;
        }
        Ok(is_long && place.size <= ROOM && self.stack.word == 8)
    }

    /// Have what reads a `long double` and what is behind it read nothing but
    /// the number. Nobody sets the rest.
    fn read_long(&mut self, op: OpId, place: Place) -> Result<(), Stop> {
        let function = &mut *self.function;
        let mut before = Before { function, op };
        let size = LONG;
        let long = input(&mut before, Place { size, ..place })?;
        let wide = compute(before.function, IntZExt, &[long], place.size.into())?;
        before.put(wide)?;
        let wide = before.function.result(wide);
        before.replace(wide)
    }

    /// Have what reads the bytes of `place` at once read the words they are in,
    /// each by itself, and take the bytes out of those.
    fn read_by_words(&mut self, op: OpId, place: Place, words: Range<u32>) -> Result<(), Stop> {
        let first = self.stack.word_at(words.start);
        let function = &mut *self.function;
        let mut before = Before { function, op };
        let mut whole = input(&mut before, first)?;
        for word in words.skip(1) {
            let high = input(&mut before, self.stack.word_at(word))?;
            whole = before.join(high, whole)?;
        }
        let skipped = (place.offset - first.offset) as u32;
        let bytes = before.cut(whole, skipped..skipped + place.size)?;
        before.replace(bytes)
    }

    /// Count what `op` reads at `place` among what the function takes, when it
    /// is some of that. A word, and the low part of one, is read as it is.
    fn take(&mut self, op: OpId, place: Place) -> Result<(), Stop> {
        let read = self.function.result(op);
        let words = self.stack.words_of(place);
        let Some(words) = words.filter(|_| self.function.is_read(read)) else {
            return Ok(());
        };
        self.count = words.end.max(self.count);
        let starts = place.offset == self.stack.word_at(words.start).offset;
        if starts && words.start.is_multiple_of(2) && self.is_long(read, place)? {
            self.longs.push(words.start);
            if place.size > LONG {
                self.read_long(op, place)?;
            }
        } else if !starts || place.size > self.stack.word {
            self.read_by_words(op, place, words)?;
        }
        Ok(())
    }

    /// Make parameters of the words.
    fn list(&self, signature: &mut Signature) {
        let (stack, read) = (self.stack, signature.params);
        // Who puts a word there has filled every register. That says nothing
        // where no word could have gone into one.
        if self.longs.len() as u32 * (ROOM / stack.word) == self.count {
            signature.registers.truncate(read as usize);
        }
        signature.idle = read..signature.registers.len() as u32;
        let mut at = 0;
        while at < self.count {
            let mut place = stack.word_at(at);
            if self.longs.contains(&at) {
                place.size = ROOM;
                let index = signature.registers.len() as u32;
                signature.reals.push((index, LONG));
            }
            signature.registers.push(place);
            at += place.size / stack.word;
        }
        signature.params = signature.registers.len() as u32;
    }
}

/// Make a parameter of each word the function reads of those its caller put on
/// the stack, and of those before it.
pub(crate) fn take_from_the_stack(
    function: &mut Function,
    conventions: &Conventions,
    signature: &mut Signature,
) -> Result<(), Stop> {
    // ponytail: where memory holds the highest byte first, what is read there
    // stays what nobody sets. The bytes of a word count from its end then.
    let stack = conventions.stack.filter(|_| !conventions.memory_bigendian);
    let Some(stack) = stack else {
        return Ok(());
    };
    let mut taken = Taken {
        function,
        stack,
        count: 0,
        longs: Vec::new(),
    };
    for op in taken.function.ops_in_order() {
        if let Kind::Pcode(Pcode::Input { varnode }) = taken.function[op].kind {
            taken.take(op, varnode)?;
        }
    }
    if taken.count > 0 {
        taken.list(signature);
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testing::{RDI, RSI, back, on_the_stack, printed, x86_function};

    /// What the caller left at an offset, `size` bytes of it, by a name.
    fn read(name: &str, offset: i64, size: u32) -> String {
        let place = format!("#pcode.varnode<\"stack\", {offset}, {size}>");
        let bits = 8 * size;
        format!("%{name} = \"pcode.input\"() <{{varnode = {place}}}> : () -> i{bits}\n")
    }

    /// What keeps a value of `size` bytes.
    fn kept(name: &str, size: u32) -> String {
        let bits = 8 * size;
        format!("\"pcode.store\"(%address, %{name}) : (i64, i{bits}) -> ()\n")
    }

    /// What a function is found to take that keeps what it reads at each of
    /// `places`, and what becomes of it. It reads the first of two registers.
    fn taken(conventions: &Conventions, places: &[(i64, u32)]) -> (Signature, String) {
        let kept = places.iter().enumerate().map(|(index, (offset, size))| {
            let name = format!("s{index}");
            read(&name, *offset, *size) + &kept(&name, *size)
        });
        let mut function = x86_function(&(kept.collect::<String>() + &back(&[])));
        let mut signature = Signature {
            params: 1,
            registers: vec![RDI, RSI],
            ..Signature::default()
        };
        take_from_the_stack(&mut function, conventions, &mut signature).unwrap();
        (signature, printed(&function))
    }

    /// What such a function takes: each place, and which of them are numbers
    /// of ten bytes.
    fn takes(places: &[(i64, u32)]) -> (Vec<Place>, Vec<(u32, u32)>) {
        let (signature, _) = taken(&on_the_stack(), places);
        assert_eq!(signature.params as usize, signature.registers.len());
        (signature.registers, signature.reals)
    }

    #[test]
    fn each_word_up_to_the_last_that_is_read_is_a_parameter() {
        let word = |offset| Place::stack(offset, 8);
        let two = vec![RDI, RSI, word(8), word(16)];
        assert_eq!(takes(&[(16, 8)]), (two.clone(), vec![]));
        // One the function reads a part of is no other parameter.
        assert_eq!(takes(&[(16, 4), (8, 8)]), (two, vec![]));
        // The last that may be one, and what is farther away or below them all:
        // the return address.
        let last = 8 * i64::from(MOST);
        assert_eq!(takes(&[(last, 8)]).0.len(), 2 + 127);
        for (offset, size) in [(last + 8, 1), (last, 9), (0, 8), (-8, 8), (i64::MAX, 1)] {
            let (signature, _) = taken(&on_the_stack(), &[(offset, size)]);
            assert_eq!((signature.params, signature.registers.len()), (1, 2));
        }
    }

    #[test]
    fn a_word_nothing_reads_is_no_parameter() {
        let body = read("unread", 16, 8) + &back(&[]);
        let mut signature = Signature::default();
        let function = &mut x86_function(&body);
        take_from_the_stack(function, &on_the_stack(), &mut signature).unwrap();
        assert_eq!(signature, Signature::default());
    }

    #[test]
    fn what_is_no_word_is_taken_out_of_those_it_is_in() {
        let after = |places: &[(i64, u32)]| taken(&on_the_stack(), places).1;
        let is = |body: &str| printed(&x86_function(&(body.to_owned() + &back(&[]))));
        let four = "%four = \"pcode.const\"() <{value = 4 : i32}> : () -> i32\n";
        let none = "%none = \"pcode.const\"() <{value = 0 : i32}> : () -> i32\n";
        // The upper half of a word.
        let cut = "%part = \"pcode.subpiece\"(%low, %four) : (i64, i32) -> i32\n";
        let upper = read("low", 8, 8) + four + cut + &kept("part", 4);
        assert_eq!(after(&[(12, 4)]), is(&upper));
        // Two words at once.
        let joined = "%both = \"pcode.piece\"(%high, %low) : (i64, i64) -> i128\n";
        let cut = "%part = \"pcode.subpiece\"(%both, %none) : (i128, i32) -> i128\n";
        let words = read("low", 8, 8) + &read("high", 16, 8) + joined;
        assert_eq!(
            after(&[(8, 16)]),
            is(&(words.clone() + none + cut + &kept("part", 16)))
        );
        // The end of one and the start of the next.
        let cut = "%part = \"pcode.subpiece\"(%both, %four) : (i128, i32) -> i64\n";
        assert_eq!(
            after(&[(12, 8)]),
            is(&(words + four + cut + &kept("part", 8)))
        );
        // The low part of a word is read as it is.
        assert_eq!(after(&[(8, 4)]), is(&(read("low", 8, 4) + &kept("low", 4))));
    }

    #[test]
    fn a_long_double_has_two_words_of_its_own() {
        let long = |offset| Place::stack(offset, 16);
        let word = |offset| Place::stack(offset, 8);
        // Such numbers are never in registers, so nothing says that those are
        // all filled.
        assert_eq!(takes(&[(8, 10)]), (vec![RDI, long(8)], vec![(1, 10)]));
        let two = (vec![RDI, long(8), long(24)], vec![(1, 10), (2, 10)]);
        assert_eq!(takes(&[(24, 10), (8, 10)]), two);
        // They are when a word comes with it, before or after.
        let after = (vec![RDI, RSI, long(8), word(24)], vec![(2, 10)]);
        assert_eq!(takes(&[(8, 10), (24, 8)]), after);
        let before = vec![RDI, RSI, word(8), word(16), long(24)];
        assert_eq!(takes(&[(8, 8), (24, 10)]), (before, vec![(4, 10)]));
        // None begins at an odd word, or within one.
        let words = vec![RDI, RSI, word(8), word(16), word(24)];
        assert_eq!(takes(&[(16, 10)]), (words.clone(), vec![]));
        assert_eq!(takes(&[(12, 10)]), (words[..4].to_vec(), vec![]));
        // It takes other room where a word has four bytes.
        let stack = StackArguments {
            first: 4,
            word: 4,
            windows: false,
        };
        let narrow = Conventions {
            stack: Some(stack),
            ..on_the_stack()
        };
        assert_eq!(taken(&narrow, &[(4, 10)]).0.reals, []);
    }

    /// What takes `width` bytes out of the `size` bytes of `%both`, all after
    /// the first `skipped`, and keeps those and the whole.
    fn taken_out(size: u32, skipped: u32, width: u32) -> String {
        let (whole, part) = (8 * size, 8 * width);
        let cut = format!(
            "%skipped = \"pcode.const\"() <{{value = {skipped} : i32}}> : () -> i32\n\
             %part = \"pcode.subpiece\"(%both, %skipped) : (i{whole}, i32) -> i{part}\n"
        );
        cut + &kept("part", width) + &kept("both", size)
    }

    #[test]
    fn a_long_double_may_be_read_with_what_is_behind_it() {
        let after = |size, skipped, width| {
            let body = read("both", 8, size) + &taken_out(size, skipped, width) + &back(&[]);
            let mut function = x86_function(&body);
            let mut signature = Signature::default();
            take_from_the_stack(&mut function, &on_the_stack(), &mut signature).unwrap();
            (signature.reals.len(), printed(&function))
        };
        let wide = "%both = \"pcode.int_zext\"(%long) : (i80) -> i128\n";
        let wanted = read("long", 8, 10) + wide + &taken_out(16, 0, 10) + &back(&[]);
        assert_eq!(after(16, 0, 10), (1, printed(&x86_function(&wanted))));
        // Nothing says so of two words that no such number is taken from, or
        // not from their start, nor of three words.
        for (size, skipped, width) in [(16, 0, 8), (16, 4, 10), (24, 0, 10)] {
            assert_eq!(after(size, skipped, width).0, 0, "{width} of {size}");
        }
    }

    #[test]
    fn the_registers_before_what_is_on_the_stack_need_not_be_filled() {
        let idle = |places: &[(i64, u32)]| taken(&on_the_stack(), places).0.idle;
        // The function reads the first of two.
        assert_eq!(idle(&[(8, 8)]), 1..2);
        assert_eq!(idle(&[(8, 10)]), 1..1);
        assert_eq!(idle(&[]), 0..0);
    }

    #[test]
    fn nothing_is_taken_where_the_convention_does_not_say_from_where() {
        let nowhere = Conventions {
            stack: None,
            ..on_the_stack()
        };
        let high_byte_first = Conventions {
            memory_bigendian: true,
            ..on_the_stack()
        };
        for conventions in [nowhere, high_byte_first] {
            assert_eq!(taken(&conventions, &[(8, 8)]).0.params, 1);
        }
    }
}

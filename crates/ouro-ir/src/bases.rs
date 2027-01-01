//! Names the addresses that an index is added to and that lie right before
//! the object they are one of.
//!
//! `a[i - 1]` is read `i` past the byte before `a`, and `digits[c - '0']` so
//! many bytes before `digits` as the first digit says. The number in the sum
//! then lies in no object, or in another than it is about.

use ouro_core::Opcode::{IntAdd, IntLeft, IntMult, IntNegative, IntSExt, IntZExt};

use crate::Stop;
use crate::accesses::Access;
use crate::addresses::Index;
use crate::function::{Def, OpId, ValueId};
use crate::inputs::{inputs_of, sides};
use crate::kinds::{High, Kind, Pcode};
use crate::objects::Object;
use crate::types::{Naming, Stands};
use crate::worklist::{Values, Walk};

/// An index goes no further with each step than this.
const LONGEST_STEP: u64 = 1 << 31;

impl Naming<'_, '_> {
    /// The values that one is, whichever way it came, or is made of by making
    /// one wider.
    fn before(&self, value: ValueId) -> Result<Vec<ValueId>, Stop> {
        let function = &*self.function;
        Ok(match function[value].def {
            Def::Argument { block, index } => function.arriving(block, index)?,
            Def::Result { op, .. } => match function[op].kind {
                Kind::Compute(IntSExt | IntZExt) => function[op].operands.to_vec(),
                _ => Vec::new(),
            },
        })
    }

    /// Whether a value is one byte, made as wide as an address, whichever way
    /// it came.
    fn is_letter(&self, value: ValueId) -> Result<bool, Stop> {
        let mut values = Values::from(value);
        while let Some(value) = values.next() {
            if self.function.size_of(value)? == 1 {
                continue;
            }
            let from = self.before(value)?;
            if from.is_empty() && self.number(value).is_none_or(|number| number >> 7 != 0) {
                return Ok(false);
            }
            values.add(from);
        }
        Ok(true)
    }

    /// The index in how far something is into an array, and how many bytes each
    /// step of it goes. None where each item takes no known number of them, or
    /// where it is counted down: what is counted down from an address is before
    /// it.
    fn index(&self, offset: ValueId) -> Result<Option<(ValueId, u64)>, Stop> {
        let function = &*self.function;
        if inputs_of(function, offset, IntNegative).is_some() {
            return Ok(None);
        }
        let (count, step) = if let Some((count, size)) = sides(function, offset, IntMult)? {
            (count, self.number(size))
        } else if let Some((count, bits)) = sides(function, offset, IntLeft)? {
            let bits = self.number(bits).and_then(|bits| u32::try_from(bits).ok());
            (count, bits.and_then(|bits| 1_u64.checked_shl(bits)))
        } else {
            (offset, Some(1))
        };
        let step = step.filter(|step| *step < LONGEST_STEP);
        Ok(step.map(|step| (count, step)))
    }

    /// How many bytes are read or written wherever a value is the address of
    /// that. None where it is something else as well, or the widths differ.
    fn width_reached(&self, address: ValueId) -> Result<Option<u32>, Stop> {
        let mut reached = None;
        for reader in self.function.readers(address) {
            let access = Access::of(self.function, reader.op)?;
            // It may be what is written.
            let access = access.filter(|access| access.value != address);
            let width = access.map(|access| access.width);
            if width.is_none() || (reached.is_some() && reached != width) {
                return Ok(None);
            }
            reached = width;
        }
        Ok(reached)
    }

    /// Whether the function adds an index to the address `start` somewhere.
    fn is_added_to(&self, index: ValueId, start: u64) -> bool {
        let function = &*self.function;
        function.readers(index).any(|reader| {
            let sum = &function[reader.op];
            sum.kind == IntAdd && match self.number(sum.operands[1]) {
                Some(number) => number == start,
                // It has its name already.
                None => function.maker(sum.operands[1]).is_some_and(|maker| {
                    matches!(function[maker].kind, Kind::High(High::Symbol { address, .. }) if address == start)
                }),
            }
        })
    }

    /// What a sum comes to, where all that is done with it is to add once
    /// more.
    fn total(&self, sum: OpId) -> ValueId {
        let function = &*self.function;
        let total = function.result(sum);
        let mut readers = function.readers(total);
        match (readers.next(), readers.next()) {
            (Some(only), None) if function[only.op].kind == IntAdd => function.result(only.op),
            _ => total,
        }
    }

    /// The object whose first `i + n` bytes end with what is reached at `i +
    /// n` past the address in a sum: the last 8 of `memset(a + i, 0, n)` are
    /// written at `a - 8 + i + n`. The function has to add `i` to the start of
    /// `a` as well, as whatever ends right before `a` is no array of one item
    /// that takes two indexes.
    fn last_piece(&self, sum: OpId, address: u64) -> Result<Option<Object>, Stop> {
        let Some(width) = self.width_reached(self.total(sum))? else {
            return Ok(None);
        };
        let start = address.checked_add(width.into());
        let whole = start.and_then(|start| self.known.objects.object_at(start));
        let Some(whole) = whole.filter(|whole| start == Some(whole.address)) else {
            return Ok(None);
        };
        let index = self.function[sum].operands[0];
        let parts = sides(self.function, index, IntAdd)?;
        let indexes = [Some(index), parts.map(|one| one.0), parts.map(|one| one.1)];
        let mut indexes = indexes.into_iter().flatten();
        let is_added = indexes.any(|index| self.is_added_to(index, whole.address));
        Ok(is_added.then_some(whole))
    }

    /// The object that the address in a sum is one of, though it lies before
    /// it, and that address.
    fn base(&self, sum: OpId) -> Result<Option<(Object, u64)>, Stop> {
        let function = &*self.function;
        let [index, address] = function[sum].operands[..] else {
            return Ok(None);
        };
        let is_indexed = function.constant(index).is_none()
            && function.size_of(function.result(sum))? == self.pointer;
        let Some(address) = self.number(address).filter(|_| is_indexed) else {
            return Ok(None);
        };
        let counted = self.index(index)?;
        let counted = counted.filter(|(_, step)| self.known.may_lead_from(address, *step));
        let Some((count, step)) = counted else {
            return Ok(None);
        };
        let is_letter = self.is_letter(count)?;
        let index = Index { step, is_letter };
        let whole = match self.known.counted_from(address, index) {
            None => self.last_piece(sum, address)?,
            found => found,
        };
        let whole = whole.filter(|whole| self.known.may_be_of(*whole, address));
        Ok(whole.map(|whole| (whole, address)))
    }

    /// Name each address an index is added to that lies right before an object
    /// it is one of. Says whether there is one.
    pub(crate) fn name_bases(&mut self) -> Result<bool, Stop> {
        let function = &*self.function;
        let constants = function
            .every_op()
            .filter_map(|op| match function[op].kind {
                Kind::Pcode(Pcode::Const { value }) => u64::try_from(value).ok(),
                _ => None,
            });
        self.known.note_constants(constants);
        let mut changed = false;
        let mut walk = Walk::over(self.function);
        while let Some(op) = walk.next(self.function) {
            if self.function[op].kind == IntAdd
                && let Some((whole, address)) = self.base(op)?
            {
                let named = self.known.part(whole, address);
                changed |= self.replace((op, 1), Some(Stands::from(named)))?;
            }
        }
        Ok(changed)
    }
}

#[cfg(test)]
mod tests {
    use crate::objects::Facts;
    use crate::testing::back;
    use crate::told::{
        COUNTS, FACTS, LIMIT, TABLE, assert_named, cut, item, laid_out, load, number, part,
        program, store, sum,
    };

    /// `%c`: the byte at `rsi`, made as wide as an address.
    fn letter(way: &str) -> String {
        load("b", "rsi", 8) + &format!("%c = \"pcode.int_{way}\"(%b) : (i8) -> i64\n")
    }

    /// `%i`: `%c` where that is how it came, and this number otherwise.
    fn or(other: u64) -> String {
        number("n", other, 64)
            + "%d = \"pcode.int_equal\"(%rdi, %rsi) : (i64, i64) -> i8\n\
               %t = \"pcode.bool\"(%d) : (i8) -> i1\n\
               cf.cond_br %t, ^other, ^both(%c : i64)\n^other:\n\
               cf.br ^both(%n : i64)\n^both(%i: i64):\n"
    }

    /// Read a byte `index` past `%base`.
    fn read(index: &str, base: String) -> String {
        base + &sum("at", "int_add", [index, "base"]) + &load("v", "at", 8) + &back(&["v: i8"])
    }

    #[test]
    fn an_address_right_before_an_array_is_one_of_it() {
        let read = |lines: &[String]| [lines, &[load("v", "at", 32), back(&["v: i32"])]].concat();
        let four = [
            number("four", 4, 64),
            sum("by", "int_mult", ["rsi", "four"]),
        ];
        let at = [
            number("base", COUNTS - 4, 64),
            sum("at", "int_add", ["by", "base"]),
        ];
        let wanted = [
            part("base", COUNTS - 4, ("counts", 40)),
            item("at", ["base", "rsi"], 4),
        ];
        let known = program(&[]);
        assert_named(&known, &read(&[four, at].concat()), &read(&wanted));
    }

    #[test]
    fn two_items_before_an_array_are_as_near() {
        let known = program(&[]);
        let read = |[opcode, by]: [&str; 2], base| {
            let by = number("by", by.parse().unwrap(), 64);
            [by, sum("far", opcode, ["rsi", "by"]), read("far", base)]
        };
        let [number, name] = [
            number("base", LIMIT - 16, 64),
            part("base", LIMIT - 16, ("limit", 4)),
        ];
        for step in [["int_mult", "8"], ["int_left", "3"]] {
            let given = read(step, number.clone());
            assert_named(&known, &given, &read(step, name.clone()));
        }
        // They are so far apart that this is no index, or so near that two of
        // them end before the array.
        for step in [
            ["int_mult", "2147483648"],
            ["int_left", "31"],
            ["int_mult", "2"],
        ] {
            let given = read(step, number.clone());
            assert_named(&known, &given, &given);
        }
    }

    #[test]
    fn a_program_that_moves_makes_its_addresses() {
        const MOVES: Facts<'_> = Facts {
            moves: true,
            ..FACTS
        };
        let far = || number("by", 8, 64) + &sum("far", "int_mult", ["rsi", "by"]);
        let before = LIMIT - 16;
        let given = [far(), read("far", number("base", before, 64))];
        let wanted = [far(), read("far", part("base", before, ("limit", 4)))];
        // It may be how far a field is into something large.
        for made in [&[][..], &[TABLE + 0x100]] {
            assert_named(&laid_out(MOVES, made), &given, &given);
        }
        assert_named(&laid_out(MOVES, &[LIMIT]), &given, &wanted);
        assert_named(&program(&[]), &given, &wanted);
    }

    #[test]
    fn what_is_no_index_is_counted_from_no_array() {
        let base = || number("base", COUNTS - 4, 64);
        let less = "%less = \"pcode.int_2comp\"(%rsi) : (i64) -> i64\n";
        // A sum of halves of registers is no address.
        let half = cut("i", ["rsi", "zero"], 32)
            + &number("base", COUNTS - 4, 32)
            + "%low = \"pcode.int_add\"(%i, %base) : (i32, i32) -> i32\n\
               %at = \"pcode.int_zext\"(%low) : (i32) -> i64\n";
        for given in [
            // What is counted down from there lies before it.
            [less.to_owned(), read("less", base())],
            [number("i", 4, 64), read("i", base())],
            [
                half,
                store("rdi", "rsi", 64) + &load("v", "at", 8) + &back(&["v: i8"]),
            ],
        ] {
            assert_named(&program(&[]), &given, &given);
        }
    }

    #[test]
    fn a_character_is_counted_from_the_first_of_its_kind() {
        let zero = TABLE - u64::from(b'0');
        let known = program(&[TABLE]);
        let [number, name] = [number("base", zero, 64), part("base", zero, ("table", 64))];
        for (index, lines) in [
            ("c", letter("zext")),
            ("c", letter("sext")),
            ("i", letter("zext") + &or(97)),
        ] {
            let given = [lines.clone(), read(index, number.clone())];
            assert_named(&known, &given, &[lines, read(index, name.clone())]);
        }
        // Any number may be as wide as that, and 128 is no character.
        for (index, lines) in [("rdi", letter("zext")), ("i", letter("zext") + &or(128))] {
            let given = [lines, read(index, number.clone())];
            assert_named(&known, &given, &given);
        }
    }

    #[test]
    fn a_character_may_lead_far() {
        // Each digit has 2048 bytes, so the number lies far before the program.
        let zero = TABLE - u64::from(b'0') * 2048;
        let size = letter("zext") + &number("size", 2048, 64);
        let far = size + &sum("far", "int_mult", ["c", "size"]);
        let read = |base| [far.clone(), read("far", base)];
        let wanted = read(part("base", zero, ("table", 64)));
        let given = read(number("base", zero, 64));
        assert_named(&program(&[TABLE]), &given, &wanted);
    }

    /// The first eight bytes of a piece of `limit` are written, and `last`. The
    /// piece begins `first` bytes after `%start`, which [`LIMIT`] is.
    fn piece([first, last]: [&str; 2], [start, end]: [String; 2]) -> [String; 5] {
        [
            start,
            sum("first", "int_add", [first, "start"]),
            store("first", "half", 64),
            last.replace("END", &end),
            back(&["rax"]),
        ]
    }

    /// `%last`: an index of the two registers added to `%end`, in this order.
    /// The line of `%end` is to stand where that is read.
    fn last([some, last]: [[&str; 2]; 2]) -> String {
        let is_first = some[1] == "end";
        let [some, last] =
            [("some", some), ("last", last)].map(|(name, of)| sum(name, "int_add", of));
        if is_first {
            format!("END{some}{last}")
        } else {
            format!("{some}END{last}")
        }
    }

    /// Where the piece of [`piece`] begins and where its last eight bytes are
    /// counted from: the start of `limit`, or what lies before that.
    fn ends(object: (&str, u64)) -> [String; 2] {
        [
            part("start", LIMIT, ("limit", 4)),
            part("end", LIMIT - 8, object),
        ]
    }

    #[test]
    fn the_last_bytes_of_a_piece_are_counted_from_its_start() {
        // `memset(limit + i, 0, n)`: the first eight bytes, and the last. The
        // code uses what lies right before `limit` too.
        let known = program(&[COUNTS + 28, LIMIT]);
        let numbers = [number("start", LIMIT, 64), number("end", LIMIT - 8, 64)];
        let write = store("last", "half", 64);
        let both = last([["rdi", "rsi"], ["some", "end"]]) + &write;
        let one = last([["rdi", "end"], ["some", "rsi"]]) + &write;
        for ways in [["rdi", &one], ["rdi", &both], ["rsi", &both]] {
            let wanted = piece(ways, ends(("limit", 4)));
            assert_named(&known, &piece(ways, numbers.clone()), &wanted);
            // The start may have its name already.
            let [start, _] = ends(("limit", 4));
            let given = piece(ways, [start, numbers[1].clone()]);
            assert_named(&known, &given, &wanted);
        }
    }

    #[test]
    fn what_ends_elsewhere_is_no_piece() {
        let known = program(&[COUNTS + 28, LIMIT]);
        let numbers = [number("start", LIMIT, 64), number("end", LIMIT - 8, 64)];
        let last = last([["rdi", "end"], ["some", "rsi"]]);
        let [write, low] = [store("last", "half", 64), store("last", "zero", 32)];
        let less = last.replace("%last = \"pcode.int_add", "%last = \"pcode.int_sub");
        for ways in [
            // The start is another index, or there is no one width.
            ["rdx", &(last.clone() + &write)],
            ["rdi", &(last.clone() + &store("last", "last", 64))],
            ["rdi", &(last.clone() + &write + &low)],
            ["rdi", &(last.clone() + &low + &write)],
            // The rest is taken away.
            ["rdi", &(less + &write)],
        ] {
            let wanted = piece(ways, ends(("counts", 40)));
            assert_named(&known, &piece(ways, numbers.clone()), &wanted);
        }
    }

    #[test]
    fn a_piece_begins_where_its_object_does() {
        let last = last([["rdi", "end"], ["some", "rsi"]]) + &store("last", "half", 64);
        // Eight bytes on from there is the middle of `counts`, or not where the
        // index is added to.
        for (made, start, end) in [
            (&[][..], COUNTS, COUNTS + 8),
            (&[COUNTS + 28], LIMIT + 4, LIMIT - 8),
        ] {
            let mut ends = [number("start", start, 64), number("end", end, 64)];
            let given = piece(["rdi", &last], ends.clone());
            if !made.is_empty() {
                ends[1] = part("end", end, ("counts", 40));
            }
            assert_named(&program(made), &given, &piece(["rdi", &last], ends));
        }
    }
}

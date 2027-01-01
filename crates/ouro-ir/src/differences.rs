//! Writes a sum with an address below zero as a difference again.
//!
//! The address taken from another is held as a number added to it: `p - a` is
//! `p + 0xFFFFFFFFFFBFEFE0`. Only the low half of both may be summed, where no
//! more of the difference is read: how many items apart two addresses are is
//! often read as an `int`.

use ouro_core::Opcode::{IntAdd, IntSub, SubPiece};
use ouro_core::number::{Number, ZERO};

use crate::Stop;
use crate::addresses::{Role, SURELY_PLACED};
use crate::function::{OpId, ValueId};
use crate::inputs::{inputs_of, two};
use crate::kinds::High;
use crate::make::Before;
use crate::types::Naming;

/// A sum with a constant.
#[derive(Clone, Copy)]
struct Sum {
    op: OpId,
    rest: ValueId,
    constant: u64,
    /// How many bytes wide it is.
    size: u32,
}

impl Sum {
    /// The address that is added below zero, if one is.
    fn address(&self) -> u64 {
        let wide = 64_u32.saturating_sub(8 * self.size);
        self.constant.wrapping_neg() << wide >> wide
    }
}

impl Naming<'_, '_> {
    /// Put a name right before an operation.
    fn named_before(&mut self, op: OpId, name: High) -> Result<ValueId, Stop> {
        let named = self.function.before(op).name(name, self.pointer)?;
        self.names.extend(self.function.maker(named));
        Ok(named)
    }

    fn sum(&self, op: OpId) -> Result<Option<Sum>, Stop> {
        let function = &*self.function;
        if function[op].kind != IntAdd {
            return Ok(None);
        }
        let (rest, by) = two(&function[op].operands)?;
        let size = function.size_of(function.result(op))?;
        Ok(self.number(by).map(|constant| Sum {
            op,
            rest,
            constant,
            size,
        }))
    }

    /// The value as wide as an address that the rest of a sum is the low part
    /// of, or is itself.
    fn whole(&self, sum: &Sum) -> Result<Option<ValueId>, Stop> {
        let function = &*self.function;
        if sum.size == self.pointer {
            return Ok(Some(sum.rest));
        }
        let Some(cut) = inputs_of(function, sum.rest, SubPiece) else {
            return Ok(None);
        };
        let (whole, from) = two(&cut)?;
        let is_low = function.constant(from).is_none_or(|from| from == ZERO);
        let is_whole = is_low && function.size_of(whole)? == self.pointer;
        Ok(is_whole.then_some(whole))
    }

    /// What to take from a value instead of an address: the start of the
    /// object the value is counted from, where the address is in none or in
    /// another, as `p - (text - 1)` is as much as `p - text + 1`.
    fn measured_from(&self, value: ValueId, address: u64) -> Result<u64, Stop> {
        let home = self.only_home(&self.counted(value)?);
        let own = self.known.objects.object_at(address);
        Ok(home
            .filter(|home| Some(*home) != own)
            .map_or(address, |home| home.address))
    }

    /// The address taken in a sum, and its name.
    fn taken(&self, sum: &Sum, whole: ValueId) -> Result<Option<(u64, High)>, Stop> {
        let address = sum.address();
        if self.known.is_made(sum.constant) {
            return Ok(None);
        }
        let made = Some(address).filter(|address| self.known.is_made(*address));
        let Some(taken) = made.or_else(|| self.known.nearest(address)) else {
            return Ok(None);
        };
        let start = self.measured_from(whole, taken)?;
        let named = self.known.symbol(start, Role::Address);
        Ok(named.map(|named| (start, named)))
    }

    /// Write a sum as what `whole` is past an address, and how much further
    /// that is than it was.
    fn take(&mut self, sum: &Sum, whole: ValueId) -> Result<bool, Stop> {
        let Some((start, named)) = self.taken(sum, whole)? else {
            return Ok(false);
        };
        let size = self.pointer;
        let named = self.named_before(sum.op, named)?;
        let mut before = Before {
            function: self.function,
            op: sum.op,
        };
        let mut value = before.compute(IntSub, [whole, named])?;
        if start != sum.address() {
            let by = before.constant(Number::from(start.wrapping_sub(sum.address())), size)?;
            value = before.compute(IntAdd, [value, by])?;
        }
        if sum.size != size {
            value = before.part(value, 0..sum.size)?;
        }
        before.replace(value)?;
        Ok(true)
    }

    /// The same of a longer sum of low halves: `(int)p - n - (int)a`.
    fn take_low_half(&mut self, sum: &Sum) -> Result<bool, Stop> {
        let address = sum.address();
        let taken = Some(address).filter(|address| *address >= SURELY_PLACED);
        let taken = taken.and_then(|address| self.known.nearest(address));
        let named = taken.and_then(|taken| self.known.symbol(taken, Role::Address));
        let (Some(taken), Some(named)) = (taken, named) else {
            return Ok(false);
        };
        let named = self.named_before(sum.op, named)?;
        let mut before = Before {
            function: self.function,
            op: sum.op,
        };
        let low = before.part(named, 0..sum.size)?;
        let value = before.compute(IntSub, [sum.rest, low])?;
        let by = before.constant(Number::from(taken.wrapping_sub(address)), sum.size)?;
        let value = before.compute(IntAdd, [value, by])?;
        before.replace(value)?;
        Ok(true)
    }

    /// Write a sum with an address below zero as a difference, with the
    /// address named. Says whether `op` is one.
    pub(crate) fn name_difference(&mut self, op: OpId) -> Result<bool, Stop> {
        let Some(sum) = self.sum(op)? else {
            return Ok(false);
        };
        match self.whole(&sum)? {
            Some(whole) => self.take(&sum, whole),
            None if 2 * sum.size == self.pointer => self.take_low_half(&sum),
            None => Ok(false),
        }
    }
}

#[cfg(test)]
mod tests {
    use std::slice;

    use crate::testing::back;
    use crate::told::{
        COUNTS, LIMIT, SMALL, TABLE, TEXTS, assert_named, cut, laid_out, number, part, program,
        store, sum, text,
    };

    /// `%by`: an address below zero, with so many bits.
    fn below(address: u64, bits: u32) -> String {
        let number_of = 0_u64.wrapping_sub(address) << (64 - bits) >> (64 - bits);
        number("by", number_of, bits)
    }

    #[test]
    fn a_sum_with_an_address_below_zero_is_a_difference() {
        let given = |address| {
            let taken = sum("d", "int_add", ["rdi", "by"]);
            [below(address, 64), taken, back(&["d"])]
        };
        let wanted = |rest: &[String]| {
            let less = sum("d", "int_sub", ["rdi", "a"]);
            [&[part("a", TABLE, ("table", 64)), less], rest].concat()
        };
        let known = program(&[TABLE]);
        assert_named(&known, &given(TABLE), &wanted(&[back(&["d"])]));
        // `p + 4 - table`.
        let more = sum("e", "int_add", ["d", "four"]);
        let more = wanted(&[number("four", 4, 64), more, back(&["e"])]);
        assert_named(&known, &given(TABLE - 4), &more);
        // Nothing the code makes is near.
        let other = given(0x1000);
        assert_named(&program(&[COUNTS]), &other, &other);
        // The number that is added is an address itself.
        let known = program(&[TABLE, TABLE.wrapping_neg()]);
        assert_named(&known, &given(TABLE), &given(TABLE));
    }

    #[test]
    fn an_address_that_is_part_of_another_number_is_the_one_taken() {
        // The code makes both of these, and has the second by itself as well.
        let known = program(&[COUNTS + 8, TABLE]);
        let ending = [store("rsi", "t", 64), back(&["d"])];
        let given = |address| {
            let taken = sum("d", "int_add", ["rdi", "by"]);
            [
                &[number("t", TABLE, 64), below(address, 64), taken],
                &ending[..],
            ]
            .concat()
        };
        let wanted = |lines: &[String]| {
            let table = part("t", TABLE, ("table", 64));
            [lines, &[table], &ending].concat()
        };
        let further = (COUNTS + 8).wrapping_sub(TABLE - 4);
        let near = wanted(&[
            part("a", COUNTS + 8, ("counts", 40)),
            sum("e", "int_sub", ["rdi", "a"]),
            number("by", further, 64),
            sum("d", "int_add", ["e", "by"]),
        ]);
        assert_named(&known, &given(TABLE - 4), &near);
        // This is the second one itself.
        let same = wanted(&[
            part("a", TABLE, ("table", 64)),
            sum("d", "int_sub", ["rdi", "a"]),
        ]);
        assert_named(&known, &given(TABLE), &same);
    }

    #[test]
    fn what_is_taken_from_an_address_is_in_the_same_object() {
        let table = ("table", 64);
        let names = part("p", TABLE + 8, table) + &part("c", COUNTS, ("counts", 40));
        // `q` is worked out from one address or from two.
        let [one, two] =
            [["p", "rdi"], ["p", "c"]].map(|of| names.clone() + &sum("q", "int_and", of));
        let less =
            |q: &String, lines: &[String]| [slice::from_ref(q), lines, &[back(&["d"])]].concat();
        let by = |address| [below(address, 64), sum("d", "int_add", ["q", "by"])];
        let is = |name| [name, sum("d", "int_sub", ["q", "a"])];
        let wanted = less(&one, &is(part("a", TABLE + 16, table)));
        assert_named(
            &program(&[TABLE + 16]),
            &less(&one, &by(TABLE + 16)),
            &wanted,
        );
        // What lies elsewhere is so far from the start of it.
        let start = [
            part("a", TABLE, table),
            sum("e", "int_sub", ["q", "a"]),
            number("by", TABLE - LIMIT, 64),
            sum("d", "int_add", ["e", "by"]),
        ];
        assert_named(
            &program(&[LIMIT]),
            &less(&one, &by(LIMIT)),
            &less(&one, &start),
        );
        // From two objects there is no one start.
        let wanted = less(&two, &is(part("a", LIMIT, ("limit", 4))));
        assert_named(&program(&[LIMIT]), &less(&two, &by(LIMIT)), &wanted);
    }

    /// `%name`: the low half of a value.
    fn low(name: &str, value: &str) -> String {
        cut(name, [value, "zero"], 32)
    }

    /// `%name = left opcode right`, for halves.
    fn half(name: &str, opcode: &str, [left, right]: [&str; 2]) -> String {
        format!("%{name} = \"pcode.{opcode}\"(%{left}, %{right}) : (i32, i32) -> i32\n")
    }

    #[test]
    fn a_text_that_is_taken_from_something_has_a_place() {
        let kept = |kept, taken: [String; 2]| {
            let [from, less] = taken;
            [kept, store("rsi", "t", 64), from, less, back(&["d"])]
        };
        let less = [below(TEXTS, 64), sum("d", "int_add", ["rdi", "by"])];
        let given = kept(text("t", TEXTS, "%d items"), less);
        let place = |name| part(name, TEXTS, ("DAT_00102000", 0x1000));
        let less = [place("a"), sum("d", "int_sub", ["rdi", "a"])];
        assert_named(&program(&[TEXTS]), &given, &kept(place("t"), less));
    }

    #[test]
    fn the_low_half_of_a_difference_is_one_too() {
        // All of both registers is read as well.
        let read = |lines: &[String]| {
            let rest = [store("rsi", "rdi", 64), back(&["d: i32"])];
            [&[low("p", "rdi"), low("n", "rsi")], lines, &rest].concat()
        };
        let table = part("a", TABLE, ("table", 64));
        let known = program(&[TABLE]);
        let given = read(&[below(TABLE, 32), half("d", "int_add", ["p", "by"])]);
        let whole = sum("whole", "int_sub", ["rdi", "a"]);
        let wanted = read(&[table.clone(), whole, low("d", "whole")]);
        assert_named(&known, &given, &wanted);
        // `(int)p - n - (int)table`.
        let less = half("m", "int_sub", ["p", "n"]);
        let given = [
            less.clone(),
            below(TABLE, 32),
            half("d", "int_add", ["m", "by"]),
        ];
        let wanted = [less, table, low("b", "a"), half("d", "int_sub", ["m", "b"])];
        assert_named(&known, &read(&given), &read(&wanted));
    }

    /// `%p + number` for so many low bits of the number, and all of `rdi` read
    /// as well.
    fn less(part: String, address: u64, bits: u32) -> [String; 4] {
        let ty = format!("i{bits}");
        let taken = format!("%d = \"pcode.int_add\"(%p, %by) : ({ty}, {ty}) -> {ty}\n");
        let rest = store("rsi", "rdi", 64) + &back(&[&format!("d: {ty}")]);
        [part, below(address, bits), taken, rest]
    }

    #[test]
    fn a_half_that_is_the_low_half_of_no_address_is_less_a_low_half() {
        let upper = number("four", 4, 32) + &cut("p", ["rdi", "four"], 32);
        let wide = "%p = \"pcode.subpiece\"(%xmm0, %zero) : (i128, i32) -> i32\n".to_owned();
        for part_of in [upper, wide] {
            let given = less(part_of.clone(), TABLE, 32);
            let taken = [
                part_of,
                part("a", TABLE, ("table", 64)) + &low("b", "a"),
                half("d", "int_sub", ["p", "b"]),
                given[3].clone(),
            ];
            assert_named(&program(&[TABLE]), &given, &taken);
        }
    }

    #[test]
    fn a_small_number_or_one_of_six_bytes_is_no_half_of_an_address() {
        let upper = |from, bits| number("n", from, 32) + &cut("p", ["rdi", "n"], bits);
        let small = less(upper(4, 32), 0x1000, 32);
        assert_named(&laid_out(SMALL, &[0x1000]), &small, &small);
        let six = less(upper(2, 48), TABLE, 48);
        assert_named(&program(&[TABLE]), &six, &six);
    }
}

//! Reads and writes in halves what lies across the end of an object.
//!
//! What is read there is a part of one object and a part of the next, which
//! only lie side by side in the program as it was. A number of more than 64
//! bits is written that way too, as C has no constant for it.

use ouro_core::Opcode::IntAdd;
use ouro_core::number::Number;

use crate::Stop;
use crate::function::{Function, NewOp, OpId, ValueId};
use crate::inputs::apart;
use crate::kinds::{Kind, Pcode};
use crate::make::{Before, int_type};
use crate::types::Naming;

/// A read or a write of memory.
#[derive(Clone, Copy)]
pub(crate) struct Access {
    pub op: OpId,
    pub address: ValueId,
    /// What is read, or written.
    pub value: ValueId,
    /// How many bytes that is.
    pub width: u32,
    pub is_read: bool,
}

impl Access {
    /// What an operation reads or writes. None for one that does neither.
    pub(crate) fn of(function: &Function, op: OpId) -> Result<Option<Self>, Stop> {
        let operands = &function[op].operands;
        let (value, is_read) = match function[op].kind {
            Kind::Pcode(Pcode::Load) => (function.result(op), true),
            Kind::Pcode(Pcode::Store) => (operands[1], false),
            _ => return Ok(None),
        };
        Ok(Some(Self {
            op,
            address: operands[0],
            value,
            width: function.size_of(value)?,
            is_read,
        }))
    }
}

impl Before<'_> {
    /// The address `by` bytes past another.
    fn moved(&mut self, address: ValueId, by: u32) -> Result<ValueId, Stop> {
        let (by, size) = (Number::from(by), self.function.size_of(address)?);
        if let Some(number) = self.function.constant(address) {
            return self.constant(number.wrapping_add(by), size);
        }
        let (base, added) = apart(self.function, address)?;
        let step = self.constant(added.wrapping_add(by), size)?;
        self.compute(IntAdd, [base, step])
    }

    /// Read half as many bytes at each of two addresses, and put them together.
    /// The second address is where the upper ones are.
    fn read_halves(&mut self, read: &Access, places: [ValueId; 2]) -> Result<[OpId; 2], Stop> {
        let ty = int_type(self.function, (read.width / 2).into())?;
        let halves = places.map(|place| self.function.make(Pcode::Load, &[place], ty));
        for half in halves {
            self.put(half)?;
        }
        let [low, high] = halves.map(|half| self.function.result(half));
        let joined = self.join(high, low)?;
        self.function.replace_all_uses_with(read.value, joined);
        Ok(halves)
    }

    /// Write half of the bytes at each of two addresses, the upper ones at the
    /// second.
    fn write_halves(&mut self, write: &Access, places: [ValueId; 2]) -> Result<[OpId; 2], Stop> {
        let half = write.width / 2;
        let mut put = |place, start| {
            let reads = [place, self.part(write.value, start..start + half)?];
            let half = self.function.create(NewOp::reading(Pcode::Store, &reads));
            self.put(half).map(|()| half)
        };
        Ok([put(places[0], 0)?, put(places[1], half)?])
    }
}

impl Naming<'_, '_> {
    /// Whether something is to be read or written in halves.
    fn is_split(&self, access: &Access) -> bool {
        let width = access.width;
        let is_across = |address| {
            let whole = self.known.objects.object_at(address);
            whole.is_some_and(|whole| whole.stop() - address < u64::from(width))
        };
        let is_wide = width > 8 && self.function.constant(access.value).is_some();
        width > 1
            && width.is_power_of_two()
            && (is_wide || self.number(access.address).is_some_and(is_across))
    }

    /// Put two reads or writes of half as many bytes in the place of one, and
    /// give them.
    fn split(&mut self, access: &Access) -> Result<[OpId; 2], Stop> {
        let mut before = Before {
            function: self.function,
            op: access.op,
        };
        let next = before.moved(access.address, access.width / 2)?;
        let mut places = [access.address, next];
        if self.bigendian {
            places.reverse();
        }
        let halves = if access.is_read {
            before.read_halves(access, places)?
        } else {
            before.write_halves(access, places)?
        };
        self.function.erase_op(access.op, true)?;
        Ok(halves)
    }

    /// The access an operation is, where it is to be made in halves.
    fn to_split(&self, op: OpId) -> Result<Option<Access>, Stop> {
        let access = Access::of(self.function, op)?;
        Ok(access.filter(|access| self.is_split(access)))
    }

    /// Read and write in halves what is to be, and the halves again. Says
    /// whether anything is.
    pub(crate) fn split_accesses(&mut self) -> Result<bool, Stop> {
        let mut work = Vec::new();
        for op in self.function.every_op() {
            if self.to_split(op)?.is_some() {
                work.push(op);
            }
        }
        let changed = !work.is_empty();
        while let Some(op) = work.pop() {
            if let Some(access) = self.to_split(op)? {
                work.extend(self.split(&access)?);
            }
        }
        Ok(changed)
    }
}

#[cfg(test)]
mod tests {
    use crate::testing::{back, printed, x86_function};
    use crate::told::{
        COUNTS, LIMIT, assert_named, field, load, name_in, number, part, program, store, sum,
        untold,
    };

    /// Read four bytes at each of two places. The second has the upper ones.
    fn halves([low, high]: [String; 2]) -> [String; 6] {
        let join = "%v = \"pcode.piece\"(%b, %a) : (i32, i32) -> i64\n";
        let [a, b] = [load("a", "low", 32), load("b", "high", 32)];
        [low, a, high, b, join.into(), back(&["v"])]
    }

    #[test]
    fn what_lies_across_an_end_is_read_in_halves() {
        let read = |at| [at, load("v", "at", 64), back(&["v"])];
        let given = read(number("at", COUNTS + 36, 64));
        let mut known = program(&[]);
        let last = |name| part(name, COUNTS + 36, ("counts", 40));
        let next = |name| part(name, LIMIT, ("limit", 4));
        assert_named(&known, &given, &halves([last("low"), next("high")]));
        known.is_bigendian = true;
        assert_named(&known, &given, &halves([next("low"), last("high")]));
        // All of it is in the one object.
        let given = read(number("at", COUNTS + 32, 64));
        let wanted = read(part("at", COUNTS + 32, ("counts", 40)));
        assert_named(&known, &given, &wanted);
    }

    #[test]
    fn a_half_that_lies_across_an_end_is_read_in_halves_too() {
        let given = [
            number("at", COUNTS + 39, 64),
            load("v", "at", 32),
            back(&["v: i32"]),
        ];
        let wanted = [
            part("last", COUNTS + 39, ("counts", 40)),
            load("a", "last", 8),
            part("next", LIMIT, ("limit", 4)),
            load("b", "next", 8),
            "%low = \"pcode.piece\"(%b, %a) : (i8, i8) -> i16\n".into(),
            part("rest", COUNTS + 41, ("limit", 4)),
            load("high", "rest", 16),
            "%v = \"pcode.piece\"(%high, %low) : (i16, i16) -> i32\n".into(),
            back(&["v: i32"]),
        ];
        assert_named(&program(&[]), &given, &wanted);
    }

    #[test]
    fn what_has_no_halves_or_no_need_of_them_is_left_whole() {
        let known = program(&[]);
        let copied = [
            load("v", "rdi", 128),
            store("rsi", "v", 128),
            back(&["rax"]),
        ];
        assert_named(&known, &copied, &copied);
        let written = [number("n", 5, 80), store("rdi", "n", 80), back(&["rax"])];
        assert_named(&known, &written, &written);
    }

    #[test]
    fn a_number_too_wide_for_c_is_written_in_halves() {
        let two_and_five = (2_u128 << 64) + 5;
        let given = [
            number("by", 16, 64),
            sum("at", "int_add", ["rdi", "by"]),
            format!("%n = \"pcode.const\"() <{{value = {two_and_five} : i128}}> : () -> i128\n"),
            store("at", "n", 128),
            back(&["rax"]),
        ];
        let wanted = [
            number("low", 5, 64),
            field("at", "rdi", 16),
            store("at", "low", 64),
            number("high", 2, 64),
            field("next", "rdi", 24),
            store("next", "high", 64),
            back(&["rax"]),
        ];
        assert_named(&program(&[]), &given, &wanted);
    }

    #[test]
    fn nothing_is_left_of_what_is_written_in_halves() {
        // Nothing is named here, as the address has a name.
        let at = "%at = \"high.var\"() <{offset = -24 : i64, size = 16 : i64}> : () -> i64\n";
        let wide = [number("n", 5, 128), store("at", "n", 128)].concat();
        let mut function = x86_function(&[at, &wide, &back(&["rax"])].concat());
        name_in(&program(&[]), &mut function, &mut untold());
        let left = printed(&function);
        assert!(left.contains("(i64, i64) -> ()") && !left.contains("i128) -> ()"));
        assert!(!left.contains("value = 5 : i128"), "{left}");
    }
}

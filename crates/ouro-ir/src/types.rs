//! Says what the addresses in a function are addresses of.
//!
//! A constant that is the address of something the program names becomes a
//! `high.symbol`, and a text handed to a call carries its letters. An address
//! worked out as a base plus a scaled index becomes a `high.array_index`, and
//! a base plus a constant a `high.field_access`, so that the printer can write
//! `p[i]` and a field where the machine did sums.
//!
//! An address of data is counted from the start of the object it is in. What
//! is read or written across the end of one object is read or written in
//! pieces, one from each: nothing is then left that only works while the
//! objects lie in memory as they did in the program.

use ouro_core::Opcode::{IntAdd, IntLeft, IntMult};
use ouro_core::number::Number;
use smallvec::smallvec;

use crate::Stop;
use crate::addresses::{Addresses, Role};
use crate::function::{Function, NewOp, OpId, Operands, ValueId};
use crate::heritage::simplify_once;
use crate::inputs::sides;
use crate::kinds::{High, Kind, Pcode};
use crate::known::Context;
use crate::make::constant_of;
use crate::prototype::Signature;
use crate::widths::Narrowing;

/// A constant further than this is not taken for how far a field of anything
/// is from its start.
const FARTHEST_FIELD: u64 = 1 << 16;

/// One operand of an operation.
pub(crate) type Slot = (OpId, usize);

/// An operation to be made that stands for a number, and what it reads.
pub(crate) struct Stands {
    pub kind: High,
    pub reads: Operands,
}

impl From<High> for Stands {
    fn from(kind: High) -> Self {
        let reads = Operands::new();
        Self { kind, reads }
    }
}

/// A function whose addresses are being named.
pub(crate) struct Naming<'f, 'a> {
    pub function: &'f mut Function,
    /// What its addresses are addresses of.
    pub known: Addresses<'a>,
    /// How many bytes wide an address is.
    pub pointer: u32,
    /// Whether the most significant byte comes first in memory.
    pub bigendian: bool,
    /// The names it has so far.
    pub names: Vec<OpId>,
}

/// The index and the size of an item in `index * size` or
/// `index << log2(size)`.
pub(crate) fn scaled(function: &Function, value: ValueId) -> Result<Option<(ValueId, u32)>, Stop> {
    let small = |by| function.constant(by).and_then(|by| u32::try_from(by).ok());
    if let Some((index, size)) = sides(function, value, IntMult)?
        && let Some(size @ (2 | 4 | 8 | 16)) = small(size)
    {
        return Ok(Some((index, size)));
    }
    let shifted = sides(function, value, IntLeft)?;
    Ok(shifted.and_then(|(index, by)| match small(by) {
        Some(by @ 1..=4) => Some((index, 1 << by)),
        _ => None,
    }))
}

impl<'f, 'a> Naming<'f, 'a> {
    pub(crate) fn of(function: &'f mut Function, context: &Context<'a>) -> Self {
        Self {
            known: Addresses::of(context),
            pointer: context.conventions.pointer.size,
            bigendian: context.conventions.memory_bigendian,
            function,
            names: Vec::new(),
        }
    }
}

impl Naming<'_, '_> {
    /// The number a value is, where it is one that an address may be.
    pub(crate) fn number(&self, value: ValueId) -> Option<u64> {
        let number = self.function.constant(value)?;
        u64::try_from(number).ok()
    }

    /// Have an operand read what is made to stand for the number it reads now.
    /// Says whether anything is.
    pub(crate) fn replace(
        &mut self,
        (op, index): Slot,
        made: Option<Stands>,
    ) -> Result<bool, Stop> {
        let Some(Stands { kind, reads }) = made else {
            return Ok(false);
        };
        let function = &mut *self.function;
        let old = function[op].operands[index];
        let is_name = matches!(kind, High::Symbol { .. });
        let made = function.make(kind, &reads, function[old].ty);
        self.names.extend(is_name.then_some(made));
        let is_branch = !function[op].successors.is_empty();
        let maker = function.maker(old).filter(|_| is_branch);
        function.insert_before(made, maker.unwrap_or(op))?;
        let new = function.result(made);
        function.set_operand(op, index, new);
        if is_branch {
            // What branches hand on stays one value, or a loop would count
            // with two that are alike.
            function.replace_uses_with_if(old, new, |function, reader| {
                !function[reader.op].successors.is_empty()
            });
        }
        Ok(true)
    }

    /// Name an operand, where it is an address in the program.
    pub(crate) fn name(&mut self, slot: Slot, role: Role) -> Result<bool, Stop> {
        let address = self.number(self.function[slot.0].operands[slot.1]);
        let symbol = address.and_then(|address| self.known.symbol(address, role));
        self.replace(slot, symbol.map(Stands::from))
    }

    /// Call an address no function was found at as the memory that is there: a
    /// program may write code to it before it calls it. Says whether there is
    /// one.
    fn call_through_pointers(&mut self, reaching: &[OpId]) -> Result<bool, Stop> {
        let mut changed = false;
        for call in reaching.iter().copied() {
            let Kind::Pcode(Pcode::Call {
                target,
                ref inputs,
                ref outputs,
                ref reals,
                returns_real,
            }) = self.function[call].kind
            else {
                continue;
            };
            if self.known.known.function_at(target).is_some() {
                continue;
            }
            let through = Pcode::CallInd {
                inputs: inputs.clone(),
                outputs: outputs.clone(),
                reals: reals.clone(),
                returns_real,
            };
            self.call_through(call, (target, through))?;
            changed = true;
        }
        Ok(changed)
    }

    fn call_through(&mut self, call: OpId, (target, kind): (u64, Pcode)) -> Result<(), Stop> {
        let function = &mut *self.function;
        let target = constant_of(function, Number::from(target), self.pointer)?;
        function.insert_before(target, call)?;
        let mut reads: Operands = smallvec![function.result(target)];
        reads.extend_from_slice(&function[call].operands);
        let results = function.results(call);
        let types: Vec<_> = results.map(|result| function[result].ty).collect();
        let held = &function[call];
        let made = NewOp::reading(kind, &reads).making(&types);
        let made = made.from(held.at).carrying(held.more);
        let made = function.create(made);
        function.replace_op(call, made)
    }

    /// What an address stands for that `width` bytes are read or written
    /// through.
    fn worked_out(&self, value: ValueId, width: u32) -> Result<Option<Stands>, Stop> {
        if let Some(address) = self.number(value) {
            let symbol = self.known.symbol(address, Role::Address);
            return Ok(symbol.map(Stands::from));
        }
        let Some((left, right)) = sides(self.function, value, IntAdd)? else {
            return Ok(None);
        };
        for (base, offset) in [(left, right), (right, left)] {
            let scaled = scaled(self.function, offset)?;
            if let Some((index, _)) = scaled.filter(|(_, size)| *size == width) {
                let kind = High::ArrayIndex {
                    scale: width.into(),
                };
                let reads = smallvec![base, index];
                return Ok(Some(Stands { kind, reads }));
            }
        }
        Ok(self.field(left, right))
    }

    /// A field a constant away from what a pointer points at. An address in
    /// the stack frame is known better than that.
    fn field(&self, base: ValueId, offset: ValueId) -> Option<Stands> {
        let maker = self.function.maker(base).map(|op| &self.function[op].kind);
        let is_framed = matches!(maker, Some(Kind::High(High::Var { .. })));
        let offset = self.number(offset)?;
        let is_field = (1..FARTHEST_FIELD).contains(&offset) && !is_framed;
        is_field.then(|| Stands {
            kind: High::FieldAccess {
                offset: offset as i64,
            },
            reads: smallvec![base],
        })
    }

    /// Name an address `width` bytes are read or written through: the first
    /// operand of `op`.
    fn name_reached(&mut self, op: OpId, width: ValueId) -> Result<bool, Stop> {
        let width = self.function.size_of(width)?;
        let made = self.worked_out(self.function[op].operands[0], width)?;
        self.replace((op, 0), made)
    }

    fn name_arguments(&mut self, call: OpId) -> Result<bool, Stop> {
        let mut changed = false;
        for index in 0..self.function[call].operands.len() {
            let role = match &self.function[call].kind {
                Kind::High(High::Call { callee, .. })
                    if self.known.known.takes_text(callee, index) =>
                {
                    Role::Text
                }
                _ => Role::Value,
            };
            changed |= self.name((call, index), role)?;
        }
        Ok(changed)
    }

    /// Say what each address stands for that is read or written through, and
    /// each that is stored or handed to a call.
    pub(crate) fn name_what_is_reached(&mut self, reaching: &[OpId]) -> Result<bool, Stop> {
        let mut changed = false;
        for op in reaching.iter().copied() {
            changed |= match self.function[op].kind {
                Kind::Pcode(Pcode::Load) => self.name_reached(op, self.function.result(op))?,
                Kind::Pcode(Pcode::Store) => {
                    let value = self.function[op].operands[1];
                    self.name_reached(op, value)? | self.name((op, 1), Role::Value)?
                }
                ref other if other.is_call() => self.name_arguments(op)?,
                _ => false,
            };
        }
        Ok(changed)
    }

    /// Name every address there is, and have the calls hand over what is used.
    /// Says whether there is one to be named.
    fn name_all(&mut self) -> Result<bool, Stop> {
        let mut sought = self.look();
        let is_called = self.call_through_pointers(&sought.reaching)?;
        let mut changed = self.split_accesses(&sought.reaching)?;
        if is_called || changed {
            sought = self.look();
        }
        changed |= self.name_bases(&sought)?;
        changed |= self.name_what_is_reached(&sought.reaching)?;
        changed |= self.name_places(&sought)?;
        changed |= self.narrow_calls(&sought.reaching)?;
        Ok(changed)
    }
}

impl Function {
    /// Name what the addresses in the function are addresses of, and find out
    /// how much of its parameters and of its result is used, which `signature`
    /// then says.
    ///
    /// # Errors
    ///
    /// A [`Stop`], when a step cannot go on. The function is then of no more
    /// use.
    pub fn name_addresses(
        &mut self,
        context: &Context<'_>,
        signature: &mut Signature,
    ) -> Result<(), Stop> {
        let mut narrowing = Narrowing {
            context,
            function: self,
            signature,
        };
        let is_narrowed = narrowing.narrow_to_the_lowest()?;
        if Naming::of(narrowing.function, context).name_all()? || is_narrowed {
            // The sums the addresses were made of have nothing left to do.
            simplify_once(narrowing.function)?;
        }
        if narrowing.narrow()? {
            simplify_once(narrowing.function)?;
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use crate::testing::{back, printed, x86_function};
    use crate::told::{
        TABLE, TEXTS, assert_named, call, call_at, carried_by_call, cut, field, item, load,
        name_in, number, part, program, store, sum, text, untold,
    };

    /// Read so many bits at `rdi + (rsi opcode by)`, and keep them.
    fn scaled(opcode: &str, by: u64, bits: u32) -> [String; 6] {
        [
            number("by", by, 64),
            sum("far", opcode, ["rsi", "by"]),
            sum("at", "int_add", ["rdi", "far"]),
            load("v", "at", bits),
            store("rsi", "v", bits),
            back(&["rax"]),
        ]
    }

    #[test]
    fn a_scaled_index_says_which_item_is_read() {
        let known = program(&[]);
        for (opcode, by, bits) in [
            ("int_mult", 8, 64),
            ("int_left", 3, 64),
            ("int_mult", 16, 128),
            ("int_left", 4, 128),
        ] {
            let given = scaled(opcode, by, bits);
            let wanted = [&[item("at", ["rdi", "rsi"], bits / 8)], &given[3..]].concat();
            assert_named(&known, &given, &wanted);
        }
        // Four bytes of an item of eight are a part of it, and what goes on by
        // single bytes says nothing about items.
        for given in [
            scaled("int_mult", 8, 32),
            scaled("int_mult", 1, 8),
            scaled("int_left", 0, 8),
        ] {
            assert_named(&known, &given, &given);
        }
    }

    #[test]
    fn what_an_address_was_worked_out_with_is_gone() {
        let left = |lines: &[String]| {
            let mut function = x86_function(&lines.concat());
            name_in(&program(&[]), &mut function, &mut untold());
            printed(&function)
        };
        assert!(!left(&scaled("int_mult", 8, 64)).contains("int_mult"));
        // So is a register of which only a part is read.
        let low = cut("a", ["rdi", "zero"], 32);
        let left = left(&[low, store("rsi", "a", 32), back(&["rax"])]);
        assert!(!left.contains("56, 8>"), "{left}");
    }

    #[test]
    fn a_constant_further_on_is_a_field() {
        let read = |lines: &[String]| [lines, &[load("v", "at", 32), back(&["v: i32"])]].concat();
        let at = |by| read(&[number("by", by, 64), sum("at", "int_add", ["rdi", "by"])]);
        let known = program(&[]);
        assert_named(&known, &at(0xFFFF), &read(&[field("at", "rdi", 0xFFFF)]));
        assert_named(&known, &at(0x1_0000), &at(0x1_0000));
        assert_named(&known, &at(0), &at(0));
        // What is in the stack frame has a name that says more.
        let framed = "%f = \"high.var\"() <{offset = -24 : i64, size = 16 : i64}> : () -> i64\n";
        let framed = [&[framed.to_owned()], &at(8)[..]].concat();
        let framed: Vec<_> = framed
            .iter()
            .map(|line| line.replace("(%rdi", "(%f"))
            .collect();
        assert_named(&known, &framed, &framed);
    }

    #[test]
    fn a_text_is_handed_to_a_call_with_its_letters() {
        let hand = |argument: String| [argument, call("c", "print", "a"), back(&["c"])];
        let given = hand(number("a", TEXTS + 9, 64));
        let known = program(&[]);
        assert_named(&known, &given, &hand(text("a", TEXTS + 9, "no items")));
        // A number that is no text and no address the function makes.
        let given = hand(number("a", TABLE + 8, 64));
        assert_named(&known, &given, &given);
        let known = program(&[TABLE + 8]);
        assert_named(&known, &given, &hand(part("a", TABLE + 8, ("table", 64))));
    }

    #[test]
    fn a_text_may_be_stored_or_handed_over_where_only_a_text_can_be() {
        let mut known = program(&[]);
        let stored = |a: String| [a, store("rdi", "a", 64), back(&["rax"])];
        let wanted = stored(text("a", TEXTS + 9, "no items"));
        assert_named(&known, &stored(number("a", TEXTS + 9, 64)), &wanted);
        // One letter may be any number everywhere else.
        let hand = |a: String| [a, call("c", "print", "a"), back(&["c"])];
        let given = hand(number("a", TEXTS + 22, 64));
        assert_named(&known, &given, &given);
        known.takes_text = vec![("print", 0)];
        assert_named(&known, &given, &hand(text("a", TEXTS + 22, "A")));
    }

    #[test]
    fn a_call_of_what_is_no_function_goes_through_a_pointer() {
        let call = |to: &str| {
            let place = "[#pcode.varnode<\"register\", 56, 8>]";
            format!(
                "%c = \"pcode.call{to}inputs = {place}, outputs = {place}, \
                 reals = array<i32: 0>, returns_real}}> : ("
            )
        };
        let direct = call_at(TABLE, "rdi", 64);
        let through = call("ind\"(%to, %rdi) <{") + "i64, i64) -> i64\n";
        let wanted = [part("to", TABLE, ("table", 64)), through, back(&["c"])];
        let given = [direct, back(&["c"])];
        assert_named(&program(&[]), &given, &wanted);
        assert_eq!(carried_by_call(&program(&[]), &given), 7);
        // A function may stand among the data.
        let mut known = program(&[]);
        known.functions = vec![(TABLE, "")];
        assert_named(&known, &given, &given);
    }
}

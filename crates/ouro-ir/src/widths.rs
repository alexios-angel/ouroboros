//! Gives parameters, arguments and results the widths that are used.
//!
//! A function that takes or gives an `int` finds or leaves it in the low half
//! of a register, and whatever is in the other half means nothing.

use ouro_core::Opcode::{self, IntSExt, IntZExt, SubPiece};
use ouro_core::evaluate;
use ouro_core::number::{ZERO, mask};

use crate::Stop;
use crate::function::{Function, NewOp, OpId, ValueId};
use crate::kinds::{High, Kind, Pcode};
use crate::known::Known;
use crate::make::{Before, int_type};
use crate::place::Place;
use crate::prototype::Signature;
use crate::types::Naming;
use crate::worklist::Walk;

/// How many bytes an `int` has.
const INT: u32 = 4;

/// How many bytes a result has, and how it is made as wide as its register.
pub(crate) type Widened = (u32, Opcode);

/// What a call takes and gives, where that is known.
pub(crate) fn signature_of<'a>(known: &'a dyn Known, call: &Kind) -> Option<&'a Signature> {
    match call {
        Kind::High(High::Call { callee, .. }) => known.signature_of(callee),
        Kind::Pcode(Pcode::Call { target, .. }) => known.signature_at(*target),
        _ => None,
    }
}

impl Naming<'_, '_> {
    /// Cut the arguments of a call down to what its callee reads of them.
    fn narrow_arguments(&mut self, call: OpId, wanted: &[(u32, u32)]) -> Result<bool, Stop> {
        let mut changed = false;
        for (index, width) in wanted {
            let index = *index as usize;
            let Some(value) = self.function[call].operands.get(index).copied() else {
                continue;
            };
            if self.function.size_of(value)? > *width {
                let mut before = Before {
                    function: self.function,
                    op: call,
                };
                let cut = before.cut(value, 0..*width)?;
                self.function.set_operand(call, index, cut);
                changed = true;
            }
        }
        Ok(changed)
    }

    /// Have a call give the bytes its callee sets, and widen those as the
    /// callee does.
    fn narrow_result(&mut self, call: OpId, (width, opcode): Widened) -> Result<bool, Stop> {
        let function = &mut *self.function;
        let Some(old) = function.results(call).next() else {
            return Ok(false);
        };
        let size = function.size_of(old)?;
        if !function.is_read(old) || width >= size {
            return Ok(false);
        }
        let mut types: Vec<_> = function.results(call).map(|one| function[one].ty).collect();
        types[0] = int_type(function, width.into())?;
        let held = function[call].clone();
        let made = NewOp::reading(held.kind, &held.operands).making(&types);
        let made = function.create(made.from(held.at).carrying(held.more));
        let ty = int_type(function, size.into())?;
        let wide = function.make(opcode, &[function.result(made)], ty);
        function.insert_all_before(&[made, wide], call)?;
        function.replace_all_uses_with(old, function.result(wide));
        for (was, is) in function.results(call).zip(function.results(made)).skip(1) {
            function.replace_all_uses_with(was, is);
        }
        function.erase_op(call, true)?;
        Ok(true)
    }

    /// Give each call's arguments and result the widths its callee was found
    /// to use. Says whether one was wider.
    pub(crate) fn narrow_calls(&mut self) -> Result<bool, Stop> {
        let known = self.known.known;
        let mut changed = false;
        let mut walk = Walk::over(self.function);
        while let Some(op) = walk.next(self.function) {
            let Some(signature) = signature_of(known, &self.function[op].kind) else {
                continue;
            };
            changed |= self.narrow_arguments(op, &signature.reals)?;
            changed |= self.narrow_arguments(op, &signature.widths)?;
            let real = signature.real_result.map(|width| (width, IntZExt));
            if let Some(widened) = real.or(signature.widened) {
                changed |= self.narrow_result(op, widened)?;
            }
        }
        Ok(changed)
    }
}

/// A function whose own parameters and result are given the widths it uses.
pub(crate) struct Narrowing<'f> {
    pub known: &'f dyn Known,
    pub function: &'f mut Function,
    pub signature: &'f mut Signature,
    /// Whether the most significant byte of a register comes first.
    pub bigendian: bool,
}

impl Narrowing<'_> {
    /// The operations that take the low bytes of a value, each with how many it
    /// takes. None where something else reads the value as well, or nothing
    /// does.
    fn cuts(&self, value: ValueId) -> Result<Option<Vec<(OpId, u32)>>, Stop> {
        let function = &*self.function;
        let mut cuts = Vec::new();
        for reader in function.readers(value) {
            let read = &function[reader.op];
            let is_low = read.kind == SubPiece && function.constant(read.operands[1]) == Some(ZERO);
            if !is_low {
                return Ok(None);
            }
            cuts.push((reader.op, function.size_of(function.result(reader.op))?));
        }
        Ok(Some(cuts).filter(|cuts| !cuts.is_empty()))
    }

    /// The low `width` bytes of a register, or those that hold them where the
    /// most significant comes first.
    const fn low(&self, register: Place, width: u32) -> Place {
        let skipped = if self.bigendian {
            register.size - width
        } else {
            0
        };
        Place {
            space: register.space,
            offset: register.offset + skipped as u64,
            size: width,
        }
    }

    /// Read no more of a register than the function uses of it, and say how
    /// many bytes that is. None where it is all of them.
    fn read_part(&mut self, input: OpId, register: Place) -> Result<Option<u32>, Stop> {
        let cuts = self.cuts(self.function.result(input))?.unwrap_or_default();
        let width = cuts.iter().map(|(_, width)| *width).max();
        let Some(width) = width.filter(|width| *width < register.size) else {
            return Ok(None);
        };
        let varnode = self.low(register, width);
        let function = &mut *self.function;
        let ty = int_type(function, width.into())?;
        let part = function.make(Pcode::Input { varnode }, &[], ty);
        function.insert_before(part, input)?;
        let part = function.result(part);
        for (cut, size) in cuts {
            if size == width {
                function.replace_all_uses_with(function.result(cut), part);
            } else {
                function.set_operand(cut, 0, part);
            }
        }
        Ok(Some(width))
    }

    /// Note how wide a part of its register each parameter is that is read as
    /// `read` already.
    fn note_part(&mut self, read: Place) {
        for index in 0..self.signature.registers.len() {
            if self.signature.registers[index].holds(read) {
                let width = self.signature.width_of(index as u32);
                *width = read.size.max(*width);
            }
        }
    }

    /// Give a parameter the width of the part of its register the function
    /// reads.
    fn narrow_parameters(&mut self) -> Result<bool, Stop> {
        let mut changed = false;
        let mut walk = Walk::over(self.function);
        while let Some(op) = walk.next(self.function) {
            let Kind::Pcode(Pcode::Input { varnode }) = self.function[op].kind else {
                continue;
            };
            let Some(index) = self.signature.parameter_in(varnode) else {
                self.note_part(varnode);
                continue;
            };
            if let Some(width) = self.read_part(op, varnode)? {
                *self.signature.width_of(index) = width;
                changed = true;
            }
        }
        Ok(changed)
    }

    /// How a value is widened, and from how many bytes.
    fn widened(&self, value: ValueId) -> Result<Option<Widened>, Stop> {
        let function = &*self.function;
        let Some(maker) = function.maker(value).map(|maker| &function[maker]) else {
            return Ok(None);
        };
        match maker.kind {
            Kind::Compute(way @ (IntZExt | IntSExt)) => {
                Ok(Some((function.size_of(maker.operands[0])?, way)))
            }
            _ => Ok(None),
        }
    }

    /// How all of `given` are widened that are no constants, when it is one
    /// way.
    fn one_way(&self, given: &[ValueId]) -> Result<Option<Widened>, Stop> {
        let function = &*self.function;
        let mut worked_out = given
            .iter()
            .filter(|value| function.constant(**value).is_none());
        let Some(first) = worked_out.next() else {
            // Only constants. One of them may be an `int` below zero.
            let is_negative = |value| {
                function
                    .constant(value)
                    .is_some_and(|one| one >> 31 != ZERO)
            };
            let is_int = given.iter().any(|value| is_negative(*value));
            return Ok(is_int.then_some((INT, IntZExt)));
        };
        let way = self.widened(*first)?;
        for other in worked_out {
            if self.widened(*other)? != way {
                return Ok(None);
            }
        }
        Ok(way)
    }

    /// Whether a value, when it is a constant, is what its low bytes are
    /// widened to.
    fn is_widened(&self, value: ValueId, (width, way): Widened) -> Result<bool, Stop> {
        let Some(number) = self.function.constant(value) else {
            return Ok(true);
        };
        let size = self.function.size_of(value)?;
        let low = mask(width).map_or(number, |mask| number & mask);
        Ok(evaluate(way, &[low], &[width], size) == Some(number))
    }

    /// Hand back the low `width` bytes of what is handed back now, which is
    /// those widened.
    fn give_low(&mut self, exit: OpId, width: u32) -> Result<(), Stop> {
        let function = &mut *self.function;
        let value = function[exit].operands[0];
        let low = match (function.constant(value), function.maker(value)) {
            (Some(number), _) => Before { function, op: exit }.constant(number, width)?,
            (None, Some(maker)) => function[maker].operands[0],
            (None, None) => value,
        };
        self.function.set_operand(exit, 0, low);
        Ok(())
    }

    /// Hand back the narrow value when every way out widens one of the same
    /// width, and all in the same way: a caller may read what a negative
    /// number is widened to.
    fn narrow_returns(&mut self) -> Result<bool, Stop> {
        let mut exits = self.function.exits();
        exits.retain(|exit| !self.function[*exit].operands.is_empty());
        let given = exits.iter().map(|exit| self.function[*exit].operands[0]);
        let given: Vec<_> = given.collect();
        let Some(way) = self.one_way(&given)? else {
            return Ok(false);
        };
        for value in &given {
            if !self.is_widened(*value, way)? {
                return Ok(false);
            }
        }
        for exit in exits {
            self.give_low(exit, way.0)?;
        }
        let is_constant = given
            .iter()
            .all(|value| self.function.constant(*value).is_some());
        self.signature.gives_signed =
            is_constant || way.1 == IntSExt || self.gives_a_signed_result();
        self.signature.widened = Some(way);
        Ok(true)
    }

    /// Whether every way out hands back a constant, or the result of a call that
    /// gives a number with a sign.
    fn gives_a_signed_result(&self) -> bool {
        let function = &*self.function;
        let is_signed = |maker: OpId| {
            let signature = signature_of(self.known, &function[maker].kind);
            signature.is_some_and(|signature| signature.gives_signed)
        };
        let mut given = function.exits().into_iter();
        given.all(|exit| {
            let given = function[exit].operands.first();
            given.is_none_or(|value| {
                let maker = function.maker(*value);
                function.constant(*value).is_some() || maker.is_some_and(is_signed)
            })
        })
    }

    /// Give the parameters and the result the widths that are used. Says
    /// whether one was wider.
    pub(crate) fn narrow(&mut self) -> Result<bool, Stop> {
        let changed = self.narrow_parameters()?;
        // The width of a floating-point result was settled when its register
        // was.
        let is_real = self.signature.real_result.is_some();
        Ok((!is_real && self.narrow_returns()?) || changed)
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{IntSExt, IntZExt};

    use super::Widened;
    use crate::Signature;
    use crate::testing::{back, x86_function};
    use crate::told::{
        TABLE, assert_named, call, call_at, carried_by_call, cut, name_in, named, number, program,
        store, untold,
    };

    /// `%name`: so many of the low bits of a value.
    fn low(name: &str, value: &str, bits: u32) -> String {
        cut(name, [value, "zero"], bits)
    }

    fn widen(name: &str, way: &str, value: &str) -> String {
        format!("%{name} = \"pcode.int_{way}\"(%{value}) : (i32) -> i64\n")
    }

    #[test]
    fn a_parameter_is_as_wide_as_what_is_read_of_it() {
        let read = |given_back| {
            [
                low("a", "rdi", 8),
                store("rsi", "a", 8),
                low("b", "rdi", 16),
                store("rsi", "b", 16),
                back(&[given_back]),
            ]
        };
        let mut known = program(&[]);
        let (left, signature) = named(&known, &read("rax"));
        assert_eq!(signature.widths, [(0, 2)]);
        assert!(left.contains("<\"register\", 56, 2>"), "{left}");
        // The low bytes of the register may be its last.
        known.is_bigendian = true;
        let (left, _) = named(&known, &read("rax"));
        assert!(left.contains("<\"register\", 62, 2>"), "{left}");
        // Something reads all of it.
        assert_eq!(named(&known, &read("rdi")).1.widths, []);
    }

    #[test]
    fn a_parameter_of_which_the_upper_bytes_are_read_is_all_of_its_register() {
        let known = program(&[]);
        let upper = [
            number("four", 4, 32) + &cut("a", ["rdi", "four"], 32),
            store("rsi", "a", 32),
        ];
        for [lines, stored] in [upper, [low("a", "rdi", 64), store("rsi", "a", 64)]] {
            let given = [lines, stored, back(&["rax"])];
            assert_eq!(named(&known, &given).1.widths, []);
        }
    }

    #[test]
    fn a_parameter_that_is_read_in_parts_is_as_wide_as_the_widest() {
        let read = |name: &str, size: u32| {
            let place = format!("#pcode.varnode<\"register\", 56, {size}>");
            let ty = format!("i{}", 8 * size);
            format!("%{name} = \"pcode.input\"() <{{varnode = {place}}}> : () -> {ty}\n")
                + &store("rsi", name, 8 * size)
        };
        let given = [read("a", 4), read("b", 1), back(&["rax"])];
        assert_eq!(named(&program(&[]), &given).1.widths, [(0, 4)]);
    }

    /// How a function widens what it gives, and whether that is a signed
    /// number.
    fn given_back(lines: &[String]) -> (Option<Widened>, bool) {
        let (_, signature) = named(&program(&[]), lines);
        (signature.widened, signature.gives_signed)
    }

    #[test]
    fn a_result_is_as_wide_as_what_was_widened() {
        let widened = |way| [low("a", "rdi", 32), widen("r", way, "a"), back(&["r"])];
        assert_eq!(given_back(&widened("sext")), (Some((4, IntSExt)), true));
        assert_eq!(given_back(&widened("zext")), (Some((4, IntZExt)), false));
        assert_eq!(given_back(&[back(&["rdi"])]), (None, false));
        // `-1` as an `int`, and a number that says nothing.
        let one = |value| [number("r", value, 64), back(&["r"])];
        assert_eq!(given_back(&one(0xFFFF_FFFF)), (Some((4, IntZExt)), true));
        assert_eq!(given_back(&one(1)), (None, false));
        // How wide a floating-point number is is known before.
        let mut function = x86_function(&widened("sext").concat());
        let mut signature = Signature {
            real_result: Some(8),
            ..untold()
        };
        name_in(&program(&[]), &mut function, &mut signature);
        assert_eq!(signature.widened, None);
    }

    #[test]
    fn a_result_has_a_sign_if_that_of_the_function_asked_has_one() {
        let gives = |gives_signed, after: &str, given: &str| {
            let mut known = program(&[]);
            let callee = Signature {
                gives_signed,
                widened: Some((4, IntZExt)),
                ..Signature::default()
            };
            known.signatures = vec![("f", callee)];
            let lines = [call("c", "f", "rdi"), after.into(), back(&[given])];
            named(&known, &lines).1.gives_signed
        };
        assert!(gives(true, "", "c") && !gives(false, "", "c"));
        let other = low("a", "rdi", 32) + &widen("r", "zext", "a");
        assert!(!gives(true, &other, "r"));
    }

    #[test]
    fn all_ways_out_of_a_function_widen_alike() {
        let signed = low("a", "rdi", 32) + &widen("r", "sext", "a");
        // Another way gives something else, or nothing.
        let or = |lines: String, given: &[&str]| {
            let fork = "%t = \"pcode.bool\"(%rsi) : (i64) -> i1\n\
                        cf.cond_br %t, ^one, ^two\n^one:\n";
            let one = back(&["r"]) + "^two:\n";
            given_back(&[signed.clone(), lines, fork.into(), one, back(given)])
        };
        let widened = (Some((4, IntSExt)), true);
        assert_eq!(or(number("n", 5, 64), &["n"]), widened);
        assert_eq!(or(String::new(), &[]), widened);
        // No `int` is widened to that, and an `unsigned` is in another way.
        assert_eq!(or(number("n", 1 << 32, 64), &["n"]), (None, false));
        assert_eq!(or(widen("n", "zext", "a"), &["n"]), (None, false));
    }

    /// Check what a call of `f`, of which this is known, becomes. All of its
    /// result and of both registers is read as well.
    fn assert_called(callee: Signature, wanted: &[String]) {
        let mut known = program(&[]);
        known.signatures = vec![("f", callee)];
        let rest = [store("rsi", "c", 64), back(&["rdi"])];
        let given = [&[call("c", "f", "rdi")], &rest[..]].concat();
        assert_named(&known, &given, &[wanted, &rest].concat());
    }

    #[test]
    fn a_call_hands_over_and_gives_what_its_callee_uses() {
        let called = |way| {
            let narrow = "%n = \"high.call\"(%a) <{callee = \"f\"}> : (i32) -> i32\n";
            [low("a", "rdi", 32), narrow.into(), widen("c", way, "n")]
        };
        let callee = Signature {
            widths: vec![(0, 4)],
            widened: Some((4, IntSExt)),
            ..Signature::default()
        };
        assert_called(callee.clone(), &called("sext"));
        // Floating-point numbers come first.
        let callee = Signature {
            reals: vec![(0, 4)],
            real_result: Some(4),
            widened: Some((2, IntSExt)),
            ..Signature::default()
        };
        assert_called(callee, &called("zext"));
        // It uses no less than all.
        let callee = Signature {
            widths: vec![(0, 16)],
            widened: Some((8, IntSExt)),
            ..Signature::default()
        };
        assert_called(callee, &[call("c", "f", "rdi")]);
    }

    #[test]
    fn what_else_a_call_gives_and_says_stays() {
        let mut known = program(&[]);
        let callee = Signature {
            widened: Some((4, IntSExt)),
            ..Signature::default()
        };
        known.signatures = vec![("f", callee)];
        let call = |given: &str, first: &str| {
            let types = format!("(i64) -> ({first}, i64)");
            format!("{given} = \"high.call\"(%rdi) <{{callee = \"f\"}}> : {types}\n")
        };
        let rest = [store("rsi", "c", 64), store("rsi", "e", 64), back(&["rdi"])];
        let given = [&[call("%c, %e", "i64")], &rest[..]].concat();
        let narrow = [call("%n, %e", "i32"), widen("c", "sext", "n")];
        assert_named(&known, &given, &[&narrow, &rest[..]].concat());
        assert_eq!(carried_by_call(&known, &given), 7);
        // Nothing reads the first.
        let unread = [&[call("%c, %e", "i64")], &rest[1..]].concat();
        assert_named(&known, &unread, &unread);
    }

    #[test]
    fn a_call_of_a_function_by_its_address_hands_over_what_that_uses() {
        let mut known = program(&[]);
        let callee = Signature {
            widths: vec![(0, 4)],
            ..Signature::default()
        };
        known.functions = vec![(TABLE, "")];
        let rest = [store("rsi", "c", 64), back(&["rdi"])];
        let given = [&[call_at(TABLE, "rdi", 64)], &rest[..]].concat();
        assert_named(&known, &given, &given);
        known.found = vec![(TABLE, callee)];
        let wanted = [low("a", "rdi", 32), call_at(TABLE, "a", 32)];
        assert_named(&known, &given, &[&wanted, &rest[..]].concat());
    }
}

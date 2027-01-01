//! Gives parameters, arguments and results the widths that are used.
//!
//! A function that takes or gives an `int` finds or leaves it in the low half
//! of a register, and whatever is in the other half means nothing.

use ouro_core::Opcode::{self, IntAnd, IntRight, IntSExt, IntSRight, IntZExt, Piece, SubPiece};
use ouro_core::evaluate;
use ouro_core::number::{Number, ZERO, mask};
use rustc_hash::FxHashSet;

use crate::Stop;
use crate::function::{Function, NewOp, OpId, Use, ValueId};
use crate::inputs::{inputs_of, sides};
use crate::kinds::{High, Kind, Pcode};
use crate::known::{Context, Known};
use crate::make::{Before, int_type};
use crate::place::Place;
use crate::prototype::Signature;
use crate::results::{given_back, sources};
use crate::types::Naming;

/// How many bytes an `int` has.
const INT: u32 = 4;

/// How many bytes a result has, and how it is made as wide as its register.
pub(crate) type Widened = (u32, Opcode);

/// What a value that is given back says of how wide the result is.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
enum Shows {
    /// Fewer bytes were made as wide as the register.
    Widened(Widened),
    /// A call gave fewer bytes. What is above them means nothing, so that they
    /// were made wider in this way only says whether the callee's has a sign.
    Called(Widened),
    /// Nothing: all of it may be meant.
    Whole,
}

impl Shows {
    /// What two of them say together.
    fn and(self, other: Self) -> Self {
        match (self, other) {
            _ if self == other => self,
            (Self::Called(one), Self::Widened(other))
            | (Self::Widened(other), Self::Called(one))
                if one == other =>
            {
                Self::Widened(other)
            }
            (
                Self::Called((one, _)) | Self::Widened((one, IntZExt)),
                Self::Called((other, _)) | Self::Widened((other, IntZExt)),
            ) => Self::Widened((one.max(other), IntZExt)),
            _ => Self::Whole,
        }
    }
}

/// What a call takes and gives, where that is known.
pub(crate) fn signature_of<'a>(known: &'a dyn Known, call: &Kind) -> Option<&'a Signature> {
    match call {
        Kind::High(High::Call { callee, .. }) => known.signature_of(callee),
        Kind::Pcode(Pcode::Call { target, .. }) => known.signature_at(*target),
        _ => None,
    }
}

/// Whether a value starts at the lowest byte of another one, which it is a part
/// of.
fn is_low_part(function: &Function, (_, skipped): (ValueId, ValueId)) -> bool {
    function.constant(skipped) == Some(ZERO)
}

/// What a call gave, where a value is that, or that made as wide as its
/// register.
fn called(function: &Function, value: ValueId) -> Option<ValueId> {
    let mut ways = [IntZExt, IntSExt].into_iter();
    let inner = ways.find_map(|way| inputs_of(function, value, way));
    let given = inner.map_or(value, |inputs| inputs[0]);
    function.is_from_call(given).then_some(given)
}

/// Whether a reader of a value gives it back, or only hands it on, or the low
/// part of it.
fn is_way_out(function: &Function, reader: Use) -> bool {
    let op = &function[reader.op];
    if let (true, [value, skipped]) = (op.kind == SubPiece, &op.operands[..]) {
        let mut readers = function.readers(function.result(reader.op));
        return is_low_part(function, (*value, *skipped))
            && readers.all(|reader| is_way_out(function, reader));
    }
    matches!(
        op.kind,
        Kind::Pcode(Pcode::Return { .. }) | Kind::Cf(_) | Kind::Compute(IntZExt | IntSExt)
    )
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
    pub(crate) fn narrow_calls(&mut self, reaching: &[OpId]) -> Result<bool, Stop> {
        let known = self.known.known;
        let mut changed = false;
        for op in reaching.iter().copied() {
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
pub(crate) struct Narrowing<'f, 'k> {
    pub context: &'f Context<'k>,
    pub function: &'f mut Function,
    pub signature: &'f mut Signature,
}

impl Narrowing<'_, '_> {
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
        let skipped = if self.context.conventions.bigendian {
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
        for (op, place) in self.function.inputs() {
            let Some(index) = self.signature.parameter_in(place) else {
                self.note_part(place);
                continue;
            };
            if let Some(width) = self.read_part(op, place)? {
                *self.signature.width_of(index) = width;
                changed = true;
            }
        }
        Ok(changed)
    }

    /// Whether what was cut from the upper part of `from` is only what a
    /// register held before its lowest bytes were set: nobody has set it, or
    /// it was made for something else. So is what a call gave, also where that
    /// was widened. A parameter with new lowest bytes is a new number.
    fn is_left_over(&self, from: ValueId) -> Result<bool, Stop> {
        let function = &*self.function;
        let makers = sources(function, vec![from])?.into_iter();
        let mut makers = makers.filter_map(|value| function.maker(value));
        Ok(makers.all(|maker| match &function[maker].kind {
            Kind::Pcode(Pcode::Undef) => true,
            Kind::Pcode(Pcode::Input { varnode }) => {
                let mut registers = self.signature.registers.iter();
                !registers.any(|register| register.holds(*varnode))
            }
            _ => {
                let value = function.result(maker);
                called(function, value).is_some() || function.readers(value).nth(1).is_some()
            }
        }))
    }

    /// How many of its lowest bytes were set last, where a value is a register
    /// of which the rest is left over, and is only given back.
    fn set_last(&self, value: ValueId) -> Result<Option<u32>, Stop> {
        let function = &*self.function;
        // `mov eax, ebx` gives back the low half of what `bl` is set in.
        let value = sides(function, value, SubPiece)?.map_or(value, |(whole, _)| whole);
        let Some((high, low)) = sides(function, value, Piece)? else {
            return Ok(None);
        };
        let size = function.size_of(low)?;
        let Some((from, skipped)) = sides(function, high, SubPiece)? else {
            return Ok(None);
        };
        let is_above = size < INT && function.constant(skipped) == Some(Number::from(size));
        let is_given = function
            .readers(value)
            .all(|reader| is_way_out(function, reader));
        Ok((is_above && is_given && self.is_left_over(from)?).then_some(size))
    }

    /// What reads a value, or an argument of a block that it is handed on as,
    /// for more than to give it back.
    fn own_readers(&self, value: ValueId) -> Vec<Use> {
        let function = &*self.function;
        let (mut own, mut values) = (Vec::new(), vec![value]);
        let mut seen = FxHashSet::from_iter([value]);
        while let Some(value) = values.pop() {
            for reader in function.readers(value) {
                match function.handed_on_as(reader) {
                    Some(argument) => values.extend(seen.insert(argument).then_some(argument)),
                    None if is_way_out(function, reader) => {}
                    None => own.push(reader),
                }
            }
        }
        own
    }

    /// How many bytes of what a call gives the function itself reads, as in a
    /// test before that is given back, where this is all that means something.
    /// An `int` is, as a longer result would be made of it by an operation.
    /// Less is where the callee gives no more. Single bits are read of a longer
    /// number too.
    fn read_of_call(&self, value: ValueId) -> Result<Option<u32>, Stop> {
        let function = &*self.function;
        let call = function.maker(value).map(|call| &function[call].kind);
        let Some(call) = call.filter(|kind| kind.is_call()) else {
            return Ok(None);
        };
        let is_of_bits = |reader: Use| {
            let kind = &function[reader.op].kind;
            matches!(kind, Kind::Compute(IntAnd | IntRight | IntSRight))
        };
        let mut widest = None;
        for reader in self.own_readers(value) {
            let read = &function[reader.op];
            let is_low = read.kind == SubPiece && function.constant(read.operands[1]) == Some(ZERO);
            if !is_low || function.readers(function.result(reader.op)).any(is_of_bits) {
                return Ok(None);
            }
            widest = widest.max(Some(function.size_of(function.result(reader.op))?));
        }
        let given = signature_of(self.context.known, call).and_then(|callee| callee.widened);
        let is_all = |width: &u32| *width == INT || given.is_some_and(|(given, _)| given <= *width);
        Ok(widest.filter(is_all))
    }

    /// How many bytes of a value mean something that a call gives, where the
    /// callee leaves the rest of something else above them.
    fn left_by_callee(&self, value: ValueId) -> Option<u32> {
        let call = &self.function[self.function.maker(value)?].kind;
        let callee = signature_of(self.context.known, call)?;
        let widened = callee.widened.filter(|_| callee.leaves_rest);
        widened.map(|(width, _)| width)
    }

    /// How many of the lowest bytes of what is given back mean something, where
    /// some way out sets no more of them or hands on no more that a call gave.
    /// Nobody can read more then, whatever the other ways give.
    fn lowest(&self, given: &[ValueId]) -> Result<Option<u32>, Stop> {
        let function = &*self.function;
        let mut lowest: Option<u32> = None;
        for value in given.iter().copied() {
            let mut ways = [IntZExt, IntSExt].into_iter();
            let inner = ways.find_map(|way| inputs_of(function, value, way));
            let mut found = vec![self.read_of_call(value)?];
            for value in sources(function, vec![inner.map_or(value, |inputs| inputs[0])])? {
                found.push(self.set_last(value)?);
                found.push(self.left_by_callee(value));
            }
            lowest = found.into_iter().chain([lowest]).flatten().min();
        }
        Ok(lowest)
    }

    /// What a value that is given back says of how wide the result is.
    fn shows(&self, value: ValueId) -> Result<Shows, Stop> {
        let function = &*self.function;
        let maker = function.maker(value).map(|maker| &function[maker]);
        Ok(
            match maker.map(|maker| (&maker.kind, &maker.operands[..])) {
                Some((Kind::Compute(way @ (IntZExt | IntSExt)), [inner])) => {
                    let widened = (function.size_of(*inner)?, *way);
                    if called(function, value).is_some() {
                        Shows::Called(widened)
                    } else {
                        Shows::Widened(widened)
                    }
                }
                _ => Shows::Whole,
            },
        )
    }

    /// Whether a number is what its low bytes are widened to.
    fn is_widened(&self, value: ValueId, (width, way): Widened) -> Result<bool, Stop> {
        let Some(number) = self.function.constant(value) else {
            return Ok(true);
        };
        let size = self.function.size_of(value)?;
        let low = mask(width).map_or(number, |mask| number & mask);
        Ok(evaluate(way, &[low], &[width], size) == Some(number))
    }

    /// How the function makes its result as wide as the register, where all
    /// that it may give back shows one way. A caller may read what a negative
    /// number is widened to.
    fn one_way(&self, given: &[ValueId]) -> Result<Option<Widened>, Stop> {
        let function = &*self.function;
        let (numbers, worked_out): (Vec<ValueId>, Vec<_>) = given
            .iter()
            .partition(|value| function.constant(**value).is_some());
        let shown = worked_out.into_iter().map(|value| self.shows(value));
        let shown = shown.collect::<Result<Vec<_>, _>>()?;
        // One of the numbers may be an `int` below zero.
        let is_negative = |value: &ValueId| {
            function
                .constant(*value)
                .is_some_and(|one| one >> 31 != ZERO)
        };
        let ways = match shown.into_iter().reduce(Shows::and) {
            Some(Shows::Widened(way)) => vec![way],
            Some(Shows::Called(way)) => vec![way, (way.0, IntZExt)],
            None if numbers.iter().any(is_negative) => vec![(INT, IntZExt)],
            _ => return Ok(None),
        };
        for way in ways {
            let fits = numbers.iter().map(|value| self.is_widened(*value, way));
            if fits
                .collect::<Result<Vec<_>, _>>()?
                .into_iter()
                .all(|fits| fits)
            {
                return Ok(Some(way));
            }
        }
        Ok(None)
    }

    /// Whether all that the function may give back is a number, or what a call
    /// gives that has a sign.
    fn gives_a_signed_result(&self, given: &[ValueId]) -> bool {
        let function = &*self.function;
        given.iter().all(|value| {
            let maker = called(function, *value).and_then(|given| function.maker(given));
            let callee =
                maker.and_then(|maker| signature_of(self.context.known, &function[maker].kind));
            function.constant(*value).is_some() || callee.is_some_and(|callee| callee.gives_signed)
        })
    }

    /// Give back only as many bytes as the ways out show to be the result. That
    /// of a floating-point number was settled when its register was.
    fn narrow_returns(&mut self, is_first: bool) -> Result<bool, Stop> {
        if self.signature.real_result.is_some() || self.signature.widened.is_some() {
            return Ok(false);
        }
        let mut given = given_back(self.function)?;
        given.retain(|value| self.function.maker(*value).is_some());
        let way = if is_first {
            self.lowest(&given)?.map(|width| (width, IntZExt))
        } else {
            self.one_way(&given)?
        };
        let Some(way) = way else {
            return Ok(false);
        };
        self.signature.gives_signed = way.1 == IntSExt || self.gives_a_signed_result(&given);
        self.signature.widened = Some(way);
        self.signature.leaves_rest = is_first;
        for exit in self.function.exits() {
            let Some(value) = self.function[exit].operands.first().copied() else {
                continue;
            };
            let function = &mut *self.function;
            let low = Before { function, op: exit }.part(value, 0..way.0)?;
            self.function.set_operand(exit, 0, low);
        }
        Ok(true)
    }

    /// Give back only the lowest bytes where some way out gives no more. To be
    /// done before the calls are narrowed, as what is left over in the bytes
    /// above is taken for zeros then. Says whether there were more.
    pub(crate) fn narrow_to_the_lowest(&mut self) -> Result<bool, Stop> {
        self.narrow_returns(true)
    }

    /// Give the parameters and the result the widths that are used. Says
    /// whether one was wider.
    pub(crate) fn narrow(&mut self) -> Result<bool, Stop> {
        let changed = self.narrow_parameters()?;
        Ok(self.narrow_returns(false)? || changed)
    }
}

#[cfg(test)]
mod tests {
    use ouro_core::Opcode::{IntSExt, IntZExt};

    use super::Widened;
    use crate::Signature;
    use crate::testing::{back, x86_function};
    use crate::told::{
        TABLE, assert_named, call, call_at, carried_by_call, cut, load, name_in, named, number,
        program, store, untold,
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
        let gives = |gives_signed, way, more: &[String]| {
            let mut known = program(&[]);
            let callee = Signature {
                gives_signed,
                widened: Some((4, way)),
                ..Signature::default()
            };
            known.signatures = vec![("f", callee)];
            let lines = [&[call("r", "f", "rdi")], more].concat();
            named(&known, &lines).1.gives_signed
        };
        for way in [IntZExt, IntSExt] {
            assert!(gives(true, way, &[back(&["r"])]));
            // `-1`, which its register does not say to have a sign.
            let or = [number("n", 0xFFFF_FFFF, 64), EITHER.into(), back(&["g"])];
            assert!(gives(true, way, &or));
            let other = [low("a", "rdi", 32), widen("o", "zext", "a"), back(&["o"])];
            assert!(!gives(true, way, &other));
        }
        assert!(!gives(false, IntZExt, &[back(&["r"])]));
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

    /// `%r`: a register with a new lowest byte, `%b`.
    fn with_low_byte(register: &str) -> String {
        below_all_from(1, register)
    }

    /// `%r`: what a register holds from one of its bytes on, with `%b` below.
    fn below_all_from(first: u64, register: &str) -> String {
        [
            low("b", "rsi", 8),
            number("one", first, 32),
            cut("u", [register, "one"], 56),
            "%r = \"pcode.piece\"(%u, %b) : (i56, i8) -> i64\n".into(),
        ]
        .concat()
    }

    #[test]
    fn a_way_out_that_sets_only_the_lowest_byte_gives_no_more() {
        let byte = Some((1, IntZExt));
        let gives = |lines: &[String]| given_back(lines).0;
        let end = back(&["r"]);
        assert_eq!(gives(&[with_low_byte("rax"), end.clone()]), byte);
        // A parameter with a new lowest byte is a new number.
        assert_eq!(gives(&[with_low_byte("rdi"), end.clone()]), None);
        // So is what was moved up to make room for the byte.
        assert_eq!(gives(&[below_all_from(0, "rax"), end.clone()]), None);
        // So is what was read for nothing else, but not an address.
        let read = [load("p", "rdi", 64), with_low_byte("p")].concat();
        assert_eq!(gives(&[read.clone(), end.clone()]), None);
        let used = [read, store("p", "b", 8)].concat();
        assert_eq!(gives(&[used, end.clone()]), byte);
        // What somebody else reads as well is all meant.
        let kept = [with_low_byte("rax"), store("rdi", "r", 64), end];
        assert_eq!(gives(&kept), None);
    }

    /// `%name = f(rdi)`, which gives an `int`.
    fn call_for_int(name: &str, way: &str) -> String {
        let narrow = "%i = \"high.call\"(%rdi) <{callee = \"f\"}> : (i64) -> i32\n";
        narrow.to_owned() + &widen(name, way, "i")
    }

    #[test]
    fn the_byte_is_set_in_what_a_call_gave() {
        let gives = |made: String| given_back(&[made, with_low_byte("c"), back(&["r"])]).0;
        for made in [
            call("c", "f", "rdi"),
            call_for_int("c", "zext"),
            call_for_int("c", "sext"),
        ] {
            assert_eq!(gives(made), Some((1, IntZExt)));
        }
        // What was worked out for nothing else is a new number.
        assert_eq!(gives(low("a", "rdi", 32) + &widen("c", "zext", "a")), None);
        // What is above the byte that `f` gives is no zero: it was never set.
        let one = number("b", 1, 8) + &number("one", 1, 32) + &cut("u", ["c", "one"], 56);
        let lines = [
            call("c", "f", "rdi"),
            one,
            "%r = \"pcode.piece\"(%u, %b) : (i56, i8) -> i64\n".into(),
            back(&["r"]),
        ];
        let mut known = program(&[]);
        let callee = Signature {
            widened: Some((1, IntZExt)),
            ..Signature::default()
        };
        known.signatures = vec![("f", callee)];
        assert_eq!(named(&known, &lines).1.widened, Some((1, IntZExt)));
    }

    #[test]
    fn what_is_tested_as_an_int_is_given_back_as_one() {
        let gives =
            |made: &str, more: &[String]| given_back(&[made.into(), more.concat(), back(&["c"])]).0;
        let called = call("c", "f", "rdi");
        let test = |bits| [low("a", "c", bits), store("rsi", "a", bits)].concat();
        assert_eq!(gives(&called, &[test(32)]), Some((4, IntZExt)));
        // A byte of it says nothing, and neither does a bit.
        assert_eq!(gives(&called, &[test(8)]), None);
        for opcode in ["and", "right", "sright"] {
            let bits = format!("%m = \"pcode.int_{opcode}\"(%a, %four) : (i32, i32) -> i32\n");
            let bits = [
                number("four", 4, 32),
                low("a", "c", 32),
                bits,
                store("rsi", "m", 32),
            ];
            assert_eq!(gives(&called, &bits), None, "{opcode}");
        }
        // All of it is read too, or its upper half, or nothing at all.
        let upper = [
            number("four", 4, 32),
            cut("u", ["c", "four"], 32),
            store("rsi", "u", 32),
        ];
        for more in [
            vec![test(32), store("rsi", "c", 64)],
            upper.to_vec(),
            vec![],
        ] {
            assert_eq!(gives(&called, &more), None);
        }
        // What no call gave is as wide as it was read.
        assert_eq!(gives(&load("c", "rdi", 64), &[test(32)]), None);
    }

    /// How wide a result is that is what `f` gives or what was read, where so
    /// many bits of the first are stored, and `f` gives so many bytes.
    fn tested_or_read(bits: u32, given: u32, more: &str) -> Option<Widened> {
        let mut known = program(&[]);
        let widened = Some((given, IntZExt));
        let callee = Signature {
            widened,
            ..Signature::default()
        };
        known.signatures = vec![("f", callee)];
        let lines = [
            call("r", "f", "rdi"),
            load("n", "rsi", 64),
            low("a", "r", bits),
            store("rsi", "a", bits),
            EITHER.into(),
            more.into(),
            back(&["g"]),
        ];
        named(&known, &lines).1.widened
    }

    #[test]
    fn nobody_reads_more_of_a_result_than_a_call_gives_on_some_way() {
        // A pointer on the other way is none, as what is above an `int` is left over.
        assert_eq!(tested_or_read(32, 8, ""), Some((4, IntZExt)));
        assert_eq!(tested_or_read(32, 1, ""), Some((4, IntZExt)));
        // A byte may be one of a longer number, if the callee gives one.
        assert_eq!(tested_or_read(8, 1, ""), Some((1, IntZExt)));
        assert_eq!(tested_or_read(8, 4, ""), None);
        // All of it is read where the two have met.
        assert_eq!(tested_or_read(32, 8, &store("rsi", "g", 64)), None);
    }

    #[test]
    fn who_hands_a_result_on_hands_on_the_rest_above_it() {
        let gives = |leaves_rest, other: [String; 2]| {
            let mut known = program(&[]);
            let callee = Signature {
                widened: Some((4, IntZExt)),
                leaves_rest,
                ..Signature::default()
            };
            known.signatures = vec![("f", callee)];
            let lines = [other.concat(), EITHER.into(), back(&["g"])];
            let signature = named(&known, &lines).1;
            (signature.widened, signature.leaves_rest)
        };
        let called = |name| call(name, "f", "rdi");
        let longer = [called("r"), load("n", "rsi", 64)];
        assert_eq!(gives(true, longer.clone()), (Some((4, IntZExt)), true));
        // What is above is nought, so the result may be longer on the other way.
        assert_eq!(gives(false, longer), (None, false));
        // Where the other way sets less, there is no more than that.
        let byte = [called("n"), with_low_byte("rax")];
        assert_eq!(gives(true, byte), (Some((1, IntZExt)), true));
        // What is widened has nought above it, and nothing is left.
        let narrow = low("a", "rsi", 32) + &widen("r", "zext", "a");
        let widened = [narrow, number("n", 5, 64)];
        assert_eq!(gives(true, widened), (Some((4, IntZExt)), false));
    }

    #[test]
    fn the_byte_is_seen_through_a_copy_of_half_of_its_register() {
        let half = low("h", "r", 32) + &widen("g", "zext", "h");
        let gives = |register, more: String| {
            let lines = [with_low_byte(register), half.clone(), more, back(&["g"])];
            given_back(&lines).0
        };
        assert_eq!(gives("rax", String::new()), Some((1, IntZExt)));
        // A parameter with a new lowest byte is a new number, and what somebody
        // else reads as well is all meant.
        let int = Some((4, IntZExt));
        assert_eq!(gives("rdi", String::new()), int);
        assert_eq!(gives("rax", store("rdi", "h", 32)), int);
        let upper = number("four", 4, 32) + &cut("m", ["r", "four"], 32);
        assert_eq!(gives("rax", upper), int);
        // The ways out may meet behind the copy, and the upper half is none.
        let meets = |half: String| {
            let to = "cf.br ^one(%h : i32)\n^one(%h2: i32):\n".to_owned();
            let ends = widen("g", "zext", "h2") + &back(&["g"]);
            given_back(&[with_low_byte("rax"), half, to, ends]).0
        };
        assert_eq!(meets(low("h", "r", 32)), Some((1, IntZExt)));
        assert_eq!(meets(low("h", "rdi", 32)), int);
        let upper = number("four", 4, 32) + &cut("h", ["r", "four"], 32);
        assert_eq!(meets(upper), int);
    }

    /// `g = rdi ? r : n;`, where the two meet before they are given back.
    const EITHER: &str = "%t = \"pcode.bool\"(%rdi) : (i64) -> i1\n\
                          cf.cond_br %t, ^one(%r : i64), ^one(%n : i64)\n^one(%g: i64):\n";

    fn either(lines: &[String]) -> Option<Widened> {
        given_back(&[&lines.concat(), EITHER, &back(&["g"])].map(String::from)).0
    }

    #[test]
    fn what_is_given_back_is_seen_where_it_comes_from() {
        let narrow = low("a", "rsi", 32) + &widen("r", "zext", "a");
        let byte = low("b", "rsi", 8) + "%n = \"pcode.int_zext\"(%b) : (i8) -> i64\n";
        let int = Some((4, IntZExt));
        assert_eq!(either(&[narrow.clone(), number("n", 5, 64)]), int);
        assert_eq!(either(&[narrow.clone(), number("n", 1 << 32, 64)]), None);
        assert_eq!(either(&[narrow.clone(), byte]), int);
        assert_eq!(either(&[narrow, load("n", "rsi", 64)]), None);
        // Nobody can read more than the byte that one way sets.
        let set = with_low_byte("rax");
        for other in [number("n", 1 << 32, 64), load("n", "rsi", 64)] {
            assert_eq!(either(&[set.clone(), other]), Some((1, IntZExt)));
        }
    }

    #[test]
    fn an_int_that_a_call_gives_fits_whatever_else_is_given() {
        let or = |way, other: String| either(&[call_for_int("r", way), other]);
        let widened = |bits, way: &str| {
            low("a", "rsi", bits) + &widen("n", way, "a").replace("i32", &format!("i{bits}"))
        };
        for way in ["sext", "zext"] {
            // `-1` or an `unsigned` may stand beside it, and a smaller number.
            assert_eq!(or(way, number("n", 0xFFFF_FFFF, 64)), Some((4, IntZExt)));
            assert_eq!(or(way, widened(32, "zext")), Some((4, IntZExt)));
            assert_eq!(or(way, widened(8, "zext")), Some((4, IntZExt)));
            // No `int` is that, or as wide as what was read.
            assert_eq!(or(way, number("n", 1 << 32, 64)), None);
            assert_eq!(or(way, load("n", "rsi", 64)), None);
            assert_eq!(or(way, widened(16, "sext")), None);
        }
        // A sign that the other way shows too is meant.
        assert_eq!(or("sext", widened(32, "sext")), Some((4, IntSExt)));
        assert_eq!(or("zext", widened(32, "sext")), None);
        assert_eq!(or("sext", number("n", u64::MAX, 64)), Some((4, IntSExt)));
        assert_eq!(or("zext", number("n", u64::MAX, 64)), None);
        // One call gives a `bool`, the other an `int`.
        let small = "%s = \"high.call\"(%rdi) <{callee = \"f\"}> : (i64) -> i8\n";
        let small = small.to_owned() + "%n = \"pcode.int_zext\"(%s) : (i8) -> i64\n";
        assert_eq!(or("sext", small), Some((4, IntZExt)));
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

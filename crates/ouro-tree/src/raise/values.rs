//! What each operation works out, as an expression.

use ouro_core::Opcode;
use ouro_core::number::Number;
use ouro_ir::kinds::{High, Kind, Pcode, Upstream};
use ouro_ir::{OpId, Place, ValueId};

use super::Raiser;
use super::memory::number;
use super::signs::reads_reals;
use crate::language::UNNAMED;
use crate::shape::Unshaped;
use crate::tree::{Expr, ExprId, ExprKind, Intrinsic, Operator, Prefix};
use crate::ty::{Ty, Type};

type Made = Result<ExprId, Unshaped>;

/// The operator C has for a computation of two values, and whether it reads
/// them as signed numbers.
const fn operator(opcode: Opcode) -> Option<(Operator, bool)> {
    Some(match opcode {
        Opcode::IntAdd | Opcode::FloatAdd => (Operator::Add, false),
        Opcode::IntSub | Opcode::FloatSub => (Operator::Sub, false),
        Opcode::IntMult | Opcode::FloatMult => (Operator::Mul, false),
        Opcode::IntDiv | Opcode::FloatDiv => (Operator::Div, false),
        Opcode::IntSDiv => (Operator::Div, true),
        Opcode::IntRem => (Operator::Rem, false),
        Opcode::IntSRem => (Operator::Rem, true),
        Opcode::IntAnd => (Operator::And, false),
        Opcode::IntOr => (Operator::Or, false),
        Opcode::IntXor => (Operator::Xor, false),
        Opcode::IntLeft => (Operator::Left, false),
        Opcode::IntRight => (Operator::Right, false),
        Opcode::IntSRight => (Operator::Right, true),
        Opcode::IntEqual | Opcode::FloatEqual => (Operator::Equal, false),
        Opcode::IntNotEqual | Opcode::BoolXor | Opcode::FloatNotEqual => {
            (Operator::NotEqual, false)
        }
        Opcode::IntLess | Opcode::FloatLess => (Operator::Less, false),
        Opcode::IntLessEqual | Opcode::FloatLessEqual => (Operator::LessEqual, false),
        Opcode::IntSLess => (Operator::Less, true),
        Opcode::IntSLessEqual => (Operator::LessEqual, true),
        Opcode::BoolAnd => (Operator::Both, false),
        Opcode::BoolOr => (Operator::Either, false),
        _ => return None,
    })
}

/// Whether an operator makes something else of its first side, and of its
/// second, where that is a signed number.
const fn asks_for_sign(op: Operator) -> [bool; 2] {
    use Operator::{Div, Greater, GreaterEqual, Less, LessEqual, Rem, Right};
    match op {
        Div | Rem | Less | LessEqual | Greater | GreaterEqual => [true, true],
        Right => [true, false],
        _ => [false, false],
    }
}

/// The narrowest of C's whole numbers, of 8, 16, 32, 64 and 128 bits, to hold
/// a value of `bits` bits.
const fn whole_width(bits: u32) -> u32 {
    // ponytail: past 128 bits this is a width C lacks.
    bits.next_power_of_two()
}

impl Raiser<'_> {
    /// Whether a value is written as a variable of a signed type.
    pub(super) fn is_signed(&self, value: ValueId) -> bool {
        let is_input = || {
            let maker = self
                .function
                .maker(value)
                .map(|op| self.function[op].kind());
            matches!(maker, Some(Kind::Pcode(Pcode::Input { .. })))
        };
        (!self.in_place.has(value) || is_input()) && self.signs.is_signed(value)
    }

    /// The expression of a value read as a whole number, an address or a
    /// truth.
    pub(super) fn value(&mut self, value: ValueId) -> Made {
        let made = self.plain(value)?;
        Ok(self.whole(made))
    }

    /// The expression of a value read as a floating-point number.
    pub(super) fn real(&mut self, value: ValueId) -> Made {
        let ty = Ty::real(self.bits(value));
        if let Some(number) = self.function.constant(value) {
            return Ok(self.tree.constant(number, ty));
        }
        let made = self.plain(value)?;
        Ok(self.fitted(made, ty))
    }

    /// What reads a value: its variable, or what works it out, written in
    /// place.
    fn plain(&mut self, value: ValueId) -> Made {
        let var = self.places[value.index()];
        let var = var.or_else(|| (!self.in_place.has(value)).then(|| self.variable(value)));
        match (var, self.function.maker(value)) {
            (Some(var), _) => Ok(self.tree.read_var(var)),
            (None, Some(op)) => self.written(op),
            (None, None) => unreachable!("an argument of a block is never written in place"),
        }
    }

    /// An expression as a whole number: the bits of a floating-point one.
    fn whole(&mut self, made: ExprId) -> ExprId {
        match self.tree[made].ty.real_bits() {
            Some(bits) => self
                .tree
                .intrinsic(Intrinsic::ToBits, &[made], Ty::unsigned(bits)),
            None => made,
        }
    }

    /// An expression as the kind of number that `wanted` is, its bits kept.
    pub(super) fn fitted(&mut self, made: ExprId, wanted: Ty) -> ExprId {
        if wanted.real_bits().is_none() {
            return self.whole(made);
        }
        if self.tree[made].ty.real_bits().is_some() {
            return made;
        }
        self.tree.intrinsic(Intrinsic::FromBits, &[made], wanted)
    }

    /// The expression that works out what an operation gives.
    pub(super) fn written(&mut self, op: OpId) -> Made {
        let held = &self.function[op];
        let bits = self.bits(self.function.result(op));
        match held.kind() {
            Kind::Compute(opcode) => self.computed(*opcode, held.operands(), bits),
            Kind::Pcode(Pcode::Bool) | Kind::Upstream(Upstream::TruncI | Upstream::XOrI) => {
                self.condition(self.function.result(op), false)
            }
            Kind::Upstream(Upstream::IndexCast) | Kind::High(High::PtrCast { .. }) => {
                self.value(held.operands()[0])
            }
            Kind::Pcode(Pcode::Load) => self.loaded(op, bits),
            Kind::High(High::Member { size, .. }) => {
                let place = self.member(op, Ty::unsigned(8 * *size as u32))?;
                Ok(self.tree.address(place))
            }
            Kind::High(High::FieldAccess { offset }) => {
                let base = self.value(held.operands()[0])?;
                Ok(self.sum(base, *offset as u64, bits))
            }
            Kind::High(High::ArrayIndex { scale }) => {
                self.element_address(held.operands(), *scale, bits)
            }
            kind if super::inline::is_call(kind) => self.call(op),
            _ => self.leaf(op, bits),
        }
    }

    /// What is read from a place, as a number. What a header declares is of the type
    /// that this says.
    fn loaded(&mut self, op: OpId, bits: u32) -> Made {
        let ty = number(bits, self.signs.gives_real(self.in_place, op));
        let place = self.place(self.function[op].operands()[0], ty)?;
        let read = self.tree.read(place);
        if self.tree[place].ty.bits().is_some() {
            return Ok(read);
        }
        Ok(self.tree.cast(ty, read))
    }

    /// The address of an element of `scale` bytes: `base + index * scale`.
    fn element_address(&mut self, operands: &[ValueId], scale: i64, bits: u32) -> Made {
        let ty = Ty::unsigned(bits);
        let base = self.value(operands[0])?;
        let index = self.value(operands[1])?;
        let scale = self.tree.number(scale as u64, ty);
        let scaled = self.tree.binary(Operator::Mul, index, scale, ty);
        Ok(self.tree.binary(Operator::Add, base, scaled, ty))
    }

    /// `base + number`
    pub(super) fn sum(&mut self, base: ExprId, number: u64, bits: u32) -> ExprId {
        let ty = Ty::unsigned(bits);
        let number = self.tree.number(number, ty);
        self.tree.binary(Operator::Add, base, number, ty)
    }

    /// The expression of an operation that reads no other value.
    fn leaf(&mut self, op: OpId, bits: u32) -> Made {
        let ty = Ty::unsigned(bits);
        Ok(match self.function[op].kind() {
            Kind::Pcode(Pcode::Const { value }) | Kind::Upstream(Upstream::Constant { value }) => {
                self.tree.constant(*value, ty)
            }
            Kind::Pcode(Pcode::Undef) | Kind::Upstream(Upstream::Poison) => self.undefined(bits),
            Kind::Pcode(Pcode::Input { varnode }) => self.input(op, *varnode),
            Kind::High(High::Var { offset, size }) if self.is_array(op, *size) => {
                let ty = self.bytes(*size);
                let array = self.local(*offset, ty);
                self.tree.read(array)
            }
            Kind::High(High::Var { offset, size }) => {
                let place = self.local(*offset, self.object_type(*offset, *size));
                self.tree.address(place)
            }
            Kind::High(High::Symbol { .. }) => self.symbol(op),
            Kind::High(High::Named { text, .. }) => {
                let name = self.tree.texts.add(text);
                self.tree.expr(ExprKind::Name(name), ty)
            }
            kind => return Err(Unshaped::of(kind)),
        })
    }

    pub(super) fn undefined(&mut self, bits: u32) -> ExprId {
        self.tree.expr(ExprKind::Undefined, Ty::unsigned(bits))
    }

    /// A value the function is given: a parameter, or what a register or the
    /// stack held when it was called.
    fn input(&mut self, op: OpId, held: Place) -> ExprId {
        let ty = Ty::unsigned(8 * held.size);
        let Some(index) = self.parameter_of(held) else {
            let unnamed = self.unnamed(held);
            return unnamed.unwrap_or_else(|| self.left_over(held));
        };
        let Some(param) = self.tree.params.get(index).copied() else {
            let name = self.tree.texts.format(format_args!("param_{}", index + 1));
            return self.tree.expr(ExprKind::Name(name), ty);
        };
        let read = self.tree.read_var(param);
        if self.widest[index].is_none_or(|widest| 8 * held.size >= widest) {
            return read;
        }
        let whole = self.whole(read);
        let cut = self.tree.cast(ty, whole);
        if self.signs.gives_real(self.in_place, op) {
            self.fitted(cut, Ty::real(8 * held.size))
        } else {
            cut
        }
    }

    /// An argument without a name that comes behind the parameters.
    fn unnamed(&mut self, held: Place) -> Option<ExprId> {
        let index = self.around.unnamed(held)?;
        let tree = &mut *self.tree;
        let list = tree.texts.add("va_list");
        tree.types.add(Type::Named(list, Ty::VOID));
        let name = tree.texts.format(format_args!("{UNNAMED}{}", index + 1));
        let whole = tree.expr(ExprKind::Name(name), Ty::unsigned(64));
        Some(tree.cast(Ty::unsigned(8 * held.size), whole))
    }

    /// What a register or the stack held when the function was called, and is
    /// no parameter, by a name.
    fn left_over(&mut self, held: Place) -> ExprId {
        let texts = &mut self.tree.texts;
        let name = match held.stack_offset() {
            Some(offset @ 0..) => texts.format(format_args!("stack_{offset:x}")),
            Some(offset) => texts.format(format_args!("uninit_{:x}", offset.unsigned_abs())),
            None => match self.around.register(held) {
                Some(register) => texts.format(format_args!("in_{register}")),
                None => texts.format(format_args!("in_{:#x}", held.offset)),
            },
        };
        self.tree
            .expr(ExprKind::Name(name), Ty::unsigned(8 * held.size))
    }

    fn computed(&mut self, opcode: Opcode, inputs: &[ValueId], bits: u32) -> Made {
        if reads_reals(opcode) || opcode == Opcode::IntToFloat {
            return self.on_reals(opcode, inputs, bits);
        }
        if let Some((op, signed)) = operator(opcode) {
            return self.operator(op, signed, inputs, bits);
        }
        let first = inputs[0];
        let ty = Ty::unsigned(bits);
        Ok(match opcode {
            Opcode::Copy => self.plain(first)?,
            Opcode::IntZExt => self.widened(first, bits)?,
            Opcode::IntSExt => {
                let inner = self.signed(first)?;
                self.tree.cast(Ty::int(bits, true), inner)
            }
            Opcode::SubPiece => {
                let skipped = self.function.constant(inputs[1]).unwrap_or_default();
                let inner = self.cut(first, skipped)?;
                self.tree.cast(ty, inner)
            }
            Opcode::Piece => self.piece(first, inputs[1], bits)?,
            Opcode::IntNot => {
                let inner = self.value(first)?;
                self.tree.unary(Prefix::Not, inner)
            }
            Opcode::IntNegative => {
                let inner = self.value(first)?;
                self.tree.unary(Prefix::Minus, inner)
            }
            Opcode::BoolNot => self.condition(first, true)?,
            _ => {
                let given = inputs.iter().map(|value| self.value(*value));
                let given = given.collect::<Result<Vec<_>, _>>()?;
                let name = Intrinsic::Computed(opcode);
                self.tree.intrinsic(name, &given, ty)
            }
        })
    }

    /// A value widened with zeros. It fits in the next width C has.
    fn widened(&mut self, value: ValueId, bits: u32) -> Made {
        let inner = self.unsigned(value)?;
        let ty = Ty::unsigned(whole_width(bits));
        if self.tree[inner].ty == ty {
            return Ok(inner);
        }
        Ok(self.tree.cast(ty, inner))
    }

    /// Two values as one, the first above the second.
    fn piece(&mut self, high: ValueId, low: ValueId, bits: u32) -> Made {
        // The two fit in the next width C has.
        let ty = Ty::unsigned(whole_width(bits));
        let above = self.unsigned(high)?;
        let above = self.tree.cast(ty, above);
        let by = u64::from(self.bits(low));
        let by = self.tree.number(by, Ty::unsigned(32));
        let above = self.tree.binary(Operator::Left, above, by, ty);
        let below = self.unsigned(low)?;
        Ok(self.tree.binary(Operator::Or, above, below, ty))
    }

    /// An operation on floating-point numbers, or one that makes a number
    /// one.
    fn on_reals(&mut self, opcode: Opcode, inputs: &[ValueId], bits: u32) -> Made {
        let ty = Ty::real(bits);
        let first = inputs[0];
        if let Some((op, _)) = operator(opcode) {
            let left = self.real(first)?;
            let right = self.real(inputs[1])?;
            let ty = if op.compares() { Ty::BOOL } else { ty };
            return Ok(self.tree.binary(op, left, right, ty));
        }
        Ok(match opcode {
            Opcode::IntToFloat => {
                // A number widened from an unsigned one has no sign to read.
                let is_unsigned =
                    self.in_place.has(first) && self.is_made_by(first, Opcode::IntZExt);
                let inner = if is_unsigned {
                    self.value(first)?
                } else {
                    self.signed(first)?
                };
                self.tree.cast(ty, inner)
            }
            Opcode::FloatToFloat => {
                let inner = self.real(first)?;
                self.tree.cast(ty, inner)
            }
            Opcode::Trunc => {
                let inner = self.real(first)?;
                self.tree.cast(Ty::int(bits, true), inner)
            }
            Opcode::FloatNeg => {
                let inner = self.real(first)?;
                self.tree.unary(Prefix::Minus, inner)
            }
            _ => {
                let inner = self.real(first)?;
                let ty = if opcode == Opcode::FloatNan {
                    Ty::BOOL
                } else {
                    ty
                };
                self.tree
                    .intrinsic(Intrinsic::Computed(opcode), &[inner], ty)
            }
        })
    }

    fn is_made_by(&self, value: ValueId, opcode: Opcode) -> bool {
        let maker = self.function.maker(value);
        maker.is_some_and(|op| *self.function[op].kind() == opcode)
    }

    /// An operation on two whole numbers that C has an operator for.
    fn operator(&mut self, op: Operator, signed: bool, inputs: &[ValueId], bits: u32) -> Made {
        let ty = if op.compares() || op.joins() {
            Ty::BOOL
        } else {
            Ty::int(bits, signed)
        };
        let known = self.function.constant(inputs[1]);
        if let Some(number) = known {
            let plain = Ty::unsigned(bits);
            if op == Operator::Add && number.bit(bits as usize - 1) {
                // Adding a number below zero reads better as a subtraction.
                let left = self.value(inputs[0])?;
                let under = number.wrapping_neg() & ouro_core::number::low_ones(bits);
                let under = self.tree.constant(under, plain);
                return Ok(self.tree.binary(Operator::Sub, left, under, ty));
            }
            if matches!(op, Operator::And | Operator::Or | Operator::Xor) {
                let left = self.value(inputs[0])?;
                let right = self.tree.constant(number, plain);
                return Ok(self.tree.binary(op, left, right, ty));
            }
        }
        let mut made = self.sides(op, signed, inputs, ty)?;
        if matches!(op, Operator::Left | Operator::Right) {
            if self.may_go_by_all(inputs, bits) {
                self.in_two_steps(made);
            } else if self.is_none_to_all(inputs[1], bits) {
                made = self.in_twice_the_width(made);
            }
        }
        if signed && matches!(op, Operator::Div | Operator::Rem | Operator::Right) {
            // The result goes back to being an unsigned value.
            return Ok(self.tree.cast(Ty::unsigned(bits), made));
        }
        Ok(made)
    }

    fn sides(&mut self, op: Operator, signed: bool, inputs: &[ValueId], ty: Ty) -> Made {
        let mut side = |at: usize| match (signed, op.joins()) {
            (true, _) => self.signed(inputs[at]),
            (_, true) => self.condition(inputs[at], false),
            _ if asks_for_sign(op)[at] => self.unsigned(inputs[at]),
            _ => self.value(inputs[at]),
        };
        let mut sides = [side(0)?, side(1)?];
        if matches!(op, Operator::Equal | Operator::NotEqual) {
            self.read_alike(&mut sides);
        }
        Ok(self.tree.binary(op, sides[0], sides[1], ty))
    }

    /// Have C find two numbers the same where their bits are. It makes an `int`
    /// of each that is narrower, and of two with the same bits only the one with
    /// a sign may be below zero then. So that is read without its sign, unless
    /// the other is no more than it can be too.
    fn read_alike(&mut self, sides: &mut [ExprId; 2]) {
        let tree = &mut *self.tree;
        let types = sides.map(|side| tree[side].ty);
        let at = usize::from(types[1].is_signed());
        let most = match tree[sides[1 - at]].kind {
            ExprKind::Const(number) => u128::from(number),
            _ => types[1 - at].largest(),
        };
        if types[at].is_signed()
            && most > types[at].largest()
            && let Some(bits @ ..32) = types[at].bits()
        {
            sides[at] = tree.cast(Ty::unsigned(bits), sides[at]);
        }
    }

    /// Whether a shift goes by all `bits` less what a mask leaves of a number,
    /// which may be nothing. Half of a rotation does, but a compiler knows that
    /// by its other half.
    fn may_go_by_all(&self, inputs: &[ValueId], bits: u32) -> bool {
        let function = self.function;
        let sides = |value, opcode, at: usize, number| {
            let maker = &function[function.maker(value)?];
            let sides = maker.operands();
            let is_so = *maker.kind() == opcode
                && function.constant(sides[at]) == Some(Number::from(number));
            is_so.then_some(sides)
        };
        let Some([_, less]) = sides(inputs[1], Opcode::IntSub, 0, bits) else {
            return false;
        };
        let back = [inputs[0], *less];
        sides(*less, Opcode::IntAnd, 1, bits - 1).is_some()
            && !function
                .readers(*less)
                .any(|reader| function[reader.op].operands() == back)
    }

    /// Have a shift go by one, and then by one less than it did. C says nothing
    /// of a shift by all bits at once.
    fn in_two_steps(&mut self, shift: ExprId) {
        let tree = &mut *self.tree;
        let ExprKind::Binary(op, value, mut by) = tree[shift].kind else {
            return;
        };
        let [one, less] = [1; 2].map(|one| tree.number(one, Ty::unsigned(32)));
        let first = tree.binary(op, value, one, tree[shift].ty);
        if let ExprKind::Binary(_, all, _) = tree[by].kind
            && let ExprKind::Const(all) = &mut tree[all].kind
        {
            *all -= 1;
        } else {
            by = tree.binary(Operator::Sub, by, less, tree[by].ty);
        }
        tree[shift].kind = ExprKind::Binary(op, first, by);
    }

    /// Whether a number is `(n <= bits) * (bits - n)`, which is how far `bzhi`
    /// shifts up and down again: by nothing, by all bits, or by what lies
    /// between.
    fn is_none_to_all(&self, by: ValueId, bits: u32) -> bool {
        let function = self.function;
        let is_all = |value| function.constant(value) == Some(Number::from(bits));
        let sides = |value, opcode| {
            let maker = &function[function.maker(value)?];
            (*maker.kind() == opcode).then_some(maker.operands())
        };
        let Some([fits, less]) = sides(by, Opcode::IntMult) else {
            return false;
        };
        let fits = sides(*fits, Opcode::IntLessEqual);
        let less = sides(*less, Opcode::IntSub);
        fits.zip(less)
            .is_some_and(|(fits, less)| fits[0] == less[1] && is_all(fits[1]) && is_all(less[0]))
    }

    /// A shift worked out in a number twice as wide. C says what one by all
    /// bits leaves of that.
    fn in_twice_the_width(&mut self, shift: ExprId) -> ExprId {
        let Expr { kind, ty } = self.tree[shift];
        let (ExprKind::Binary(op, value, by), Some((bits, signed))) = (kind, ty.whole()) else {
            return shift;
        };
        let wide = Ty::int(2 * bits, signed);
        let value = self.tree.cast(wide, value);
        let made = self.tree.binary(op, value, by, wide);
        self.tree.cast(ty, made)
    }

    /// A value moved down by so many bytes, before it is cut to a narrower
    /// width.
    fn cut(&mut self, value: ValueId, skipped: Number) -> Made {
        let inner = self.value(value)?;
        if skipped.is_zero() {
            return Ok(inner);
        }
        let by = 8 * u64::try_from(skipped).unwrap_or_default();
        let by = self.tree.number(by, Ty::unsigned(32));
        let ty = self.tree[inner].ty;
        Ok(self.tree.binary(Operator::Right, inner, by, ty))
    }

    /// A value read as a number without a sign. One that is worked out in place
    /// may have one, as `~x` has that of `x`.
    pub(super) fn unsigned(&mut self, value: ValueId) -> Made {
        let inner = self.value(value)?;
        if matches!(self.tree[inner].ty.whole(), Some((_, true))) {
            let ty = Ty::unsigned(self.bits(value));
            return Ok(self.tree.cast(ty, inner));
        }
        Ok(inner)
    }

    /// A value read as a signed number.
    pub(super) fn signed(&mut self, value: ValueId) -> Made {
        let ty = Ty::int(self.bits(value), true);
        if let Some(number) = self.function.constant(value) {
            return Ok(self.tree.constant(number, ty));
        }
        if self.is_signed(value) {
            return self.value(value);
        }
        let mut inner = value;
        if self.in_place.has(value)
            && let Some(op) = self.function.maker(value)
            && *self.function[op].kind() == Opcode::SubPiece
            && self.function.constant(self.function[op].operands()[1]) == Some(Number::ZERO)
        {
            // A cut followed by a signed reading is one cast.
            inner = self.function[op].operands()[0];
        }
        let inner = self.value(inner)?;
        Ok(self.tree.cast(ty, inner))
    }

    /// A value as a truth, the other way round when `negate` is set.
    pub(crate) fn condition(&mut self, value: ValueId, negate: bool) -> Made {
        if let Some((inner, turns)) = self.truth_under(value) {
            return self.condition(inner, negate != turns);
        }
        if negate && let Some(turned) = self.turned(value)? {
            return Ok(turned);
        }
        let truth = self.value(value)?;
        Ok(if negate {
            self.tree.unary(Prefix::IsFalse, truth)
        } else {
            truth
        })
    }

    /// The value that a truth only passes on, and whether it turns that
    /// over.
    pub(super) fn truth_under(&self, value: ValueId) -> Option<(ValueId, bool)> {
        let held = &self.function[self.function.maker(value)?];
        let turns = match held.kind() {
            Kind::Pcode(Pcode::Bool) | Kind::Upstream(Upstream::TruncI) => false,
            Kind::Upstream(Upstream::XOrI) => true,
            Kind::Compute(Opcode::BoolNot) if self.in_place.has(value) => true,
            _ => return None,
        };
        Some((held.operands()[0], turns))
    }

    /// The opposite of a comparison, or of truths joined, as one expression
    /// where there is one and the value is written in place.
    fn turned(&mut self, value: ValueId) -> Result<Option<ExprId>, Unshaped> {
        let maker = self.function.maker(value);
        let Some(op) = maker.filter(|_| self.in_place.has(value)) else {
            return Ok(None);
        };
        let held = &self.function[op];
        let known = match held.kind() {
            Kind::Compute(opcode) if !reads_reals(*opcode) => operator(*opcode),
            _ => None,
        };
        let Some((op, signed)) = known else {
            return Ok(None);
        };
        let inputs = held.operands();
        if let Some(opposite) = op.opposite() {
            return self.sides(opposite, signed, inputs, Ty::BOOL).map(Some);
        }
        if !op.joins() {
            return Ok(None);
        }
        // De Morgan: the negation moves inwards and the operator flips.
        let left = self.condition(inputs[0], true)?;
        let right = self.condition(inputs[1], true)?;
        Ok(Some(self.tree.binary(op.flipped(), left, right, Ty::BOOL)))
    }
}

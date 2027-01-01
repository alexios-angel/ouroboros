//! The places in memory that a function reads and writes.

use ouro_core::Opcode;
use ouro_ir::kinds::{High, Kind};
use ouro_ir::{OpId, ValueId};

use super::Raiser;
use crate::shape::Unshaped;
use crate::text::Text;
use crate::tree::{ExprId, ExprKind, VarName};
use crate::ty::{Ty, Type};

/// Whether an object of so many bytes is one number, and not bytes kept
/// together.
const fn is_scalar(size: i64) -> bool {
    matches!(size, 1 | 2 | 4 | 8)
}

/// The type of a number of so many bits: a floating-point one, or a whole one
/// without a sign.
pub(super) const fn number(bits: u32, is_real: bool) -> Ty {
    if is_real {
        Ty::real(bits)
    } else {
        Ty::unsigned(bits)
    }
}

/// What the program keeps at an address: where the object starts, how far
/// into it the address is, and how many bytes it has, where that is known.
#[derive(Clone, Copy)]
struct Global {
    start: u64,
    offset: i64,
    size: Option<i64>,
}

impl Raiser<'_> {
    fn global_of(&self, op: OpId) -> Option<Global> {
        match self.function[op].kind() {
            Kind::High(High::Symbol {
                address,
                text: None,
                offset,
                size,
                ..
            }) => {
                let offset = offset.unwrap_or(0);
                Some(Global {
                    start: address.wrapping_sub(offset as u64),
                    offset,
                    size: *size,
                })
            }
            _ => None,
        }
    }

    /// The place of the number of type `ty` at an address.
    pub(super) fn place(&mut self, address: ValueId, ty: Ty) -> Result<ExprId, Unshaped> {
        if let Some(op) = self.function.maker(address)
            && let Some(place) = self.known_place(op, ty)?
        {
            return Ok(place);
        }
        let address = self.value(address)?;
        Ok(self.at(address, ty))
    }

    /// The place whose address an operation gives, where that is one of its
    /// own: a variable of the frame, a field, a global, an element.
    fn known_place(&mut self, op: OpId, ty: Ty) -> Result<Option<ExprId>, Unshaped> {
        let held = &self.function[op];
        let is_whole = |size: i64| ty.bits().map(i64::from) == Some(8 * size);
        let place = match held.kind() {
            Kind::High(High::Var { offset, size }) if !self.is_array(op, *size) => {
                let place = self.local(*offset, self.object_type(*offset, *size));
                return Ok(is_whole(*size).then_some(place));
            }
            Kind::High(High::Member { size, alias, .. }) if is_whole(*size) => {
                if alias.is_empty() {
                    return self.member(op, ty).map(Some);
                }
                let name = self.tree.texts.add(alias);
                self.tree.expr(ExprKind::Outside(name), ty)
            }
            Kind::High(High::Symbol { text: None, .. }) => self.part(op, ty),
            Kind::High(High::ArrayIndex { scale }) if is_whole(*scale) => {
                self.element(held.operands(), ty)?
            }
            _ => return Ok(None),
        };
        Ok(Some(place))
    }

    /// An element of the array that a value is the start of.
    fn element(&mut self, operands: &[ValueId], ty: Ty) -> Result<ExprId, Unshaped> {
        let base = self.value(operands[0])?;
        let pointer = self.tree.types.pointer(ty);
        let base = self.tree.cast(pointer, base);
        let index = self.index(operands[1])?;
        Ok(self.tree.expr(ExprKind::Element(base, index), ty))
    }

    /// What has type `ty` at an address: `*(type *)address`.
    fn at(&mut self, address: ExprId, ty: Ty) -> ExprId {
        let pointer = self.tree.types.pointer(ty);
        let address = self.tree.cast(pointer, address);
        self.tree.deref(address)
    }

    /// The field of the structure that the base of `op` points at: `p->f`,
    /// or `p[i].f` where the base is an element of an array of structures.
    pub(super) fn member(&mut self, op: OpId, ty: Ty) -> Result<ExprId, Unshaped> {
        let held = &self.function[op];
        let Kind::High(High::Member { field, .. }) = held.kind() else {
            return Err(Unshaped::of(held.kind()));
        };
        let base = held.operands()[0];
        let element = self.function.maker(base).map(|op| &self.function[op]);
        let structure = if let Some(op) = element
            && let Kind::High(High::ArrayIndex { .. }) = op.kind()
        {
            let base = self.value(op.operands()[0])?;
            let index = self.index(op.operands()[1])?;
            let held = self.tree.types.pointee(self.tree[base].ty);
            let held = held.unwrap_or(Ty::VOID);
            self.tree.expr(ExprKind::Element(base, index), held)
        } else {
            let base = self.value(base)?;
            self.tree.deref(base)
        };
        let field: Text = self.tree.texts.add(field);
        Ok(self.tree.expr(ExprKind::Member(structure, field), ty))
    }

    /// An array index, without the widening C does to it anyway.
    fn index(&mut self, value: ValueId) -> Result<ExprId, Unshaped> {
        if let Some(op) = self.function.maker(value)
            && self.in_place.has(value)
        {
            let held = &self.function[op];
            let widens = match held.kind() {
                Kind::Compute(Opcode::IntSExt) => self.is_signed(held.operands()[0]),
                Kind::Compute(Opcode::IntZExt) => !self.is_signed(held.operands()[0]),
                _ => false,
            };
            if widens {
                return self.value(held.operands()[0]);
            }
        }
        self.value(value)
    }

    /// Whether an object of the frame is written as an array of bytes: one
    /// that no number is as wide as, or one an address is worked out into,
    /// which C would otherwise count in steps of the number's width.
    pub(super) fn is_array(&self, op: OpId, size: i64) -> bool {
        let mut users = self.function.readers(self.function.result(op));
        !is_scalar(size) || users.any(|user| *self.function[user.op].kind() == Opcode::IntAdd)
    }

    /// The type of an object of the frame that is written as one number.
    pub(super) fn object_type(&self, offset: i64, size: i64) -> Ty {
        number(8 * size as u32, self.signs.is_real_object(offset))
    }

    /// The type of so many bytes kept together.
    pub(super) fn bytes(&mut self, count: i64) -> Ty {
        self.tree.types.add(Type::Array(Ty::BYTE, count as u64))
    }

    /// The variable that is an object of the stack frame. What lies above the
    /// return address is the caller's, so it is named where it is used and
    /// not declared.
    pub(super) fn local(&mut self, offset: i64, ty: Ty) -> ExprId {
        if offset >= 0 {
            let name = self.tree.texts.format(format_args!("stack_{offset:x}"));
            return self.tree.expr(ExprKind::Outside(name), ty);
        }
        let known = self.frame.get(&offset).copied();
        let var = known.unwrap_or_else(|| {
            let var = self.declare(VarName::Frame(offset.unsigned_abs()), ty);
            self.frame.insert(offset, var);
            var
        });
        self.tree.var(var)
    }

    /// A string, a function or an address in a global.
    pub(super) fn symbol(&mut self, op: OpId) -> ExprId {
        let Kind::High(High::Symbol { address, text, .. }) = self.function[op].kind() else {
            unreachable!("only a symbol is asked about");
        };
        if let Some(text) = text {
            let text = self.tree.texts.add(text);
            let ty = self.tree.types.pointer(Ty::BYTE);
            return self.tree.expr(ExprKind::String(text), ty);
        }
        if self.around.is_function(*address) {
            return self.tree.expr(ExprKind::Function(*address), Ty::CODE);
        }
        let global = self.global_of(op).expect("it has no text");
        let start = self.start_of(global);
        if global.offset == 0 {
            return start;
        }
        let bits = self.bits(self.function.result(op));
        let start = self.tree.cast(Ty::unsigned(bits), start);
        self.sum(start, global.offset as u64, bits)
    }

    /// The variable of a library that a global is, of the type that its header says.
    fn borrowed(&mut self, global: Global) -> Option<ExprId> {
        let (name, ty) = self.around.variable(global.start)?;
        let (name, ty) = (self.tree.texts.add(name), self.tree.header_type(ty));
        Some(self.tree.expr(ExprKind::Outside(name), ty))
    }

    /// The address of a global, which is the name of an array and `&` and the
    /// name of one number.
    fn start_of(&mut self, global: Global) -> ExprId {
        if let Some(place) = self.borrowed(global) {
            return self.tree.address(place);
        }
        let size = global.size.unwrap_or(1);
        if is_scalar(size) {
            let ty = Ty::unsigned(8 * size as u32);
            let place = self.tree.expr(ExprKind::Global(global.start), ty);
            return self.tree.address(place);
        }
        let ty = self.bytes(size);
        let place = self.tree.expr(ExprKind::Global(global.start), ty);
        self.tree.read(place)
    }

    /// Whether what is at a place has as many bits as a number.
    fn has_bits_of(&self, place: ExprId, number: Ty) -> bool {
        let types = &self.tree.types;
        let held = types.bare(self.tree[place].ty);
        let address = types.pointee(held).map(|_| self.around.widths().address);
        held.bits().or(address) == number.bits()
    }

    /// The thing of type `ty` at an address in a global.
    fn part(&mut self, op: OpId, ty: Ty) -> ExprId {
        let global = self.global_of(op).expect("it has no text");
        if let Some(place) = self.borrowed(global) {
            if global.offset == 0 && self.has_bits_of(place, ty) {
                return place;
            }
            let address = self.symbol(op);
            return self.at(address, ty);
        }
        let width = i64::from(ty.bits().unwrap_or(0) / 8);
        let size = global.size.unwrap_or(width);
        if size == width && is_scalar(size) && ty.whole().is_some() {
            return self.tree.expr(ExprKind::Global(global.start), ty);
        }
        let (index, over) = (
            global.offset.div_euclid(width.max(1)),
            global.offset.rem_euclid(width.max(1)),
        );
        if index == 0 || over != 0 {
            let address = self.symbol(op);
            return self.at(address, ty);
        }
        let start = self.start_of(global);
        let pointer = self.tree.types.pointer(ty);
        let base = self.tree.cast(pointer, start);
        let index = match i32::try_from(index) {
            Ok(index) => self
                .tree
                .number(u64::from(index as u32), Ty::int(32, index < 0)),
            Err(_) => self.tree.number(index as u64, Ty::int(64, true)),
        };
        self.tree.expr(ExprKind::Element(base, index), ty)
    }
}

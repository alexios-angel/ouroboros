//! When a value needs a cast where it stands, and how one is written.

use ouro_core::number::Number;

use super::{Convert, Given};
use crate::language::Language;
use crate::tree::{Expr, ExprId, ExprKind};
use crate::ty::{Ty, Type};

/// Asking about types.
impl Convert<'_> {
    pub fn is_address(&self, ty: Ty) -> bool {
        self.tree.types.pointee(ty).is_some()
    }

    pub fn is_real(&self, ty: Ty) -> bool {
        self.tree.types.bare(ty).real_bits().is_some()
    }

    /// How many bits a value of a type has where C wants a number.
    pub fn bits(&self, ty: Ty) -> u32 {
        self.tree.types.number(ty).bits().unwrap_or(0)
    }

    /// How many bits a value has in the tree.
    pub fn bits_of(&self, value: ExprId) -> u32 {
        self.bits(self.tree[value].ty)
    }

    /// The type `void *`.
    pub fn anywhere(&mut self) -> Ty {
        self.tree.types.pointer(Ty::VOID)
    }

    /// A type without the names above it, but for one of which nothing else is
    /// known.
    fn plain(&self, ty: Ty) -> Ty {
        match self.tree.types.get(ty) {
            Type::Named(_, Ty::VOID) => ty,
            _ => self.tree.types.bare(ty),
        }
    }

    /// Whether two types are the same but for the names they are written by.
    fn is_same(&self, one: Ty, other: Ty) -> bool {
        let (one, other) = (self.plain(one), self.plain(other));
        let types = &self.tree.types;
        one == other
            || match (types.get(one), types.get(other)) {
                (Type::Pointer(one), Type::Pointer(other)) => self.is_same(one, other),
                (Type::Function(one, takes), Type::Function(other, others)) => {
                    let (takes, others) = (types.list(takes), types.list(others));
                    let mut pairs = takes.iter().zip(others);
                    self.is_same(one, other)
                        && takes.len() == others.len()
                        && pairs.all(|(one, other)| self.is_same(*one, *other))
                }
                _ => false,
            }
    }

    /// Whether an address of one type goes where one of another does: they are
    /// addresses of the same, or one of them is that of anything, which C++
    /// takes only for what is wanted. Numbers of one width that differ in
    /// their sign pass in C, as a `char` and a byte do.
    pub fn goes_for(&self, given: Ty, wanted: Ty) -> bool {
        let to = |ty| self.tree.types.pointee(ty).unwrap_or(Ty::VOID);
        let (given, wanted) = (self.plain(to(given)), self.plain(to(wanted)));
        if wanted == Ty::VOID || self.is_same(given, wanted) {
            return true;
        }
        let bits = |ty: Ty| ty.whole().map(|(bits, _)| bits);
        let is_as_wide = bits(given).is_some() && bits(given) == bits(wanted);
        self.language == Language::C && (given == Ty::VOID || is_as_wide)
    }
}

/// Having a value be what is wanted of it.
impl Convert<'_> {
    /// Write a value with a cast.
    pub fn cast(&mut self, value: ExprId, ty: Ty) -> Given {
        // An address that was made a number needs no cast to one in between.
        let is_address = |ty| self.is_address(ty);
        let inner = self.tree.before_cast(value);
        let address = inner.filter(|inner| is_address(ty) && is_address(self.given(*inner).ty));
        // Nor does it need one where it is of that type.
        if let Some(same) = address.filter(|address| self.tree[*address].ty == ty) {
            self.tree.put(value, same);
            self.given[value.index()] = self.given(same);
            return self.given(value);
        }
        let inner = address.unwrap_or_else(|| {
            let (Expr { kind, ty }, given) = (self.tree[value], self.given(value));
            self.given.push(given);
            self.tree.expr(kind, ty)
        });
        let kind = ExprKind::Cast(inner);
        self.tree[value] = Expr { kind, ty };
        self.given[value.index()] = self.unchanged(ty);
        self.given(value)
    }

    /// Have a value be the one that the tree means.
    pub fn exact(&mut self, value: ExprId) -> Given {
        let given = self.given(value);
        if given.is_exact {
            given
        } else {
            self.cast(value, self.tree[value].ty)
        }
    }

    /// A value that is asked whether it is 0: any bits above those that the
    /// tree gives it would count.
    pub fn asked(&mut self, value: ExprId) {
        if self.bits(self.given(value).ty) > self.bits_of(value) {
            self.exact(value);
        }
    }

    /// Have a value go where one of a type does, as an assignment or a call
    /// puts it there.
    pub fn fit(&mut self, value: ExprId, wanted: Ty) {
        let bare = self.tree.types.get(self.tree.types.bare(wanted));
        if matches!(bare, Type::Pointer(_)) {
            self.fit_address(value, wanted);
        } else if matches!(bare, Type::Void | Type::Struct(_)) {
            // Nothing is known of the type but its name.
            let is_named = matches!(self.tree.types.get(wanted), Type::Named(..));
            if is_named && self.tree.constant_of(value).is_none() {
                self.cast(value, wanted);
            }
        } else if self.is_address(self.given(value).ty) {
            self.cast(value, wanted);
        } else if matches!(bare, Type::Real(_)) || self.bits_of(value) < self.bits(wanted) {
            self.exact(value);
        }
    }

    fn fit_address(&mut self, value: ExprId, wanted: Ty) {
        let given = self.given(value).ty;
        let fits = self.is_address(given) && self.goes_for(given, wanted);
        if self.is_zero(value) || fits && !self.is_told(value, wanted) {
            return;
        }
        self.whole_address(value);
        self.cast(value, wanted);
    }

    /// Whether a value is a 0 as it stands there.
    pub fn is_zero(&self, value: ExprId) -> bool {
        self.tree.constant_of(value) == Some(Number::ZERO)
    }

    /// Whether a value is where an array of the program begins, and is wanted
    /// for bytes. What the elements of such an array are is settled by all that
    /// use it, so each says what it takes them for.
    fn is_told(&self, value: ExprId, wanted: Ty) -> bool {
        let ExprKind::Read(place) = self.tree[value].kind else {
            return false;
        };
        let Expr { kind, ty } = self.tree[place];
        let is_global = matches!(kind, ExprKind::Global(_) | ExprKind::Outside(_));
        let is_array = matches!(
            self.tree.types.get(self.tree.types.bare(ty)),
            Type::Array(..)
        );
        let to = self.tree.types.pointee(wanted);
        is_global && is_array && to.is_some_and(|to| self.plain(to) == Ty::BYTE)
    }

    /// Have a value that is made an address have all the bits of one.
    pub fn whole_address(&mut self, value: ExprId) {
        if self.bits_of(value) < self.around.widths().address {
            self.exact(value);
        }
    }

    /// Have a value be the address of a place of type `held`.
    pub fn reached(&mut self, value: ExprId, held: Ty) {
        let given = self.tree.types.pointee(self.given(value).ty);
        if !given.is_some_and(|given| self.is_same(given, held)) {
            self.whole_address(value);
            let address = self.tree.types.pointer(held);
            self.cast(value, address);
        }
    }
}

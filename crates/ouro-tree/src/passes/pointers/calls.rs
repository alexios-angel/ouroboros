//! What the functions that are called, and the function itself, say of the
//! values they take and give.

use super::{Pointers, Way};
use crate::tree::{Call, CallId, Callee, ExprId, ExprKind, StmtKind, VarId};
use crate::ty::{Ty, Type};

impl Pointers<'_> {
    /// What a call makes of a value that it takes.
    pub(super) fn way_taken(&mut self, call: CallId, value: ExprId) -> Way {
        let tree = &mut *self.edit.tree;
        let Call {
            callee, arguments, ..
        } = tree[call];
        // What this function takes itself is not chosen yet.
        if matches!(callee, Callee::Value(_)) || callee == Callee::Function(self.entry) {
            return Way::Handed;
        }
        let found = tree.declared(callee, self.around);
        let at = tree.listed(arguments).iter().position(|one| *one == value);
        let named = found.as_ref().zip(at);
        if let Some(ty) = named.and_then(|(found, at)| found.takes.get(at)) {
            return self.way_as(*ty);
        }
        // The listing declares one of which nothing is known to take numbers.
        let name = callee.library(&tree.texts, self.around);
        if found.is_some() || name.is_some_and(ouro_library::is_built_in) {
            Way::Handed
        } else {
            Way::Worked
        }
    }

    /// What there is at the address that a value is, where a function gives it
    /// that is said to give one.
    pub(super) fn given_to(&mut self, value: ExprId) -> Option<Ty> {
        let ExprKind::Call(call) = self.edit.tree[value].kind else {
            return None;
        };
        let callee = self.edit.tree[call].callee;
        let found = self.edit.tree.declared(callee, self.around)?;
        match self.way_as(found.gives) {
            Way::Taken(to) => Some(to),
            _ => None,
        }
    }

    /// What it says of a value that this is its type where it goes.
    fn way_as(&self, ty: Ty) -> Way {
        let (types, texts) = (&self.edit.tree.types, &self.edit.tree.texts);
        let Some(to) = types.pointee(ty) else {
            return Way::Worked;
        };
        // A header has names for the addresses of what has none: `va_list`.
        let is_sayable = match (types.get(ty), types.get(to)) {
            (Type::Named(text, _), Type::Named(name, Ty::VOID)) => {
                let before = texts.get(text).strip_suffix(" *");
                before.is_some_and(|before| before.ends_with(texts.get(name)))
            }
            _ => true,
        };
        if is_sayable {
            Way::Taken(to)
        } else {
            Way::Handed
        }
    }

    /// What the callers were told of each value that the function takes.
    pub(super) fn told(&self) -> Vec<(VarId, Ty)> {
        let takes = self.told.iter().flat_map(|told| told.takes.iter().copied());
        self.edit.tree.params.iter().copied().zip(takes).collect()
    }

    /// Have each value that the callers hand over as a number stay one.
    pub(super) fn keep_numbers(&mut self) {
        for (param, ty) in self.told() {
            let is_address = self.edit.tree.types.pointee(ty).is_some();
            self.known[param.index()].is_free &= is_address;
        }
    }

    /// Take the types of addresses that the callers were told, whatever else
    /// would save more casts.
    // ponytail: two values that hold the same address get one type, though the
    // callers may have been told two.
    pub(super) fn choose_told(&mut self) {
        let gives = self.gives.zip(self.told.as_ref().map(|told| told.gives));
        for (var, ty) in gives.into_iter().chain(self.told()) {
            let to = self.edit.tree.types.pointee(ty);
            if to.is_some() && self.known_free(var) {
                self.known_of(var).to = to;
            }
        }
    }

    /// What the function gives at each way out. Nothing where any of that is no
    /// address, or the callers take it for a number.
    pub(super) fn may_give(&mut self) -> Vec<ExprId> {
        let tree = &*self.edit.tree;
        let told = self.told.as_ref().map(|told| told.gives);
        let is_number = told.is_some_and(|ty| tree.types.pointee(ty).is_none());
        if is_number || tree.gives != Ty::unsigned(self.word) {
            return Vec::new();
        }
        let stmts = self.edit.uses.stmts().iter();
        let given = stmts.filter_map(|stmt| match tree[*stmt].kind {
            StmtKind::Return(value) => value,
            _ => None,
        });
        let mut given: Vec<_> = given.collect();
        if !given.iter().all(|value| self.may_be_address(*value)) {
            given.clear();
        }
        given
    }

    fn may_be_address(&mut self, value: ExprId) -> bool {
        self.edit.tree.number_of(value) == Some(0)
            || self
                .base_of(value)
                .is_some_and(|(var, _)| self.known_free(var))
            || self.is_address(value) == Some(true)
            || self.given_to(value).is_some()
            || self.is_word_there(value)
    }

    /// Whether a value is read from memory, as wide as an address is.
    fn is_word_there(&self, value: ExprId) -> bool {
        let tree = &*self.edit.tree;
        let ExprKind::Read(place) = tree[value].kind else {
            return false;
        };
        tree.cast_to(place).is_some() && tree[place].ty == Ty::unsigned(self.word)
    }

    /// Have the function give an address where all it gives is 0 or one of the
    /// same type.
    pub(super) fn give(&mut self) {
        let mut address = None;
        for value in std::mem::take(&mut self.given) {
            let ty = match self.given_to(value) {
                Some(to) => self.edit.tree.types.pointer(to),
                None => self.edit.tree[value].ty,
            };
            if self.edit.tree.number_of(value) != Some(0) && *address.get_or_insert(ty) != ty {
                return;
            }
        }
        // C has no short name for the address of a function.
        let is_sayable = |ty: &Ty| *ty != Ty::CODE && self.edit.tree.types.pointee(*ty).is_some();
        if let Some(ty) = address.filter(is_sayable) {
            self.edit.tree.gives = ty;
        }
    }
}

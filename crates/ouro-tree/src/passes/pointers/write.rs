//! How each use of a variable is written once it has its type.

use super::{Pointers, Use};
use crate::tree::{Expr, ExprId, ExprKind, Operator, Tree, VarId};
use crate::ty::{Ty, Type};
use crate::uses::Above;

impl Pointers<'_> {
    /// Give each variable that holds addresses its type, with what reads and
    /// sets it.
    pub(super) fn retype(&mut self) {
        let vars = self.edit.uses.declared().iter().copied();
        let vars: Vec<VarId> = vars.chain(self.cells.all()).collect();
        for var in &vars {
            self.change(*var);
        }
        for var in &vars {
            self.set(*var);
        }
        let uses = std::mem::take(&mut self.uses);
        for same in uses.chunk_by(|one, other| one.var == other.var) {
            if let Some(to) = self.known[same[0].var.index()].to {
                self.use_all(same, to);
            }
        }
        for assign in std::mem::take(&mut self.kept) {
            self.keep(assign);
        }
        self.give();
    }

    /// Give a variable its type, and say so wherever it stands. What is kept
    /// at an address is there as one of its type.
    fn change(&mut self, var: VarId) {
        let Some(to) = self.known_of(var).to else {
            return;
        };
        if self.is_object(var) && self.edit.tree.layout(to).is_some() {
            return self.change_object(var, to);
        }
        let size = self.size_of(to).unwrap_or(1);
        let was = self.held(var);
        let types = &mut self.edit.tree.types;
        let pointer = types.pointer(to);
        let held = match types.get(was) {
            Type::Array(_, count) => types.add(Type::Array(to, count / size)),
            _ => pointer,
        };
        if !self.cells.has(var) {
            self.edit.tree[var].ty = held;
        }
        for at in 0..self.places_of(var).len() {
            let place = self.places_of(var)[at];
            self.hold(place, held);
            if let Some(read) = self.edit.read_of(place) {
                self.edit.tree[read].ty = pointer;
            }
        }
    }

    /// Have what is at a place be of a type, and so the address that is cast to
    /// where it is.
    fn hold(&mut self, place: ExprId, ty: Ty) {
        let tree = &mut *self.edit.tree;
        tree[place].ty = ty;
        if let Some(cast) = tree.cast_to(place) {
            tree[cast].ty = tree.types.pointer(ty);
        }
    }

    /// Where a variable is read or set, or what is kept at an address.
    fn places_of(&self, var: VarId) -> &[ExprId] {
        if self.cells.has(var) {
            self.cells.places(var)
        } else {
            self.edit.uses.of_var(var)
        }
    }

    /// Have all that sets a variable set it to an address of its type.
    fn set(&mut self, var: VarId) {
        let Some(to) = self.known_of(var).to else {
            return;
        };
        let pointer = self.edit.tree.types.pointer(to);
        for at in 0..self.places_of(var).len() {
            let place = self.places_of(var)[at];
            let Some(assign) = self.edit.set_alone(place) else {
                continue;
            };
            if let ExprKind::Assign(_, _, value) = self.edit.tree[assign].kind
                && self.given_to(value).is_some()
            {
                self.edit.tree[value].ty = pointer;
            }
            self.edit.set_as(assign, pointer);
            self.kept.push(assign);
        }
    }

    /// Write the uses of variables that are the address of what has type `to`.
    fn use_all(&mut self, uses: &[Use], to: Ty) {
        let size = self.size_of(to);
        let parts = self.edit.tree.layout(to);
        let parts = parts.map_or_else(Vec::new, |layout| layout.parts.clone());
        for used in uses {
            let field = self.field_for(used, to, &parts);
            if let Some(field) = field {
                self.point_at(used, to, field);
            }
            self.use_as(used, size, field.is_some());
        }
    }

    /// Write one use of a variable that is the address of what has so many bytes:
    /// what is added to it in elements of that, in place of bytes. Where it is a
    /// field all of that is done.
    fn use_as(&mut self, used: &Use, size: Option<u64>, is_field: bool) {
        if !is_field && used.is_number(size) {
            if !self.is_array(used.read) {
                self.make_number(used.read);
            }
            return;
        }
        let mut value = if is_field { used.value } else { used.read };
        while value != used.value
            && let Some((sum, added)) = self.sum_of(value)
        {
            self.rescale(sum, value, added, size.unwrap_or(1));
            value = sum;
        }
        let Above::Expr(user) = self.edit.uses.above(value) else {
            return;
        };
        match self.edit.tree[user].kind {
            ExprKind::Cast(_) | ExprKind::Implied(_) => self.reach(used.read, value, user),
            ExprKind::Binary(_, left, right) => {
                self.compare(value, if left == value { right } else { left });
            }
            ExprKind::Assign(_, _, set) if set == value => self.kept.push(user),
            _ => {}
        }
    }

    /// Whether what is read is an array.
    fn is_array(&self, read: ExprId) -> bool {
        let tree = &*self.edit.tree;
        let ExprKind::Read(place) = tree[read].kind else {
            return false;
        };
        matches!(tree.types.get(tree[place].ty), Type::Array(..))
    }

    /// Have an address be a number where it stands.
    fn make_number(&mut self, value: ExprId) {
        let Expr { kind, ty } = self.edit.tree[value];
        if self.edit.tree.types.pointee(ty).is_none() {
            return;
        }
        let address = self.edit.tree.expr(kind, ty);
        self.edit.tree[value] = Expr {
            kind: ExprKind::Cast(address),
            ty: Ty::unsigned(self.word),
        };
        self.edit.hold_parts(address);
        self.edit.hold_parts(value);
    }

    /// Leave out the cast of an address to its own type, and write what is
    /// there as `p[i]` or `p->f`.
    fn reach(&mut self, read: ExprId, value: ExprId, cast: ExprId) {
        let to = |expr: ExprId| self.edit.tree.types.pointee(self.edit.tree[expr].ty);
        let Some((given, wanted)) = to(value).zip(to(cast)) else {
            return;
        };
        let place = match self.edit.uses.above(cast) {
            Above::Expr(place) => Some(place),
            _ => None,
        };
        if !self.is_same(given, wanted) && !place.is_some_and(|place| self.hold_as(place, given)) {
            return;
        }
        let Some(place) = place else {
            return self.edit.put(cast, value);
        };
        if let (ExprKind::Deref(_), ExprKind::Address(field)) =
            (self.edit.tree[place].kind, self.edit.tree[value].kind)
        {
            return self.edit.put(place, field);
        }
        let index = match self.edit.tree[place].kind {
            ExprKind::Deref(_) => self.index_from(read, value),
            ExprKind::Element(_, index) => self.index_past(read, value, index),
            _ => None,
        };
        if let Some(index) = index {
            self.edit.tree[place].kind = ExprKind::Element(read, index);
            self.edit.hold_parts(place);
        } else {
            self.edit.put(cast, value);
        }
    }

    /// Have a place hold a whole number or an address of type `ty`, where one as
    /// wide is read or set there: that is cast. Says whether it could be done.
    fn hold_as(&mut self, place: ExprId, ty: Ty) -> bool {
        let tree = &mut *self.edit.tree;
        let is_place = matches!(tree[place].kind, ExprKind::Deref(_) | ExprKind::Element(..));
        if !is_place || !self.holds(self.edit.tree[place].ty, ty) {
            return false;
        }
        if let Some(read) = self.edit.read_of(place) {
            let inner = self.edit.tree.expr(ExprKind::Read(place), ty);
            self.edit.tree[read].kind = ExprKind::Cast(inner);
            self.edit.hold_parts(inner);
            self.edit.hold_parts(read);
        } else if let Some(assign) = self.edit.set_alone(place) {
            self.edit.set_as(assign, ty);
        } else {
            return false;
        }
        self.edit.tree[place].ty = ty;
        true
    }

    /// Have an address that memory is set to, or that comes from there, be one
    /// there as well: `p = *(uint8_t **)(q + 8)` needs no other cast.
    fn keep(&mut self, assign: ExprId) {
        let tree = &mut *self.edit.tree;
        let ExprKind::Assign(_, set, value) = tree[assign].kind else {
            return;
        };
        let ty = tree[value].ty;
        let read = tree.before_cast(value);
        let place = match (tree.var_of(set), read.map(|read| tree[read].kind)) {
            (None, _) => set,
            (_, Some(ExprKind::Read(place))) => place,
            _ => return,
        };
        if place == set && tree[place].ty == ty {
            return;
        }
        let Some(cast) = tree.cast_to(place) else {
            if place == set {
                self.make_number(value);
            }
            return;
        };
        tree[cast].ty = tree.types.pointer(ty);
        tree[place].ty = ty;
        if place == set {
            tree[assign].ty = ty;
        } else if let Some(read) = read {
            tree[read].ty = ty;
            self.edit.put(value, read);
        }
    }

    /// Have both sides of a comparison be addresses, or both be numbers: `other`
    /// may become an address later, and be compared again then.
    fn compare(&mut self, value: ExprId, other: ExprId) {
        let tree = &*self.edit.tree;
        let is_address = |expr: ExprId| tree.types.pointee(tree[expr].ty).is_some();
        if is_address(other) || tree.number_of(other) == Some(0) {
            return;
        }
        match tree.before_cast(other).filter(|inner| is_address(*inner)) {
            Some(address) => self.edit.put(other, address),
            None => self.make_number(value),
        }
    }

    /// Have a sum add elements of so many bytes to an address `value`, in place
    /// of bytes, and that address stand first.
    fn rescale(&mut self, sum: ExprId, value: ExprId, added: ExprId, size: u64) {
        let tree = &mut *self.edit.tree;
        let ExprKind::Binary(mut op, ..) = tree[sum].kind else {
            return;
        };
        let mut index = added;
        if let Some(number) = tree.signed(index) {
            let is_down = (op == Operator::Sub) != (number < 0) && number != 0;
            op = if is_down {
                Operator::Sub
            } else {
                Operator::Add
            };
            tree[index].kind = ExprKind::Const(number.unsigned_abs() as u64 / size);
        } else {
            index = tree.counted_in(index, size);
        }
        tree[sum].kind = ExprKind::Binary(op, value, index);
        tree[sum].ty = tree[value].ty;
        self.edit.hold_parts(sum);
        // C adds no address to another one.
        self.make_number(index);
    }

    /// The index of the element of what a variable points to that is at an
    /// address: of `p + i`, and of an array itself. None where it is written
    /// better without.
    fn index_from(&mut self, read: ExprId, address: ExprId) -> Option<ExprId> {
        let tree = &mut *self.edit.tree;
        match tree[address].kind {
            ExprKind::Binary(Operator::Add, base, index) if base == read => Some(index),
            ExprKind::Binary(Operator::Sub, base, index) if base == read => {
                tree.signed(index)?;
                tree.negate(index);
                Some(index)
            }
            ExprKind::Binary(Operator::Add, base, index) => self.index_past(read, base, index),
            ExprKind::Read(place) => {
                let is_array = matches!(tree.types.get(tree[place].ty), Type::Array(..));
                is_array.then(|| tree.number(0, Ty::unsigned(32)))
            }
            _ => None,
        }
    }
}

impl Pointers<'_> {
    /// The index of what is `index` elements after `p + 1` or `p - 1`, where `p`
    /// is what is read: `i + 1` or `i - 1`.
    fn index_past(&mut self, read: ExprId, base: ExprId, index: ExprId) -> Option<ExprId> {
        let tree = &*self.edit.tree;
        let ExprKind::Binary(op, start, first) = tree[base].kind else {
            return None;
        };
        // What is narrower than an address would need a cast of its own.
        let is_wide =
            |index| tree.whole_bits(index) == self.word && tree.before_cast(index).is_none();
        let is_whole = start == read && is_wide(index) && is_wide(first);
        if !is_whole || !self.edit.may_trade(first, index) {
            return None;
        }
        let ty = tree[index].ty;
        let sum = self.edit.tree.binary(op, index, first, ty);
        self.edit.hold_parts(sum);
        Some(sum)
    }
}

impl Tree {
    /// Have `i * k` and `i << k`, which are a number of bytes, be how many times
    /// `size` bytes that is. Any other value is that already.
    fn counted_in(&mut self, value: ExprId, size: u64) -> ExprId {
        let ExprKind::Binary(op, counted, by) = self[value].kind else {
            return value;
        };
        match self.scale(value).map(|step| step / size) {
            Some(1) => return counted,
            Some(left) if op == Operator::Mul => self[by].kind = ExprKind::Const(left),
            Some(left) => self[by].kind = ExprKind::Const(left.ilog2().into()),
            None => {}
        }
        value
    }

    /// Make a number the one that is as far below zero.
    fn negate(&mut self, number: ExprId) {
        let bits = self.whole_bits(number);
        if let ExprKind::Const(value) = &mut self[number].kind {
            *value = value.wrapping_neg() & u64::MAX >> 64_u32.saturating_sub(bits);
        }
        self[number].ty = Ty::int(bits, true);
    }
}

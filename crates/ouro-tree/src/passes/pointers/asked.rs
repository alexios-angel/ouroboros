//! What each use of a variable says of what it holds.

use num_integer::Integer;

use super::{Pointers, Use, Way};
use crate::tree::{ExprId, ExprKind, Operator, StmtId, StmtKind, Tree, Var, VarId};
use crate::ty::{Ty, Type};
use crate::uses::Above;

/// A number that is this large may be where a table begins that something is an
/// index of. One that is smaller is how far into something a field is.
// ponytail: the map of the program's memory would tell the two apart.
const FIELDS: u128 = 4096;

impl Pointers<'_> {
    /// Look at each use of each variable. What a plain use says is known then,
    /// and tells which of two that are added is the address.
    pub(super) fn gather(&mut self) {
        for at in 0..self.edit.uses.declared().len() {
            let var = self.edit.uses.declared()[at];
            self.known[var.index()].is_free = self.may_change(var);
        }
        self.keep_numbers();
        self.given = self.may_give();
        for at in 0..self.edit.uses.declared().len() {
            let var = self.edit.uses.declared()[at];
            if self.known[var.index()].is_free {
                self.see(var);
            }
        }
        let known = (0..self.known.len()).map(VarId::new);
        self.sure = known.map(|var| self.sure_of(var)).collect();
        for used in std::mem::take(&mut self.waiting) {
            self.follow(used);
        }
        for (var, value) in std::mem::take(&mut self.sets) {
            let is_address = self.base_of(value).is_some()
                || self.is_kept(value)
                || self.is_address(value) == Some(true);
            if !is_address {
                self.uses.push(Use::of(var, value, Way::Passed));
            }
        }
    }

    /// Whether a variable may get another type: it is a number as wide as an
    /// address or an array of bytes, and is only read, and set by statements of
    /// their own.
    fn may_change(&self, var: VarId) -> bool {
        let Var { ty, first, .. } = self.edit.tree[var];
        let is_held = match self.edit.tree.types.get(ty) {
            Type::Int { bits, signed } => bits == self.word && !signed,
            Type::Array(of, _) => of == Ty::BYTE,
            _ => false,
        };
        let is_plain = |place: &ExprId| {
            self.edit.read_of(*place).is_some() || self.edit.set_alone(*place).is_some()
        };
        is_held && first.is_none() && self.edit.uses.of_var(var).iter().all(is_plain)
    }

    /// See what each read of a variable says of it, and each call that sets it.
    fn see(&mut self, var: VarId) {
        for at in 0..self.edit.uses.of_var(var).len() {
            self.see_place(var, self.edit.uses.of_var(var)[at]);
        }
    }

    /// See what it says of a variable that it is read or set at a place.
    pub(super) fn see_place(&mut self, var: VarId, place: ExprId) {
        if let Some(read) = self.edit.read_of(place) {
            self.follow(Use::of(var, read, Way::Worked));
        } else if let Some(assign) = self.edit.set_alone(place)
            && let ExprKind::Assign(None, _, value) = self.edit.tree[assign].kind
        {
            self.see_set(var, value);
        }
    }

    /// See what it says of a variable that it is set to a value.
    fn see_set(&mut self, var: VarId, value: ExprId) {
        if let Some(to) = self.given_to(value) {
            self.say(Use::of(var, value, Way::Taken(to)));
        } else if let Some(other) = self.read_from(value) {
            self.join(&Use::of(var, value, Way::Handed), other);
        } else if self.edit.tree.number_of(value) != Some(0) {
            self.known_of(var).is_number |= self.is_address(value) == Some(false);
            self.sets.push((var, value));
        }
    }

    /// Whether a variable is an address, by all plain uses of those that hold
    /// the same.
    fn sure_of(&mut self, var: VarId) -> Option<bool> {
        let known = self.known_of(var);
        (known.is_address || known.is_number).then_some(known.is_address)
    }

    /// Whether what is not known yet is not known at all.
    fn is_last(&self) -> bool {
        !self.sure.is_empty()
    }

    /// See what is done with an address, past all that is added to it. Where
    /// that may be one as well, it waits until more is known.
    fn follow(&mut self, mut used: Use) {
        if self.sure_by_now(used.var) == Some(false) {
            return self.say(used);
        }
        while let Some((sum, added)) = self.sum_of(used.value) {
            let is_other = match self.is_address(added) {
                None if !self.is_last() => return self.waiting.push(used),
                None => self.sure_by_now(used.var) != Some(true),
                Some(is_other) => is_other,
            };
            if is_other {
                return self.say(used);
            }
            let tree = &*self.edit.tree;
            let is_down = matches!(tree[sum].kind, ExprKind::Binary(Operator::Sub, ..));
            let bytes = tree.signed(added).map(|bytes| bytes as i64);
            let bytes = bytes.map(|bytes| if is_down { bytes.wrapping_neg() } else { bytes });
            let further = used.offset.zip(bytes);
            used.offset = further.map(|(so_far, bytes)| so_far.wrapping_add(bytes));
            used.step = used.step.gcd(&tree.bytes_added(added));
            used.value = sum;
        }
        match self.way_of(&used) {
            None if !self.is_last() => self.waiting.push(used),
            way => {
                used.way = way.unwrap_or(Way::Worked);
                self.enter(&mut used);
                self.say(used);
            }
        }
    }

    /// Keep a use, and what it says of the variable.
    fn say(&mut self, used: Use) {
        let reach = self.reach_of(&used);
        let is_number = used.way == Way::Worked && self.is_counted(used.value);
        let known = self.known_of(used.var);
        known.is_address |= matches!(used.way, Way::Reached(_) | Way::Taken(_));
        known.is_number |= is_number;
        known.reach = known.reach.and(reach);
        self.uses.push(used);
    }

    /// Whether something is done with a value that nobody does with an address.
    /// One may be shifted down, or compared, or some of its bits kept.
    fn is_counted(&self, value: ExprId) -> bool {
        let Above::Expr(user) = self.edit.uses.above(value) else {
            return false;
        };
        match self.edit.tree[user].kind {
            ExprKind::Element(_, index) => index == value,
            ExprKind::Binary(op, ..) => matches!(
                op,
                Operator::Mul | Operator::Div | Operator::Rem | Operator::Left
            ),
            _ => false,
        }
    }

    /// Whether a variable is known to be an address or not, once all plain uses
    /// were seen.
    fn sure_by_now(&self, var: VarId) -> Option<bool> {
        self.sure.get(var.index()).copied().flatten()
    }

    /// The sum that an address goes into as it is, and what is added to it or
    /// taken from it there.
    pub(super) fn sum_of(&self, value: ExprId) -> Option<(ExprId, ExprId)> {
        let Above::Expr(sum) = self.edit.uses.above(value) else {
            return None;
        };
        match self.edit.tree[sum].kind {
            ExprKind::Binary(Operator::Add, other, right) if right == value => Some((sum, other)),
            ExprKind::Binary(Operator::Add | Operator::Sub, left, other) if left == value => {
                Some((sum, other))
            }
            _ => None,
        }
    }

    /// What is done with an address that nothing more is added to. None where
    /// that is not known yet.
    fn way_of(&mut self, used: &Use) -> Option<Way> {
        let (tree, value) = (&*self.edit.tree, used.value);
        let user = match self.edit.uses.above(value) {
            Above::Expr(user) => user,
            Above::Stmt(stmt) if !self.given.is_empty() && tree.returns(stmt) => {
                return Some(self.way_given(used));
            }
            _ => return Some(Way::Worked),
        };
        match tree[user].kind {
            ExprKind::Cast(_) | ExprKind::Implied(_) => Some(self.way_cast(tree[user].ty)),
            ExprKind::Call(call) => Some(self.way_taken(call, value)),
            ExprKind::Binary(op, left, right) if op.compares() => {
                self.beside(used, op, if left == value { right } else { left })
            }
            ExprKind::Assign(None, place, _) => self.way_into(used, place),
            _ => Some(Way::Worked),
        }
    }

    /// What it says of an address that the function gives it. One further on in
    /// something is that of another thing.
    fn way_given(&mut self, used: &Use) -> Way {
        if used.step != 0 {
            return Way::Handed;
        }
        let gives = *self.gives.get_or_insert(used.var);
        self.join(used, gives)
    }

    /// What it says of an address that it is cast to a type. What is called is
    /// the address of code.
    fn way_cast(&self, ty: Ty) -> Way {
        match self.edit.tree.types.pointee(ty) {
            Some(to) if self.size_of(to).is_some() => Way::Reached(to),
            Some(to) if ty == Ty::CODE || self.edit.tree.layout(to).is_some() => Way::Taken(to),
            Some(_) => Way::Handed,
            None => Way::Worked,
        }
    }

    /// What it says of an address that a place is set to it. None where it is
    /// not known yet whether that is one where an address is kept.
    fn way_into(&mut self, used: &Use, place: ExprId) -> Option<Way> {
        if let Some(other) = self.holder_of(place) {
            return Some(self.join(used, other));
        }
        if self.edit.tree.cast_to(place).is_none() {
            return Some(Way::Worked);
        }
        let way = || {
            if self.keeps(place) {
                Way::Handed
            } else {
                Way::Passed
            }
        };
        self.is_last().then(way)
    }

    /// What it says of an address that it is compared with another value.
    fn beside(&mut self, used: &Use, op: Operator, other: ExprId) -> Option<Way> {
        let tree = &*self.edit.tree;
        let is_equality = matches!(op, Operator::Equal | Operator::NotEqual);
        if is_equality && tree.number_of(other) == Some(0) {
            return Some(Way::Handed);
        }
        let inner = tree.before_cast(other).unwrap_or(other);
        if tree.types.pointee(tree[inner].ty).is_some() {
            return Some(Way::Handed);
        }
        let (base, step) = self.base_of(other)?;
        let step = used.step.gcd(&step);
        Some(self.join(&Use { step, ..*used }, base))
    }

    /// Say that two variables hold the same addresses, or addresses in the same
    /// thing, where both may become pointers.
    fn join(&mut self, used: &Use, other: VarId) -> Way {
        let var = used.var;
        let are_free = self.known_free(var) && self.known_free(other);
        if !are_free || self.held(var) != self.held(other) {
            return Way::Worked;
        }
        if used.step == 0 {
            self.unite(var, other);
        } else {
            self.apart.push((var, other, used.step));
        }
        Way::Handed
    }

    /// Whether a value comes from a place that may hold an address of any type.
    fn is_kept(&self, value: ExprId) -> bool {
        matches!(self.edit.tree[value].kind, ExprKind::Read(place) if self.keeps(place))
    }

    /// Whether a place may hold an address of any type: a number is cast to
    /// where it is, and is no variable that may become a pointer to numbers.
    fn keeps(&self, place: ExprId) -> bool {
        let tree = &*self.edit.tree;
        let address = tree.cast_to(place).and_then(|cast| tree.before_cast(cast));
        let base = address.map(|address| self.base_of(address));
        base.is_some_and(|base| !base.is_some_and(|(var, _)| self.known_free(var)))
    }

    /// Whether a variable may become a pointer.
    pub(super) fn known_free(&self, var: VarId) -> bool {
        self.known[var.index()].is_free
    }

    /// The variable that an address is worked out from by adding numbers to it,
    /// and what each of those is a multiple of.
    pub(super) fn base_of(&self, mut address: ExprId) -> Option<(VarId, u64)> {
        let (tree, mut step) = (&*self.edit.tree, 0);
        while let ExprKind::Binary(op @ (Operator::Add | Operator::Sub), left, right) =
            tree[address].kind
        {
            let added;
            (address, added) = match (self.is_address(left), self.is_address(right)) {
                (_, Some(false)) | (Some(true), None) => (left, right),
                (Some(false), _) | (None, Some(true)) if op == Operator::Add => (right, left),
                _ => return None,
            };
            step = step.gcd(&tree.bytes_added(added));
        }
        self.read_from(address).map(|var| (var, step))
    }

    /// Whether a value is an address. None where nothing tells.
    pub(super) fn is_address(&self, value: ExprId) -> Option<bool> {
        let tree = &*self.edit.tree;
        if tree.types.pointee(tree[value].ty).is_some() {
            return Some(true);
        }
        match tree[value].kind {
            ExprKind::Const(_) => {
                let is_field = tree.signed(value)?.unsigned_abs() < FIELDS;
                is_field.then_some(false)
            }
            ExprKind::Binary(op, left, right) => self.is_sum_address(op, left, right),
            ExprKind::Cast(inner) | ExprKind::Implied(inner) => {
                let is_narrow = tree.types.bare(tree[inner].ty).bits() < Some(self.word);
                let is_address = tree.types.pointee(tree[inner].ty).is_some();
                if is_narrow && !is_address {
                    return Some(false);
                }
                self.is_address(inner)
            }
            ExprKind::Read(_) => self.sure_by_now(self.read_from(value)?),
            ExprKind::Unary(..) | ExprKind::Wide(_) => Some(false),
            _ => None,
        }
    }

    /// Whether what an operator gives is an address.
    fn is_sum_address(&self, op: Operator, left: ExprId, right: ExprId) -> Option<bool> {
        let sides = || (self.is_address(left), self.is_address(right));
        match op {
            Operator::Add => match sides() {
                (Some(true), _) | (_, Some(true)) => Some(true),
                (Some(false), Some(false)) => Some(false),
                _ => None,
            },
            // How far apart two addresses are is a number.
            Operator::Sub => match sides() {
                (Some(false), _) | (Some(true), Some(true)) => Some(false),
                (left, Some(false)) => left,
                _ => None,
            },
            // What is left of an address is one where only its low bits go.
            Operator::And if self.is_address(right) == Some(false) => {
                let is_low = self.edit.tree.signed(right).is_some_and(|mask| mask >= 0);
                (!is_low)
                    .then(|| self.is_address(left))
                    .flatten()
                    .or(is_low.then_some(false))
            }
            Operator::And | Operator::Or => None,
            _ => Some(false),
        }
    }
}

impl Tree {
    /// Whether a statement gives something back to the caller.
    fn returns(&self, stmt: StmtId) -> bool {
        matches!(self[stmt].kind, StmtKind::Return(_))
    }

    /// The cast of a number to the address that a place is at.
    pub(super) fn cast_to(&self, place: ExprId) -> Option<ExprId> {
        let ExprKind::Deref(address) = self[place].kind else {
            return None;
        };
        matches!(self[address].kind, ExprKind::Cast(_)).then_some(address)
    }

    /// The whole number that an expression is, with its highest bit for a sign.
    pub(super) fn signed(&self, expr: ExprId) -> Option<i128> {
        let ExprKind::Const(number) = self[expr].kind else {
            return None;
        };
        let (bits, _) = self[expr].ty.whole()?;
        let above = 128_u32.saturating_sub(bits);
        Some(i128::from(number) << above >> above)
    }

    /// How many bytes a number that is added to an address is, or each step of
    /// what is counted there.
    fn bytes_added(&self, added: ExprId) -> u64 {
        match self.signed(added) {
            Some(number) => number.unsigned_abs() as u64,
            None => self.scale(added).unwrap_or(1),
        }
    }

    /// How many bytes each step of `i` adds in `i * k` and `i << k`.
    pub(super) fn scale(&self, value: ExprId) -> Option<u64> {
        let ExprKind::Binary(op, _, by) = self[value].kind else {
            return None;
        };
        match (op, self.signed(by)?) {
            (Operator::Mul, by @ 1..) => u64::try_from(by).ok(),
            (Operator::Left, by @ 0..8) => Some(1 << by),
            _ => None,
        }
    }
}

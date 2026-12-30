//! Gives a variable that holds an address the type of what is there.
//!
//! | There                      | Written    |
//! |----------------------------|------------|
//! | `*(uint8_t *)(p + 1)`      | `p[1]`     |
//! | `*(uint32_t *)(p + i * 4)` | `p[i]`     |
//! | `f((uint32_t *)(p + 8))`   | `f(p + 2)` |
//!
//! After rev.ng's analysis of data layouts, read for its ideas. None of its
//! code is here.

use num_integer::Integer;

use crate::editor::Editor;
use crate::tree::{Callee, ExprId, ExprKind, Operator, Tree, VarId};
use crate::ty::{Ty, Type};
use crate::uses::Above;

/// A number added to an address that is this large is taken for where a table
/// begins that the variable is an index of, and not for where a field is.
// ponytail: a structure of 4096 bytes or more is not seen through. The map of
// the program's memory would tell the two apart.
const FIELDS: i128 = 4096;

/// Make a variable a pointer that only ever holds the address of what is read
/// and written at one type.
///
/// What is copied into such a variable or compared with it goes with it. An
/// array of bytes that is read and written at one type becomes an array of
/// that type.
pub fn pointers(tree: &mut Tree) {
    let vars = (0..tree.var_count()).map(VarId::new);
    let mut pass = Pointers {
        known: vars.map(Known::under).collect(),
        numbers: vec![false; tree.var_count()],
        waiting: Vec::new(),
        edit: Editor::new(tree),
    };
    pass.gather();
    pass.follow_waiting();
    pass.retype();
    debug_assert!(pass.edit.uses.are_of(pass.edit.tree));
}

/// What is known of the variables that hold the same addresses.
#[derive(Clone, Copy)]
struct Known {
    /// The one that stands for them all, or one that is nearer to it.
    above: VarId,
    /// The type of what is at the addresses.
    to: Option<Ty>,
    /// What every number of bytes that is added to them is a multiple of.
    step: u64,
    /// Whether there are two such types, or variables of two types.
    is_mixed: bool,
    /// Whether one is used as only a number can be.
    is_number: bool,
}

impl Known {
    /// What is known of a variable that `above` stands for at first.
    const fn under(above: VarId) -> Self {
        Self {
            above,
            to: None,
            step: 0,
            is_mixed: false,
            is_number: false,
        }
    }

    /// Something of type `to` is at such an address, multiples of `step` bytes
    /// further on.
    fn add(&mut self, to: Option<Ty>, step: u64) {
        self.is_mixed |= to.is_some() && self.to.is_some() && self.to != to;
        self.to = self.to.or(to);
        self.step = self.step.gcd(&step);
    }
}

/// An address that is worked out from a variable.
#[derive(Clone, Copy)]
struct Worked {
    var: VarId,
    value: ExprId,
    /// What every number of bytes added on the way is a multiple of.
    step: u64,
}

/// A sum that an address goes into.
struct Sum {
    expr: ExprId,
    added: ExprId,
    /// How many bytes that is, or each step of what is counted there.
    step: u64,
}

struct Pointers<'t> {
    edit: Editor<'t>,
    /// What is known of each variable, by its place in the tree.
    known: Vec<Known>,
    /// Whether each is sure to be a number, once all uses were seen.
    numbers: Vec<bool>,
    /// The addresses that something is added to which may be one as well.
    waiting: Vec<Worked>,
}

/// What the uses of the variables say of them.
impl Pointers<'_> {
    /// Look at each use of each variable.
    fn gather(&mut self) {
        for at in 0..self.edit.uses.declared().len() {
            let var = self.edit.uses.declared()[at];
            if self.edit.tree[var].first.is_some() {
                self.known_of(var).is_number = true;
            }
            for at in 0..self.edit.uses.of_var(var).len() {
                self.see(var, self.edit.uses.of_var(var)[at]);
            }
        }
    }

    /// See what one use of a variable says of it, at `place`.
    fn see(&mut self, var: VarId, place: ExprId) {
        if let Some(value) = self.edit.read_of(place) {
            let step = 0;
            self.follow(Worked { var, value, step });
        } else if self.edit.set_alone(place).is_none() {
            self.known_of(var).is_number = true;
        }
    }

    /// See what is done with an address. Where something is added to it that
    /// may be one as well, it waits until that is known.
    fn follow(&mut self, mut worked: Worked) {
        while let Some(sum) = self.sum_of(worked.value) {
            let may_be_address = |var: VarId| !self.numbers[var.index()];
            if self.edit.tree.any_added(sum.added, &may_be_address) {
                self.waiting.push(worked);
                return;
            }
            worked.value = sum.expr;
            worked.step = worked.step.gcd(&sum.step);
        }
        let to = self.cast_to(worked.value).map(|(_, to)| to);
        self.known_of(worked.var).add(to, worked.step);
        if to.is_none() {
            self.see_last(worked.var, worked.value);
        }
    }

    /// Of two variables added one to the other, the address is the one whose
    /// other side is a number by all else that is done with it.
    fn follow_waiting(&mut self) {
        let waiting = std::mem::take(&mut self.waiting);
        if waiting.is_empty() {
            return;
        }
        for at in 0..self.known.len() {
            self.numbers[at] = self.known_of(VarId::new(at)).is_number;
        }
        for worked in waiting {
            self.follow(worked);
        }
        for worked in std::mem::take(&mut self.waiting) {
            self.known_of(worked.var).is_number = true;
        }
    }

    /// See what is done with an address that is worked out from a variable,
    /// where nothing is read or written there.
    fn see_last(&mut self, var: VarId, value: ExprId) {
        let tree = &*self.edit.tree;
        let user = match self.edit.uses.above(value) {
            Above::Expr(user) => tree[user].kind,
            _ => ExprKind::Undefined,
        };
        let other = match user {
            ExprKind::Call(call) if !matches!(tree[call].callee, Callee::Value(_)) => return,
            ExprKind::Binary(op, left, right) if op.compares() => {
                let other = if left == value { right } else { left };
                let is_equal = matches!(op, Operator::Equal | Operator::NotEqual);
                if is_equal && tree.number_of(other) == Some(0) {
                    return;
                }
                tree.base_of(other)
            }
            ExprKind::Assign(_, place, _) => tree.var_of(place),
            _ => None,
        };
        match other {
            Some(other) => self.join(var, other),
            None => self.known_of(var).is_number = true,
        }
    }

    /// Say that two variables hold the same addresses.
    fn join(&mut self, one: VarId, two: VarId) {
        let (one, two) = (self.root(one), self.root(two));
        if one == two {
            return;
        }
        let is_alike = self.edit.tree[one].ty == self.edit.tree[two].ty;
        let other = std::mem::replace(&mut self.known[two.index()], Known::under(one));
        let known = &mut self.known[one.index()];
        known.add(other.to, other.step);
        known.is_mixed |= other.is_mixed || !is_alike;
        known.is_number |= other.is_number;
    }

    /// What is known of a variable, and of all that hold the same addresses.
    fn known_of(&mut self, var: VarId) -> &mut Known {
        let root = self.root(var);
        &mut self.known[root.index()]
    }

    /// The variable that stands for one.
    fn root(&mut self, mut var: VarId) -> VarId {
        while self.known[var.index()].above != var {
            let next = self.known[var.index()].above;
            // The way is half as long the next time.
            self.known[var.index()].above = self.known[next.index()].above;
            var = next;
        }
        var
    }

    /// The sum that an address goes into as it is.
    fn sum_of(&self, value: ExprId) -> Option<Sum> {
        let Above::Expr(expr) = self.edit.uses.above(value) else {
            return None;
        };
        let tree = &*self.edit.tree;
        let ExprKind::Binary(op, left, right) = tree[expr].kind else {
            return None;
        };
        let added = if left == value { right } else { left };
        let step = tree.distance(op, right).or_else(|| {
            let is_index = op == Operator::Add && tree.is_counted(added);
            is_index.then(|| tree.scale(added).unwrap_or(1))
        })?;
        Some(Sum { expr, added, step })
    }

    /// What makes a value the address of something whose size is known, and the
    /// type of that.
    fn cast_to(&self, value: ExprId) -> Option<(ExprId, Ty)> {
        let cast = self.edit.cast_of(value)?;
        let Type::Pointer(to) = self.edit.tree.types.get(self.edit.tree[cast].ty) else {
            return None;
        };
        to.bytes().map(|_| (cast, to))
    }
}

/// The variables with their new types.
impl Pointers<'_> {
    /// Give each variable that holds addresses its type, with what reads and
    /// sets it.
    fn retype(&mut self) {
        for at in 0..self.edit.uses.declared().len() {
            let var = self.edit.uses.declared()[at];
            let Some((to, held)) = self.new_type(var) else {
                continue;
            };
            self.edit.tree[var].ty = held;
            for at in 0..self.edit.uses.of_var(var).len() {
                let place = self.edit.uses.of_var(var)[at];
                self.edit.tree[place].ty = held;
                self.use_as(place, to);
            }
        }
    }

    /// Have what reads or sets a variable at `place` do so with the address of
    /// what has type `to`.
    fn use_as(&mut self, place: ExprId, to: Ty) {
        let pointer = self.edit.tree.types.pointer(to);
        if let Some(assign) = self.edit.set_alone(place) {
            self.edit.set_as(assign, pointer);
        } else if let Some(read) = self.edit.read_of(place) {
            self.edit.tree[read].ty = pointer;
            self.read_as(read, to);
        }
    }

    /// The type of what is at the addresses that a variable holds, and the type
    /// that it gets by that. None where it stays what it is.
    fn new_type(&mut self, var: VarId) -> Option<(Ty, Ty)> {
        let known = *self.known_of(var);
        let to = known.to.filter(|_| !known.is_mixed && !known.is_number)?;
        let size = u64::from(to.bytes()?);
        let tree = &mut *self.edit.tree;
        let held = match tree.types.get(tree[var].ty) {
            Type::Array(Ty::BYTE, count) if count.is_multiple_of(size) => {
                Type::Array(to, count / size)
            }
            Type::Int { signed: false, .. } => Type::Pointer(to),
            _ => return None,
        };
        known
            .step
            .is_multiple_of(size)
            .then(|| (to, tree.types.add(held)))
    }

    /// Write what is done with an address in bytes, from where a variable is
    /// read on, as it is done with one of what has type `to`.
    fn read_as(&mut self, read: ExprId, to: Ty) {
        let mut value = read;
        while let Some(sum) = self.sum_of(value) {
            self.rescale(&sum, value, to);
            value = sum.expr;
        }
        let Some((cast, _)) = self.cast_to(value) else {
            return;
        };
        let place = match self.edit.uses.above(cast) {
            Above::Expr(place) if matches!(self.edit.tree[place].kind, ExprKind::Deref(_)) => {
                self.index_from(read, value).map(|index| (place, index))
            }
            _ => None,
        };
        if let Some((place, index)) = place {
            self.edit.tree[place].kind = ExprKind::Element(read, index);
            self.edit.hold_parts(place);
        } else {
            self.edit.put(cast, value);
        }
    }

    /// Have a sum add elements of type `to` to an address `value`, in place of
    /// bytes, and that address stand first.
    fn rescale(&mut self, sum: &Sum, value: ExprId, to: Ty) {
        let size = u64::from(to.bytes().unwrap_or(1));
        let tree = &mut *self.edit.tree;
        let ExprKind::Binary(mut op, ..) = tree[sum.expr].kind else {
            return;
        };
        let mut index = sum.added;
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
        tree[sum.expr].kind = ExprKind::Binary(op, value, index);
        tree[sum.expr].ty = tree[value].ty;
        self.edit.hold_parts(sum.expr);
    }

    /// The index of the element of what a variable points to that is at an
    /// address: of `p + i`, and of an array itself. None where it is written
    /// better without.
    fn index_from(&mut self, read: ExprId, address: ExprId) -> Option<ExprId> {
        let tree = &mut *self.edit.tree;
        match tree[address].kind {
            ExprKind::Binary(op, base, index) if base == read => {
                if op == Operator::Sub {
                    tree.negate(index);
                }
                Some(index)
            }
            ExprKind::Read(place) => {
                let is_array = matches!(tree.types.get(tree[place].ty), Type::Array(..));
                is_array.then(|| tree.number(0, Ty::unsigned(32)))
            }
            _ => None,
        }
    }
}

impl Tree {
    /// The whole number that an expression is, with its highest bit for a sign.
    fn signed(&self, expr: ExprId) -> Option<i128> {
        let ExprKind::Const(number) = self[expr].kind else {
            return None;
        };
        let (bits, _) = self[expr].ty.whole()?;
        let above = 128_u32.saturating_sub(bits);
        Some(i128::from(number) << above >> above)
    }

    /// Whether a value is a whole number that is not known.
    fn is_counted(&self, value: ExprId) -> bool {
        let is_known = matches!(self[value].kind, ExprKind::Const(_) | ExprKind::Wide(_));
        self[value].ty.whole().is_some() && !is_known
    }

    /// How many bytes each step of `i` adds in `i * k` and `i << k`.
    fn scale(&self, value: ExprId) -> Option<u64> {
        let ExprKind::Binary(op, _, by) = self[value].kind else {
            return None;
        };
        match (op, self.signed(by)?) {
            (Operator::Mul, by @ 1..) => u64::try_from(by).ok(),
            (Operator::Left, by @ 0..8) => Some(1 << by),
            _ => None,
        }
    }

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

    /// How many bytes `p + k` and `p - k` are away from `p`, and each step of
    /// `i` moves `p + i * k`.
    fn distance(&self, op: Operator, by: ExprId) -> Option<u64> {
        match (op, self.signed(by)) {
            (Operator::Add | Operator::Sub, Some(number)) => {
                (number.abs() < FIELDS).then_some(number.unsigned_abs() as u64)
            }
            (Operator::Add, None) => self.scale(by),
            _ => None,
        }
    }

    /// The variable that an address is worked out from: `p` in `p`, `p + k` and
    /// `p + i * k`.
    fn base_of(&self, address: ExprId) -> Option<VarId> {
        match self[address].kind {
            ExprKind::Binary(op, base, by) if self.distance(op, by).is_some() => {
                self.read_var_of(base)
            }
            _ => self.read_var_of(address),
        }
    }

    /// Whether a variable of some kind may be what makes a value an address:
    /// one that is read, or that something is added to or taken from.
    fn any_added(&self, value: ExprId, test: &impl Fn(VarId) -> bool) -> bool {
        match self[value].kind {
            ExprKind::Binary(Operator::Add, left, right) => {
                self.any_added(left, test) || self.any_added(right, test)
            }
            ExprKind::Binary(Operator::Sub, left, _) => self.any_added(left, test),
            _ => self.read_var_of(value).is_some_and(test),
        }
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

//! What an expression does when it is worked out, and by that what may change
//! places with it.

use crate::editor::Editor;
use crate::tree::{CallId, Callee, ExprId, ExprKind, Operator, StmtId, StmtKind, Tree, VarId};
use crate::ty::Type;
use crate::uses::Above;

/// The most operations that work out a value which a variable is set to before
/// a test, needed or not.
const USUAL: usize = 5;

impl Tree {
    /// Whether an expression itself does something besides what it gives: it
    /// sets a place, or calls what may.
    pub(crate) fn acts(&self, expr: ExprId) -> bool {
        match self[expr].kind {
            ExprKind::Call(call) => !self[call].pure,
            _ => self.set_by(expr).is_some(),
        }
    }

    /// The place that an expression itself sets.
    pub(crate) fn set_by(&self, expr: ExprId) -> Option<ExprId> {
        match self[expr].kind {
            ExprKind::Assign(_, place, _) | ExprKind::Step { place, .. } => Some(place),
            _ => None,
        }
    }

    /// The place that an expression itself reads.
    fn read_by(&self, expr: ExprId) -> Option<ExprId> {
        match self[expr].kind {
            ExprKind::Read(place) => Some(place),
            _ => None,
        }
    }

    /// Whether a place is the function's own: a variable, a part of one, or an
    /// element of one of its arrays. Nobody else sees what is put there.
    pub(crate) fn is_own(&self, place: ExprId) -> bool {
        match self[place].kind {
            ExprKind::Var(_) => true,
            ExprKind::Member(base, _) => self.is_own(base),
            ExprKind::Element(base, _) => self.read_by(base).is_some_and(|array| {
                matches!(self.types.get(self[array].ty), Type::Array(..)) && self.is_own(array)
            }),
            _ => false,
        }
    }

    /// Whether a place is a variable, or what the program names.
    pub(crate) fn is_named(&self, place: ExprId) -> bool {
        matches!(
            self[place].kind,
            ExprKind::Var(_) | ExprKind::Global(_) | ExprKind::Outside(_)
        )
    }

    /// Whether the function, with these statements and beginning at `entry`,
    /// changes anything that its caller could see: it sets a place that is not
    /// its own, or calls another one that may. Where it does not, no more do
    /// its calls of itself, and this says so of them.
    pub(crate) fn settle(&mut self, stmts: &[StmtId], entry: u64) -> bool {
        let (tree, own) = (&*self, Callee::Function(entry));
        let changes = |part: ExprId| match tree[part].kind {
            ExprKind::Call(call) => !tree[call].pure && tree[call].callee != own,
            _ => tree.set_by(part).is_some_and(|place| !tree.is_own(place)),
        };
        let any_changes = |stmt: &StmtId| {
            let exprs = tree.exprs_of(*stmt);
            let is_jump = matches!(tree[*stmt].kind, StmtKind::Jump(_));
            is_jump || exprs.iter().any(|expr| tree.any_under(*expr, &changes))
        };
        if stmts.iter().any(any_changes) {
            return true;
        }
        for at in 0..self.calls().len() {
            self[CallId::new(at)].pure = true;
        }
        false
    }

    /// Whether an expression works out its first part before the others, and
    /// by that whether it comes to them.
    pub(crate) fn decides(&self, expr: ExprId) -> bool {
        match self[expr].kind {
            ExprKind::Binary(op, ..) => op.joins(),
            ExprKind::Choose(..) => true,
            _ => false,
        }
    }

    /// Whether an expression does nothing but work a value out of numbers, of
    /// variables and of what the program names, so that it can be worked out
    /// where nobody asks for the value.
    pub(crate) fn always_works(&self, expr: ExprId) -> bool {
        !self.any_under(expr, &|part| match self[part].kind {
            ExprKind::Deref(_)
            | ExprKind::Element(..)
            | ExprKind::Member(..)
            | ExprKind::Call(_)
            | ExprKind::Binary(Operator::Div | Operator::Rem, ..) => true,
            _ => self.acts(part),
        })
    }

    /// The variable that a statement sets, where it does nothing else and can as
    /// well be done before a test: that does not use the variable, nor change
    /// what it is set to.
    pub(crate) fn usual(&self, stmt: StmtId, test: ExprId) -> Option<VarId> {
        let (place, value) = self.assignment(stmt)?;
        let var = self.var_of(place)?;
        let is_read = |part: ExprId| matches!(self[part].kind, ExprKind::Read(_));
        let is_free = !self.uses_var(test, var)
            && self.always_works(value)
            && self.size_of(value) <= USUAL
            && (self.is_idle(test) || !self.any_under(value, &is_read));
        is_free.then_some(var)
    }

    /// Whether an expression uses a variable.
    pub(crate) fn uses_var(&self, expr: ExprId, var: VarId) -> bool {
        self.any_under(expr, &|part| self[part].kind == ExprKind::Var(var))
    }

    /// What an address is made of by casts that keep all of it.
    fn uncast(&self, mut address: ExprId) -> ExprId {
        while let Some(inner) = self.before_cast(address)
            && matches!(self.whole_bits(inner), 0 | 64)
        {
            address = inner;
        }
        address
    }

    /// Where a place is: how many bytes past what a variable holds or an array
    /// starts at, or, with no variable, its address.
    fn spot(&self, place: ExprId) -> Option<(Option<VarId>, i64)> {
        let address = match self[place].kind {
            ExprKind::Global(address) => return Some((None, address as i64)),
            ExprKind::Deref(address) => self.uncast(address),
            _ => return None,
        };
        let (base, past) = match self[address].kind {
            ExprKind::Binary(Operator::Add, base, past) if self.whole_bits(address) == 64 => {
                (self.uncast(base), self.number_of(past)?)
            }
            _ => (address, 0),
        };
        let base = self.var_of(self.read_by(base)?)?;
        Some((Some(base), past as i64))
    }

    /// Whether two places are whole numbers at addresses the program names, or
    /// at so many bytes from the same one, of which neither reaches into the
    /// other.
    fn are_apart(&self, one: ExprId, two: ExprId) -> bool {
        let (Some((base, one_at)), Some((other, two_at))) = (self.spot(one), self.spot(two)) else {
            return false;
        };
        let ends_before = |at: i64, place, next: i64| {
            let bits = i128::from(self.whole_bits(place));
            bits != 0 && i128::from(at) * 8 + bits <= i128::from(next) * 8
        };
        let is_known = self.whole_bits(one) != 0 && self.whole_bits(two) != 0;
        let is_clear = ends_before(one_at, one, two_at) || ends_before(two_at, two, one_at);
        base == other && is_known && is_clear
    }
}

impl Editor<'_> {
    /// Whether an expression itself reads what a call could change. An array
    /// gives where it is, which none changes.
    fn reads_memory(&self, expr: ExprId) -> bool {
        if let ExprKind::Call(call) = self.tree[expr].kind {
            return self.tree[call].pure;
        }
        self.tree.read_by(expr).is_some_and(|place| {
            let held = self.tree.types.get(self.tree[place].ty);
            self.own(place).is_none() && !matches!(held, Type::Array(..))
        })
    }

    /// Whether an expression itself may read a place, or what is changed where
    /// something `is_called`.
    pub(crate) fn meets(&self, expr: ExprId, place: ExprId, is_called: bool) -> bool {
        let read = self.tree.read_by(expr);
        if read.is_some_and(|read| self.tree.same(read, place)) {
            return true;
        }
        let is_apart = || read.is_some_and(|read| self.tree.are_apart(read, place));
        self.reads_memory(expr) && (is_called || self.own(place).is_none() && !is_apart())
    }

    /// Whether an expression itself may read what `work` changes: any memory
    /// where that calls something, and else not what is certainly elsewhere
    /// than the places it sets.
    fn is_told(&self, expr: ExprId, work: ExprId) -> bool {
        let tells = |part| self.may_change(part, expr);
        self.reads_memory(expr) && self.tree.any_under(work, &tells)
    }

    /// Whether an expression itself may change what another one reads from
    /// memory.
    fn may_change(&self, expr: ExprId, read: ExprId) -> bool {
        let pair = self.tree.set_by(expr).zip(self.tree.read_by(read));
        let is_apart = || pair.is_some_and(|(one, two)| self.tree.are_apart(one, two));
        self.tree.acts(expr) && !is_apart()
    }

    /// Whether an expression sets a variable that another one uses.
    pub(crate) fn sets_for(&self, expr: ExprId, other: ExprId) -> bool {
        self.tree.any_under(expr, &|part| {
            let set = self.tree.set_by(part).and_then(|place| self.own(place));
            set.is_some_and(|var| self.tree.uses_var(other, var))
        })
    }

    /// Whether nobody can tell which of the two is worked out first: `work`,
    /// or what stands `beside` it.
    pub(crate) fn may_trade(&self, work: ExprId, beside: ExprId) -> bool {
        let tree = &*self.tree;
        let is_told = if tree.is_idle(work) {
            !tree.is_idle(beside) && tree.any_under(work, &|part| self.reads_memory(part))
        } else {
            !tree.is_idle(beside) || tree.any_under(beside, &|part| self.is_told(part, work))
        };
        !is_told && !self.sets_for(work, beside) && !self.sets_for(beside, work)
    }

    /// Whether a test can be asked after a statement, with all that this
    /// holds, as well as before it: it only asks, and for nothing that is
    /// changed there.
    pub(crate) fn may_wait(&self, test: ExprId, stmt: StmtId) -> bool {
        let tree = &*self.tree;
        let is_told = |work: ExprId| {
            let own = tree.set_by(work).and_then(|place| self.own(place));
            let tells = |part| self.reads_memory(part) && self.may_change(work, part);
            own.map_or_else(
                || tree.any_under(test, &tells),
                |var| tree.uses_var(test, var),
            )
        };
        let mut work = Vec::new();
        tree.find_exprs_of(stmt, &mut work);
        tree.is_idle(test) && !work.into_iter().any(is_told)
    }

    /// Whether a statement only sets a variable or what the program names, and
    /// neither sets nor reads a `place` by that.
    pub(crate) fn is_beside(&self, stmt: StmtId, place: ExprId) -> bool {
        let tree = &*self.tree;
        let Some((other, value)) = tree.assignment(stmt) else {
            return false;
        };
        let is_own = |place| self.own(place).is_some();
        let is_apart = is_own(other) || is_own(place) || tree.are_apart(other, place);
        let is_read = |part| self.meets(part, place, false);
        tree.is_named(other)
            && is_apart
            && !tree.same(other, place)
            && tree.is_idle(value)
            && !tree.any_under(value, &is_read)
    }

    /// Whether a value that a variable is set to can be worked out where
    /// `read` reads that: moved, nothing it does or reads may change places
    /// with what is done there.
    pub(crate) fn may_move(&self, value: ExprId, read: ExprId) -> bool {
        let tree = &*self.tree;
        let is_idle = tree.is_idle(value);
        let mut inner = read;
        while let Above::Expr(outer) = self.uses.above(inner) {
            let parts = tree.parts(outer);
            // What is only done on some ways must not do anything.
            if !is_idle && tree.decides(outer) && parts[0] != inner {
                return false;
            }
            let is_place = |part: ExprId| matches!(tree[part].kind, ExprKind::Var(_));
            let is_free = |part: ExprId| is_place(part) || is_idle && tree.is_idle(part);
            let mut beside = parts.iter().filter(|part| **part != inner);
            if !beside.all(|part| is_free(*part) || self.may_trade(value, *part)) {
                return false;
            }
            inner = outer;
        }
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::small::Small;
    use crate::ty::Ty;

    fn may_trade(small: &mut Small, work: ExprId, beside: ExprId) -> bool {
        small.run([work, beside].map(StmtKind::Expr));
        Editor::new(&mut small.tree).may_trade(work, beside)
    }

    fn call(small: &mut Small, pure: bool) -> ExprId {
        let callee = Callee::Function(16);
        small.tree.call(callee, &[], pure, Ty::INT)
    }

    /// Whether a function that begins at `entry` and does no more than this
    /// changes anything its caller could see.
    fn changes(small: &mut Small, work: ExprId, entry: u64) -> bool {
        small.run([StmtKind::Expr(work)]);
        let stmts = small.tree.all_stmts();
        small.tree.settle(&stmts, entry)
    }

    #[test]
    fn a_call_of_itself_changes_no_more_than_the_rest() {
        let settled = |entry, pure| {
            let mut small = Small::new(0);
            let called = call(&mut small, pure);
            let changes = changes(&mut small, called, entry);
            (changes, small.tree[CallId::new(0)].pure)
        };
        assert_eq!(settled(16, false), (false, true));
        assert_eq!(settled(32, false), (true, false));
        assert_eq!(settled(32, true), (false, true));
    }

    #[test]
    fn a_caller_sees_what_is_set_outside() {
        let mut small = Small::new(2);
        let own = small.set(0, 1);
        assert!(!changes(&mut small, own, 16));
        let value = small.read(1);
        let global = small.tree.expr(ExprKind::Global(0x100), Ty::INT);
        let set = small.tree.assign(global, value);
        assert!(changes(&mut small, set, 16));
    }

    #[test]
    fn what_a_variable_is_set_to_is_told_where_it_is_read() {
        let mut small = Small::new(3);
        let (set, other, same) = (small.set(0, 1), small.read(2), small.read(0));
        assert!(may_trade(&mut small, set, other));
        assert!(!may_trade(&mut small, set, same));
        assert!(!may_trade(&mut small, same, set));
    }

    #[test]
    fn a_call_changes_what_others_can_reach() {
        let mut small = Small::new(2);
        let (called, pure) = (call(&mut small, false), call(&mut small, true));
        let read = [0, 1].map(|var| small.read(var));
        let place = small.tree.var(small.vars[1]);
        let handed_on = small.tree.address(place);
        small.run([StmtKind::Expr(handed_on)]);
        assert!(may_trade(&mut small, called, read[0]));
        assert!(!may_trade(&mut small, called, read[1]));
        assert!(!may_trade(&mut small, called, pure));
        assert!(!may_trade(&mut small, pure, called));
        assert!(may_trade(&mut small, pure, read[1]));
        let again = call(&mut small, false);
        assert!(!may_trade(&mut small, called, again));
    }

    /// Whether a place can be read before or after another is set, for places
    /// that two addresses are made into.
    fn are_apart(places: impl Fn(&mut Small, u64) -> ExprId, one: u64, two: u64) -> bool {
        let mut small = Small::new(2);
        let (set, read) = (places(&mut small, one), places(&mut small, two));
        let value = small.read(1);
        let (set, read) = (small.tree.assign(set, value), small.tree.read(read));
        may_trade(&mut small, set, read)
    }

    #[test]
    fn a_place_is_apart_from_one_that_it_does_not_reach() {
        let global = |small: &mut Small, at| small.tree.expr(ExprKind::Global(at), Ty::INT);
        let held = |small: &mut Small, at| {
            let word = Ty::unsigned(64);
            small.tree[small.vars[0]].ty = word;
            let (base, past) = (small.read(0), small.tree.number(at, word));
            let sum = small.binary(Operator::Add, base, past);
            let pointer = small.tree.types.pointer(Ty::INT);
            let address = small.tree.cast(pointer, sum);
            small.tree.deref(address)
        };
        for places in [&global as &dyn Fn(&mut Small, u64) -> ExprId, &held] {
            assert!(are_apart(places, 0x100, 0x104) && are_apart(places, 0x104, 0x100));
            assert!(!are_apart(places, 0x100, 0x103) && !are_apart(places, 0x103, 0x100));
        }
    }

    #[test]
    fn a_place_of_a_real_number_is_apart_from_none() {
        let mixed = |small: &mut Small, at| {
            let ty = [Ty::real(32), Ty::INT][usize::from(at == 0x100)];
            small.tree.expr(ExprKind::Global(at), ty)
        };
        assert!(!are_apart(mixed, 0x100, 0x104) && !are_apart(mixed, 0x104, 0x100));
    }

    #[test]
    fn an_address_that_was_cut_is_apart_from_none() {
        let widened = |small: &mut Small, at| {
            let word = Ty::unsigned(64);
            let (half, past) = (small.read(0), small.tree.number(at, word));
            let base = small.tree.cast(word, half);
            let sum = small.binary(Operator::Add, base, past);
            let pointer = small.tree.types.pointer(Ty::INT);
            let address = small.tree.cast(pointer, sum);
            small.tree.deref(address)
        };
        assert!(!are_apart(widened, 0x100, 0x104) && !are_apart(widened, 0x104, 0x100));
    }

    #[test]
    fn a_call_that_reads_may_read_any_place() {
        let mut small = Small::new(1);
        let called = call(&mut small, true);
        let own = small.tree.var(small.vars[0]);
        let global = small.tree.expr(ExprKind::Global(0x100), Ty::INT);
        small.run([StmtKind::Expr(called)]);
        let edit = Editor::new(&mut small.tree);
        assert!(edit.meets(called, global, false));
        assert!(!edit.meets(called, own, false));
    }

    /// Whether `x = 1;` can be written where each part of `a ? b : c` is read.
    fn may_move_to(x: usize) -> [bool; 3] {
        let mut small = Small::new(5);
        let parts = [1, 2, 3].map(|var| small.read(var));
        let ty = small.tree[parts[0]].ty;
        let [a, b, c] = parts;
        let whole = small.tree.expr(ExprKind::Choose(a, b, c), ty);
        let value = small.set(x, 4);
        small.run([StmtKind::Expr(whole)]);
        let edit = Editor::new(&mut small.tree);
        parts.map(|part| edit.may_move(value, part))
    }

    #[test]
    fn what_acts_moves_only_to_where_it_always_runs() {
        assert_eq!(may_move_to(0), [true, false, false]);
        // It would change what is read after it.
        assert_eq!(may_move_to(2), [false; 3]);
    }
}

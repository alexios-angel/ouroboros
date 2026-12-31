//! What a loop does last, done before the test it ends with.
//!
//! `while (1) { a; if (t) break; x += 4; }` ends with its test once the step
//! stands before it. The test then asks what it did of the value the step
//! gives, and where `x` is read after the loop the step is undone there.

use smallvec::SmallVec;

use super::Loops;
use super::ways_out::Way;
use crate::editor::Editor;
use crate::exprs::lowest_bits;
use crate::tree::{BlockId, ExprId, ExprKind, Operator, StmtId, StmtKind, Tree, VarId};
use crate::ty::{Ty, Type};
use crate::uses::Above;

/// One of the last statements of a loop, which sets a variable.
#[derive(Clone, Copy)]
struct Set {
    /// The loop.
    around: StmtId,
    var: VarId,
    /// What sets the variable.
    made: ExprId,
}

/// How a loop ends: a way out, and what the statements after it set, from the
/// last to the first.
struct End {
    way: Way,
    sets: Vec<Set>,
}

/// Where a last test asks for a variable that is set next.
#[derive(Clone, Copy)]
struct Asked {
    read: ExprId,
    set: Set,
}

/// A value that a variable is set to.
#[derive(Clone, Copy)]
struct Given {
    var: VarId,
    value: ExprId,
}

/// The `y = x + 4;` before a last `x = y;` of a loop.
#[derive(Clone, Copy)]
struct Carrier {
    /// The statement that sets `y`.
    stmt: StmtId,
    y: VarId,
    /// What `x` is set to by way of `y`.
    given: Given,
    /// What sets `x`.
    made: ExprId,
}

/// A variable that is read after a loop, and how much the last statements of
/// the loop add to it.
struct Late {
    var: VarId,
    by: i128,
}

impl Late {
    /// What to take away or to add to undo it, whichever is less, in a number of
    /// so many bits. The first is whether it is taken away.
    fn undone_by(&self, wide: u32) -> (bool, u64) {
        let down = lowest_bits(self.by, wide);
        if down < 1 << (wide - 1) {
            (true, down)
        } else {
            (false, lowest_bits(-self.by, wide))
        }
    }
}

impl Loops<'_> {
    /// Write `while (1) { a; if (t) break; x = k; }` as `while (1) { a; x = k;
    /// if (t) break; }`, which ends with its test. Where `x` is read after the
    /// loop, a step of it is undone there.
    pub(super) fn set_early(&mut self, stmt: StmtId) {
        let Some(way) = self.way_before_last(stmt) else {
            return;
        };
        let Some(sets) = self.set_last(stmt, &way) else {
            return;
        };
        let end = End { way, sets };
        let Some(late) = self.read_late(&end) else {
            return;
        };
        if !self.asks_ahead(&end) {
            return;
        }
        self.test_last(&end.way);
        self.undo_after(stmt, &late);
        for set in &end.sets {
            self.uncarried(set, end.way.test);
        }
    }

    /// Put a way out of a loop after all else that the loop does.
    fn test_last(&mut self, way: &Way) {
        let body = &mut self.edit.tree[way.body];
        let guard = body.remove(way.at);
        body.push(guard);
    }

    /// Take from some variables after a loop what its last statements added.
    fn undo_after(&mut self, stmt: StmtId, late: &[Late]) {
        let late = late.iter();
        let undone: Vec<_> = late.map(|late| undoing(self.edit.tree, late)).collect();
        self.put_after(stmt, &undone);
        for each in undone {
            self.edit.uses.add_made(self.edit.tree, each);
        }
    }

    /// The way out of a `while (1)` which only statements that set something
    /// come after, where the loop does not begin with its test already.
    fn way_before_last(&self, stmt: StmtId) -> Option<Way> {
        let tree = &*self.edit.tree;
        let body = tree.endless(stmt)?;
        let stmts = tree[body].iter().rev();
        let last = stmts
            .take_while(|each| set_at(tree, **each).is_some())
            .count();
        let at = tree[body].len().checked_sub(last + 1)?;
        let way = self.way_out(body, at)?;
        let begins = self.way_out(body, 0).is_some() || self.returns_first(body);
        let is_free = !begins && !self.goes_on(body);
        (is_free && tree[way.then].len() == 1).then_some(way)
    }

    /// Whether a loop begins with a way out of the function, which makes the
    /// test it begins with together with the next way out.
    fn returns_first(&self, body: BlockId) -> bool {
        let tree = &*self.edit.tree;
        let first = tree[body].first().map(|first| tree[*first].kind);
        let Some(StmtKind::If(_, then, _)) = first else {
            return false;
        };
        let last = tree[then].last().map(|last| tree[*last].kind);
        matches!(last, Some(StmtKind::Return(_)))
    }

    /// What the statements after a way out of a loop set, from the last to the
    /// first. None where one can't be set earlier for what it does, or is set
    /// twice.
    fn set_last(&self, around: StmtId, way: &Way) -> Option<Vec<Set>> {
        let (tree, after) = (&*self.edit.tree, self.after.as_ref()?);
        let mut sets: Vec<Set> = Vec::new();
        for each in tree[way.body][way.at + 1..].iter().rev() {
            let (place, made) = set_at(tree, *each)?;
            let var = tree.var_of(place).filter(|var| after.follows(*var))?;
            let is_twice = sets.iter().any(|other| other.var == var);
            let mut parts = tree.parts(made).into_iter();
            if is_twice || !parts.all(|part| tree.always_works(part)) {
                return None;
            }
            sets.push(Set { around, var, made });
        }
        tree.is_idle(way.test).then_some(sets)
    }

    /// Those of the variables set last that are read after the loop. None
    /// where one of them is not only added to, or something else leaves the
    /// loop.
    fn read_late(&self, end: &End) -> Option<Vec<Late>> {
        let after = self.after.as_ref()?;
        let late = end.sets.iter();
        let late = late.filter(|set| after.reads(set.around, set.var));
        let late = late.map(|set| {
            let (var, by) = (set.var, self.added(set)?);
            Some(Late { var, by })
        });
        let late: Vec<_> = late.collect::<Option<_>>()?;
        let leaving = self.edit.tree[end.way.then][0];
        (late.is_empty() || self.is_only_break(end.way.body, leaving)).then_some(late)
    }

    /// Whether a test asks what it does of no variable that is set next, or can
    /// ask it of one after that.
    fn asks_ahead(&mut self, end: &End) -> bool {
        match self.asked_of(end)[..] {
            [] => true,
            [asked] => {
                self.asks_of_next(asked)
                    || self.asks_of_sum(asked)
                    || self.steps_in(&end.way, asked)
            }
            _ => false,
        }
    }

    /// Where the test of a way out asks for variables that are set after it.
    fn asked_of(&self, end: &End) -> SmallVec<[Asked; 2]> {
        let tree = &*self.edit.tree;
        let mut asked = SmallVec::new();
        tree.each_under(end.way.test, &mut |read| {
            let is_read = matches!(tree[read].kind, ExprKind::Read(_));
            let var = tree.var_of(read).filter(|_| is_read);
            let set = end.sets.iter().find(|set| Some(set.var) == var);
            asked.extend(set.map(|set| Asked { read, set: *set }));
        });
        asked
    }

    /// The `y = x + 4;` before a last `x = y;` of a loop, where both hold the
    /// same and nothing else sets either, or reads `y` if that is to be `alone`.
    fn carrier(&self, set: &Set, alone: bool) -> Option<Carrier> {
        let Editor { tree, uses } = &self.edit;
        let ExprKind::Assign(None, place, read) = tree[set.made].kind else {
            return None;
        };
        let (x, y) = (tree.var_of(place)?, self.edit.own_read(read)?);
        let [found] = self.edit.sets_in(y, set.around)[..] else {
            return None;
        };
        let stmt = uses.stmt_of(found)?;
        let (_, value) = tree.assignment(stmt)?;
        let is_carrier = tree[x].ty == tree[y].ty
            && self.edit.sets_in(x, set.around)[..] == [set.made]
            && (!alone || self.edit.count_uses(y) == 2)
            && uses.block_of(stmt) == uses.block_of(uses.stmt_of(set.made)?);
        is_carrier.then_some(Carrier {
            stmt,
            y,
            given: Given { var: x, value },
            made: set.made,
        })
    }

    /// How much more a place holds after `x++`, `x -= 4` or `x = x + 4`, in its
    /// lowest `wide` bits.
    fn more(&self, made: ExprId, wide: u32) -> Option<i128> {
        let tree = &*self.edit.tree;
        match tree[made].kind {
            ExprKind::Step { down, .. } => Some(if down { -1 } else { 1 }),
            ExprKind::Assign(Some(op), _, by) => tree.added_by(op, by),
            ExprKind::Assign(None, place, value) => {
                let var = tree.var_of(place)?;
                self.more_of(Given { var, value }, wide)
            }
            _ => None,
        }
    }

    /// How much more a variable holds after it is set to a value that is `x +
    /// 4` of itself, in its lowest `wide` bits.
    fn more_of(&self, given: Given, wide: u32) -> Option<i128> {
        let tree = &*self.edit.tree;
        let sum = tree.lowest(given.value, wide);
        let ExprKind::Binary(op, left, by) = tree[sum].kind else {
            return None;
        };
        let read = tree.lowest(left, wide);
        let is_read = matches!(tree[read].kind, ExprKind::Read(_));
        let is_own = is_read && tree.var_of(read) == Some(given.var);
        is_own.then(|| tree.added_by(op, by))?
    }

    /// How much a last `x += 4;` of a loop adds, or a last `x = y;` where `y`
    /// is `x + 4`.
    fn added(&self, set: &Set) -> Option<i128> {
        // What is added to a pointer counts its items: a sum of bytes is cast
        // to one, which `more_of` takes for no sum.
        let wide = bits_of_steps(self.edit.tree, set.var)?;
        match self.carrier(set, false) {
            Some(carrier) => self.more_of(carrier.given, wide),
            None => self.more(set.made, wide),
        }
    }

    /// Whether a test only asks `x == e` of an `x` that is about to be 4 more,
    /// say, or `x != e`: it then asks `x == e + 4` instead, of the new value.
    fn asks_of_next(&mut self, asked: Asked) -> bool {
        let Some((test, wide)) = self.asks_only_of(asked.read) else {
            return false;
        };
        let carrier = self.carrier(&asked.set, true);
        let by = match carrier {
            Some(carrier) => self.more_of(carrier.given, wide),
            None => self.more(asked.set.made, wide),
        };
        let Some(by) = by else {
            return false;
        };
        self.move_on(test, by);
        if let Some(carrier) = carrier {
            self.at_once(carrier);
        }
        true
    }

    /// The `x == e` or `x != e` that a read of `x` stands in, and how many bits
    /// it asks of `x`, where that is all that `x` has.
    fn asks_only_of(&self, read: ExprId) -> Option<(ExprId, u32)> {
        let tree = &*self.edit.tree;
        let mut value = read;
        while let Some(cast) = self.edit.cast_of(value) {
            value = cast;
        }
        let Above::Expr(test) = self.edit.uses.above(value) else {
            return None;
        };
        let ExprKind::Binary(Operator::Equal | Operator::NotEqual, left, right) = tree[test].kind
        else {
            return None;
        };
        let wide = tree.whole_bits(value);
        let keeps_all = wide != 0 && tree.lowest(value, wide) == read;
        let is_all = left == value && tree[value].ty == tree[right].ty && keeps_all;
        is_all.then_some((test, wide))
    }

    /// Have a comparison ask for `by` more on its right.
    fn move_on(&mut self, test: ExprId, by: i128) {
        let tree = &mut *self.edit.tree;
        let ExprKind::Binary(_, _, right) = tree[test].kind else {
            return;
        };
        let (last, by) = match tree[right].kind {
            ExprKind::Binary(op @ (Operator::Add | Operator::Sub), _, number)
                if tree.number_of(number).is_some() =>
            {
                (number, if op == Operator::Add { by } else { -by })
            }
            _ => (right, by),
        };
        let (known, wide) = (tree.number_of(last), tree.whole_bits(last));
        let number = lowest_bits(known.unwrap_or(0) + by, wide);
        if known.is_some() {
            tree[last].kind = ExprKind::Const(number);
            return;
        }
        let ty = tree[last].ty;
        let more = tree.number(number, ty);
        let sum = tree.binary(Operator::Add, last, more, ty);
        if let ExprKind::Binary(_, _, right) = &mut tree[test].kind {
            *right = sum;
        }
        self.edit
            .uses
            .set_under(self.edit.tree, sum, Above::Expr(test));
    }

    /// Write `y = x + 4; ...; x = y;`, where nothing else reads `y`, as `...; x
    /// += 4;`.
    fn at_once(&mut self, carrier: Carrier) {
        let made = carrier.made;
        if let ExprKind::Assign(None, _, read) = self.edit.tree[made].kind {
            self.edit.take_out(&[carrier.stmt]);
            self.edit.write_at(carrier.given.value, read);
            self.edit.compound(made);
            self.edit.step(made);
        }
    }

    /// Write `y = x + 4; ...; x = y;` before a last test that alone reads `y`
    /// besides as `...; x += 4;`, with the test asking for `x`.
    fn uncarried(&mut self, set: &Set, test: ExprId) {
        let Some(carrier) = self.carrier(set, false) else {
            return;
        };
        if self.added(set).is_none() {
            return;
        }
        if let Some(asks) = self.asks_of_carrier(&carrier, test) {
            for ask in asks {
                self.edit.use_instead(ask, carrier.given.var);
            }
            self.at_once(carrier);
        }
    }

    /// Where a last test asks for the `y` of a [`Carrier`]. None where
    /// something else does besides the last `x = y;`.
    fn asks_of_carrier(&self, carrier: &Carrier, test: ExprId) -> Option<Vec<ExprId>> {
        let uses = &self.edit.uses;
        let own = [uses.stmt_of(carrier.made), Some(carrier.stmt)];
        let asks = uses.of_var(carrier.y).iter().filter(|place| {
            let stands_in = uses.stmt_of(**place);
            stands_in.is_some() && !own.contains(&stands_in)
        });
        let asks = asks.map(|ask| {
            let is_tested = uses.stmt_of(*ask) == uses.stmt_of(test);
            self.edit
                .read_of(*ask)
                .and_then(|_| is_tested.then_some(*ask))
        });
        asks.collect()
    }

    /// Whether a test asks for `x + 1` or `x * 6 + 6` of an `x` that is about
    /// to be 1 more: it then asks for `x` or `x * 6` instead, of the new value.
    fn asks_of_sum(&mut self, asked: Asked) -> bool {
        let tree = &*self.edit.tree;
        let (mut value, mut wide) = (asked.read, tree.whole_bits(asked.read));
        let Some(mut by) = self.more(asked.set.made, wide) else {
            return false;
        };
        loop {
            let Above::Expr(outer) = self.edit.uses.above(value) else {
                return false;
            };
            let bits = tree.whole_bits(outer);
            if bits > wide {
                return false;
            }
            (value, wide) = (outer, bits);
            match tree[outer].kind {
                ExprKind::Cast(_) | ExprKind::Implied(_) if bits > 0 => {}
                ExprKind::Binary(Operator::Mul, _, number) => match tree.number_of(number) {
                    Some(number) => by *= number,
                    None => return false,
                },
                ExprKind::Binary(Operator::Add, ..) => return self.take_from(outer, by),
                _ => return false,
            }
        }
    }

    /// Take `by` from the number that is added in a sum, where that is as much
    /// or more. Gives whether it is.
    fn take_from(&mut self, sum: ExprId, by: i128) -> bool {
        let ExprKind::Binary(_, left, number) = self.edit.tree[sum].kind else {
            return false;
        };
        let known = self.edit.tree.number_of(number);
        let Some(more) = known.filter(|known| *known >= by).map(|known| known - by) else {
            return false;
        };
        match lowest_bits(more, self.edit.tree.whole_bits(sum)) {
            0 => self.edit.put(sum, left),
            more => self.edit.tree[number].kind = ExprKind::Const(more),
        }
        true
    }

    /// Whether a test that asks for an `x` which is about to be 1 more can step
    /// it itself, as in `*x++ == 7`; it then does.
    fn steps_in(&mut self, way: &Way, asked: Asked) -> bool {
        let (read, made) = (asked.read, asked.set.made);
        let (edit, tree) = (&self.edit, &*self.edit.tree);
        let ExprKind::Step { place, .. } = tree[made].kind else {
            return false;
        };
        let (Some(stmt), Some(var)) = (edit.uses.stmt_of(made), tree.var_of(place)) else {
            return false;
        };
        let last = tree[way.body][way.at + 1..].iter();
        let mut beside = last.filter(|each| **each != stmt);
        let is_free = beside.all(|each| tree.leaves_alone(*each, var));
        if !is_free || self.edit.settable(place, place, made, way.test) != Some(read) {
            return false;
        }
        self.edit.set_at(stmt, made, read);
        true
    }
}

impl Tree {
    /// How much `+= by` or `-= by` adds, where that is a number.
    fn added_by(&self, op: Operator, by: ExprId) -> Option<i128> {
        let by = self.number_of(by)?;
        match op {
            Operator::Add => Some(by),
            Operator::Sub => Some(-by),
            _ => None,
        }
    }
}

/// The place that a statement `x = e;`, `x += e;` or `x++;` sets, and what does
/// it, but for one that divides.
fn set_at(tree: &Tree, stmt: StmtId) -> Option<(ExprId, ExprId)> {
    let set = tree.expr_of(stmt)?;
    let place = tree.set_by(set)?;
    let divides = matches!(
        tree[set].kind,
        ExprKind::Assign(Some(Operator::Div | Operator::Rem), ..)
    );
    (!divides).then_some((place, set))
}

/// How many bits a variable has that is stepped: a pointer is 64 wide. None
/// for what is no number.
fn bits_of_steps(tree: &Tree, var: VarId) -> Option<u32> {
    let ty = tree[var].ty;
    if matches!(tree.types.get(ty), Type::Pointer(_)) {
        return Some(64);
    }
    tree.types.bare(ty).whole().map(|(bits, _)| bits)
}

/// The statement `x -= 4;` that undoes `x += 4;`.
fn undoing(tree: &mut Tree, late: &Late) -> StmtId {
    let ty = tree[late.var].ty;
    let wide = bits_of_steps(tree, late.var).unwrap_or(64);
    let (down, by) = late.undone_by(wide);
    let place = tree.var(late.var);
    let kind = if by == 1 {
        ExprKind::Step {
            place,
            down,
            after: true,
        }
    } else {
        let is_pointer = matches!(tree.types.get(ty), Type::Pointer(_));
        let counts = if is_pointer { Ty::unsigned(wide) } else { ty };
        let op = [Operator::Add, Operator::Sub][usize::from(down)];
        ExprKind::Assign(Some(op), place, tree.number(by, counts))
    };
    let undone = tree.expr(kind, ty);
    tree.stmt(StmtKind::Expr(undone))
}

//! What a loop does last, done before the test it ends with.
//!
//! `while (1) { a; if (t) break; x += 4; }` ends with its test once the step
//! stands before it. The test then asks what it did of the value the step
//! gives, and where `x` is read after the loop the step is undone there.

use super::Loops;
use super::ways_out::Way;
use crate::editor::Editor;
use crate::tree::{BlockId, ExprId, ExprKind, Operator, StmtId, StmtKind, Tree, VarId};
use crate::ty::{Ty, Type};
use crate::uses::Above;
use crate::walk::Parts;

/// A variable that one of the last statements of a loop sets, and what does.
type Set = (VarId, ExprId);

/// The `y = x + 4;` before a last `x = y;` of a loop.
#[derive(Clone, Copy)]
struct Carrier {
    /// The statement that sets `y`.
    stmt: StmtId,
    x: VarId,
    y: VarId,
    value: ExprId,
}

impl Loops<'_> {
    /// Write `while (1) { a; if (t) break; x = k; }` as `while (1) { a; x = k;
    /// if (t) break; }`, which ends with its test. Where `x` is read after the
    /// loop, a step of it is undone there.
    pub(super) fn set_early(&mut self, stmt: StmtId) {
        let Some(way) = self.way_before_last(stmt) else {
            return;
        };
        let guard = self.edit.tree[way.body][way.at];
        let Some(made) = self.set_last(&way) else {
            return;
        };
        let Some(late) = self.read_late(stmt, &way, &made) else {
            return;
        };
        if !self.asks_ahead(stmt, &way, &made) {
            return;
        }
        let body = &mut self.edit.tree[way.body];
        body.retain(|each| *each != guard);
        body.push(guard);
        let late = late.iter();
        let undone: Vec<_> = late
            .map(|(var, by)| undoing(self.edit.tree, *var, *by))
            .collect();
        self.put_after(stmt, &undone);
        for each in undone {
            self.edit.uses.add_made(self.edit.tree, each);
        }
        for (_, made) in made {
            self.uncarried(stmt, made, way.test);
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

    /// The variables that the statements after a way out set, and what sets
    /// each, from the last to the first. None where one can't be set earlier
    /// for what it does, or is set twice.
    fn set_last(&self, way: &Way) -> Option<Vec<Set>> {
        let (tree, after) = (&*self.edit.tree, self.after.as_ref()?);
        let mut made: Vec<Set> = Vec::new();
        for each in tree[way.body][way.at + 1..].iter().rev() {
            let (place, set) = set_at(tree, *each)?;
            let var = tree.var_of(place).filter(|var| after.follows(*var))?;
            let is_twice = made.iter().any(|(other, _)| *other == var);
            let mut parts = tree.parts(set).into_iter();
            if is_twice || !parts.all(|part| tree.always_works(part)) {
                return None;
            }
            made.push((var, set));
        }
        tree.is_idle(way.test).then_some(made)
    }

    /// Those of some variables that are read after a loop, and how much its
    /// last statements add to each. None where one of them is not only added
    /// to, or something else leaves the loop.
    fn read_late(&self, stmt: StmtId, way: &Way, made: &[Set]) -> Option<Vec<(VarId, i128)>> {
        let after = self.after.as_ref()?;
        let late = made.iter().filter(|(var, _)| after.reads(stmt, *var));
        let steps = late.map(|(var, set)| Some((*var, self.added(stmt, *var, *set)?)));
        let steps: Vec<_> = steps.collect::<Option<_>>()?;
        let leaving = self.edit.tree[way.then][0];
        (steps.is_empty() || self.is_only_break(way.body, leaving)).then_some(steps)
    }

    /// Whether a test asks what it does of no variable that is set next, or can
    /// ask it of one after that.
    fn asks_ahead(&mut self, stmt: StmtId, way: &Way, made: &[Set]) -> bool {
        let tree = &*self.edit.tree;
        let mut asked = Parts::new();
        tree.each_under(way.test, &mut |part| {
            let is_read = matches!(tree[part].kind, ExprKind::Read(_));
            let read = tree.var_of(part).filter(|_| is_read);
            let set = made.iter().find(|(var, _)| Some(*var) == read);
            asked.extend(set.map(|(_, set)| (part, *set)));
        });
        match asked[..] {
            [] => true,
            [(read, set)] => {
                self.asks_of_next(stmt, read, set)
                    || self.asks_of_sum(read, set)
                    || self.steps_in(way, read, set)
            }
            _ => false,
        }
    }

    /// The `y = x + 4;` before a last `x = y;` of a loop, where both hold the
    /// same and nothing else sets either, or reads `y` if that is to be `alone`.
    fn carrier(&self, stmt: StmtId, made: ExprId, alone: bool) -> Option<Carrier> {
        let Editor { tree, uses } = &self.edit;
        let ExprKind::Assign(None, place, read) = tree[made].kind else {
            return None;
        };
        let (x, y) = (tree.var_of(place)?, self.edit.own_read(read)?);
        let [found] = self.edit.sets_in(y, stmt)[..] else {
            return None;
        };
        let holder = uses.stmt_of(found)?;
        let (_, value) = tree.assignment(holder)?;
        let is_carrier = tree[x].ty == tree[y].ty
            && self.edit.sets_in(x, stmt)[..] == [made]
            && (!alone || self.edit.count_uses(y) == 2)
            && uses.block_of(holder) == uses.block_of(uses.stmt_of(made)?);
        is_carrier.then_some(Carrier {
            stmt: holder,
            x,
            y,
            value,
        })
    }

    /// How much more a place holds after `x++`, `x -= 4`, or `x = value` where
    /// that is `x + 4`, in its lowest `wide` bits.
    fn more(&self, made: ExprId, value: Option<ExprId>, wide: u32) -> Option<i128> {
        let tree = &*self.edit.tree;
        let (op, by) = match tree[made].kind {
            ExprKind::Step { down, .. } => return Some(if down { -1 } else { 1 }),
            ExprKind::Assign(Some(op), _, by) => (op, by),
            ExprKind::Assign(None, place, set) => {
                let sum = tree.lowest(value.unwrap_or(set), wide);
                let ExprKind::Binary(op, left, by) = tree[sum].kind else {
                    return None;
                };
                let read = tree.lowest(left, wide);
                let is_read = matches!(tree[read].kind, ExprKind::Read(_));
                if !is_read || tree.var_of(read) != Some(tree.var_of(place)?) {
                    return None;
                }
                (op, by)
            }
            _ => return None,
        };
        let by = tree.number_of(by)?;
        match op {
            Operator::Add => Some(by),
            Operator::Sub => Some(-by),
            _ => None,
        }
    }

    /// How much a last `x += 4;` of a loop adds, or a last `x = y;` where `y`
    /// is `x + 4`.
    fn added(&self, stmt: StmtId, var: VarId, made: ExprId) -> Option<i128> {
        // What is added to a pointer counts its items: a sum of bytes is cast
        // to one, which `more` takes for no sum.
        let wide = bits_of_steps(self.edit.tree, var)?;
        let carrier = self.carrier(stmt, made, false);
        self.more(made, carrier.map(|carrier| carrier.value), wide)
    }

    /// Whether a test only asks `x == e` of an `x` that is about to be 4 more,
    /// say, or `x != e`: it then asks `x == e + 4` instead, of the new value.
    fn asks_of_next(&mut self, stmt: StmtId, read: ExprId, made: ExprId) -> bool {
        let tree = &*self.edit.tree;
        let mut value = read;
        while let Some(cast) = self.edit.cast_of(value) {
            value = cast;
        }
        let Above::Expr(test) = self.edit.uses.above(value) else {
            return false;
        };
        let ExprKind::Binary(Operator::Equal | Operator::NotEqual, left, right) = tree[test].kind
        else {
            return false;
        };
        let wide = tree.whole_bits(value);
        let keeps_all = wide != 0 && tree.lowest(value, wide) == read;
        if left != value || tree[value].ty != tree[right].ty || !keeps_all {
            return false;
        }
        let carrier = self.carrier(stmt, made, true);
        let Some(by) = self.more(made, carrier.map(|carrier| carrier.value), wide) else {
            return false;
        };
        self.move_on(test, right, by);
        if let Some(carrier) = carrier {
            self.at_once(carrier, made);
        }
        true
    }

    /// Have `test` ask for `by` more than the `last` on its right.
    fn move_on(&mut self, test: ExprId, last: ExprId, by: i128) {
        let tree = &mut *self.edit.tree;
        let (last, by) = match tree[last].kind {
            ExprKind::Binary(op @ (Operator::Add | Operator::Sub), _, number)
                if tree.number_of(number).is_some() =>
            {
                (number, if op == Operator::Add { by } else { -by })
            }
            _ => (last, by),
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
    fn at_once(&mut self, carrier: Carrier, made: ExprId) {
        if let ExprKind::Assign(None, _, read) = self.edit.tree[made].kind {
            self.edit.take_out(&[carrier.stmt]);
            self.edit.write_at(carrier.value, read);
            self.edit.compound(made);
            self.edit.step(made);
        }
    }

    /// Write `y = x + 4; ...; x = y;` before a last test that alone reads `y`
    /// besides as `...; x += 4;`, with the test asking for `x`.
    fn uncarried(&mut self, stmt: StmtId, made: ExprId, test: ExprId) {
        let Some(carrier) = self.carrier(stmt, made, false) else {
            return;
        };
        if self.added(stmt, carrier.x, made).is_none() {
            return;
        }
        if let Some(asks) = self.asks_of_carrier(&carrier, made, test) {
            for ask in asks {
                self.edit.use_instead(ask, carrier.x);
            }
            self.at_once(carrier, made);
        }
    }

    /// Where a last test asks for the `y` of a [`Carrier`]. None where
    /// something else does besides the last `x = y;`, which is `made`.
    fn asks_of_carrier(
        &self,
        carrier: &Carrier,
        made: ExprId,
        test: ExprId,
    ) -> Option<Vec<ExprId>> {
        let uses = &self.edit.uses;
        let own = [uses.stmt_of(made), Some(carrier.stmt)];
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
    fn asks_of_sum(&mut self, read: ExprId, made: ExprId) -> bool {
        let tree = &*self.edit.tree;
        let (mut value, mut wide) = (read, tree.whole_bits(read));
        let Some(mut by) = self.more(made, None, wide) else {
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
                ExprKind::Binary(Operator::Add, left, number) => {
                    return self.take_from(outer, left, number, by);
                }
                _ => return false,
            }
        }
    }

    /// Take `by` from the number that is added to `left` in a sum, where that
    /// is as much or more. Gives whether it is.
    fn take_from(&mut self, sum: ExprId, left: ExprId, number: ExprId, by: i128) -> bool {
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
    fn steps_in(&mut self, way: &Way, read: ExprId, made: ExprId) -> bool {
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
fn undoing(tree: &mut Tree, var: VarId, by: i128) -> StmtId {
    let ty = tree[var].ty;
    let wide = bits_of_steps(tree, var).unwrap_or(64);
    let (down, up) = (lowest_bits(by, wide), lowest_bits(-by, wide));
    let is_down = down < 1 << (wide - 1);
    let by = if is_down { down } else { up };
    let place = tree.var(var);
    let kind = if by == 1 {
        ExprKind::Step {
            place,
            down: is_down,
            after: true,
        }
    } else {
        let counts = match tree.types.get(ty) {
            Type::Pointer(_) => Ty::unsigned(wide),
            _ => ty,
        };
        let op = if is_down {
            Operator::Sub
        } else {
            Operator::Add
        };
        ExprKind::Assign(Some(op), place, tree.number(by, counts))
    };
    let undone = tree.expr(kind, ty);
    tree.stmt(StmtKind::Expr(undone))
}

/// The lowest bits of a number, of which there are 64 at most.
fn lowest_bits(number: i128, wide: u32) -> u64 {
    let above = u64::BITS.saturating_sub(wide);
    let kept = (number as u64).checked_shl(above);
    kept.map_or(0, |bits| bits >> above)
}

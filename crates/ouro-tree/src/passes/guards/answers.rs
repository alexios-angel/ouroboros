//! Jumps to where little is left to do, and to what comes next anyway.

use rustc_hash::FxHashMap;

use super::{Guards, SHORT};
use crate::tree::{Label, StmtId, StmtKind};

/// The most statements that are done in two places before a `return`.
const FEW: usize = 3;

/// A label, and how many jumps go to it.
struct Landing {
    stmt: StmtId,
    leaps: usize,
}

type Landings = FxHashMap<Label, Landing>;

/// Writes a jump to a label in another way. Gives what stood at the label only
/// for that jump, and None where that can't be.
type Rule<'t> = fn(&mut Guards<'t>, StmtId, StmtId) -> Option<Vec<StmtId>>;

impl<'t> Guards<'t> {
    /// Write each `goto L;` as `return x;` where that is what stands at `L`,
    /// and short, or without the jump where `L` comes next anyway. A label goes
    /// with the last jump to it.
    pub(super) fn answered(&mut self, stmts: &[StmtId]) {
        let tree = &*self.edit.tree;
        let leaps = stmts.iter().filter_map(|stmt| match tree[*stmt].kind {
            StmtKind::Goto(label) => Some((*stmt, label)),
            _ => None,
        });
        let leaps: Vec<_> = leaps.collect();
        let mut landings = self.landings(stmts, &leaps);
        let rules: [Rule<'t>; 2] = [Self::answer, Self::straight_on];
        for rule in rules {
            for leap in &leaps {
                self.write_by(rule, *leap, &mut landings);
            }
        }
    }

    /// The labels among some statements.
    fn landings(&self, stmts: &[StmtId], leaps: &[(StmtId, Label)]) -> Landings {
        let label = |stmt: &StmtId| match self.edit.tree[*stmt].kind {
            StmtKind::Label(label) => Some(label),
            _ => None,
        };
        let none = |stmt: &StmtId| {
            let (stmt, leaps) = (*stmt, 0);
            Some((label(&stmt)?, Landing { stmt, leaps }))
        };
        let mut found: Landings = stmts.iter().filter_map(none).collect();
        for (_, label) in leaps {
            found.entry(*label).and_modify(|landing| landing.leaps += 1);
        }
        found
    }

    /// Write a jump to a label by a rule, if it is still there.
    fn write_by(
        &mut self,
        rule: Rule<'t>,
        (leap, label): (StmtId, Label),
        landings: &mut Landings,
    ) -> Option<()> {
        self.edit.uses.block_of(leap)?;
        let landing = landings.get_mut(&label)?;
        let way = rule(self, leap, landing.stmt)?;
        landing.leaps -= 1;
        if landing.leaps == 0 {
            self.without(landing.stmt, way);
        }
        Some(())
    }

    /// Take out a label that no jump goes to any more, and what is done from
    /// there on where nothing else comes to it.
    fn without(&mut self, landing: StmtId, mut way: Vec<StmtId>) {
        let (before, block) = (self.edit.before(landing), self.edit.uses.block_of(landing));
        self.edit.take_out(&[landing]);
        if before.is_some_and(|before| self.edit.tree.leaves(before, None)) {
            // Others come to what stands past the end of a side.
            way.retain(|stmt| self.edit.uses.block_of(*stmt) == block);
            self.edit.take_out(&way);
        }
    }

    /// Write `goto L;` as what is done from `L` on until the function returns.
    fn answer(&mut self, leap: StmtId, landing: StmtId) -> Option<Vec<StmtId>> {
        let way = self.way_out(landing)?;
        let (block, at) = self.edit.place_of(leap)?;
        for (past, each) in way.iter().enumerate() {
            let kind = self.edit.tree[*each].kind;
            self.edit.put_again(kind, block, at + past);
        }
        self.edit.take_out(&[leap]);
        Some(way)
    }

    /// What is done from a label on until the function returns, where that is
    /// short: a few statements that do not branch and the `return`, with not
    /// much of a value.
    fn way_out(&self, landing: StmtId) -> Option<Vec<StmtId>> {
        let tree = &*self.edit.tree;
        let is_step = |stmt: &StmtId| matches!(tree[*stmt].kind, StmtKind::Expr(_));
        let next = |stmt: &StmtId| self.next(*stmt);
        let steps = std::iter::successors(next(&landing), next);
        let mut way: Vec<_> = steps.take_while(is_step).take(FEW).collect();
        let last = next(way.last().unwrap_or(&landing))?;
        let StmtKind::Return(value) = tree[last].kind else {
            return None;
        };
        // One past the end of a side is not looked for.
        let is_near = tree.branch(self.edit.before(last)?).is_none();
        let is_short = value.is_none_or(|value| tree.size_of(value) <= SHORT);
        way.push(last);
        (is_near && is_short).then_some(way)
    }

    /// Write `if (t) { a; goto L; } L:` as `if (t) { a; } L:`, and `while (t) {
    /// a; goto L; } L:` as `while (t) { a; break; } L:`.
    fn straight_on(&mut self, leap: StmtId, landing: StmtId) -> Option<Vec<StmtId>> {
        if self.comes_next(leap, landing) {
            self.edit.take_out(&[leap]);
        } else {
            // What a `break` in its place would leave.
            let whole = self.outside(leap)?;
            if !self.comes_next(whole, landing) {
                return None;
            }
            self.edit.tree[leap].kind = StmtKind::Break;
        }
        Some(Vec::new())
    }

    /// Whether a label comes right after a statement.
    fn comes_next(&self, stmt: StmtId, landing: StmtId) -> bool {
        let is_label = |stmt: &StmtId| matches!(self.edit.tree[*stmt].kind, StmtKind::Label(_));
        let next = |stmt: &StmtId| self.next(*stmt).filter(is_label);
        std::iter::successors(next(&stmt), next).any(|label| label == landing)
    }
}

//! Writes loops the way a person would: with the test they are left by as
//! their own, as `while (t)` or `do ... while (t)`, and as `for` where they
//! start, test and step a counter.

mod first_tests;
mod for_loops;
mod into_tests;
mod last_steps;
mod ways_out;

use rustc_hash::FxHashMap;

use crate::editor::Editor;
use crate::liveness::After;
use crate::passes::returns::Returning;
use crate::tree::{BlockId, StmtId, StmtKind, Tree};

/// Write loops as `for`, `while (t)` and `do ... while (t)` where their shape
/// allows it.
///
/// They come as `while (1)` with an `if (!t) break;` somewhere in them.
pub fn loops(tree: &mut Tree) {
    let edit = Editor::new(tree);
    let mut pass = Loops { edit, after: None };
    let left = pass.begun();
    let stmts = pass.edit.tree.all_stmts();
    let (loops, others): (Vec<_>, Vec<_>) = stmts.into_iter().partition(|stmt| pass.is_loop(*stmt));
    if !loops.is_empty() {
        pass.after = After::of(&pass.edit);
    }
    for each in &loops {
        pass.tested(*each, left.get(each).copied());
    }
    let steps = [
        Loops::uninverted,
        Loops::rested,
        Loops::entered,
        Loops::counted,
    ];
    pass.each(&loops, &steps);
    // What a way out of a loop sets may stand right before a `return` by now.
    Returning(&mut pass.edit).each(&others);
    pass.each(&loops, &[Loops::gone_on, Loops::sure]);
    debug_assert!(pass.edit.uses.are_of(pass.edit.tree));
}

struct Loops<'t> {
    edit: Editor<'t>,
    /// What was read after each loop before any was given its test. None
    /// where that is not known.
    after: Option<After>,
}

impl Loops<'_> {
    /// Do some things, each with every loop.
    fn each(&mut self, loops: &[StmtId], steps: &[fn(&mut Self, StmtId)]) {
        for step in steps {
            for each in loops {
                step(self, *each);
            }
        }
    }

    fn is_loop(&self, stmt: StmtId) -> bool {
        let kind = self.edit.tree[stmt].kind;
        matches!(
            kind,
            StmtKind::While(..) | StmtKind::Do(..) | StmtKind::For { .. }
        )
    }

    /// Have each `while (1)` begin where it did before a compiler turned it,
    /// and be left by `break`. Gives what was put after one for that.
    ///
    /// A loop comes before those it holds and those ahead of it, which may be
    /// written twice.
    fn begun(&mut self) -> FxHashMap<StmtId, StmtId> {
        let mut found = Vec::new();
        if let Some(body) = self.edit.tree.body {
            self.find_endless(body, &mut found);
        }
        let mut left = FxHashMap::default();
        for each in found {
            // It may have been part of what was written twice.
            if self.edit.uses.block_of(each).is_some() {
                let leaving = self.left_by_break(each);
                left.extend(leaving.map(|leaving| (each, leaving)));
                self.unrotated(each);
            }
        }
        left
    }

    /// Every `while (1)`, from the last to the first, each before those that
    /// it holds.
    fn find_endless(&self, block: BlockId, found: &mut Vec<StmtId>) {
        for stmt in self.edit.tree[block].iter().rev() {
            found.extend(self.edit.tree.endless(*stmt).map(|_| *stmt));
            for inner in self.edit.tree.blocks_of(*stmt) {
                self.find_endless(inner, found);
            }
        }
    }

    /// Give a `while (1)` the test it is left by. `leaving` was put after it
    /// for that.
    fn tested(&mut self, stmt: StmtId, leaving: Option<StmtId>) {
        self.set_before(stmt);
        self.gathered(stmt);
        self.set_early(stmt);
        self.unhoisted(stmt);
        self.promoted(stmt);
        self.left_at_once(stmt, leaving);
    }

    /// Write `goto L;` as `continue;` where `L` is the last statement of the
    /// loop it is in, and no other loop stands between: past `L` comes the
    /// step of a `for`, or the test.
    fn gone_on(&mut self, stmt: StmtId) {
        let [body] = self.edit.tree.blocks_of(stmt)[..] else {
            return;
        };
        let last = self.edit.tree[body].last().copied();
        let Some(StmtKind::Label(label)) = last.map(|last| self.edit.tree[last].kind) else {
            return;
        };
        let leap = StmtKind::Goto(label);
        let own = self.edit.tree.jumps(body, leap);
        for each in &own {
            self.edit.tree[*each].kind = StmtKind::Continue;
        }
        let mut stmts = self.edit.tree.stmts_under(body).into_iter();
        if !stmts.any(|each| self.edit.tree[each].kind == leap) {
            self.edit.take_out(last.as_slice());
        }
    }
}

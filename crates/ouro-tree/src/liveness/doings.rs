//! What each expression does with the variables that a walk follows.

use std::num::NonZeroU32;

use super::Followed;
use crate::editor::Editor;
use crate::tree::{ExprId, ExprKind, Prefix, Tree};
use crate::uses::Above;

/// A place where a variable is set.
#[derive(Clone, Copy, Debug)]
pub(crate) struct Write {
    pub var: usize,
    /// The variable it is set to a copy of, where that is followed too.
    pub copied: Option<usize>,
}

impl Write {
    /// One that sets a variable to something else than a copy.
    pub const fn other(var: usize) -> Self {
        Self { var, copied: None }
    }
}

/// One thing that is done with the variables that are followed.
#[derive(Clone, Copy, Debug)]
pub(super) enum Does {
    /// One is read.
    Reads(usize),
    /// One is set.
    Sets(Write),
    /// An operator is worked out that decides which of its parts are.
    Decides(ExprId),
}

/// What expressions do, each thing after what is done before it.
///
/// An operator like `&&` decides which of its parts are worked out. So each
/// part of one has a list of its own, and so has each expression that stands
/// right under a statement. In the list that it is part of, the operator is
/// one thing that is done. An expression that does nothing has no list.
pub(super) struct Doings {
    /// Each thing that is done, and the one before it in its list.
    all: Vec<(Does, Option<At>)>,
    /// The last of each expression's list.
    last: Vec<Option<At>>,
}

/// Which of all things that are done one is, counted from 1.
type At = NonZeroU32;

impl Doings {
    /// Find what is done with the variables that are followed.
    pub fn of(edit: &Editor<'_>, followed: &Followed) -> Self {
        let mut found = Self {
            all: Vec::with_capacity(edit.uses.places().len()),
            last: vec![None; edit.tree.expr_count()],
        };
        for place in edit.uses.places() {
            if let Some(does) = done_at(edit, followed, *place) {
                found.add(edit, *place, does);
            }
        }
        found
    }

    /// The last thing that an expression does.
    pub fn last_of(&self, expr: ExprId) -> Option<At> {
        self.last[expr.index()]
    }

    /// What one of the things is, and the one before it.
    pub fn at(&self, at: Option<At>) -> Option<(Does, Option<At>)> {
        self.all.get(at?.get() as usize - 1).copied()
    }

    /// Put what a part of an expression does at the end of its list. Where
    /// that is the first thing done under an operator that decides, put the
    /// operator into the list that it is part of.
    fn add(&mut self, edit: &Editor<'_>, mut part: ExprId, does: Does) {
        while let Above::Expr(outer) = edit.uses.above(part)
            && !decides(edit.tree, outer)
        {
            part = outer;
        }
        self.push(part, does);
        // The parts of `a && b && c` are parts of one test.
        while let Above::Expr(outer) = edit.uses.above(part)
            && decides(edit.tree, outer)
        {
            if self.last_of(outer).is_some() {
                return;
            }
            self.push(outer, Does::Decides(outer));
            part = outer;
        }
        if let Above::Expr(outer) = edit.uses.above(part) {
            self.add(edit, outer, Does::Decides(part));
        }
    }

    fn push(&mut self, list: ExprId, does: Does) {
        let last = &mut self.last[list.index()];
        self.all.push((does, *last));
        *last = At::new(self.all.len() as u32);
    }
}

/// What is done with a variable at one of the places it stands. None where it
/// is not followed.
fn done_at(edit: &Editor<'_>, followed: &Followed, place: ExprId) -> Option<Does> {
    let var = followed.number(edit.tree.var_of(place)?)?;
    let Above::Expr(user) = edit.uses.above(place) else {
        return None;
    };
    if !matches!(edit.tree[user].kind, ExprKind::Assign(None, ..)) {
        // What changes a variable by what it holds reads it too.
        return Some(Does::Reads(var));
    }
    let copied = edit.tree.copied(user);
    let copied = copied.and_then(|copied| followed.number(copied));
    Some(Does::Sets(Write { var, copied }))
}

/// Whether an operator decides which of its parts are worked out, or turns
/// round what one of those decides.
fn decides(tree: &Tree, expr: ExprId) -> bool {
    let turns = matches!(tree[expr].kind, ExprKind::Unary(Prefix::IsFalse, _));
    turns || tree.decides(expr)
}

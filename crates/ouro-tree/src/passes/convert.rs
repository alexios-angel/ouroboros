//! Writes a cast wherever C, by its own rules, would make another value of an
//! expression than the tree means, or would refuse it.
//!
//! An expression has the type its value is meant to have. Its text has the
//! type C gives it: what is narrower than an `int` is worked out as an `int`,
//! both sides of an operator are made one type, and a constant is no wider
//! than its digits need. Where the two types differ, the values may too:
//! `a + b` of two bytes goes past 255, and `x << 40` of an `int` loses its
//! top. Nor does C take a number for an address, or the address of one thing
//! for that of another.
//!
//! The pass goes over each expression from the inside outwards and keeps what
//! C makes of every part of it. The low bits of a sum are right whatever C
//! works it out as, so a sum that is only stored or masked needs no cast.
//!
//! | Module      | What it is                                               |
//! |-------------|----------------------------------------------------------|
//! | `casts`     | when an operand needs a cast, and how that is written    |
//! | `operators` | what C makes of operators                                |
//! | `range`     | how large a number can be                                |
//! | `calls`     | what C makes of calls, and what it takes for arguments   |

mod calls;
mod casts;
mod operators;
mod range;

use std::cell::OnceCell;

use crate::around::Around;
use crate::language::{Language, is_unset};
use crate::text::Text;
use crate::tree::{BlockId, Callee, Expr, ExprId, ExprKind, StmtId, StmtKind, Tree, VarId};
use crate::ty::{Ty, Type};
use operators::Operation;

/// Write the casts that a function needs. `entry` is where it starts, by which
/// it may call itself.
///
/// This goes last: the casts would hide what other passes look for.
pub fn c_convert(tree: &mut Tree, entry: u64, around: &dyn Around, language: Language) {
    let Some(body) = tree.body else {
        return;
    };
    // With room for some casts, so that it need not move for the first of them.
    let count = tree.expr_count();
    let mut given = Vec::with_capacity(count + count / 4);
    given.resize(count, Given::exactly(Ty::VOID));
    let mut pass = Convert {
        given,
        tree,
        entry,
        around,
        language,
        changed: OnceCell::new(),
    };
    pass.block(body);
}

/// What an `int` is without its name.
const INT: Ty = Ty::int(32, true);

/// What C makes of the text of an expression.
#[derive(Clone, Copy, Debug)]
struct Given {
    /// The type it has.
    ty: Ty,
    /// Whether its value is the one that the tree means, as that of an address
    /// always is. Where it is not, its low bits are: as many as the type has
    /// that the tree gives it.
    is_exact: bool,
}

impl Given {
    const fn exactly(ty: Ty) -> Self {
        let is_exact = true;
        Self { ty, is_exact }
    }
}

struct Convert<'a> {
    tree: &'a mut Tree,
    entry: u64,
    around: &'a dyn Around,
    language: Language,
    /// What C makes of each expression, by its number, once it was gone over.
    /// That of a place says nothing.
    given: Vec<Given>,
    /// Whether each variable is more than read, by its number.
    changed: OnceCell<Vec<bool>>,
}

/// Statements.
impl Convert<'_> {
    fn block(&mut self, block: BlockId) {
        for at in 0..self.tree[block].len() {
            let stmt = self.tree[block][at];
            self.stmt(stmt);
        }
    }

    /// Go over all that is under a statement, and have each of its expressions
    /// be what the statement needs.
    fn stmt(&mut self, stmt: StmtId) {
        match self.tree[stmt].kind {
            StmtKind::Local(var) => self.start(var),
            StmtKind::Expr(value) => self.expr(value),
            StmtKind::Return(value) => {
                if let Some(value) = value {
                    self.expr(value);
                    self.fit(value, self.tree.gives);
                }
            }
            StmtKind::Jump(to) => {
                self.expr(to);
                let anywhere = self.anywhere();
                self.fit(to, anywhere);
            }
            StmtKind::Switch(by, ways) => {
                self.expr(by);
                self.exact(by);
                self.block(self.tree[ways].default);
                for at in 0..self.tree[ways].arms.len() {
                    self.block(self.tree[ways].arms[at].body);
                }
            }
            StmtKind::If(test, then, other) => {
                self.test(test);
                self.block(then);
                self.block(other);
            }
            StmtKind::While(..) | StmtKind::Do(..) | StmtKind::For { .. } => self.turns(stmt),
            StmtKind::Break
            | StmtKind::Continue
            | StmtKind::Goto(_)
            | StmtKind::Label(_)
            | StmtKind::Comment(_) => {}
        }
    }

    fn turns(&mut self, turns: StmtId) {
        match self.tree[turns].kind {
            StmtKind::While(test, body) | StmtKind::Do(body, test) => {
                self.test(test);
                self.block(body);
            }
            StmtKind::For {
                first,
                test,
                step,
                body,
            } => {
                if let Some(first) = first {
                    self.stmt(first);
                }
                if let Some(test) = test {
                    self.test(test);
                }
                if let Some(step) = step {
                    self.expr(step);
                }
                self.block(body);
            }
            _ => {}
        }
    }

    /// An expression that is asked whether it holds.
    fn test(&mut self, test: ExprId) {
        self.expr(test);
        self.asked(test);
    }

    /// Have what a variable starts as fit into it, and into each element of an
    /// array.
    fn start(&mut self, var: VarId) {
        let var = self.tree[var];
        let Some(first) = var.first else {
            return;
        };
        self.expr(first);
        let Type::Array(element, _) = self.tree.types.get(var.ty) else {
            return self.fit(first, var.ty);
        };
        if let ExprKind::List(values) = self.tree[first].kind {
            for at in 0..values.len() {
                self.fit(self.tree.listed(values)[at], element);
            }
        }
    }
}

/// Expressions.
impl Convert<'_> {
    /// Go over an expression.
    fn expr(&mut self, expr: ExprId) {
        self.given[expr.index()] = self.made(expr);
    }

    /// What C makes of an expression that was gone over.
    fn given(&self, expr: ExprId) -> Given {
        self.given[expr.index()]
    }

    /// What C makes of an expression. Whoever tells what it makes of one kind
    /// goes over the parts of that first.
    fn made(&mut self, expr: ExprId) -> Given {
        let Expr { kind, ty } = self.tree[expr];
        match kind {
            ExprKind::Const(_) | ExprKind::Wide(_) => self.constant(expr, false),
            ExprKind::Name(name) => self.name(name, ty),
            ExprKind::Read(place) => self.read(place, ty),
            ExprKind::Binary(op, one, other) => {
                let sides = [one, other];
                self.binary(Operation { op, sides, ty })
            }
            ExprKind::Unary(op, value) => self.unary(op, value, ty),
            ExprKind::Cast(value) => self.cast_of(value, ty),
            ExprKind::Implied(value) => self.implied(value, ty),
            ExprKind::Choose(test, one, other) => self.choose(test, [one, other], ty),
            _ => self.done(kind, ty),
        }
    }

    /// What C makes of a call, of what sets a place or gives where it is, and
    /// of a place itself.
    fn done(&mut self, kind: ExprKind, ty: Ty) -> Given {
        match kind {
            ExprKind::Function(address) => self.function(Callee::Function(address)),
            ExprKind::Intrinsic(name, values) => self.intrinsic(name, values, ty),
            ExprKind::Call(call) => self.call(call, ty),
            ExprKind::Assign(op, place, value) => self.assign(op, place, value),
            ExprKind::Address(place) => {
                self.found_by(place);
                let to = self.tree[place].ty;
                Given::exactly(self.tree.types.pointer(to))
            }
            ExprKind::Step { place, .. } => {
                self.found_by(place);
                self.unchanged(self.tree[place].ty)
            }
            _ => {
                self.place(kind, ty);
                self.unchanged(ty)
            }
        }
    }

    /// What C makes of a value that it takes for what it is.
    fn unchanged(&self, ty: Ty) -> Given {
        Given::exactly(self.tree.types.bare(ty))
    }

    /// Go over what a place is found by. Nobody asks what C makes of the place
    /// itself.
    fn found_by(&mut self, place: ExprId) {
        let Expr { kind, ty } = self.tree[place];
        self.place(kind, ty);
    }

    /// Have what a place of a type is found by be what it needs, and what a
    /// new structure or array starts as.
    fn place(&mut self, kind: ExprKind, ty: Ty) {
        match kind {
            ExprKind::Deref(address) => {
                self.expr(address);
                if ty != Ty::VOID {
                    self.reached(address, ty);
                }
            }
            ExprKind::Element(array, index) => {
                self.expr(array);
                self.reached(array, ty);
                self.expr(index);
                self.exact(index);
            }
            ExprKind::Member(inner, _) => self.found_by(inner),
            ExprKind::Compound(value) => {
                self.expr(value);
                self.fit(value, ty);
            }
            ExprKind::List(values) => {
                for at in 0..values.len() {
                    self.expr(self.tree.listed(values)[at]);
                }
            }
            _ => {}
        }
    }

    fn constant(&self, expr: ExprId, is_mask: bool) -> Given {
        let ty = self.tree[expr].ty;
        Given::exactly(if self.is_real(ty) {
            ty
        } else {
            self.tree.taken_for(expr, is_mask)
        })
    }

    /// A value that is known by its name. That of a macro is an `int`.
    fn name(&mut self, name: Text, ty: Ty) -> Given {
        if ty == Ty::CODE {
            return self.function(Callee::Named(name));
        }
        let text = self.tree.texts.get(name);
        if text.ends_with(')') {
            return Given::exactly(self.anywhere());
        }
        let is_macro = ty.whole().is_some() && !is_unset(text);
        Given::exactly(if is_macro { INT } else { ty })
    }

    /// What a place holds, as it is read.
    fn read(&mut self, place: ExprId, ty: Ty) -> Given {
        self.found_by(place);
        let Expr { kind, ty: held } = self.tree[place];
        if let ExprKind::Outside(name) = kind
            && self.tree.texts.get(name).ends_with(')')
        {
            // The block of the thread that runs: a function gives its address.
            return Given::exactly(self.anywhere());
        }
        let held = self.tree.types.bare(held);
        if let Type::Array(element, _) = self.tree.types.get(held) {
            return Given::exactly(self.tree.types.pointer(element));
        }
        let is_exact = held == self.tree.types.bare(ty) || self.is_address(held);
        Given { ty: held, is_exact }
    }
}

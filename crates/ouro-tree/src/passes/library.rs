//! Writes back the calls that the headers of a C library put in the place of
//! those a program made.
//!
//! When a program is optimised, glibc's headers make `atoi(s)`
//! `(int)strtol(s, NULL, 10)`. Under `_FORTIFY_SOURCE` they make
//! `printf(format, ...)` `__printf_chk(flag, format, ...)`, which checks what
//! printf does not.

use ouro_core::Opcode;
use ouro_library::printf;

use crate::around::Around;
use crate::editor::Editor;
use crate::tree::{CallId, Callee, ExprId, ExprKind, Intrinsic, Tree};
use crate::ty::Ty;
use crate::uses::Above;

/// Write back each such call, where the two do the same for every input.
///
/// This goes after [`narrow`](super::narrow), which gives a variable the width
/// its reads take of it.
pub fn c_library(tree: &mut Tree, around: &dyn Around) {
    if !tree.calls().iter().any(|call| {
        let name = call.callee.library(&tree.texts, around);
        matches!(name, Some("strtol" | "__printf_chk" | "sqrt" | "sqrtf"))
    }) {
        return;
    }
    let mut pass = Library(Editor::new(tree));
    for at in 0..pass.0.uses.exprs().len() {
        let expr = pass.0.uses.exprs()[at];
        let ExprKind::Call(call) = pass.0.tree[expr].kind else {
            continue;
        };
        let callee = pass.0.tree[call].callee;
        match callee.library(&pass.0.tree.texts, around) {
            Some("strtol") => pass.atoi(expr, call),
            Some("__printf_chk") => pass.printf(call),
            Some("sqrt") => pass.square_root(expr, call, 64),
            Some("sqrtf") => pass.square_root(expr, call, 32),
            _ => {}
        }
    }
}

struct Library<'t>(Editor<'t>);

impl Library<'_> {
    /// `strtol(s, 0, 10)` read as a number of 32 bits is `atoi(s)`: it has the
    /// same value, and `errno` is set the same way.
    fn atoi(&mut self, expr: ExprId, call: CallId) {
        let tree = &*self.0.tree;
        let &[text, end, base] = tree.listed(tree[call].arguments) else {
            return;
        };
        let is_decimal = (tree.number_of(end), tree.number_of(base)) == (Some(0), Some(10));
        if is_decimal && self.is_cut(expr) {
            self.call_instead(call, "atoi", &[text]);
            self.0.tree[expr].ty = Ty::INT;
        }
    }

    /// Whether what reads a number takes no more of it than its low 32 bits,
    /// and at least 8 of them: a cast to such a number, a cast to a wider one
    /// that is read so in turn, or a plain assignment to a place that holds
    /// one. A truth is no such number, as `(bool)x` asks whether all of `x` is
    /// 0.
    fn is_cut(&self, value: ExprId) -> bool {
        let Above::Expr(user) = self.0.uses.above(value) else {
            return false;
        };
        let bits = self.0.tree.whole_bits(user);
        match self.0.tree[user].kind {
            ExprKind::Cast(_) | ExprKind::Implied(_) if bits > 32 => self.is_cut(user),
            ExprKind::Cast(_) | ExprKind::Implied(_) | ExprKind::Assign(None, ..) => {
                (8..=32).contains(&bits)
            }
            _ => false,
        }
    }

    /// `__printf_chk(flag, format, ...)` is `printf(format, ...)` where it
    /// checks nothing in `format`, a string that the program holds.
    fn printf(&mut self, call: CallId) {
        let tree = &*self.0.tree;
        let [flag, given @ ..] = tree.listed(tree[call].arguments) else {
            return;
        };
        let format = given.first().map(|format| tree[*format].kind);
        let Some(ExprKind::String(format)) = format else {
            return;
        };
        if tree.number_of(*flag).is_some() && printf::is_unchecked(tree.texts.get(format)) {
            let given = given.to_vec();
            self.call_instead(call, "printf", &given);
        }
    }

    /// `sqrt(x)`, which a compiler calls beside the processor's own square
    /// root for `errno` alone, where `x < 0`. Both are written `sqrt(x)`, so
    /// both are the same operation here.
    fn square_root(&mut self, expr: ExprId, call: CallId, bits: u32) {
        let tree = &mut *self.0.tree;
        let given = tree[call].arguments;
        let is_real = |expr: &ExprId| tree[*expr].ty == Ty::real(bits);
        if given.len() == 1 && tree.listed(given).iter().chain([&expr]).all(is_real) {
            let root = Intrinsic::Computed(Opcode::FloatSqrt);
            tree[expr].kind = ExprKind::Intrinsic(root, given);
        }
    }

    /// Have a call call another function, with these.
    fn call_instead(&mut self, call: CallId, name: &str, given: &[ExprId]) {
        let tree = &mut *self.0.tree;
        tree[call].callee = Callee::Named(tree.texts.add(name));
        tree[call].arguments = tree.list(given);
    }
}

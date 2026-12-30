//! A function as the syntax tree of a language of C's family, and how a
//! function in SSA form is raised to it.
//!
//! What reads a program ends in this tree, and what writes C, C++ or another
//! such language starts from it, so the passes between are shared.
//!
//! | Module  | What it is                                                     |
//! |---------|----------------------------------------------------------------|
//! | `text`  | names, strings and comments, each kept once                    |
//! | `ty`    | types                                                          |
//! | `tree`  | variables, statements and expressions, in lists                |
//! | `walk`  | going through them                                             |
//! | `raise` | a function in SSA form made a tree                             |
//! | `shape` | its blocks and branches as loops, `if` and `switch`            |

#![forbid(unsafe_code)]

mod raise;
mod shape;
mod text;
mod tree;
mod ty;
mod walk;

pub use raise::{Around, Called, raise};
pub use shape::Unshaped;
pub use text::{Text, Texts};
pub use tree::{
    Arm, BlockId, Call, CallId, Callee, Expr, ExprId, ExprKind, Exprs, Intrinsic, Label, Operator,
    Prefix, Stmt, StmtId, StmtKind, Switch, SwitchId, Tree, Var, VarId, VarName,
};
pub use ty::{Ty, TyList, Type, Types};
pub use walk::Parts;

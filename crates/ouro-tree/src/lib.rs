//! A function as the syntax tree of a language of C's family, and how a
//! function in SSA form is raised to it.
//!
//! What reads a program ends in this tree, and what writes C, C++ or another
//! such language starts from it, so the passes between are shared.
//!
//! | Module      | What it is                                              |
//! |-------------|---------------------------------------------------------|
//! | `text`      | names, strings and comments, each kept once             |
//! | `ty`        | types                                                   |
//! | `tree`      | variables, statements and expressions, in lists         |
//! | `walk`      | going through them                                      |
//! | `uses`      | where each part stands, and where each variable is used |
//! | `exprs`     | what several passes ask of an expression                |
//! | `stmts`     | what several passes ask of a statement                  |
//! | `alike`     | parts that are written alike                            |
//! | `effects`   | which expressions may change places                     |
//! | `editor`    | a tree while a pass changes it                          |
//! | `inside`    | assignments taken into the test right after them        |
//! | `compound`  | `x = x + y` as `x += y`, and `x += 1` as `x++`          |
//! | `liveness`  | which variables are read later than one is set          |
//! | `digits`    | the digits a whole number is written in                 |
//! | `language`  | what C reads in the text of a number and an operator    |
//! | `prototype` | what a function takes and gives, apart from its tree    |
//! | `declared`  | what a function that is called takes and gives          |
//! | `structure` | what a structure of a program is                        |
//! | `layouts`   | what is in the structures that a tree names             |
//! | `around`    | what is asked of the program a function is part of      |
//! | `raise`     | a function in SSA form made a tree                      |
//! | `shape`     | its blocks and branches as loops, `if` and `switch`     |
//! | `passes`    | what makes a tree read better, one file for each pass   |

#![forbid(unsafe_code)]

mod alike;
mod around;
mod compound;
mod declared;
mod digits;
mod editor;
mod effects;
mod exprs;
mod inside;
mod language;
mod layouts;
mod liveness;
pub mod passes;
mod prototype;
mod raise;
mod shape;
#[cfg(test)]
mod small;
mod stmts;
mod structure;
mod text;
mod tree;
mod ty;
mod uses;
mod walk;

pub use around::Around;
pub use digits::Digits;
pub use editor::Editor;
pub use language::{Language, UNNAMED, is_unset};
pub use layouts::{Layout, Part};
pub use ouro_library::printf::Widths;
pub use prototype::Prototype;
pub use raise::{Called, raise};
pub use shape::Unshaped;
pub use structure::{Field, Kind, Structure, There};
pub use text::{Text, Texts};
pub use tree::{
    Arm, BlockId, Call, CallId, Callee, Expr, ExprId, ExprKind, Exprs, Intrinsic, Label, Operator,
    Prefix, Stmt, StmtId, StmtKind, Switch, SwitchId, Tree, Var, VarId, VarName,
};
pub use ty::{Ty, TyList, Type, Types};
pub use uses::{Above, Uses};
pub use walk::Parts;

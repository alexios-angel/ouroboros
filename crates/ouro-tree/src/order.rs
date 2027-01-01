//! In which order a function uses its variables.

use smallvec::SmallVec;

use crate::editor::Editor;
use crate::tree::{ExprId, VarId};

/// The order in which a function works out its expressions, as long as it is
/// not changed.
///
/// Which of two statements comes first is known once they are listed. Only
/// where both are of one statement a walk through that tells it.
#[derive(Default)]
pub(crate) struct Order {
    /// The number of each expression among those of its statement, from 1 on.
    /// 0 where nobody asked for one of that yet.
    at: Vec<u32>,
}

impl Order {
    /// Whether uses of a variable are in this order for sure, and none is gone.
    pub fn has(edit: &Editor<'_>, places: &[ExprId]) -> bool {
        let mut last = None;
        places.iter().all(|place| {
            let Some(turn) = edit.uses.turn_of(*place) else {
                return false;
            };
            let before = last.replace(turn);
            // What a statement sets it sets after all else.
            before < Some(turn) || before == Some(turn) && edit.set_alone(*place).is_some()
        })
    }

    /// Uses of a variable in this order, without those that are gone.
    pub fn sorted(&mut self, edit: &Editor<'_>, places: &[ExprId]) -> SmallVec<[ExprId; 4]> {
        let all = places.iter();
        let all = all.filter_map(|place| Some((edit.uses.turn_of(*place)?, *place)));
        let mut found: SmallVec<[(u32, ExprId); 8]> = all.collect();
        found.sort_by_key(|(turn, _)| *turn);
        for same in found.chunk_by_mut(|one, two| one.0 == two.0) {
            if same.len() > 1 {
                self.number(edit, same[0].1);
                same.sort_by_key(|(_, place)| self.at[place.index()]);
            }
        }
        found.into_iter().map(|(_, place)| place).collect()
    }

    /// Put variables in the order in which the function first uses them, where
    /// the uses of each are in order. Those that it does not use stay in theirs,
    /// after the others.
    pub fn sort_vars(&mut self, edit: &Editor<'_>, vars: &mut [VarId]) {
        let first = |var: &VarId| {
            let first = edit.uses.of_var(*var).first();
            let turn = first.and_then(|first| edit.uses.turn_of(*first));
            (turn.unwrap_or(u32::MAX), *var)
        };
        let mut found: Vec<_> = vars.iter().map(first).collect();
        found.sort_by_key(|(turn, _)| *turn);
        for same in found.chunk_by_mut(|one, two| one.0 == two.0) {
            if same.len() > 1 && same[0].0 != u32::MAX {
                same.sort_by_cached_key(|(_, var)| self.number(edit, edit.uses.of_var(*var)[0]));
            }
        }
        for (var, (_, sorted)) in vars.iter_mut().zip(found) {
            *var = sorted;
        }
    }

    /// The number of an expression among all that its statement works out.
    fn number(&mut self, edit: &Editor<'_>, part: ExprId) -> u32 {
        self.at.resize(edit.tree.expr_count(), 0);
        if self.at[part.index()] == 0 {
            self.number_all(edit, part);
        }
        self.at[part.index()]
    }

    /// Number all that the statement works out of which an expression is a part.
    fn number_all(&mut self, edit: &Editor<'_>, part: ExprId) {
        let stmt = edit.uses.stmt_of(part);
        let exprs = stmt.map(|stmt| edit.tree.exprs_of(stmt));
        let mut last = 0;
        for expr in exprs.into_iter().flatten() {
            edit.tree.each_under(expr, &mut |part| {
                last += 1;
                self.at[part.index()] = last;
            });
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::small::Small;
    use crate::tree::{ExprKind, Operator, StmtKind, Tree};
    use crate::uses::Uses;
    use StmtKind::{Do, Expr, For, If, While};

    /// A function of these three, of which the last was made first.
    fn with_loops() -> Small {
        let mut small = Small::new(4);
        let last = branch(&mut small);
        let (next, first) = (counted(&mut small), turned(&mut small));
        small.run([first, next, last]);
        small
    }

    /// `do { a + (b + a); } while (a);`
    fn turned(small: &mut Small) -> StmtKind {
        let [right, b, left] = [0, 1, 0].map(|var| small.read(var));
        let sum = small.binary(Operator::Add, b, right);
        let sum = Expr(small.binary(Operator::Add, left, sum));
        Do(small.block([sum]), small.read(0))
    }

    /// `for (b; a; a) { b; }`
    fn counted(small: &mut Small) -> StmtKind {
        let (held, begun) = (Expr(small.read(1)), Expr(small.read(1)));
        For {
            first: Some(small.tree.stmt(begun)),
            test: Some(small.read(0)),
            step: Some(small.read(0)),
            body: small.block([held]),
        }
    }

    /// `if (c) {} else { while (b) { a = c; } }`
    fn branch(small: &mut Small) -> StmtKind {
        let set = Expr(small.set(0, 2));
        let inner = small.block([set]);
        let inner = While(small.read(1), inner);
        let (then, other) = (small.block([]), small.block([inner]));
        If(small.read(2), then, other)
    }

    /// The uses of a variable in the order of a walk.
    fn walked(tree: &Tree, var: VarId) -> Vec<ExprId> {
        let all = tree.all_exprs().into_iter();
        let uses = all.filter(|expr| tree[*expr].kind == ExprKind::Var(var));
        uses.collect()
    }

    #[test]
    fn uses_are_in_the_order_of_a_walk() {
        let Small { mut tree, vars } = with_loops();
        let mut edit = Editor::new(&mut tree);
        for var in &vars {
            let from_last = edit.uses.of_var(*var).iter().rev();
            let from_last = from_last.copied().collect();
            edit.uses.set_uses(*var, from_last);
        }
        edit.sort_uses();
        let counts = vars.iter().map(|var| {
            let sorted = edit.uses.of_var(*var);
            assert_eq!(sorted, walked(edit.tree, *var));
            sorted.len()
        });
        assert_eq!(counts.collect::<Vec<_>>(), [6, 4, 2, 0]);
    }

    #[test]
    fn lists_are_in_order_again_once_two_variables_are_one() {
        // `2 = 0; 1 = 0; 0; 2;`, where 2 becomes 0, and `1 = 0` goes.
        let mut small = Small::new(3);
        let gone = small.set(1, 0);
        let line = [small.set(2, 0), gone, small.read(0), small.read(2)];
        small.run(line.map(Expr));
        let mut edit = Editor::new(&mut small.tree);
        edit.rename(small.vars[2], small.vars[0]);
        let gone = edit.uses.stmt_of(gone).unwrap();
        edit.take_out(&[gone]);
        edit.uses.list_again(edit.tree);
        let found = Uses::of(edit.tree);
        assert_eq!(edit.uses.stmts(), found.stmts());
        assert_eq!(edit.uses.declared(), found.declared());
        edit.sort_uses();
        let counts = small.vars.iter().map(|var| {
            let sorted = edit.uses.of_var(*var);
            assert_eq!(sorted, walked(edit.tree, *var));
            sorted.len()
        });
        assert_eq!(counts.collect::<Vec<_>>(), [4, 0, 0]);
    }

    #[test]
    fn variables_go_by_their_first_use() {
        let Small { mut tree, mut vars } = with_loops();
        let edit = Editor::new(&mut tree);
        let [a, b, c, unused] = vars[..] else {
            panic!("it has four variables");
        };
        vars.rotate_left(1);
        Order::default().sort_vars(&edit, &mut vars);
        assert_eq!(vars, [a, b, c, unused]);
    }
}

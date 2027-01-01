//! The making of a tree, a part at a time.

use super::{
    Arm, BlockId, Call, CallId, Callee, Expr, ExprId, ExprKind, Exprs, Intrinsic, Label, Operator,
    Prefix, Stmt, StmtId, StmtKind, Switch, SwitchId, Tree, Var, VarId, VarName,
};
use crate::ty::{Ty, Type};
use ouro_core::number::Number;

impl Tree {
    /// Make it empty, and keep the room it has for the next function.
    pub fn clear(&mut self) {
        self.exprs.clear();
        self.lists.clear();
        self.wide.clear();
        self.calls.clear();
        self.stmts.clear();
        self.blocks_used = 0;
        self.switches.clear();
        self.vars.clear();
        self.labels = 0;
        self.types.clear();
        self.layouts.clear();
        self.texts.clear();
        self.gives = Ty::VOID;
        self.params.clear();
        self.takes_more = false;
        self.body = None;
        self.called.clear();
        self.changes.blocks += 1;
    }

    /// An expression.
    pub fn expr(&mut self, kind: ExprKind, ty: Ty) -> ExprId {
        self.exprs.push(Expr { kind, ty });
        ExprId::new(self.exprs.len() - 1)
    }

    /// Say the same of the parts of an expression in another way. They stand
    /// where they did, so this does not count as a change.
    pub(crate) fn reword(&mut self, expr: ExprId, said: Expr) {
        self.exprs[expr.index()] = said;
    }

    /// Some expressions as a list.
    pub fn list(&mut self, held: &[ExprId]) -> Exprs {
        let start = self.lists.len() as u32;
        self.lists.extend_from_slice(held);
        let count = held.len() as u32;
        Exprs { start, count }
    }

    /// The expressions of a list.
    #[must_use]
    pub fn listed(&self, list: Exprs) -> &[ExprId] {
        &self.lists[list.start as usize..][..list.len()]
    }

    /// A number of a type, by its bits.
    pub fn constant(&mut self, number: Number, ty: Ty) -> ExprId {
        let kind = if let Ok(small) = u64::try_from(number) {
            ExprKind::Const(small)
        } else {
            self.wide.push(number);
            ExprKind::Wide(self.wide.len() as u32 - 1)
        };
        self.expr(kind, ty)
    }

    /// A small number of a type without a sign.
    pub fn number(&mut self, number: u64, ty: Ty) -> ExprId {
        self.expr(ExprKind::Const(number), ty)
    }

    /// What a place holds.
    pub fn read(&mut self, place: ExprId) -> ExprId {
        let held = self[place].ty;
        let ty = match self.types.get(held) {
            Type::Array(element, _) => self.types.pointer(element),
            _ => held,
        };
        self.expr(ExprKind::Read(place), ty)
    }

    /// Where a place is.
    pub fn address(&mut self, place: ExprId) -> ExprId {
        let ty = self.types.pointer(self[place].ty);
        self.expr(ExprKind::Address(place), ty)
    }

    /// The place an address is that of.
    pub fn deref(&mut self, address: ExprId) -> ExprId {
        let ty = self.types.pointee(self[address].ty).unwrap_or(Ty::VOID);
        self.expr(ExprKind::Deref(address), ty)
    }

    /// A value as another type.
    pub fn cast(&mut self, ty: Ty, value: ExprId) -> ExprId {
        self.expr(ExprKind::Cast(value), ty)
    }

    /// Two values and an operator between them, giving a value of a type.
    pub fn binary(&mut self, op: Operator, left: ExprId, right: ExprId, ty: Ty) -> ExprId {
        self.expr(ExprKind::Binary(op, left, right), ty)
    }

    /// An operator and the value after it.
    pub fn unary(&mut self, op: Prefix, value: ExprId) -> ExprId {
        let ty = if op == Prefix::IsFalse {
            Ty::BOOL
        } else {
            self[value].ty
        };
        self.expr(ExprKind::Unary(op, value), ty)
    }

    /// A place set to a value.
    pub fn assign(&mut self, place: ExprId, value: ExprId) -> ExprId {
        let ty = self[place].ty;
        self.expr(ExprKind::Assign(None, place, value), ty)
    }

    /// A call written by a name that C has no operator for.
    pub fn intrinsic(&mut self, name: Intrinsic, given: &[ExprId], ty: Ty) -> ExprId {
        let given = self.list(given);
        self.expr(ExprKind::Intrinsic(name, given), ty)
    }

    /// A call that gives a value of a type.
    pub fn call(&mut self, callee: Callee, arguments: &[ExprId], pure: bool, ty: Ty) -> ExprId {
        let arguments = self.list(arguments);
        self.calls.push(Call {
            callee,
            arguments,
            pure,
        });
        let call = CallId::new(self.calls.len() - 1);
        self.expr(ExprKind::Call(call), ty)
    }

    /// A variable as a place.
    pub fn var(&mut self, var: VarId) -> ExprId {
        let ty = self[var].ty;
        self.expr(ExprKind::Var(var), ty)
    }

    /// What a variable holds.
    pub fn read_var(&mut self, var: VarId) -> ExprId {
        let place = self.var(var);
        self.read(place)
    }

    /// A new variable. It is part of the function once something declares it.
    pub fn declare(&mut self, name: VarName, ty: Ty) -> VarId {
        self.vars.push(Var {
            name,
            ty,
            first: None,
            constant: false,
        });
        VarId::new(self.vars.len() - 1)
    }

    /// A statement, in no block yet.
    pub fn stmt(&mut self, kind: StmtKind) -> StmtId {
        self.stmts.push(Stmt { kind });
        StmtId::new(self.stmts.len() - 1)
    }

    /// An empty block.
    pub fn block(&mut self) -> BlockId {
        match self.blocks.get_mut(self.blocks_used) {
            Some(left) => left.clear(),
            None => self.blocks.push(Vec::new()),
        }
        self.blocks_used += 1;
        BlockId::new(self.blocks_used - 1)
    }

    /// The ways on of a `switch`.
    pub fn switch(&mut self, arms: Vec<Arm>, default: BlockId) -> SwitchId {
        self.switches.push(Switch { arms, default });
        SwitchId::new(self.switches.len() - 1)
    }

    /// A label no other statement has.
    pub fn new_label(&mut self) -> Label {
        self.labels += 1;
        Label(self.labels)
    }
}

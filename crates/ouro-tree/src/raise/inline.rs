//! Which values are written where they are read.
//!
//! A value read once is, and so are leaves (constants, inputs, objects of the
//! frame, named things) and what only says how a truth is read. A value read
//! more than once, a call, or a load whose reading cannot be moved past a
//! store or a call, gets a variable of its own.

use ouro_core::Opcode;
use ouro_ir::kinds::{High, Kind, Pcode, Upstream};
use ouro_ir::{Function, OpId, ValueId};

/// Whether an operation calls something.
pub(super) const fn is_call(kind: &Kind) -> bool {
    matches!(
        kind,
        Kind::Pcode(Pcode::Call { .. } | Pcode::CallInd { .. } | Pcode::CallOther { .. })
            | Kind::High(High::Call { .. })
    )
}

/// Whether an operation does more than work something out.
pub(super) const fn is_statement(kind: &Kind) -> bool {
    match kind {
        Kind::Compute(_) => false,
        Kind::Pcode(held) => !matches!(
            held,
            Pcode::Const { .. }
                | Pcode::Bool
                | Pcode::Load
                | Pcode::Read { .. }
                | Pcode::Input { .. }
                | Pcode::Undef
        ),
        Kind::High(held) => matches!(held, High::Call { .. }),
        Kind::Upstream(held) => matches!(held, Upstream::Return),
        Kind::Cf(_) | Kind::Scf(_) | Kind::Open(_) | Kind::Foreign(_) => true,
    }
}

/// Whether an operation gives a value that nothing set.
pub(super) const fn gives_nothing(kind: &Kind) -> bool {
    matches!(
        kind,
        Kind::Pcode(Pcode::Undef) | Kind::Upstream(Upstream::Poison)
    )
}

/// Whether an operation only says how a truth is to be read.
pub(super) const fn is_transparent(kind: &Kind) -> bool {
    matches!(
        kind,
        Kind::Pcode(Pcode::Bool)
            | Kind::Upstream(Upstream::TruncI | Upstream::XOrI | Upstream::IndexCast)
    )
}

/// Whether an operation reads nothing and costs nothing to write again.
const fn is_leaf(kind: &Kind) -> bool {
    matches!(
        kind,
        Kind::Pcode(Pcode::Const { .. } | Pcode::Undef | Pcode::Input { .. })
            | Kind::Upstream(Upstream::Constant { .. } | Upstream::Poison)
            | Kind::High(High::Var { .. } | High::Symbol { .. } | High::Named { .. })
    )
}

/// How many values are written one inside another at most. What walks over a
/// tree calls itself for each, and a program may have 400,000.
const DEEPEST: u16 = 1_000;

/// The values that are written where they are read.
pub(super) struct InPlace<'a> {
    function: &'a Function,
    /// How deep each of them lies in its statement, by its number. 0 for what
    /// is none.
    depths: Vec<u16>,
    /// How many operations from each one on may change memory. Two of one block
    /// have the same count where none lies between them.
    changes: Vec<u32>,
    /// That count for all that were seen.
    change_count: u32,
}

impl<'a> InPlace<'a> {
    pub(super) fn new(function: &'a Function) -> Self {
        Self {
            function,
            depths: vec![0; function.value_count()],
            changes: vec![0; function.op_count()],
            change_count: 0,
        }
    }

    /// Choose for an operation, which was done for all that come after it. Says
    /// whether it is written as a statement of its own.
    pub(super) fn choose(&mut self, op: OpId) -> bool {
        let held = &self.function[op];
        let kind = held.kind();
        let changes = matches!(kind, Kind::Pcode(Pcode::Store)) || is_call(kind);
        self.change_count += u32::from(changes);
        self.changes[op.index()] = self.change_count;
        if !is_statement(kind) && held.makes() > 0 && self.fits(op) {
            self.depths[self.function.result(op).index()] = self.depth_of(op);
        }
        self.stands(op)
    }

    pub(super) fn has(&self, value: ValueId) -> bool {
        self.depths[value.index()] > 0
    }

    /// How deep what an operation works out lies where it is written in place,
    /// or 0 where that is too deep.
    fn depth_of(&self, op: OpId) -> u16 {
        let kind = self.function[op].kind();
        if is_leaf(kind) {
            return 1;
        }
        let users = self.function.readers(self.function.result(op));
        let makes = users.filter_map(|user| self.function.results(user.op).next());
        let above = makes.map(|made| self.depths[made.index()]).max();
        let depth = above.unwrap_or(0).saturating_add(1);
        if depth > DEEPEST && !is_transparent(kind) {
            0
        } else {
            depth
        }
    }

    /// Whether an operation is written as a statement of its own.
    pub(super) fn stands(&self, op: OpId) -> bool {
        let mut results = self.function.results(op);
        is_statement(self.function[op].kind())
            || results.any(|value| self.function.is_read(value) && !self.has(value))
    }

    /// Whether what an operation works out is written where it is read.
    fn fits(&self, op: OpId) -> bool {
        let kind = self.function[op].kind();
        if is_leaf(kind) || is_transparent(kind) {
            return true;
        }
        let value = self.function.result(op);
        let once = self.readings(value) == 1;
        if matches!(kind, Kind::Pcode(Pcode::Load)) {
            once && self.is_movable(op)
        } else {
            once || self.is_cheap(value)
        }
    }

    /// Whether writing a value out again wherever it is read costs nothing.
    fn is_cheap(&self, value: ValueId) -> bool {
        let function = self.function;
        let Some(op) = function.maker(value) else {
            return true;
        };
        let held = &function[op];
        if is_leaf(held.kind()) {
            return true;
        }
        let inner = |at: usize| held.operands()[at];
        match held.kind() {
            Kind::Pcode(Pcode::Bool) | Kind::Upstream(Upstream::TruncI | Upstream::IndexCast) => {
                self.is_cheap(inner(0))
            }
            // An address inside an object of the frame.
            Kind::Compute(Opcode::IntAdd) => {
                let base = function.maker(inner(0));
                base.is_some_and(|op| matches!(function[op].kind(), Kind::High(High::Var { .. })))
                    && function.constant(inner(1)).is_some()
            }
            Kind::Compute(Opcode::IntZExt | Opcode::IntSExt | Opcode::SubPiece | Opcode::Copy) => {
                match function.maker(inner(0)) {
                    None => true,
                    Some(op) => is_leaf(function[op].kind()) || !self.has(inner(0)),
                }
            }
            _ => false,
        }
    }

    /// Whether a load can be read where its value is used: nothing between
    /// may change memory.
    fn is_movable(&self, load: OpId) -> bool {
        let function = self.function;
        let mut value = function.result(load);
        loop {
            let mut users = function.readers(value);
            let (Some(user), None) = (users.next(), users.next()) else {
                return false;
            };
            let held = &function[user.op];
            if is_statement(held.kind()) || !self.has(function.result(user.op)) {
                return held.block() == function[load].block()
                    && self.changes[user.op.index()] == self.changes[load.index()];
            }
            value = function.result(user.op);
        }
    }

    /// How many times a value would be written out if it were written in place,
    /// counted no further than to two.
    fn readings(&self, value: ValueId) -> usize {
        let mut count = 0;
        for user in self.function.readers(value) {
            count += if is_transparent(self.function[user.op].kind()) {
                self.readings(self.function.result(user.op))
            } else {
                1
            };
            if count > 1 {
                break;
            }
        }
        count
    }
}

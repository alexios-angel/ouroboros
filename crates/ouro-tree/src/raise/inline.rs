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

/// The values that are written where they are read, by their numbers.
pub(super) struct InPlace(Vec<bool>);

impl InPlace {
    /// Choose them, the last operation first.
    pub(super) fn of(function: &Function, ops: &[OpId]) -> Self {
        let mut chosen = Self(vec![false; function.value_count()]);
        let changes = changes_before(function, ops);
        for op in ops.iter().rev() {
            let held = &function[*op];
            if !is_statement(held.kind())
                && held.makes() > 0
                && chosen.fits(function, *op, &changes)
            {
                chosen.0[function.result(*op).index()] = true;
            }
        }
        chosen
    }

    pub(super) fn has(&self, value: ValueId) -> bool {
        self.0[value.index()]
    }

    /// Whether what an operation works out is written where it is read.
    fn fits(&self, function: &Function, op: OpId, changes: &[u32]) -> bool {
        let kind = function[op].kind();
        if is_leaf(kind) || is_transparent(kind) {
            return true;
        }
        let value = function.result(op);
        let once = readings(function, value) == 1;
        if matches!(kind, Kind::Pcode(Pcode::Load)) {
            once && self.is_movable(function, op, changes)
        } else {
            once || self.is_cheap(function, value)
        }
    }

    /// Whether writing a value out again wherever it is read costs nothing.
    fn is_cheap(&self, function: &Function, value: ValueId) -> bool {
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
                self.is_cheap(function, inner(0))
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
    fn is_movable(&self, function: &Function, load: OpId, changes: &[u32]) -> bool {
        let mut value = function.result(load);
        loop {
            let mut users = function.readers(value);
            let (Some(user), None) = (users.next(), users.next()) else {
                return false;
            };
            let held = &function[user.op];
            if is_statement(held.kind()) || !self.has(function.result(user.op)) {
                return held.block() == function[load].block()
                    && changes[user.op.index()] == changes[load.index()];
            }
            value = function.result(user.op);
        }
    }
}

/// How many operations before each one, all through the function, may change
/// memory. Two of one block have the same count where none lies between them.
fn changes_before(function: &Function, ops: &[OpId]) -> Vec<u32> {
    let mut found = vec![0; function.op_count()];
    let mut count = 0;
    for op in ops {
        found[op.index()] = count;
        let kind = function[*op].kind();
        count += u32::from(matches!(kind, Kind::Pcode(Pcode::Store)) || is_call(kind));
    }
    found
}

/// How many times a value would be written out if it were written in place.
fn readings(function: &Function, value: ValueId) -> usize {
    let users = function.readers(value);
    users
        .map(|user| match function[user.op].kind() {
            kind if is_transparent(kind) => readings(function, function.result(user.op)),
            _ => 1,
        })
        .sum()
}

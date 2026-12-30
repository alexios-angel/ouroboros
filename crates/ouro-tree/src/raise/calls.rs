//! Calls.

use ouro_core::{Number, Opcode};
use ouro_ir::kinds::{High, Kind, Pcode, Upstream};
use ouro_ir::{Function, OpId, ValueId};

use super::inline::is_transparent;
use super::{Called, Raiser};
use crate::shape::Unshaped;
use crate::tree::{Callee, ExprId, ExprKind, StmtKind};
use crate::ty::Ty;

/// The one that C hands the value it expects by its address, for what it
/// found to be written there.
const EXCHANGES: &str = "atomic_compare_exchange_strong";

/// What a call hands over, the address it calls left out.
pub(super) fn given(function: &Function, op: OpId) -> &[ValueId] {
    let held = &function[op];
    match held.kind() {
        Kind::Pcode(Pcode::CallInd { .. }) => &held.operands()[1..],
        _ => held.operands(),
    }
}

/// Which values a call hands over as floating-point numbers, and whether it
/// gives one.
pub(super) fn reals_of(kind: &Kind) -> (&[u32], bool) {
    match kind {
        Kind::Pcode(
            Pcode::Call {
                reals,
                returns_real,
                ..
            }
            | Pcode::CallInd {
                reals,
                returns_real,
                ..
            },
        )
        | Kind::High(High::Call {
            reals,
            returns_real,
            ..
        }) => (reals.as_deref().unwrap_or_default(), *returns_real),
        _ => (&[], false),
    }
}

impl Raiser<'_> {
    /// Write a call as a statement, and put what it gives into its variable.
    pub(super) fn called(&mut self, op: OpId) -> Result<(), Unshaped> {
        let results = self.function.results(op);
        let mut used = results.filter(|value| self.function.is_read(*value));
        let Some(first) = used.next() else {
            let call = self.call(op)?;
            self.emit(StmtKind::Expr(call));
            return Ok(());
        };
        let var = self.variable(first);
        let made = self.call(op)?;
        let made = self.fitted(made, self.tree[var].ty);
        self.set(var, made);
        for extra in used {
            let made = self.undefined(self.bits(extra));
            let var = self.variable(extra);
            self.set(var, made);
        }
        Ok(())
    }

    /// A call as an expression.
    pub(super) fn call(&mut self, op: OpId) -> Result<ExprId, Unshaped> {
        let (callee, known) = self.callee(op)?;
        let mut arguments = self.arguments(op)?;
        if matches!(callee, Callee::Named(name) if self.tree.texts.get(name) == EXCHANGES) {
            self.place_expected(op, &mut arguments);
        }
        let is_real = self.signs.gives_real(self.function, &self.in_place, op);
        let ty = match self.function.results(op).next() {
            None => Ty::VOID,
            Some(value) if is_real => Ty::real(self.bits(value)),
            Some(value) => Ty::int(self.bits(value), known.gives_signed),
        };
        Ok(self.tree.call(callee, &arguments, known.pure, ty))
    }

    /// What a call calls, and what is known of that.
    fn callee(&mut self, op: OpId) -> Result<(Callee, Called), Unshaped> {
        let held = &self.function[op];
        let callee = match held.kind() {
            Kind::Pcode(Pcode::Call { target, .. }) => {
                return Ok((Callee::Function(*target), self.around.called(*target)));
            }
            Kind::High(High::Call { callee: name, .. })
            | Kind::Pcode(Pcode::CallOther { userop: name }) => {
                Callee::Named(self.tree.texts.add(name))
            }
            Kind::Pcode(Pcode::CallInd { .. }) => {
                let target = self.value(held.operands()[0])?;
                Callee::Value(self.tree.cast(Ty::CODE, target))
            }
            kind => return Err(Unshaped::of(kind)),
        };
        Ok((callee, Called::default()))
    }

    /// Have an exchange find the value it expects in a place of its own,
    /// where C lets it write what it found instead.
    fn place_expected(&mut self, op: OpId, arguments: &mut [ExprId]) {
        if let [_, expected, ..] = arguments {
            let ty = Ty::unsigned(self.bits(given(self.function, op)[1]));
            let place = self.tree.expr(ExprKind::Compound(*expected), ty);
            *expected = self.tree.address(place);
        }
    }

    /// What there is to say of each side of a test on what `fork` gave: the
    /// same code runs in two processes, and the test tells them apart.
    pub(super) fn sides_of_fork(&self, asked: ValueId) -> Option<[&'static str; 2]> {
        let function = self.function;
        let is_zero = |value: ValueId| function.constant(value) == Some(Number::ZERO);
        let mut op = function.maker(asked)?;
        let mut turned = false;
        while is_transparent(function[op].kind()) {
            turned ^= *function[op].kind() == Upstream::XOrI;
            op = function.maker(function[op].operands()[0])?;
        }
        let equal = match function[op].kind() {
            Kind::Compute(Opcode::IntEqual) => true,
            Kind::Compute(Opcode::IntNotEqual) => false,
            _ => return None,
        };
        let mut tested = match function[op].operands()[..] {
            [tested, zero] | [zero, tested] if is_zero(zero) => tested,
            _ => return None,
        };
        loop {
            let op = function.maker(tested)?;
            match function[op].kind() {
                Kind::Compute(Opcode::SubPiece | Opcode::IntZExt | Opcode::IntSExt) => {
                    tested = function[op].operands()[0];
                }
                Kind::High(High::Call { callee, .. }) if self.around.forks(callee) => break,
                _ => return None,
            }
        }
        let [child, parent] = ["in the child process", "in the parent process"];
        Some(if equal == turned {
            [parent, child]
        } else {
            [child, parent]
        })
    }

    fn arguments(&mut self, op: OpId) -> Result<Vec<ExprId>, Unshaped> {
        let (reals, _) = reals_of(self.function[op].kind());
        let given = given(self.function, op).iter().enumerate();
        given
            .map(|(index, value)| {
                if reals.contains(&(index as u32)) {
                    self.real(*value)
                } else {
                    self.value(*value)
                }
            })
            .collect()
    }
}

//! A function in SSA form raised to the tree.
//!
//! Three things are settled first: which values are written where they are
//! read ([`inline`]), and which variables are signed or hold floating-point
//! numbers ([`signs`]). Every other value lives in a variable of its own.
//! Then each operation is written as a statement, and what it reads as
//! expressions ([`values`], [`memory`], [`calls`]). How the blocks follow one
//! another is for [`crate::shape`] to say.

mod calls;
mod inline;
mod memory;
mod same;
mod signs;
mod values;

use ouro_ir as ir;
use ouro_ir::kinds::{Cf, Kind, Pcode};
use ouro_ir::{Function, OpId, Place, Signature, ValueId};
use rustc_hash::FxHashMap;

use crate::around::Around;
use crate::shape::Unshaped;
use crate::tree::{BlockId, ExprId, ExprKind, StmtKind, Tree, VarId, VarName};
use crate::ty::Ty;
use inline::InPlace;
use signs::Signs;

/// What is known of what a call calls.
#[derive(Clone, Copy, PartialEq, Eq, Default, Debug)]
pub struct Called {
    /// Whether what it gives is a signed number.
    pub gives_signed: bool,
    /// Whether it changes nothing its caller could see but what it gives.
    pub pure: bool,
    /// Whether it never comes back to its caller.
    pub never_returns: bool,
}

/// Raises one function. It has what all parts of the work need.
pub(crate) struct Raiser<'a> {
    pub function: &'a Function,
    pub tree: &'a mut Tree,
    around: &'a dyn Around,
    signature: &'a Signature,
    in_place: InPlace,
    signs: Signs,
    /// The variable of each value that has one, by the value's number.
    pub places: Vec<Option<VarId>>,
    /// How many bits of each parameter are read at most. None for one that is
    /// not read.
    widest: Vec<Option<u32>>,
    /// The variables that are objects of the stack frame, by their offsets.
    frame: FxHashMap<i64, VarId>,
    /// The variables that were made, in their order.
    declared: Vec<VarId>,
    locals: u32,
    /// The values that were given a variable, in that order.
    placed: Vec<ValueId>,
    /// The block that is all there is of the function, where one is.
    only: Option<ir::BlockId>,
    /// Where statements go now.
    pub block: BlockId,
    /// Whether blocks may set what comes after a test before it, to ask that
    /// once for all of them.
    pub may_hand_first: bool,
}

/// Raise a function to `tree`, which has to be empty.
///
/// # Errors
///
/// [`Unshaped`], where it has something in it that is not raised here. The
/// tree is of no use then.
pub fn raise(
    function: &Function,
    signature: &Signature,
    around: &dyn Around,
    tree: &mut Tree,
) -> Result<(), Unshaped> {
    let ops = function.ops_in_order();
    let written = |tree: &mut Tree, may_hand_first| {
        let mut raiser = Raiser::new(function, signature, around, tree, &ops);
        raiser.may_hand_first = may_hand_first;
        raiser.make_parameters(&ops);
        let (statements, hands_first) = crate::shape::statements(&mut raiser)?;
        let gives = raiser.gives(&ops);
        raiser.finish(statements, gives);
        Ok(hands_first)
    };
    if written(tree, true)? {
        // That saves jumps in most functions, but it makes some where other
        // ways go past such a test.
        let mut plain = Tree::default();
        written(&mut plain, false)?;
        if plain.length() <= tree.length() {
            *tree = plain;
        }
    }
    Ok(())
}

impl<'a> Raiser<'a> {
    fn new(
        function: &'a Function,
        signature: &'a Signature,
        around: &'a dyn Around,
        tree: &'a mut Tree,
        ops: &[OpId],
    ) -> Self {
        let in_place = InPlace::of(function, ops);
        let signs = Signs::of(function, ops, signature);
        let mut blocks = function.blocks_in_order();
        let only = blocks.next().filter(|_| blocks.next().is_none());
        let block = tree.block();
        Self {
            function,
            tree,
            around,
            signature,
            in_place,
            signs,
            places: vec![None; function.value_count()],
            widest: vec![None; signature.registers.len()],
            frame: FxHashMap::default(),
            declared: Vec::new(),
            locals: 0,
            placed: Vec::new(),
            only,
            block,
            may_hand_first: true,
        }
    }

    /// How many bits a value has. An index, which has no width of its own, is
    /// as wide as an address.
    pub(super) fn bits(&self, value: ValueId) -> u32 {
        self.function.bits_of(value).unwrap_or(64)
    }

    /// Which parameter a value from outside the function is part of.
    fn parameter_of(&self, held: Place) -> Option<usize> {
        let end = |place: Place| u128::from(place.offset) + u128::from(place.size);
        self.signature.registers.iter().position(|register| {
            held.space == register.space
                && register.offset <= held.offset
                && end(held) <= end(*register)
        })
    }

    /// A variable for each parameter, as wide as it is read at its widest.
    fn make_parameters(&mut self, ops: &[OpId]) {
        for op in ops {
            if let Kind::Pcode(Pcode::Input { varnode }) = self.function[*op].kind()
                && let Some(index) = self.parameter_of(*varnode)
            {
                let widest = &mut self.widest[index];
                *widest = (*widest).max(Some(8 * varnode.size));
            }
        }
        for index in 0..self.signature.params as usize {
            let ty = self.parameter_type(index);
            let var = self.tree.declare(VarName::Param(index as u32 + 1), ty);
            self.tree.params.push(var);
        }
    }

    fn parameter_type(&self, index: usize) -> Ty {
        let read = self.widest.get(index).copied().flatten();
        let bits = read.unwrap_or(64);
        let mut reals = self.signature.reals.iter();
        if reals.any(|(at, _)| *at as usize == index) {
            return Ty::real(bits);
        }
        let register = self.signature.registers.get(index);
        let is_signed = |place: &Place| self.signs.is_signed_input(*place);
        Ty::int(bits, read.is_some() && register.is_some_and(is_signed))
    }

    /// The type of what the function gives.
    fn gives(&self, ops: &[OpId]) -> Ty {
        let given = ops.iter().find_map(|op| match self.function[*op].kind() {
            Kind::Pcode(Pcode::Return { .. }) => self.function[*op].operands().first(),
            _ => None,
        });
        match given {
            None => Ty::VOID,
            Some(value) if self.signature.real_result.is_some() => Ty::real(self.bits(*value)),
            Some(value) => Ty::int(self.bits(*value), self.signature.gives_signed),
        }
    }

    /// The function with these statements, its variables declared before them.
    fn finish(&mut self, statements: BlockId, gives: Ty) {
        let declared: Vec<_> = self
            .declared
            .iter()
            .map(|var| self.tree.stmt(StmtKind::Local(*var)))
            .collect();
        self.tree[statements].splice(0..0, declared);
        self.tree.gives = gives;
        self.tree.body = Some(statements);
    }

    // Variables.

    fn declare(&mut self, name: VarName, ty: Ty) -> VarId {
        let var = self.tree.declare(name, ty);
        self.declared.push(var);
        var
    }

    /// A new variable with no name that says anything.
    pub(super) fn fresh(&mut self, ty: Ty) -> VarId {
        self.locals += 1;
        self.declare(VarName::Local(self.locals), ty)
    }

    /// The variable a value lives in, made when it is first asked for.
    pub(super) fn variable(&mut self, value: ValueId) -> VarId {
        if let Some(var) = self.places[value.index()] {
            return var;
        }
        let bits = self.bits(value);
        let ty = if self.signs.is_real_place(self.function, value) {
            Ty::real(bits)
        } else {
            Ty::int(bits, self.signs.is_signed(self.function, value))
        };
        let var = self.fresh(ty);
        self.places[value.index()] = Some(var);
        self.placed.push(value);
        var
    }

    /// Have `taking`, arguments of a block, and what the block works out get
    /// variables of their own, until [`Self::put_back`] is given what this
    /// gives.
    pub(crate) fn set_apart(&mut self, block: ir::BlockId, taking: &[ValueId]) -> Apart {
        let kept = taking.iter();
        let kept = kept.map(|value| (*value, self.places[value.index()].take()));
        Apart {
            block,
            kept: kept.collect(),
            placed: self.placed.len(),
        }
    }

    pub(crate) fn put_back(&mut self, apart: Apart) {
        // What follows the block may have got variables too, and those stay.
        let function = self.function;
        for value in self.placed.split_off(apart.placed) {
            let maker = function.maker(value);
            if maker.is_some_and(|op| function[op].block() == Some(apart.block)) {
                self.places[value.index()] = None;
            } else {
                self.placed.push(value);
            }
        }
        for (value, var) in apart.kept {
            self.places[value.index()] = var;
        }
    }

    /// Whether a value is written with a variable that a block sets or is
    /// handed.
    pub(super) fn is_of(&self, value: ValueId, block: ir::BlockId) -> bool {
        let function = self.function;
        let maker = function.maker(value);
        let Some(op) = maker.filter(|op| function[*op].block() == Some(block)) else {
            return function[block].args().contains(&value);
        };
        let mut read = function[op].operands().iter();
        self.stands(op) || read.any(|value| self.is_of(*value, block))
    }

    /// Whether a value is one that nothing gave.
    fn is_unset(&self, value: ValueId) -> bool {
        let maker = self.function.maker(value);
        maker.is_some_and(|op| inline::gives_nothing(self.function[op].kind()))
    }

    // Statements.

    pub(super) fn emit(&mut self, kind: StmtKind) {
        let stmt = self.tree.stmt(kind);
        self.tree[self.block].push(stmt);
    }

    /// Whether an operation is written as a statement of its own.
    pub(super) fn stands(&self, op: OpId) -> bool {
        let mut results = self.function.results(op);
        inline::is_statement(self.function[op].kind())
            || results.any(|value| self.function.is_read(value) && !self.in_place.has(value))
    }

    /// Write one operation that is not how its block goes on.
    pub(super) fn statement(&mut self, op: OpId) -> Result<(), Unshaped> {
        let held = &self.function[op];
        match held.kind() {
            Kind::Pcode(Pcode::Store) => {
                let [address, value] = held.operands()[..] else {
                    return Err(Unshaped::of(held.kind()));
                };
                let is_real = self.signs.stores_real(self.function, &self.in_place, op);
                let place = self.place(address, self.bits(value), is_real)?;
                let value = if is_real {
                    self.real(value)?
                } else {
                    self.value(value)?
                };
                let set = self.tree.assign(place, value);
                self.emit(StmtKind::Expr(set));
            }
            Kind::Pcode(Pcode::Return { .. }) => self.returned(op)?,
            Kind::Pcode(Pcode::BranchInd { .. }) => {
                let target = self.value(held.operands()[0])?;
                self.emit(StmtKind::Jump(target));
            }
            kind if inline::is_call(kind) => self.called(op)?,
            Kind::Upstream(ir::kinds::Upstream::Return) => self.emit(StmtKind::Return(None)),
            kind if inline::is_statement(kind) => return Err(Unshaped::of(kind)),
            _ => self.kept(op)?,
        }
        Ok(())
    }

    /// Set a variable to what an operation works out, when that has one.
    fn kept(&mut self, op: OpId) -> Result<(), Unshaped> {
        let Some(result) = self.function.results(op).next() else {
            return Ok(());
        };
        if !self.in_place.has(result) && self.function.is_read(result) {
            let var = self.variable(result);
            let made = self.written(op)?;
            let made = self.fitted(made, self.tree[var].ty);
            self.set(var, made);
        }
        Ok(())
    }

    /// A statement that sets a variable.
    fn set(&mut self, var: VarId, value: ExprId) {
        let place = self.tree.var(var);
        let set = self.tree.assign(place, value);
        self.emit(StmtKind::Expr(set));
    }

    fn returned(&mut self, op: OpId) -> Result<(), Unshaped> {
        let held = &self.function[op];
        let Some(value) = held.operands().first().copied() else {
            self.emit(StmtKind::Return(None));
            return Ok(());
        };
        // Nothing is said of a value nobody set, but where more follows the
        // way out counts.
        if self.is_unset(value) && held.block() == self.only {
            return Ok(());
        }
        let is_real = matches!(
            held.kind(),
            Kind::Pcode(Pcode::Return { returns_real: true })
        );
        let value = if is_real {
            self.real(value)?
        } else {
            self.value(value)?
        };
        self.emit(StmtKind::Return(Some(value)));
        Ok(())
    }

    // What is handed on.

    /// What the variable of `target` is set to when it is handed `source`.
    fn copied(&mut self, target: VarId, source: ValueId) -> Result<ExprId, Unshaped> {
        let ty = self.tree[target].ty;
        if ty.real_bits().is_some() {
            return self.real(source);
        }
        match (self.function.constant(source), ty.whole()) {
            (Some(number), Some((_, true))) => {
                let ty = Ty::int(self.bits(source), true);
                Ok(self.tree.constant(number, ty))
            }
            _ => self.value(source),
        }
    }

    /// The variables that take what `target` holds, as it is, where control
    /// goes on.
    fn onward(&self, target: ValueId) -> Vec<VarId> {
        let mut found = Vec::new();
        for user in self.function.readers(target) {
            for (block, handed) in self.function.ways(user.op) {
                let pairs = self.function[block].args().iter().zip(handed);
                let taking = pairs.filter(|(_, source)| **source == target);
                found.extend(taking.filter_map(|(to, _)| self.places[to.index()]));
            }
        }
        found
    }

    /// Set the variable of each target to its source, all at once as far as
    /// anyone can tell.
    pub(super) fn copies(&mut self, pairs: &[(ValueId, ValueId)]) -> Result<(), Unshaped> {
        let mut pending = self.pending(pairs)?;
        let mut parked = Vec::new();
        while !pending.is_empty() {
            if let Some(at) = unread(&pending) {
                let copy = pending.remove(at);
                self.set(copy.var, copy.value);
                continue;
            }
            // Every target is still read by another copy: park one source.
            let copy = pending.remove(0);
            let ty = self.tree[copy.value].ty;
            let ty = ty.whole().map_or(ty, |(bits, _)| Ty::unsigned(bits));
            let spare = self.fresh(ty);
            self.set(spare, copy.value);
            parked.push((copy.var, spare));
        }
        for (var, spare) in parked {
            let value = self.tree.read_var(spare);
            self.set(var, value);
        }
        Ok(())
    }

    /// The copies worth making.
    fn pending(&mut self, pairs: &[(ValueId, ValueId)]) -> Result<Vec<Copy>, Unshaped> {
        let mut pending = Vec::with_capacity(pairs.len());
        for (target, source) in pairs {
            if !self.is_unset(*source) {
                pending.extend(self.copy_to(*target, *source)?);
            }
        }
        Ok(pending)
    }

    /// The copy that has the variable of `target` hold `source`. None where
    /// it does already.
    fn copy_to(&mut self, target: ValueId, source: ValueId) -> Result<Option<Copy>, Unshaped> {
        let var = self.variable(target);
        let value = self.copied(var, source)?;
        let is_read = matches!(self.tree[value].kind, ExprKind::Read(_));
        if is_read && self.tree.var_of(value) == Some(var) {
            return Ok(None);
        }
        let mut reads = Vec::new();
        self.tree.each_under(value, &mut |expr| {
            if let ExprKind::Var(read) = self.tree[expr].kind {
                reads.push(read);
            }
        });
        let onward = self.onward(target);
        Ok(Some(Copy {
            var,
            value,
            reads,
            onward,
        }))
    }

    /// An `if` on what `test` makes, the other way round when it is told so.
    /// `asked` is the one value it asks, if it asks no more.
    pub(super) fn either(
        &mut self,
        test: impl FnOnce(&mut Self, bool) -> Result<ExprId, Unshaped>,
        asked: Option<ValueId>,
        then: BlockId,
        other: BlockId,
    ) -> Result<(), Unshaped> {
        let empty = |tree: &Tree, block: BlockId| tree[block].is_empty();
        if empty(self.tree, then) && empty(self.tree, other) {
            return Ok(());
        }
        let said = asked.and_then(|asked| self.sides_of_fork(asked));
        for (block, text) in [then, other].into_iter().zip(said.into_iter().flatten()) {
            let text = self.tree.texts.add(text);
            let said = self.tree.stmt(StmtKind::Comment(text));
            self.tree[block].insert(0, said);
        }
        let nothing_first = empty(self.tree, then);
        let test = test(self, nothing_first)?;
        let (then, other) = if nothing_first {
            (other, then)
        } else {
            (then, other)
        };
        self.emit(StmtKind::If(test, then, other));
        Ok(())
    }

    /// What a `switch` goes by.
    pub(super) fn choice(&mut self, op: OpId) -> Result<ExprId, Unshaped> {
        let (flag, signed, _) = signs::numbered(self.function, op);
        if signed == Some(true) {
            self.signed(flag)
        } else {
            self.value(flag)
        }
    }

    /// The number of each way on of a `switch` but the first, which is taken
    /// for every other number.
    pub(super) fn numbers(&self, op: OpId) -> Vec<i128> {
        signs::numbered(self.function, op).2
    }
}

/// What [`Raiser::set_apart`] took away.
pub(crate) struct Apart {
    block: ir::BlockId,
    kept: Vec<(ValueId, Option<VarId>)>,
    placed: usize,
}

/// A variable to be set, what it is set to and which variables that reads,
/// and the variables that take what it then holds.
struct Copy {
    var: VarId,
    value: ExprId,
    reads: Vec<VarId>,
    onward: Vec<VarId>,
}

/// A copy that sets a variable no other copy reads. One comes first where
/// none reads what takes its value next either, as the two can then be one
/// variable.
fn unread(pending: &[Copy]) -> Option<usize> {
    let read = |at: usize, vars: &[VarId]| {
        let others = pending.iter().enumerate().filter(|(other, _)| *other != at);
        let mut read = others.flat_map(|(_, copy)| &copy.reads);
        read.any(|var| vars.contains(var))
    };
    let mut second = None;
    for (at, copy) in pending.iter().enumerate() {
        if read(at, &[copy.var]) {
            continue;
        }
        if !read(at, &copy.onward) {
            return Some(at);
        }
        second = second.or(Some(at));
    }
    second
}

/// Whether an operation is how its block goes on to another.
pub(crate) const fn goes_on(kind: &Kind) -> bool {
    matches!(
        kind,
        Kind::Cf(Cf::Branch | Cf::CondBranch { .. } | Cf::Switch { .. })
    )
}

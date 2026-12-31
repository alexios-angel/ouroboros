//! What the tests of this crate build their functions with and read them by.

use std::fmt::Write as _;

use super::links::add_use;
use super::{BlockId, Function, NewOp, Op, OpId, RegionId, TypeId, ValueId, Written};
use crate::kinds::{Cf, Does, Foreign, High, Kind, Pcode, Scf, Upstream};
use crate::make::{Case, switch};
use crate::place::Place;
use ouro_core::number::Number;

/// An operation of a class the crate knows nothing more of: it ends a
/// block and does something besides.
pub(crate) const OTHER: Foreign = Foreign {
    class: 0,
    does: Does::Ends,
};

impl From<Foreign> for Kind {
    fn from(held: Foreign) -> Self {
        Self::Foreign(held)
    }
}

/// Builds a function an operation at a time, each reader put at the head
/// of what it reads, as xDSL links an operation when it is made.
pub(crate) struct Build {
    function: Function,
}

impl Build {
    /// A function whose types have these widths, by their place.
    pub(crate) fn new(widths: &[i32]) -> Self {
        Self {
            function: Function::new(widths.to_vec()),
        }
    }

    /// A new last block, with arguments of the types at these places.
    pub(crate) fn block(&mut self, argument_types: &[usize]) -> BlockId {
        let types: Vec<TypeId> = argument_types.iter().map(|ty| TypeId::new(*ty)).collect();
        self.function.append_block(&types)
    }

    pub(crate) fn argument(&self, block: BlockId, index: usize) -> ValueId {
        self.function[block].args[index]
    }

    /// The one value an operation makes.
    pub(crate) fn result(&self, op: OpId) -> ValueId {
        self.function.result(op)
    }

    pub(crate) fn append(&mut self, block: BlockId, written: NewOp<'_>) -> OpId {
        let (operands, successors) = (written.operands, written.successors);
        let op = self.function.append_op(block, written);
        for (index, value) in operands.iter().enumerate() {
            let slot = self.function.operand_slot(op, index).unwrap();
            self.function.read(*value, slot);
        }
        for (index, to) in successors.iter().enumerate() {
            let slot = self.function.successor_slot(op, index).unwrap();
            let function = &mut self.function;
            add_use(
                &mut function.blocks[to.index()].first_use,
                &mut function.uses,
                slot,
            );
        }
        op
    }

    /// An operation with one result, of the type at that place.
    pub(crate) fn op(
        &mut self,
        block: BlockId,
        kind: impl Into<Kind>,
        operands: &[ValueId],
        ty: usize,
    ) -> ValueId {
        let made = [TypeId::new(ty)];
        let op = self.append(block, NewOp::reading(kind, operands).making(&made));
        self.function.result(op)
    }

    pub(crate) fn constant(&mut self, block: BlockId, number: u64, ty: usize) -> ValueId {
        let value = Number::from(number);
        self.op(block, Pcode::Const { value }, &[], ty)
    }

    pub(crate) fn branch(&mut self, block: BlockId, to: BlockId, handed: &[ValueId]) -> OpId {
        self.append(block, NewOp::reading(Cf::Branch, handed).leading_to(&[to]))
    }

    /// A branch two ways, each a block and what it is handed.
    pub(crate) fn split(
        &mut self,
        block: BlockId,
        condition: ValueId,
        then: (BlockId, &[ValueId]),
        other: (BlockId, &[ValueId]),
    ) -> OpId {
        let operands: Vec<ValueId> = [&[condition], then.1, other.1].concat();
        let handed = [then.1.len() as u32, other.1.len() as u32];
        let made = NewOp::reading(Cf::CondBranch { handed }, &operands);
        self.append(block, made.leading_to(&[then.0, other.0]))
    }

    /// A switch on `flag`: where it goes by default, then each case.
    pub(crate) fn switch(
        &mut self,
        block: BlockId,
        flag: ValueId,
        default: (BlockId, &[ValueId]),
        cases: &[Case],
    ) -> OpId {
        let made = switch(&mut self.function, flag, cases, default);
        self.function.add_last(block, made);
        made
    }

    /// An operation of the class the crate knows nothing more of.
    pub(crate) fn other(
        &mut self,
        block: BlockId,
        operands: &[ValueId],
        successors: &[BlockId],
    ) -> OpId {
        self.append(
            block,
            NewOp::reading(OTHER, operands).leading_to(successors),
        )
    }

    /// An operation that came from the instruction at `at`.
    pub(crate) fn noted(
        &mut self,
        block: BlockId,
        (kind, at): (impl Into<Kind>, Option<u64>),
        operands: &[ValueId],
        result_types: &[usize],
        successors: &[BlockId],
    ) -> OpId {
        let types: Vec<TypeId> = result_types.iter().map(|ty| TypeId::new(*ty)).collect();
        let made = NewOp::reading(kind, operands).making(&types);
        self.append(block, made.leading_to(successors).from(at))
    }

    /// A computed jump on `target` that leads to each of `ways`.
    pub(crate) fn computed_jump(
        &mut self,
        block: BlockId,
        target: ValueId,
        ways: &[BlockId],
    ) -> OpId {
        let targets = vec![0x1000; ways.len()];
        self.noted(
            block,
            (Pcode::BranchInd { targets }, None),
            &[target],
            &[],
            ways,
        )
    }

    /// The function, everything in it counted as written by the Python.
    pub(crate) fn done(mut self) -> Function {
        self.function.written = Written {
            types: self.function.widths.len(),
            ops: self.function.ops.len(),
            values: self.function.values.len(),
            blocks: self.function.blocks.len(),
        };
        self.function
    }
}

/// `read` for `pcode.read`, `br` for `cf.br`, `high.call` and `scf.if` as
/// they are, and `INT_ADD` for a computation.
fn name_of(kind: &Kind) -> String {
    match kind {
        Kind::Compute(opcode) => opcode.name().to_owned(),
        // Only the two dialects every function is made of go unsaid.
        Kind::Pcode(held) => held.name()["pcode.".len()..].to_owned(),
        Kind::Cf(held) => held.name()["cf.".len()..].to_owned(),
        Kind::High(held) => held.name().to_owned(),
        Kind::Scf(held) => held.name().to_owned(),
        Kind::Upstream(held) => held.name().to_owned(),
        Kind::Open(held) => held.name.to_string(),
        Kind::Foreign(held) => format!("other{}", held.class),
    }
}

fn place(place: Place) -> String {
    match place.stack_offset() {
        Some(offset) => format!("stack:{offset}:{}", place.size),
        None => format!("{}:{:x}:{}", place.space, place.offset, place.size),
    }
}

fn places(places: &[Place]) -> String {
    let all: Vec<String> = places.iter().map(|one| place(*one)).collect();
    all.join(" ")
}

/// The registers of a call and where it goes, as [`carried`] has them.
fn call(kind: &Pcode) -> Vec<String> {
    let (Pcode::Call {
        inputs, outputs, ..
    }
    | Pcode::CallInd {
        inputs, outputs, ..
    }) = kind
    else {
        return Vec::new();
    };
    let target = match kind {
        Pcode::Call { target, .. } => Some(format!("->{target:x}")),
        _ => None,
    };
    let inputs = inputs.as_ref().map(|held| format!("in({})", places(held)));
    let outputs = outputs
        .as_ref()
        .map(|held| format!("out({})", places(held)));
    target.into_iter().chain(inputs).chain(outputs).collect()
}

/// What an operation carries, in square brackets after its name: a place
/// as `space:offset:size`, where a call or a jump goes after `->`, the
/// registers of a call after `in` and `out`, a userop as `#name`, the
/// name of a call by name as `named#name`, an object in the stack frame
/// as `frame:offset:size`, and last the address the operation came from,
/// after `@`. Nothing for an operation that carries nothing.
fn carried(op: &Op) -> String {
    let mut parts: Vec<String> = match &op.kind {
        Kind::Pcode(
            Pcode::Read { varnode } | Pcode::Write { varnode } | Pcode::Input { varnode },
        ) => vec![place(*varnode)],
        Kind::Pcode(Pcode::CallOther { userop }) => vec![format!("#{userop}")],
        Kind::Pcode(Pcode::BranchInd { targets }) => {
            let all: Vec<String> = targets.iter().map(|to| format!("{to:x}")).collect();
            vec![format!("->{}", all.join(","))]
        }
        Kind::Pcode(kind) => call(kind),
        Kind::High(High::Call { callee, .. }) => vec![format!("named#{callee}")],
        Kind::High(High::Var { offset, size }) => vec![format!("frame:{offset}:{size}")],
        _ => Vec::new(),
    };
    parts.extend(op.at.map(|at| format!("@{at:x}")));
    if parts.is_empty() {
        String::new()
    } else {
        format!("[{}]", parts.join(" "))
    }
}

fn list(values: &[ValueId]) -> String {
    let names: Vec<String> = values
        .iter()
        .map(|value| {
            if *value == ValueId::ERASED {
                "erased".to_owned()
            } else {
                format!("v{}", value.0)
            }
        })
        .collect();
    names.join(", ")
}

/// A function as text, a line a block, for a test to hold against what
/// it expects: `^1(v4): v2 = const 0; br(v2) -> ^0`. An operation that
/// holds regions has each after it in braces, with ` | ` between the
/// blocks of one, and a switch has its cases in square brackets.
pub(crate) fn text(function: &Function) -> Vec<String> {
    lines_of(function, RegionId::TOP)
}

fn lines_of(function: &Function, region: RegionId) -> Vec<String> {
    function
        .blocks_of(region)
        .map(|block| {
            let ops: Vec<String> = function
                .ops_of(block)
                .map(|op| one_op(function, op))
                .collect();
            let args = list(&function[block].args);
            format!("^{}({args}): {}", block.0, ops.join("; "))
                .trim_end()
                .to_owned()
        })
        .collect()
}

/// One operation of a line.
fn one_op(function: &Function, op: OpId) -> String {
    let held = &function[op];
    let mut line = String::new();
    let results: Vec<ValueId> = function.results(op).collect();
    if !results.is_empty() {
        write!(line, "{} = ", list(&results)).unwrap();
    }
    line += &name_of(&held.kind);
    match &held.kind {
        Kind::Pcode(Pcode::Const { value }) | Kind::Upstream(Upstream::Constant { value }) => {
            write!(line, " {value}").unwrap();
        }
        kind => {
            line += &carried(held);
            if let Kind::Scf(Scf::IndexSwitch { cases }) | Kind::Cf(Cf::Switch { cases, .. }) = kind
            {
                write!(line, "{cases:?}").unwrap();
            }
            write!(line, "({})", list(&held.operands)).unwrap();
        }
    }
    for (index, to) in held.successors.iter().enumerate() {
        line.push_str(if index == 0 { " -> " } else { " " });
        write!(line, "^{}", to.0).unwrap();
    }
    for inner in &held.regions {
        let blocks = lines_of(function, *inner).join(" | ");
        write!(line, " {{ {blocks} }}").unwrap();
    }
    line
}

/// Who reads a value, newest first, as (operation, operand).
pub(crate) fn readers(function: &Function, value: ValueId) -> Vec<(u32, u32)> {
    function
        .readers(value)
        .map(|reader| (reader.op.0, reader.index))
        .collect()
}

/// A function of one block, with one argument 32 bits wide.
pub(crate) fn one_block() -> (Function, BlockId, ValueId) {
    let mut function = Function::new(vec![32]);
    let block = function.append_block(&[TypeId::new(0)]);
    let argument = function[block].args[0];
    (function, block, argument)
}

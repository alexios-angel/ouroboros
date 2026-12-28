//! A function read from its text.

use chumsky::span::{SimpleSpan, Spanned};
use logos::Logos;
use ouro_core::Opcode;
use rustc_hash::FxHashMap;

use super::grammar::{self, Block, Given, Named, Operand, Operation, Region, Type};
use super::tokens::Token;
use crate::attribute::{Attr, Attributes, Name};
use crate::function::{BlockId, Function, NewOp, OpId, Operands, RegionId, TypeId, ValueId};
use crate::kinds::{Does, Kind, Open};
use crate::wire;

/// Why a text is no function.
#[derive(Clone, Debug, PartialEq, Eq, thiserror::Error)]
#[error("line {line}: {what}")]
pub(crate) struct Unreadable {
    /// The line it was found on, from one.
    pub line: usize,
    /// What is wrong there.
    pub what: String,
}

/// What is wrong, and how far into the text.
pub(super) struct Wrong {
    pub at: usize,
    pub what: String,
}

type Read<T> = Result<T, Wrong>;

fn wrong<T>(at: usize, what: impl Into<String>) -> Read<T> {
    let what = what.into();
    Err(Wrong { at, what })
}

/// How many brackets may stand in one another. A text may come from anywhere,
/// and each of them takes some of the stack. A region stands in two.
const DEEPEST: usize = 400;

/// Read a function. `spaces` are the names of the address spaces, by their
/// numbers.
pub(crate) fn read(text: &str, spaces: &[Name]) -> Result<Function, Unreadable> {
    let read = tokens(text).and_then(|tokens| {
        let region = grammar::function(&tokens, Given { text, spaces })?;
        let linker = Linker {
            function: Function::new(Vec::new()),
            starts: Vec::new(),
            values: FxHashMap::default(),
            defined: Vec::new(),
            late: Vec::new(),
        };
        linker.function(&region)
    });
    read.map_err(|Wrong { at, what }| {
        let line = 1 + text[..at].matches('\n').count();
        Unreadable { line, what }
    })
}

/// The words and signs of a text, each with where it stands.
fn tokens(text: &str) -> Read<Vec<(Token<'_>, SimpleSpan)>> {
    let mut depth = 0_usize;
    let tokens = Token::lexer(text).spanned().map(|(token, at)| {
        let token = token.or_else(|what| wrong(at.start, what))?;
        depth = match token {
            Token::Sign("(" | "[" | "{" | "<") => depth + 1,
            Token::Sign(")" | "]" | "}" | ">") => depth.saturating_sub(1),
            _ => depth,
        };
        if depth > DEEPEST {
            return wrong(at.start, "it is nested too deeply");
        }
        Ok((token, at.into()))
    });
    tokens.collect()
}

/// The blocks of a region, by their names.
type Blocks<'a> = FxHashMap<&'a str, BlockId>;

/// An operand that was read before the value it names was met.
struct Late<'a> {
    op: OpId,
    index: usize,
    operand: Operand<'a>,
    ty: TypeId,
}

/// Makes a function of what a text says.
struct Linker<'a> {
    function: Function,
    /// Where each operation starts.
    starts: Vec<usize>,
    /// The values that can be named here: the first that a name stands for,
    /// and how many there are.
    values: FxHashMap<&'a str, (ValueId, u32)>,
    /// Their names, in the order they were met.
    defined: Vec<&'a str>,
    late: Vec<Late<'a>>,
}

impl<'a> Linker<'a> {
    fn function(mut self, region: &Region<'a>) -> Read<Function> {
        self.region(RegionId::TOP, region)?;
        if let Some(late) = self.late.first() {
            let name = late.operand.name;
            return wrong(name.span.start, format!("{} is not defined", name.inner));
        }
        for (op, start) in self.starts.iter().enumerate() {
            if !self.function.hands_what_is_taken(OpId::new(op)) {
                return wrong(*start, "a branch hands on other than its blocks take");
            }
        }
        Ok(self.function)
    }

    fn region(&mut self, id: RegionId, region: &Region<'a>) -> Read<()> {
        let seen = self.defined.len();
        let mut blocks = Blocks::default();
        let made = region.0.iter().map(|block| {
            let made = self.function.new_block();
            self.function.add_block(id, made);
            let label = block
                .label
                .map(|label| (label, blocks.insert(label.inner, made)));
            match label {
                Some((name, Some(_))) => twice(name),
                _ => Ok((made, block)),
            }
        });
        let made: Vec<_> = made.collect::<Read<_>>()?;
        for (id, block) in made {
            self.block(id, block, &blocks)?;
        }
        // Nothing in a region is seen from outside it.
        self.link_the_late()?;
        for name in self.defined.drain(seen..) {
            self.values.remove(name);
        }
        Ok(())
    }

    fn block(&mut self, id: BlockId, block: &Block<'a>, blocks: &Blocks<'a>) -> Read<()> {
        for (name, ty) in &block.arguments {
            let ty = self.ty(*ty);
            let argument = self.function.add_arg(id, ty);
            self.define(*name, (argument, 1))?;
        }
        for op in &block.ops {
            let made = self.op(op, blocks)?;
            self.function.add_last(id, made);
            let mut first = self.function[made].first_result;
            for (name, count) in &op.results {
                self.define(*name, (first, *count))?;
                first = ValueId(first.0 + count);
            }
        }
        Ok(())
    }

    fn define(&mut self, name: Named<'a>, values: (ValueId, u32)) -> Read<()> {
        self.defined.push(name.inner);
        match self.values.insert(name.inner, values) {
            Some(_) => twice(name),
            None => Ok(()),
        }
    }

    fn ty(&mut self, ty: Type) -> TypeId {
        match ty {
            Type::Index => self.function.index_type(),
            Type::Number(bits) => self.function.type_of_width(bits as i32),
        }
    }

    /// Make an operation. What it reads that was not met yet is linked at the
    /// end of its region.
    fn op(&mut self, op: &Spanned<Operation<'a>>, blocks: &Blocks<'a>) -> Read<OpId> {
        let (at, kind) = described(op).or_else(|what| wrong(op.span.start, what))?;
        let to = led_to(op, blocks)?;
        let regions = self.regions(op)?;
        let types = [&op.operand_types, &op.result_types]
            .map(|types| types.iter().map(|ty| self.ty(*ty)).collect::<Vec<_>>());
        let operands = op.operands.iter().map(|operand| self.known(operand));
        let operands: Operands = operands
            .map(|value| value.unwrap_or(ValueId::ERASED))
            .collect();
        let new = NewOp::reading(kind, &operands).making(&types[1]);
        let new = new.leading_to(&to).holding(&regions).from(at);
        if wire::check_shape(&self.function, &new).is_err() {
            let what = format!("`{}` has another shape than its class", op.name);
            return wrong(op.span.start, what);
        }
        let made = self.function.create(new);
        self.starts.push(op.span.start);
        self.check_operands(made, &op.operands, &types[0])?;
        Ok(made)
    }

    fn regions(&mut self, op: &Operation<'a>) -> Read<Vec<RegionId>> {
        let mut regions = Vec::new();
        for region in &op.regions {
            let id = self.function.new_region();
            self.region(id, region)?;
            regions.push(id);
        }
        Ok(regions)
    }

    /// Check the types of what an operation reads, now or once it is met.
    fn check_operands(&mut self, op: OpId, operands: &[Operand<'a>], types: &[TypeId]) -> Read<()> {
        for (index, (operand, ty)) in operands.iter().zip(types).enumerate() {
            let read = Late {
                op,
                index,
                operand: *operand,
                ty: *ty,
            };
            match self.known(operand) {
                Some(value) => self.check_type(value, &read)?,
                None => self.late.push(read),
            }
        }
        Ok(())
    }

    fn known(&self, operand: &Operand<'_>) -> Option<ValueId> {
        let (first, count) = self.values.get(operand.name.inner)?;
        (operand.part < *count).then(|| ValueId(first.0 + operand.part))
    }

    fn check_type(&self, value: ValueId, read: &Late<'_>) -> Read<()> {
        let name = read.operand.name;
        if self.function[value].ty == read.ty {
            return Ok(());
        }
        wrong(
            name.span.start,
            format!("{} is of another type", name.inner),
        )
    }

    /// Link what was read before it was met, as far as it is met now.
    fn link_the_late(&mut self) -> Read<()> {
        for late in std::mem::take(&mut self.late) {
            let Some(value) = self.known(&late.operand) else {
                self.late.push(late);
                continue;
            };
            self.check_type(value, &late)?;
            self.function.set_operand(late.op, late.index, value);
        }
        Ok(())
    }
}

/// The blocks an operation leads to.
fn led_to(op: &Operation<'_>, blocks: &Blocks<'_>) -> Read<Vec<BlockId>> {
    let to = op.successors.iter().map(|to| match blocks.get(to.inner) {
        Some(block) => Ok(*block),
        None => wrong(to.span.start, format!("{} is not defined", to.inner)),
    });
    to.collect()
}

fn twice<T>(name: Named<'_>) -> Read<T> {
    wrong(name.span.start, format!("{} is there twice", name.inner))
}

/// The address and the kind of an operation, or what is wrong with it.
fn described(op: &Operation<'_>) -> Result<(Option<u64>, Kind), String> {
    let name = &op.name;
    let count: usize = op.results.iter().map(|(_, count)| *count as usize).sum();
    if count != op.result_types.len() {
        return Err(format!("`{name}` makes another number of values"));
    }
    if op.operands.len() != op.operand_types.len() {
        return Err(format!("`{name}` reads another number of values"));
    }
    let mut held = Attributes::new();
    for (name, attribute) in &op.held {
        if held.iter().any(|(before, _)| before == name) {
            return Err(format!("`{name}` is there twice"));
        }
        held.push((name.clone(), attribute.clone()));
    }
    let at = held.iter().position(|(name, _)| &**name == "at");
    let at = match at.map(|at| held.remove(at).1) {
        None => None,
        Some(Attr::Address(at)) => Some(at),
        Some(Attr::Int(at)) if at >= 0 => Some(at as u64),
        Some(_) => return Err("`at` is no address".into()),
    };
    Ok((at, kind(op, held)?))
}

fn kind(op: &Operation<'_>, mut held: Attributes) -> Result<Kind, String> {
    let name = &op.name;
    let kind = match Kind::read(name, &mut held) {
        Some(Ok(kind)) => kind,
        Some(Err(property)) => {
            let what = "is missing, or is something else";
            return Err(format!("`{property}` of `{name}` {what}"));
        }
        None => match computation(name) {
            Some(opcode) => opcode.into(),
            None => return Ok(open(op, held)),
        },
    };
    match held.first() {
        Some((left, _)) => Err(format!("`{name}` has no `{left}`")),
        None => Ok(kind),
    }
}

/// The computation of a name: `pcode.int_add`.
fn computation(name: &str) -> Option<Opcode> {
    let name = name.strip_prefix("pcode.")?;
    let mut computations = Opcode::ALL.iter().filter(|opcode| opcode.is_computation());
    computations
        .find(|opcode| opcode.name().to_lowercase() == name)
        .copied()
}

/// An operation no table has: it may do anything, unless it says otherwise.
fn open(op: &Operation<'_>, mut attributes: Attributes) -> Kind {
    let says = [Does::Computes, Does::Ends].into_iter().find_map(|does| {
        let word = (Name::from("does"), Attr::Text(does.name().into()));
        let at = attributes.iter().position(|held| *held == word)?;
        attributes.remove(at);
        Some(does)
    });
    // One that leads somewhere can only end its block.
    let leads = !op.successors.is_empty();
    let does = says.unwrap_or(if leads { Does::Ends } else { Does::Acts });
    let name = op.name.as_str().into();
    Kind::Open(Box::new(Open {
        name,
        attributes,
        does,
    }))
}

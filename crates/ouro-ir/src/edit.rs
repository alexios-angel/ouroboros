//! A function looked at and changed from outside this crate, an operation at
//! a time: what the handles of `ouroboros.ir` are made of.
//!
//! The passes of this crate change a function as they know to be right. Here
//! nothing is known of who asks, so each change is looked at first, and one
//! that would leave no function is a [`Refusal`] and changes nothing.
//! [`Function::check`] looks at what only shows in the whole.

use rustc_hash::FxHashSet;

use crate::attribute::{Attr, Attributes, Name};
use crate::dominance::{self, Dominance};
use crate::function::{BlockId, Def, Function, NewOp, OpId, RegionId, TypeId, ValueId};
use crate::kinds::{Cf, Does, Kind, Pcode};
use crate::{Stop, nested, text};
use ouro_core::number::{Number, low_ones};

/// Why something was not done. The function is as it was.
#[derive(Clone, PartialEq, Eq, Debug, thiserror::Error)]
pub enum Refusal {
    /// What was asked for is no longer part of the function: its name.
    #[error("{0} was removed from the function")]
    Removed(String),
    /// It would leave something that is no function.
    #[error("{0}")]
    Wrong(String),
    /// A step could not go on.
    #[error(transparent)]
    Stopped(#[from] Stop),
}

fn wrong<T>(why: impl Into<String>) -> Result<T, Refusal> {
    Err(Refusal::Wrong(why.into()))
}

/// An operation to be put into a function.
#[derive(Clone, Debug)]
pub struct New {
    /// Its name in the text form.
    pub name: Name,
    /// What it carries. How many values a branch hands on is worked out.
    pub held: Attributes,
    /// The values it reads.
    pub reads: Vec<ValueId>,
    /// How many bits each value it makes has.
    pub bits: Vec<u32>,
    /// The blocks it leads to.
    pub leads_to: Vec<BlockId>,
    /// The address of the instruction it stands for.
    pub at: Option<u64>,
}

/// Where an operation is put.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Put {
    /// Right before another.
    Before(OpId),
    /// Right after another.
    After(OpId),
    /// In the place of another, which is removed. What read the values of
    /// that one reads those of the new one.
    InsteadOf(OpId),
    /// At the end of a block, before what ends it.
    Last(BlockId),
}

/// What makes a value.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Source {
    /// An operation, as this one of its results.
    Result(OpId, u32),
    /// A block, as this one of its arguments.
    Argument(BlockId, u32),
}

/// Something in a function that is none, as [`Function::check`] found it.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Fault {
    /// The address of the instruction it is at, when that is known.
    pub at: Option<u64>,
    /// What is wrong.
    pub what: String,
}

/// Lets an id go out of Rust as its number and come back, when it is one.
macro_rules! numbered {
    ($id:ident, $rows:ident, $numbered:ident) => {
        impl $id {
            /// The number it goes by outside of Rust.
            #[must_use]
            pub const fn number(self) -> u32 {
                self.0
            }
        }

        impl Function {
            /// What has this number, when something does.
            #[must_use]
            pub fn $numbered(&self, number: u32) -> Option<$id> {
                ((number as usize) < self.$rows.len()).then_some($id(number))
            }
        }
    };
}

numbered!(OpId, ops, op_numbered);
numbered!(ValueId, values, value_numbered);
numbered!(BlockId, blocks, block_numbered);

/// A function as text, in MLIR's generic form. `spaces` are the names of the
/// address spaces, by their numbers.
impl Function {
    /// The function a text says.
    ///
    /// # Errors
    ///
    /// The line where it says none, and what is wrong there.
    pub fn from_text(text: &str, spaces: &[Name]) -> Result<Self, Refusal> {
        text::read(text, spaces).map_err(|why| Refusal::Wrong(why.to_string()))
    }

    /// The function as text, under this name.
    #[must_use]
    pub fn to_text(&self, name: &str, spaces: &[Name]) -> String {
        text::write(self, name, spaces)
    }
}

/// Looking at a function.
impl Function {
    /// Every operation of the function, one before what its regions hold.
    #[must_use]
    pub fn operations(&self) -> Vec<OpId> {
        nested::walk(self, RegionId::TOP, false)
    }

    /// The operations of this name in the text form, in the same order.
    #[must_use]
    pub fn named(&self, name: &str) -> Vec<OpId> {
        let mut found = self.operations();
        found.retain(|op| self[*op].kind.called() == name);
        found
    }

    /// Whether an operation is still part of the function.
    #[must_use]
    pub fn has(&self, op: OpId) -> bool {
        self[op].block.is_some()
    }

    /// Whether a value is still part of the function.
    #[must_use]
    pub fn has_value(&self, value: ValueId) -> bool {
        match self[value].def {
            Def::Result { op, .. } => self.has(op),
            Def::Argument { block, .. } => {
                self[block].region.is_some() && self[block].args.contains(&value)
            }
        }
    }

    /// The name of an operation in the text form. A removed one still has it.
    #[must_use]
    pub fn name_of(&self, op: OpId) -> String {
        self[op].kind.called().into_owned()
    }

    /// What an operation is said to be when something is told of it: its name
    /// and the address it came from.
    #[must_use]
    pub fn told(&self, op: OpId) -> String {
        let name = self[op].kind.called();
        match self[op].at {
            Some(at) => format!("{name} at {at:#x}"),
            None => name.into_owned(),
        }
    }

    /// What an operation is.
    ///
    /// # Errors
    ///
    /// [`Refusal::Removed`], as every question about one operation.
    pub fn kind_of(&self, op: OpId) -> Result<&Kind, Refusal> {
        self.there(op).map(|()| &self[op].kind)
    }

    /// The address of the instruction an operation came from.
    ///
    /// # Errors
    ///
    /// [`Refusal::Removed`].
    pub fn address_of(&self, op: OpId) -> Result<Option<u64>, Refusal> {
        self.there(op).map(|()| self[op].at)
    }

    /// The values an operation reads, in order.
    ///
    /// # Errors
    ///
    /// [`Refusal::Removed`], when it was, or what makes one of them was.
    pub fn read_by(&self, op: OpId) -> Result<&[ValueId], Refusal> {
        self.there(op)?;
        if self[op].operands.contains(&ValueId::ERASED) {
            let told = self.told(op);
            return Err(Refusal::Removed(format!("a value that {told} reads")));
        }
        Ok(&self[op].operands)
    }

    /// The values an operation makes, in order.
    ///
    /// # Errors
    ///
    /// [`Refusal::Removed`].
    pub fn made_by(&self, op: OpId) -> Result<Vec<ValueId>, Refusal> {
        self.there(op).map(|()| self.results(op).collect())
    }

    /// The blocks an operation leads to, in order.
    ///
    /// # Errors
    ///
    /// [`Refusal::Removed`].
    pub fn led_to_by(&self, op: OpId) -> Result<&[BlockId], Refusal> {
        self.there(op).map(|()| &self[op].successors[..])
    }

    /// The blocks of each region an operation holds.
    ///
    /// # Errors
    ///
    /// [`Refusal::Removed`].
    pub fn held_by(&self, op: OpId) -> Result<Vec<Vec<BlockId>>, Refusal> {
        self.there(op)?;
        let regions = self[op].regions.iter();
        Ok(regions
            .map(|region| self.blocks_of(*region).collect())
            .collect())
    }

    /// The block an operation is in.
    ///
    /// # Errors
    ///
    /// [`Refusal::Removed`].
    pub fn block_of(&self, op: OpId) -> Result<BlockId, Refusal> {
        self[op].block.ok_or_else(|| self.removed(op))
    }

    /// What makes a value.
    #[must_use]
    pub fn source_of(&self, value: ValueId) -> Source {
        match self[value].def {
            Def::Result { op, index } => Source::Result(op, index),
            Def::Argument { block, index } => Source::Argument(block, index),
        }
    }

    /// How many bits a value has. None for an `index`, which has no width of
    /// its own, and for what is no plain integer.
    #[must_use]
    pub fn bits_of(&self, value: ValueId) -> Option<u32> {
        let width = self.widths[self[value].ty.index()];
        u32::try_from(width).ok().filter(|width| *width > 0)
    }

    /// What reads a value, and as which of its operands, newest first.
    #[must_use]
    pub fn readers_of(&self, value: ValueId) -> Vec<(OpId, u32)> {
        let readers = self.readers(value);
        readers.map(|reader| (reader.op, reader.index)).collect()
    }

    /// The blocks of the function, without those that an operation holds.
    #[must_use]
    pub fn all_blocks(&self) -> Vec<BlockId> {
        self.blocks_in_order().collect()
    }

    /// Whether a block is still part of the function.
    #[must_use]
    pub fn has_block(&self, block: BlockId) -> bool {
        self[block].region.is_some()
    }

    /// The operations of a block, in order.
    #[must_use]
    pub fn all_ops_of(&self, block: BlockId) -> Vec<OpId> {
        self.ops_of(block).collect()
    }

    /// The arguments of a block, in order.
    #[must_use]
    pub fn arguments_of(&self, block: BlockId) -> &[ValueId] {
        &self[block].args
    }

    /// Whether two values are one, or worked out in the same way from the
    /// same values. A read of memory is only the same as itself: something
    /// may have been stored between two of them.
    #[must_use]
    pub fn say_the_same(&self, left: ValueId, right: ValueId) -> bool {
        let mut seen = FxHashSet::default();
        let mut left_over = vec![(left, right)];
        while let Some((left, right)) = left_over.pop() {
            if left == right || !seen.insert((left, right)) {
                continue;
            }
            let (Source::Result(ours, first), Source::Result(theirs, second)) =
                (self.source_of(left), self.source_of(right))
            else {
                return false;
            };
            if first != second
                || !self.is_told_by_its_inputs(ours)
                || !self.do_the_same(ours, theirs)
            {
                return false;
            }
            let pairs = self[ours].operands.iter().zip(&self[theirs].operands);
            left_over.extend(pairs.map(|(left, right)| (*left, *right)));
        }
        true
    }

    /// Whether an operation makes the same of the same inputs each time.
    fn is_told_by_its_inputs(&self, op: OpId) -> bool {
        let kind = &self[op].kind;
        kind.does() == Does::Computes && *kind != Pcode::Undef && self[op].regions.is_empty()
    }

    fn removed(&self, op: OpId) -> Refusal {
        Refusal::Removed(self.told(op))
    }

    fn there(&self, op: OpId) -> Result<(), Refusal> {
        self.block_of(op).map(|_| ())
    }

    fn value_there(&self, value: ValueId) -> Result<(), Refusal> {
        if self.has_value(value) {
            return Ok(());
        }
        Err(match self[value].def {
            Def::Result { op, .. } => self.removed(op),
            Def::Argument { index, .. } => Refusal::Removed(format!("argument {index} of a block")),
        })
    }
}

/// Changing a function.
impl Function {
    /// Put a new operation into the function.
    ///
    /// # Errors
    ///
    /// A [`Refusal`], when the operation or its place is none.
    pub fn put(&mut self, new: &New, place: Put) -> Result<OpId, Refusal> {
        let kind = self.kind_of_new(new)?;
        self.look_at_reads(new, place)?;
        self.look_at_place(kind.does(), place)?;
        self.look_at_widths(&kind, new)?;
        if let Put::InsteadOf(old) = place {
            self.look_at_successor(old, &new.bits)?;
        }
        let types: Vec<TypeId> = new
            .bits
            .iter()
            .map(|bits| self.type_of_width(*bits as i32))
            .collect();
        let made = self.create(
            NewOp::reading(kind, &new.reads)
                .making(&types)
                .leading_to(&new.leads_to)
                .from(new.at),
        );
        match place {
            Put::Before(op) => self.insert_before(made, op)?,
            Put::After(op) => self.insert_after(made, op)?,
            Put::InsteadOf(op) => self.replace_op(op, made)?,
            Put::Last(block) => match self[block].last_op {
                Some(last) if self[last].kind.does() == Does::Ends => {
                    self.insert_before(made, last)?;
                }
                _ => self.add_last(block, made),
            },
        }
        Ok(made)
    }

    /// Have what reads the values of `op` read these instead, one for each,
    /// and remove it.
    ///
    /// # Errors
    ///
    /// A [`Refusal`], when they can't be read in its place.
    pub fn give_way(&mut self, op: OpId, to: &[ValueId]) -> Result<(), Refusal> {
        self.there(op)?;
        for value in to {
            self.value_there(*value)?;
            if self.maker(*value) == Some(op) {
                return wrong(format!("{} can't take its own place", self.told(op)));
            }
        }
        if self[op].kind.does() == Does::Ends {
            return wrong(format!("{} ends its block, and has to", self.told(op)));
        }
        let bits: Vec<u32> = to
            .iter()
            .map(|value| self.bits_of(*value).unwrap_or_default())
            .collect();
        self.look_at_successor(op, &bits)?;
        for (was, is) in self.results(op).zip(to) {
            self.replace_all_uses_with(was, *is);
        }
        Ok(self.erase_op(op, true)?)
    }

    /// Take an operation out of the function, and all it holds.
    ///
    /// # Errors
    ///
    /// A [`Refusal`], when something reads what it makes, or it ends its block.
    pub fn remove(&mut self, op: OpId) -> Result<(), Refusal> {
        self.there(op)?;
        if self[op].kind.does() == Does::Ends {
            return wrong(format!("{} ends its block, and has to", self.told(op)));
        }
        let read = self.results(op).find_map(|made| self.readers(made).next());
        if let Some(reader) = read {
            let (op, reader) = (self.told(op), self.told(reader.op));
            return wrong(format!("{op} is still read, by {reader}"));
        }
        Ok(self.erase_op(op, true)?)
    }

    /// Have an operation read another value as its operand `index`.
    ///
    /// # Errors
    ///
    /// A [`Refusal`], when it has no such operand, or that is of another width.
    pub fn have_read(&mut self, op: OpId, index: usize, value: ValueId) -> Result<(), Refusal> {
        self.there(op)?;
        self.value_there(value)?;
        let Some(old) = self[op].operands.get(index).copied() else {
            return wrong(format!("{} has no operand {index}", self.told(op)));
        };
        if self.maker(value) == Some(op) {
            return wrong(format!("{} can't read what it makes", self.told(op)));
        }
        if old != ValueId::ERASED && self[old].ty != self[value].ty {
            return wrong(format!(
                "operand {index} of {} has {}, not {}",
                self.told(op),
                self.width_told(old),
                self.width_told(value)
            ));
        }
        self.set_operand(op, index, value);
        Ok(())
    }

    fn width_told(&self, value: ValueId) -> String {
        match self.bits_of(value) {
            Some(bits) => format!("{bits} bits"),
            None => "no width of its own".into(),
        }
    }

    /// What a new operation is, when it reads and makes what one of its name
    /// does.
    fn kind_of_new(&self, new: &New) -> Result<Kind, Refusal> {
        for block in &new.leads_to {
            if !self.has_block(*block) {
                return Err(Refusal::Removed(format!(
                    "a block that {} leads to",
                    new.name
                )));
            }
        }
        let mut held = new.held.clone();
        let handed = || new.leads_to.iter().map(|to| self[*to].args.len() as u32);
        match &*new.name {
            "cf.cond_br" => {
                let counts = std::iter::once(1).chain(handed()).collect();
                held.push(("operandSegmentSizes".into(), Attr::Counts(counts)));
            }
            "cf.switch" => {
                let counts = handed().collect();
                held.push(("case_operand_segments".into(), Attr::Counts(counts)));
            }
            _ => {}
        }
        let kind = Kind::made(&new.name, held, !new.leads_to.is_empty()).map_err(Refusal::Wrong)?;
        if !kind.takes(new.reads.len(), new.bits.len()) {
            let (reads, makes) = (new.reads.len(), new.bits.len());
            return wrong(format!(
                "`{}` does not read {reads} and make {makes} values",
                new.name
            ));
        }
        Ok(kind)
    }

    /// Whether the values a new operation reads are there where it is put.
    fn look_at_reads(&self, new: &New, place: Put) -> Result<(), Refusal> {
        for value in &new.reads {
            self.value_there(*value)?;
            let (Put::Before(op) | Put::InsteadOf(op)) = place else {
                continue;
            };
            if self.maker(*value) == Some(op) {
                let op = self.told(op);
                return wrong(format!("`{}` reads {op}, which comes after it", new.name));
            }
        }
        Ok(())
    }

    /// Whether an operation that does this may be put there.
    fn look_at_place(&self, does: Does, place: Put) -> Result<(), Refusal> {
        let ends = does == Does::Ends;
        match place {
            Put::Before(op) => {
                self.there(op)?;
                if ends {
                    return wrong("what ends a block can only be its last");
                }
            }
            Put::After(op) => {
                self.there(op)?;
                if ends || self[op].kind.does() == Does::Ends {
                    return wrong("nothing comes after what ends a block");
                }
            }
            Put::InsteadOf(op) => {
                self.there(op)?;
                if ends != (self[op].kind.does() == Does::Ends) {
                    return wrong(format!(
                        "of {} and what takes its place only one ends the block",
                        self.told(op)
                    ));
                }
            }
            Put::Last(block) => {
                if !self.has_block(block) {
                    return Err(Refusal::Removed("the block".into()));
                }
                let last = self[block].last_op;
                if ends && last.is_some_and(|last| self[last].kind.does() == Does::Ends) {
                    return wrong("the block has an end already");
                }
            }
        }
        Ok(())
    }

    /// Whether the widths of a new operation are those its kind has, as far as
    /// that can be told, and a branch hands on what its blocks take.
    fn look_at_widths(&self, kind: &Kind, new: &New) -> Result<(), Refusal> {
        if new.bits.iter().any(|bits| *bits == 0 || *bits > 512) {
            return wrong(format!("`{}` makes a value of no width there is", new.name));
        }
        let taken = new.leads_to.iter().flat_map(|to| &self[*to].args);
        let taken: Vec<_> = taken.map(|value| self[*value].ty).collect();
        let first = match kind {
            Kind::Cf(Cf::Branch) => 0,
            Kind::Cf(Cf::CondBranch { .. } | Cf::Switch { .. }) => 1,
            _ => return self.look_at_computation(kind, new),
        };
        let handed = new.reads[first..].iter().map(|value| self[*value].ty);
        if handed.eq(taken) {
            Ok(())
        } else {
            wrong(format!(
                "`{}` hands on other than its blocks take",
                new.name
            ))
        }
    }

    fn look_at_computation(&self, kind: &Kind, new: &New) -> Result<(), Refusal> {
        if let (Kind::Pcode(Pcode::Const { value }), [bits]) = (kind, &new.bits[..])
            && *value & low_ones::<{ Number::BITS }, { Number::LIMBS }>(*bits) != *value
        {
            return wrong(format!("{value:#x} does not fit into {bits} bits"));
        }
        let Some(opcode) = kind.opcode() else {
            return Ok(());
        };
        let reads: Vec<_> = new.reads.iter().map(|value| self.bits_of(*value)).collect();
        let alike = !opcode.reads_one_width() || reads.windows(2).all(|two| two[0] == two[1]);
        let kept = !opcode.keeps_width() || reads.first() == Some(&new.bits.first().copied());
        if alike && kept {
            Ok(())
        } else {
            let (name, bits) = (&new.name, &new.bits[0]);
            let reads: Vec<_> = reads.iter().map(|bits| bits.unwrap_or_default()).collect();
            wrong(format!("`{name}` can't make {bits} bits of {reads:?}"))
        }
    }

    /// Whether values of these widths can be read in place of those of `op`.
    fn look_at_successor(&self, op: OpId, bits: &[u32]) -> Result<(), Refusal> {
        let old: Vec<u32> = self
            .results(op)
            .map(|value| self.bits_of(value).unwrap_or_default())
            .collect();
        if old == bits {
            return Ok(());
        }
        wrong(format!(
            "{} makes values of {old:?} bits, and what takes its place {bits:?}",
            self.told(op)
        ))
    }
}

/// Looking at the whole.
impl Function {
    /// Whether this still is a function: every block has an end, every branch
    /// hands on what its blocks take, and nothing is read on a way that did
    /// not come by where it is made. Gives the first thing amiss.
    ///
    /// # Errors
    ///
    /// The [`Fault`].
    pub fn check(&self) -> Result<(), Fault> {
        let Some(entry) = self.entry() else {
            return Ok(());
        };
        let reached = dominance::walk(self, entry).reached;
        let ops = self.operations();
        let mut order = Order::of(self, &ops);
        for op in ops {
            let runs = self
                .block_in(RegionId::TOP, self[op].block)
                .is_none_or(|block| reached[block.index()]);
            let misread = || order.misread(op);
            let amiss = self.misplaced(op);
            if let Some(what) = amiss.or_else(|| runs.then(misread).flatten()) {
                return Err(Fault {
                    at: self[op].at,
                    what: format!("{} {what}", self[op].kind.called()),
                });
            }
        }
        Ok(())
    }

    /// What is wrong with where an operation stands, or with what it hands on.
    fn misplaced(&self, op: OpId) -> Option<&'static str> {
        let ends = self[op].kind.does() == Does::Ends;
        if ends == self[op].next.is_none() {
            let amiss = "hands on other than its blocks take";
            return (!self.hands_what_is_taken(op)).then_some(amiss);
        }
        Some(if ends {
            "is not the last of its block"
        } else {
            "is the last of its block, and does not end it"
        })
    }
}

/// Which operation of a function comes before which.
struct Order<'a> {
    function: &'a Function,
    dominance: Dominance,
    /// The place of each operation among all of them, by its number.
    turns: Vec<usize>,
}

impl<'a> Order<'a> {
    /// For a function that has these operations, in this order.
    fn of(function: &'a Function, ops: &[OpId]) -> Self {
        let mut turns = vec![0; function.ops.len()];
        for (turn, op) in ops.iter().enumerate() {
            turns[op.index()] = turn;
        }
        Self {
            function,
            dominance: Dominance::default(),
            turns,
        }
    }

    /// What is wrong with the values an operation reads.
    fn misread(&mut self, op: OpId) -> Option<&'static str> {
        for value in &self.function[op].operands {
            if *value == ValueId::ERASED || !self.function.has_value(*value) {
                return Some("reads what was removed");
            }
            if !self.is_made_before(*value, op) {
                return Some("reads what is not made on every way to it");
            }
        }
        None
    }

    /// Whether a value is made on every way to an operation that reads it.
    fn is_made_before(&mut self, value: ValueId, op: OpId) -> bool {
        let function = self.function;
        let (Some(home), Some(block)) = (function.home(value), function[op].block) else {
            return false;
        };
        let around = function[home].region;
        let is_in_home =
            around.is_some_and(|region| function.block_in(region, Some(block)) == Some(home));
        match function.maker(value) {
            Some(maker) if is_in_home => {
                self.turns[maker.index()] < self.turns[op.index()] && !function.is_within(op, maker)
            }
            _ => self
                .dominance
                .dominates(function, home, block)
                .unwrap_or(false),
        }
    }
}

#[cfg(test)]
mod tests;

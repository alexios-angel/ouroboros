//! The forms of the instructions that were met.
//!
//! Some bits of an instruction tell what it does and how it finds what it works on.
//! The others are numbers: a register, a distance, an address, a constant. So nearly
//! every instruction of a program is like one met before, but for its numbers and for
//! where it is. [`Forms`] keeps the p-code of each such form with blanks in it, and
//! only fills in those.

use std::sync::atomic::{AtomicUsize, Ordering};

use ouro_core::Opcode;
use smallvec::{Array, SmallVec};

use super::emit::own;
use super::resolve::Resolver;
use super::steps::{Place, Step, run};
use super::table::Table;
use super::{Stop, decode};
use crate::Number;
use crate::context::Context;
use crate::evidence::{Evidence, Mark, first_bytes};
use crate::image::Image;
use crate::pcode::{Inputs, PcodeOp, Varnode};

/// How many forms are learned. A program has some that it uses again and again, and
/// they come early. To learn one takes as long as to decode a few instructions.
const MOST_LEARNED: usize = 1 << 15;

/// Most instructions have no more varnodes than this.
const USUAL_VARNODES: usize = 16;

/// A language, and the forms of its instructions that were met in one context.
///
/// Any number of threads may share it, and none of them waits for another.
pub struct Forms {
    image: Image,
    context: Context,
    /// By their marks the forms, and also what has none.
    table: Table<Option<Form>>,
    /// How many times a form was learned.
    learned: AtomicUsize,
    /// How many bytes the forms take that are kept.
    held: AtomicUsize,
}

/// What instructions have in common that differ only in their numbers and in where
/// they are.
pub(super) struct Form {
    pub length: u32,
    /// Every varnode of the operations, once. Its temporaries have no bits of an address in
    /// them.
    pub varnodes: SmallVec<[Varnode; 8]>,
    /// What puts the numbers into them.
    pub steps: SmallVec<[Step; 8]>,
    pub ops: SmallVec<[Op; 8]>,
}

/// An operation of a form. It names its varnodes by their places.
pub(super) struct Op {
    pub opcode: Opcode,
    pub output: Option<u8>,
    /// How many inputs there are.
    pub count: u8,
    pub inputs: [u8; 4],
}

impl Form {
    /// How many bytes it takes outside of itself, where its lists are longer than usual.
    fn bytes_outside(&self) -> usize {
        fn outside<A: Array>(list: &SmallVec<A>) -> usize {
            let bytes = list.capacity() * size_of::<A::Item>();
            if list.spilled() { bytes } else { 0 }
        }
        outside(&self.varnodes) + outside(&self.steps) + outside(&self.ops)
    }
}

impl Forms {
    /// A language with no form learned yet. Every instruction is decoded in `context`.
    #[must_use]
    pub fn new(image: Image, context: Context) -> Self {
        Self {
            image,
            context,
            table: Table::new(),
            learned: AtomicUsize::new(0),
            held: AtomicUsize::new(0),
        }
    }

    /// Decode the instruction at the start of `data`, which sits at `address`, and add
    /// its p-code to `ops`. Gives how many bytes the instruction takes.
    ///
    /// The p-code is what [`decode`] and [`Instruction::pcode`] give.
    ///
    /// # Errors
    ///
    /// As theirs. Nothing is added then.
    ///
    /// [`Instruction::pcode`]: super::Instruction::pcode
    pub fn pcode(&self, data: &[u8], address: u64, ops: &mut Vec<PcodeOp>) -> Result<u32, Stop> {
        let place = (data, address);
        let first = first_bytes(data);
        let filled = match self.table.find(first) {
            Some(form) => self.fill(form.as_ref(), place, ops),
            None => self.learn(place, first).and_then(|(mark, form)| {
                let filled = self.fill(form.as_ref(), place, ops);
                self.keep(mark, form);
                filled
            }),
        };
        filled.map_or_else(|| self.decode(place, ops), Ok)
    }

    /// How many bytes of memory the forms take now. The language is not counted.
    #[must_use]
    pub fn bytes(&self) -> usize {
        self.table.bytes() + self.held.load(Ordering::Relaxed)
    }

    /// Whether there is a form for the instruction at the start of `data`.
    #[cfg(test)]
    pub(super) fn has_form(&self, data: &[u8]) -> bool {
        let known = self.table.find(first_bytes(data));
        known.is_some_and(Option::is_some)
    }

    /// Keep a form for the instructions to come.
    fn keep(&self, mark: Mark, form: Option<Form>) {
        let lacks = size_of_val(&*mark.lacks);
        let bytes = size_of::<(Mark, Option<Form>)>() + lacks;
        let bytes = bytes + form.as_ref().map_or(0, Form::bytes_outside);
        if self.table.keep(mark, form) {
            self.held.fetch_add(bytes, Ordering::Relaxed);
        }
    }

    /// The same with a form. `None` when there is none, or when the p-code cannot be made,
    /// for a reason that decoding the instruction will find too.
    fn fill(
        &self,
        form: Option<&Form>,
        (data, address): (&[u8], u64),
        ops: &mut Vec<PcodeOp>,
    ) -> Option<u32> {
        let form = form.filter(|form| form.length as usize <= data.len())?;
        let mut varnodes: SmallVec<[Varnode; USUAL_VARNODES]> =
            SmallVec::from_slice(&form.varnodes);
        let varnodes = varnodes.as_mut_slice();
        own(varnodes, &self.image, address);
        let place = Place {
            image: &self.image,
            data,
            address,
            next_address: Number::from(address) + Number::from(form.length),
        };
        run(&form.steps, place, varnodes)?;
        let varnode = |place: u8| {
            let varnode = varnodes.get(usize::from(place)).copied();
            varnode.unwrap_or(Varnode::constant(0, 0))
        };
        ops.extend(form.ops.iter().map(|op| PcodeOp {
            opcode: op.opcode,
            output: op.output.map(varnode),
            inputs: Inputs::from_buf_and_len(op.inputs.map(varnode), usize::from(op.count)),
        }));
        Some(form.length)
    }

    /// The same without a form.
    fn decode(&self, place: (&[u8], u64), ops: &mut Vec<PcodeOp>) -> Result<u32, Stop> {
        let (data, address) = place;
        let found = decode(&self.image, data, address, self.context)?;
        let mut own = Vec::new();
        found.pcode(&self.image, data, address, &mut own)?;
        ops.append(&mut own);
        Ok(found.length())
    }

    /// What tells the instruction at the start of `data`, and its form if it has one.
    /// `None` when no mark can tell it, or when enough of them were learned.
    fn learn(&self, place: (&[u8], u64), first: u128) -> Option<(Mark, Option<Form>)> {
        if self.learned.load(Ordering::Relaxed) >= MOST_LEARNED {
            return None;
        }
        let (data, address) = place;
        let mut seen = Evidence::default();
        let mut resolver = Resolver::new(&self.image, data, address, self.context);
        resolver.seen = Some(&mut seen);
        let found = resolver.decode().ok()?;
        self.learned.fetch_add(1, Ordering::Relaxed);
        let view = found.view(&self.image, data, address);
        view.note_operands(&mut seen)?;
        let mark = seen.mark(first)?;
        let form = found.form(&self.image, place, mark.has.mask);
        Some((mark, form))
    }
}

#[cfg(test)]
mod tests;

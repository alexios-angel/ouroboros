//! The forms of the instructions that were met.
//!
//! Some bits of an instruction tell what it does and how it finds what it works on.
//! The others are numbers: a register, a distance, an address, a constant. So nearly
//! every instruction of a program is like one met before, but for its numbers and for
//! where it is. [`Forms`] keeps the p-code of each such form with blanks in it, and
//! only fills in those.

use std::sync::atomic::{AtomicUsize, Ordering};

use smallvec::{Array, SmallVec};

use super::emit::own_bits;
use super::fields::Fields;
use super::resolve::Resolver;
use super::steps::{Place, Step, run};
use super::table::Table;
use super::{Stop, decode};
use crate::Number;
use crate::context::Context;
use crate::evidence::{Evidence, Mark, first_bytes};
use crate::image::Image;
use crate::pcode::{Head, Pcode, Varnode};

/// How many forms are learned. A program has some that it uses again and again, and
/// they come early. To learn one takes as long as to decode a few instructions.
const MOST_LEARNED: usize = 1 << 15;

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
    /// The operations, and the varnodes of all of them.
    pub heads: SmallVec<[Head; 8]>,
    pub varnodes: SmallVec<[Blank; 16]>,
    /// What works out the numbers that are put into these. Few need any steps.
    pub fields: Fields,
    pub steps: Box<[Step]>,
}

/// A varnode of a form.
pub(super) struct Blank {
    /// As much of its offset as is the same for all instructions.
    pub offset: u64,
    pub size: u16,
    pub space: u8,
    /// Which of an instruction's numbers is put into it.
    pub number: u8,
}

/// The numbers that are put into the varnodes of one instruction.
pub(super) type Numbers = [u64; MOST_NUMBERS];

/// An instruction with more of them has no form.
pub(super) const MOST_NUMBERS: usize = 32;

/// The place of the number that changes nothing, of the one for temporaries, and of the
/// first that is worked out.
pub(super) const NOTHING: u8 = 0;
pub(super) const OWN_BITS: u8 = 1;
pub(super) const FIRST_NUMBER: u8 = 2;

impl Form {
    /// How many bytes it takes outside of itself, where its lists are longer than usual.
    fn bytes_outside(&self) -> usize {
        fn outside<A: Array>(list: &SmallVec<A>) -> usize {
            let bytes = list.capacity() * size_of::<A::Item>();
            if list.spilled() { bytes } else { 0 }
        }
        let fields = outside(&self.fields.list) + outside(&self.fields.entries);
        outside(&self.heads) + outside(&self.varnodes) + fields + size_of_val(&*self.steps)
    }
}

impl Blank {
    /// A varnode that the number at a place goes into. One that is worked out is all of its
    /// offset. `None` if the varnode is larger than any of an instruction.
    pub fn of(varnode: &Varnode, number: u8) -> Option<Self> {
        let is_known = number < FIRST_NUMBER;
        Some(Self {
            offset: if is_known { varnode.offset } else { 0 },
            size: varnode.size.try_into().ok()?,
            space: varnode.space.try_into().ok()?,
            number,
        })
    }

    /// The varnode with an instruction's number in it.
    fn filled(&self, numbers: &Numbers) -> Varnode {
        Varnode {
            space: self.space.into(),
            size: self.size.into(),
            offset: self.offset | numbers[usize::from(self.number) % MOST_NUMBERS],
        }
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
    pub fn pcode(&self, data: &[u8], address: u64, ops: &mut Pcode) -> Result<u32, Stop> {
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
        ops: &mut Pcode,
    ) -> Option<u32> {
        let form = form.filter(|form| form.length as usize <= data.len())?;
        let next_address = Number::from(address) + Number::from(form.length);
        let mut numbers = [0; MOST_NUMBERS];
        numbers[usize::from(OWN_BITS)] = own_bits(&self.image, address);
        form.fields.fill(data, next_address as u64, &mut numbers);
        let place = Place {
            image: &self.image,
            data,
            address,
            next_address,
        };
        run(&form.steps, place, &mut numbers)?;
        let varnodes = form.varnodes.iter().map(|blank| blank.filled(&numbers));
        ops.add(&form.heads, varnodes);
        Some(form.length)
    }

    /// The same without a form.
    fn decode(&self, place: (&[u8], u64), ops: &mut Pcode) -> Result<u32, Stop> {
        let (data, address) = place;
        let found = decode(&self.image, data, address, self.context)?;
        let mut own = Vec::new();
        found.pcode(&self.image, data, address, &mut own)?;
        ops.extend(&own);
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

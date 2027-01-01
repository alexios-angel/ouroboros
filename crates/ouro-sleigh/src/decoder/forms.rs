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
use super::needs::{ALL_FLAGS, Flags, MOST_FLAGS, Needs};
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
    /// The registers that are flags: of one byte, and part of no other.
    flags: Vec<Varnode>,
    /// By their marks the forms, and also what has none.
    table: Table<Option<Form>>,
    /// How many times a form was learned.
    learned: AtomicUsize,
    /// How many bytes the forms take that are kept.
    held: AtomicUsize,
}

/// One of the forms that are kept.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct FormId(u16);

/// What is found of an instruction.
#[derive(Clone, Copy, Debug)]
pub struct Found {
    /// How many bytes it takes.
    pub length: u32,
    /// Its form, if it has one. When no operation was added, they are still to be made.
    pub form: Option<FormId>,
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
    /// What the operations have to do with the flags.
    pub needs: Needs,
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
        let ops = outside(&self.heads) + outside(&self.varnodes) + outside(&self.needs.of_ops);
        ops + fields + size_of_val(&*self.steps)
    }

    /// The operations with nothing in their blanks.
    fn outline(&self) -> Pcode {
        let mut ops = Pcode::default();
        let varnodes = self.varnodes.iter();
        ops.add(
            &self.heads,
            varnodes.map(|blank| blank.filled(&[0; MOST_NUMBERS])),
        );
        ops
    }

    /// Add the operations with these numbers in them, as far as they are needed for some
    /// flags.
    fn add_to(&self, ops: &mut Pcode, wanted: Flags, numbers: &Numbers) {
        let fill = |blank: &Blank| blank.filled(numbers);
        if self.needs.are_all_needed(wanted) {
            return ops.add(&self.heads, self.varnodes.iter().map(fill));
        }
        let needed = self.heads.iter().zip(self.needs.needed(wanted));
        for (head, _) in needed.filter(|(_, is_needed)| *is_needed) {
            let own = &self.varnodes[head.start as usize..][..usize::from(head.count)];
            ops.add(&[Head { start: 0, ..*head }], own.iter().map(fill));
        }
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
    /// `flags` are the registers that are flags: of one byte, and part of no other.
    #[must_use]
    pub fn new(image: Image, context: Context, mut flags: Vec<Varnode>) -> Self {
        flags.truncate(MOST_FLAGS);
        Self {
            image,
            context,
            flags,
            table: Table::new(),
            learned: AtomicUsize::new(0),
            held: AtomicUsize::new(0),
        }
    }

    /// Read the instruction at the start of `data`, which sits at `address`.
    ///
    /// Its p-code is what [`decode`] and [`Instruction::pcode`] give, and is added to `ops`.
    /// Only what goes on to the next instruction for sure has to wait for it, until it is
    /// known which of its flags are read. [`Self::fill`] adds it then.
    ///
    /// # Errors
    ///
    /// As theirs. Nothing is added then.
    ///
    /// [`Instruction::pcode`]: super::Instruction::pcode
    pub fn read(&self, data: &[u8], address: u64, ops: &mut Pcode) -> Result<Found, Stop> {
        let place = (data, address);
        if let Some((id, form)) = self.form_of(place) {
            let (length, can_wait) = (form.length, form.needs.can_wait());
            if can_wait || self.add((form, ALL_FLAGS), place, ops).is_some() {
                let form = Some(id);
                return Ok(Found { length, form });
            }
        }
        let length = self.decode(place, ops)?;
        Ok(Found { length, form: None })
    }

    /// Add the p-code of an instruction that waits for it, without what is only there for
    /// flags that are not `wanted` after it.
    pub fn fill(&self, (form, wanted): (FormId, Flags), place: (&[u8], u64), ops: &mut Pcode) {
        if let Some(form) = self.kept(form) {
            let made = self.add((form, wanted), place, ops);
            debug_assert!(made.is_some(), "steps always lead to a number");
        }
    }

    /// The flags that are wanted before an instruction of a form, if these are after it.
    #[must_use]
    pub fn wanted_before(&self, form: FormId, after: Flags) -> Flags {
        let form = self.kept(form);
        form.map_or(ALL_FLAGS, |form| form.needs.before(after))
    }

    /// The operations of the instructions of a form, with nothing in place of what differs.
    #[must_use]
    pub fn outline(&self, form: FormId) -> Pcode {
        let form = self.kept(form);
        form.map(Form::outline).unwrap_or_default()
    }

    fn kept(&self, form: FormId) -> Option<&Form> {
        self.table.at(form.0)?.as_ref()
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
        known.is_some_and(|(_, form)| form.is_some())
    }

    /// The form of the instruction at a place. It is learned from the first that has it.
    fn form_of(&self, place: (&[u8], u64)) -> Option<(FormId, &Form)> {
        let first = first_bytes(place.0);
        let known = self.table.find(first);
        let (id, form) = known.or_else(|| {
            self.learn(place, first)?;
            self.table.find(first)
        })?;
        let form = form.as_ref();
        let form = form.filter(|form| form.length as usize <= place.0.len())?;
        Some((FormId(id), form))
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

    /// Add the p-code of an instruction of a form, as far as it is needed for these flags.
    /// `None` when it cannot be made, for a reason that decoding the instruction will find
    /// too.
    fn add(
        &self,
        (form, wanted): (&Form, Flags),
        (data, address): (&[u8], u64),
        ops: &mut Pcode,
    ) -> Option<()> {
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
        form.add_to(ops, wanted, &numbers);
        Some(())
    }

    /// The same without a form, for all flags. Gives how long the instruction is.
    fn decode(&self, place: (&[u8], u64), ops: &mut Pcode) -> Result<u32, Stop> {
        let (data, address) = place;
        let found = decode(&self.image, data, address, self.context)?;
        let mut own = Vec::new();
        found.pcode(&self.image, data, address, &mut own)?;
        ops.extend(&own);
        Ok(found.length())
    }

    /// Keep what tells the instruction at a place, and its form if it has one. `None` when
    /// no mark can tell it, or when enough of them were learned.
    fn learn(&self, place: (&[u8], u64), first: u128) -> Option<()> {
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
        let form = form.map(|form| Form {
            needs: self.needs_of(&form),
            ..form
        });
        self.keep(mark, form);
        Some(())
    }

    /// What the instructions of a form have to do with the flags.
    fn needs_of(&self, form: &Form) -> Needs {
        // Where a table has the place of a flag, nobody can tell which flag is read. What a
        // step looks up is not known here.
        let is_flag = |entry: &u16| self.flags.iter().any(|flag| flag.offset == (*entry).into());
        let is_lookup = |step: &Step| matches!(step, Step::Entry(_));
        if form.fields.entries.iter().any(is_flag) || form.steps.iter().any(is_lookup) {
            return Needs::everything();
        }
        let outline = form.outline();
        Needs::of(outline.all(), &self.flags, self.image.unique_space())
    }
}

#[cfg(test)]
mod tests;

//! What an operation carries besides what it reads, makes and leads to.
//!
//! On the Python side these are an operation's attributes and properties:
//! the address of the instruction it came from, the register a read reads,
//! where a call goes. `passes/pcode/flat.py` writes them as *records* (its
//! docstring has the layout), and operations that carry the same share one.
//!
//! The crate keeps them the same way. An operation holds the [`CarriedId`]
//! of its record, so asking whether two operations carry the same is asking
//! whether two numbers are equal.

use rustc_hash::FxHashMap;

use crate::kinds::{
    CALL, CALLIND, CALLOTHER, HIGH_CALL, HIGH_VAR, INPUT, JUMPIND, Kind, READ, WRITE,
};

/// A run of bytes in an address space: `VarnodeAttr` of `dialects/pcode.py`.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Place {
    /// Its space, by the space's place among the language's, or
    /// [`Place::STACK`].
    pub space: u32,
    /// Where in the space it starts. For a slot of the stack frame this is
    /// not the offset as it is counted: see [`Place::stack`].
    pub offset: u64,
    /// How many bytes it is.
    pub size: u32,
}

impl Place {
    /// The space the slots of the stack frame are in: `STACK` of
    /// `passes/pcode/ssa.py`. It is no space of the language, and so has no place
    /// among them.
    pub const STACK: u32 = u32::MAX;

    /// The bit that says whether a number is below zero.
    const SIGN: u64 = 1 << 63;

    /// A slot of the stack frame, `offset` bytes from where the stack pointer
    /// was when the function was entered.
    ///
    /// The offset may be below zero, and the slots are kept in order by it.
    /// It is held with its sign bit turned over: that puts the offsets below
    /// zero before the others when they are compared as the numbers they are
    /// held as. So what sorts places, and measures from one to another, need
    /// not tell a slot from a register.
    #[must_use]
    pub const fn stack(offset: i64, size: u32) -> Self {
        Self {
            space: Self::STACK,
            offset: offset as u64 ^ Self::SIGN,
            size,
        }
    }

    /// How far a slot of the stack frame is from the stack pointer on entry.
    /// None for a place that is no such slot.
    #[must_use]
    pub const fn stack_offset(self) -> Option<i64> {
        if self.space == Self::STACK {
            Some((self.offset ^ Self::SIGN) as i64)
        } else {
            None
        }
    }

    /// One past its last byte, when that is an offset there is.
    pub(crate) fn stop(self) -> Option<u64> {
        self.offset.checked_add(u64::from(self.size))
    }
}

/// The registers the operands of a call arrive in and those its results come
/// back in: `inputs` and `outputs` of a call in SSA form.
#[derive(Clone, PartialEq, Eq, Hash, Debug, Default)]
pub(crate) struct Registers {
    pub inputs: Vec<Place>,
    pub outputs: Vec<Place>,
}

/// What an operation carries besides the address it came from. Which of these
/// an operation may carry goes by its kind: [`More::fits`].
#[derive(Clone, PartialEq, Eq, Hash, Debug, Default)]
pub(crate) enum More {
    #[default]
    Nothing,
    /// `varnode` of a read, a write or an input.
    Place(Place),
    /// `target` of a call as decoded.
    Target(u64),
    /// A call in SSA form: its `target`, when it has one, and its registers.
    Registers {
        target: Option<u64>,
        registers: Registers,
    },
    /// `userop` of a `pcode.callother`: the number `flat.py` gave the name.
    Userop(u32),
    /// `targets` of a computed jump.
    Targets(Vec<u64>),
    /// `callee` of a `high.call`: the number `flat.py` gave the name.
    Named(u32),
    /// `offset` and `size` of a `high.var`: where an object in the stack
    /// frame starts, counted from the stack pointer on entry, and how many
    /// bytes it is.
    Variable { offset: i64, size: i64 },
    /// A call cut down to the arguments its callee takes: its `target`, when
    /// it has one, and the registers its results come back in (`outputs`).
    /// It no longer says which registers its operands arrive in.
    Outputs {
        target: Option<u64>,
        outputs: Vec<Place>,
    },
}

impl More {
    /// Whether an operation of `kind` may carry this: what `_record` of
    /// `flat.py` writes for an operation of the kind.
    pub(crate) fn fits(&self, kind: Kind) -> bool {
        match self {
            Self::Nothing => !matches!(
                kind,
                READ | WRITE | INPUT | CALL | CALLOTHER | JUMPIND | HIGH_CALL | HIGH_VAR
            ),
            Self::Place(_) => matches!(kind, READ | WRITE | INPUT),
            Self::Target(_) => kind == CALL,
            // A call of a known address says where it goes, and a computed
            // one does not.
            Self::Registers { target, .. } | Self::Outputs { target, .. } => match kind {
                CALL => target.is_some(),
                CALLIND => target.is_none(),
                _ => false,
            },
            Self::Userop(_) => kind == CALLOTHER,
            Self::Targets(_) => kind == JUMPIND,
            Self::Named(_) => kind == HIGH_CALL,
            Self::Variable { .. } => kind == HIGH_VAR,
        }
    }
}

/// All an operation carries.
#[derive(Clone, PartialEq, Eq, Hash, Debug, Default)]
pub(crate) struct Carried {
    /// The address of the instruction it came from: the attribute `at`.
    pub at: Option<u64>,
    pub more: More,
}

/// A record, by its place in [`Records`].
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub(crate) struct CarriedId(u32);

impl CarriedId {
    /// The record of an operation that carries nothing.
    pub(crate) const NOTHING: Self = Self(0);
    /// What an operation holds whose record was not written. The Python is
    /// asked what it carries, through `Host::extras`.
    pub(crate) const ASKED: Self = Self(u32::MAX);

    pub(crate) const fn index(self) -> usize {
        self.0 as usize
    }
}

/// The records of one function. Equal records have one id.
pub(crate) struct Records {
    records: Vec<Carried>,
    ids: FxHashMap<Carried, CarriedId>,
}

impl Records {
    pub(crate) fn new() -> Self {
        let mut ids = FxHashMap::default();
        ids.insert(Carried::default(), CarriedId::NOTHING);
        Self {
            records: vec![Carried::default()],
            ids,
        }
    }

    /// The id of a record, which is a new one if no record like it was met.
    pub(crate) fn id_of(&mut self, carried: Carried) -> CarriedId {
        if let Some(found) = self.ids.get(&carried) {
            return *found;
        }
        let id = CarriedId(self.records.len() as u32);
        self.records.push(carried.clone());
        self.ids.insert(carried, id);
        id
    }

    /// The record of an id. None for [`CarriedId::ASKED`].
    pub(crate) fn get(&self, id: CarriedId) -> Option<&Carried> {
        self.records.get(id.index())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn equal_records_have_one_id() {
        let mut records = Records::new();
        assert_eq!(records.id_of(Carried::default()), CarriedId::NOTHING);
        let place = Place {
            space: 1,
            offset: 8,
            size: 4,
        };
        let read = Carried {
            at: None,
            more: More::Place(place),
        };
        let first = records.id_of(read.clone());
        assert_ne!(first, CarriedId::NOTHING);
        assert_eq!(records.id_of(read.clone()), first);
        // The same place, noted at an address, is another record.
        let noted = Carried {
            at: Some(0x1000),
            ..read.clone()
        };
        assert_ne!(records.id_of(noted), first);
        assert_eq!(records.get(first), Some(&read));
        assert_eq!(records.get(CarriedId::ASKED), None);
    }

    #[test]
    fn each_kind_carries_what_its_class_has() {
        let place = More::Place(Place {
            space: 0,
            offset: 0,
            size: 8,
        });
        assert!(place.fits(READ) && place.fits(WRITE) && place.fits(INPUT));
        assert!(!place.fits(CALL) && !More::Nothing.fits(READ));
        assert!(More::Target(5).fits(CALL) && !More::Target(5).fits(CALLIND));
        let registers = |target| More::Registers {
            target,
            registers: Registers::default(),
        };
        assert!(registers(Some(5)).fits(CALL) && !registers(None).fits(CALL));
        assert!(registers(None).fits(CALLIND) && !registers(Some(5)).fits(CALLIND));
        // A computed call as decoded carries nothing, and a call always says where it goes.
        assert!(More::Nothing.fits(CALLIND) && !More::Nothing.fits(CALL));
        assert!(More::Userop(0).fits(CALLOTHER) && More::Targets(vec![]).fits(JUMPIND));
    }

    #[test]
    fn what_the_steps_after_ssa_form_make_carries_its_own() {
        let outputs = |target| More::Outputs {
            target,
            outputs: Vec::new(),
        };
        // A call cut down to its arguments says where it goes as it did before.
        assert!(outputs(Some(5)).fits(CALL) && !outputs(None).fits(CALL));
        assert!(outputs(None).fits(CALLIND) && !outputs(Some(5)).fits(CALLIND));
        assert!(!outputs(None).fits(HIGH_CALL));
        let variable = More::Variable {
            offset: -8,
            size: 8,
        };
        assert!(More::Named(0).fits(HIGH_CALL) && !More::Named(0).fits(CALL));
        assert!(variable.fits(HIGH_VAR) && !variable.fits(HIGH_CALL));
        // A call by name always has its name, and an object in the frame its place.
        assert!(!More::Nothing.fits(HIGH_CALL) && !More::Nothing.fits(HIGH_VAR));
    }

    #[test]
    fn stack_slots_are_in_the_order_of_their_offsets() {
        let offsets = [i64::MIN, -16, -1, 0, 1, 8, i64::MAX];
        let slots = offsets.map(|offset| Place::stack(offset, 8));
        assert!(slots.windows(2).all(|pair| pair[0].offset < pair[1].offset));
        assert_eq!(slots.map(Place::stack_offset), offsets.map(Some));
        assert!(slots.iter().all(|slot| slot.space == Place::STACK));
        // From one slot to another is as far as from one offset to the other.
        let (below, above) = (Place::stack(-8, 8), Place::stack(8, 4));
        assert_eq!(above.offset - below.offset, 16);
        assert_eq!(below.stop(), Some(Place::stack(0, 1).offset));
        // A slot that would end past the last offset there is has no end.
        assert_eq!(Place::stack(i64::MAX, 1).stop(), None);
        let register = Place {
            space: 2,
            offset: 8,
            size: 8,
        };
        assert_eq!(register.stack_offset(), None);
    }

    #[test]
    fn a_place_ends_where_its_bytes_do() {
        let place = |offset, size| Place {
            space: 0,
            offset,
            size,
        };
        assert_eq!(place(8, 4).stop(), Some(12));
        assert_eq!(place(u64::MAX, 1).stop(), None);
    }
}

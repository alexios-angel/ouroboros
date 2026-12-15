//! What an operation carries besides what it reads, makes and leads to.
//!
//! On the Python side these are an operation's attributes and properties:
//! the address of the instruction it came from, the register a read reads,
//! where a call goes. `passes/flat.py` writes them as *records* (its
//! docstring has the layout), and operations that carry the same share one.
//!
//! The crate keeps them the same way. An operation holds the [`CarriedId`]
//! of its record, so asking whether two operations carry the same is asking
//! whether two numbers are equal.

use rustc_hash::FxHashMap;

use crate::kinds::{CALL, CALLIND, CALLOTHER, INPUT, JUMPIND, Kind, READ, WRITE};

/// A run of bytes in an address space: `VarnodeAttr` of `dialects/pcode.py`.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Place {
    /// Its space, by the space's place among the language's.
    pub space: u32,
    /// Where in the space it starts.
    pub offset: u64,
    /// How many bytes it is.
    pub size: u32,
}

impl Place {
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
}

impl More {
    /// Whether an operation of `kind` may carry this: what `_record` of
    /// `flat.py` writes for an operation of the kind.
    pub(crate) fn fits(&self, kind: Kind) -> bool {
        match self {
            Self::Nothing => !matches!(kind, READ | WRITE | INPUT | CALL | CALLOTHER | JUMPIND),
            Self::Place(_) => matches!(kind, READ | WRITE | INPUT),
            Self::Target(_) => kind == CALL,
            Self::Registers { target, .. } => match kind {
                CALL => target.is_some(),
                CALLIND => target.is_none(),
                _ => false,
            },
            Self::Userop(_) => kind == CALLOTHER,
            Self::Targets(_) => kind == JUMPIND,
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

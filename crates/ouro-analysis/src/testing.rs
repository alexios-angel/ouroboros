//! What the tests of this crate share: a small made-up language, a program
//! that answers from a table, and short ways to write sets and operations.

use ouro_core::Opcode;
use std::rc::Rc;

use ouro_sleigh::pcode::{CONST_SPACE, Inputs, PcodeOp, Varnode};
use rustc_hash::FxHashMap;

use crate::Stop;
use crate::state::Key;
use crate::value_set::{Plain, Stack, ValueSet};
use crate::vsa::{Program, Told, ValueSets};

/// The space memory is in.
pub(crate) const RAM: u32 = 3;
/// The space the registers are in.
pub(crate) const REGISTER: u32 = 4;
/// A space whose numbers have their highest byte first.
pub(crate) const BIG: u32 = 5;
/// Where the stack pointer is among the registers.
pub(crate) const SP: u64 = 0x20;
/// A register a call changes.
pub(crate) const RESULT: u64 = 0x0;

/// A program that answers from what a test wrote down, and notes what it
/// was asked.
#[derive(Default)]
pub(crate) struct Table {
    /// What the file fixes, by address and size.
    pub fixed: FxHashMap<(u64, u32), Option<u128>>,
    /// The functions known to leave memory as it is.
    pub leaves: Vec<u64>,
    /// Every place the file was asked of, in order.
    pub asked: Vec<(u64, u32)>,
    /// Every function it was asked of, in order.
    pub called: Vec<u64>,
}

impl Program for Table {
    fn fixed(&mut self, address: u64, size: u32) -> Result<Option<u128>, Stop> {
        self.asked.push((address, size));
        Ok(self.fixed.get(&(address, size)).copied().flatten())
    }

    fn leaves_memory(&mut self, address: u64) -> Result<bool, Stop> {
        self.called.push(address);
        Ok(self.leaves.contains(&address))
    }
}

/// A language of 64 bits whose calls change one register and pop the
/// address they come back to.
pub(crate) fn told() -> Told {
    Told {
        ram: RAM,
        pointer: 64,
        sp: Key::of(&register(SP, 8)),
        killed: vec![Key::of(&register(RESULT, 8))],
        extra_pop: 8,
        bigendian: vec![false, false, false, false, false, true],
    }
}

pub(crate) fn sets<'a>(told: &'a Told, table: &'a mut Table) -> ValueSets<'a, Table> {
    ValueSets::new(told, table)
}

pub(crate) fn register(offset: u64, size: u32) -> Varnode {
    Varnode {
        space: REGISTER,
        size,
        offset,
    }
}

/// A register of the space whose numbers have their highest byte first.
pub(crate) fn wide_register(offset: u64, size: u32) -> Varnode {
    Varnode {
        space: BIG,
        size,
        offset,
    }
}

pub(crate) fn memory(offset: u64, size: u32) -> Varnode {
    Varnode {
        space: RAM,
        size,
        offset,
    }
}

pub(crate) fn constant(value: u64, size: u32) -> Varnode {
    Varnode {
        space: CONST_SPACE,
        size,
        offset: value,
    }
}

pub(crate) fn op(opcode: Opcode, output: Option<Varnode>, inputs: &[Varnode]) -> PcodeOp {
    PcodeOp {
        opcode,
        output,
        inputs: Inputs::from_slice(inputs),
    }
}

/// These plain numbers, listed.
pub(crate) fn numbers(listed: &[u128], bits: u32) -> Rc<ValueSet> {
    let set = Plain::of(listed.to_vec(), bits).expect("a set of these");
    Rc::new(ValueSet::Plain(set))
}

/// Plain numbers as an interval.
pub(crate) fn interval(bits: u32, stride: u128, low: u128, high: u128) -> Rc<ValueSet> {
    Rc::new(ValueSet::Plain(Plain {
        bits,
        stride,
        low,
        high,
        members: None,
    }))
}

/// These offsets from the stack pointer, as wide as an address.
pub(crate) fn offsets(listed: &[i128]) -> Rc<ValueSet> {
    let set = Stack::of(listed.to_vec(), 64).expect("some offsets");
    Rc::new(ValueSet::Stack(set.expect("few enough")))
}

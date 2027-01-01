//! What is known of a processor and its calling convention before any program
//! is looked at.

use ouro_core::Opcode;
use ouro_ir::{Conventions, Machine, Name, Place, StackArguments};
use ouro_sleigh::context::Context;
use ouro_sleigh::decoder::Forms;
use ouro_sleigh::image::{Image, ImageError};
use ouro_sleigh::pcode::{Op, Varnode};
use rustc_hash::FxHashMap;
use serde::Deserialize;

use crate::holders::Holders;
use crate::kernel::Kernel;
use crate::passing::Passing;

/// A processor and how its functions call one another.
pub struct Target {
    /// Its language, and the forms of its instructions that were met. Every function is
    /// decoded in one context, from its first instruction on.
    pub(crate) forms: Forms,
    pub(crate) machine: Machine,
    pub(crate) conventions: Conventions,
    /// The registers in which functions hand values to one another.
    pub(crate) passing: Passing,
    /// Those that can hold an address.
    pub(crate) holders: Holders,
    /// What each register is called.
    pub(crate) registers: FxHashMap<Place, String>,
    /// What the language calls the operations that only it knows, by their
    /// numbers.
    pub(crate) userops: Vec<Name>,
    /// How a program asks the kernel for something, where that is told.
    pub(crate) kernel: Option<Kernel>,
    /// The instructions of a test, which stand for what would be decoded: how
    /// many bytes each has, and its p-code.
    #[cfg(test)]
    pub(crate) code: std::sync::OnceLock<FxHashMap<u64, (u32, Vec<ouro_sleigh::pcode::PcodeOp>)>>,
}

/// Why a processor cannot be worked with.
#[derive(Debug, thiserror::Error)]
pub enum Untold {
    /// The decoder's tables cannot be read.
    #[error("the processor's description cannot be read: {0}")]
    Image(#[from] ImageError),
    /// What is told of the calling convention cannot be read.
    #[error("the calling convention cannot be read: {0}")]
    Conventions(#[from] serde_json::Error),
}

/// A place as it is written down: its space, its offset, its size.
pub(crate) type Written = (u32, u64, u32);

/// A register: the same, and what it is called.
type Register = (u32, u64, u32, String);

/// What is told of a processor and its calling convention, as it is written
/// down. The names are those of [`Conventions`] and [`Machine`], where each is
/// explained.
#[derive(Deserialize)]
struct Told {
    ram: u32,
    pointer_size: u32,
    context: Option<u128>,
    /// For each space, whether its numbers have their highest byte first.
    space_bigendian: Vec<bool>,
    bigendian: bool,
    register: Option<u32>,
    unique: Option<u32>,
    ranks: Vec<u32>,
    arguments: Vec<Written>,
    results: Vec<Written>,
    unaffected: Vec<Written>,
    pointer: Written,
    extra_pop: i64,
    integers: Vec<Written>,
    integer_result: Option<Written>,
    reals: Vec<Written>,
    by_place: bool,
    stack: Option<(i64, u32, bool)>,
    guards: Vec<String>,
    writes: Vec<(String, usize, usize)>,
    memory_bigendian: bool,
    entered: Vec<(Written, u64)>,
    registers: Vec<Register>,
    userops: Vec<String>,
    kernel: Option<Kernel>,
}

const fn place((space, offset, size): Written) -> Place {
    Place {
        space,
        offset,
        size,
    }
}

fn places(written: &[Written]) -> Vec<Place> {
    written.iter().copied().map(place).collect()
}

fn names(written: &[String]) -> Vec<Name> {
    written.iter().map(|name| name.as_str().into()).collect()
}

impl Target {
    /// Read a processor from the tables of its decoder and from what is told
    /// of its calling convention, which is JSON.
    ///
    /// # Errors
    ///
    /// [`Untold`], where one of them is not what it should be.
    pub fn read(image: &[u8], told: &[u8]) -> Result<Self, Untold> {
        let told: Told = serde_json::from_slice(told)?;
        let conventions = told.conventions();
        let context = Context(told.context.unwrap_or(0));
        Ok(Self {
            forms: Forms::new(Image::parse(image)?, context, flags_of(&told.registers)),
            machine: Machine {
                ram: told.ram,
                spaces: told.space_bigendian.len() as u32,
                pointer_size: told.pointer_size,
            },
            passing: Passing::of(&conventions),
            holders: Holders::of(&conventions, told.ram),
            conventions,
            registers: told.registers(),
            userops: names(&told.userops),
            kernel: told.kernel,
            #[cfg(test)]
            code: std::sync::OnceLock::new(),
        })
    }

    /// Whether a call leaves a register as it was.
    pub(crate) fn is_kept(&self, register: &Varnode) -> bool {
        let mut kept = self.conventions.unaffected.iter();
        kept.any(|kept| {
            let (space, offset, size) = (kept.space, kept.offset, kept.size);
            Varnode {
                space,
                size,
                offset,
            }
            .covers(register)
        })
    }

    /// The place that an operation writes. An operation that enters the kernel
    /// does not say itself that the answer comes back in a register.
    pub(crate) fn made_by(&self, op: Op<'_>) -> Option<Varnode> {
        if op.opcode != Opcode::CallOther || op.output.is_some() {
            return op.output.copied();
        }
        let kernel = self.kernel.as_ref()?;
        let is_entry = kernel.is_entered_by(op.inputs.first()?.offset);
        is_entry.then(|| kernel.result())
    }

    /// How many bytes of memory are taken now by what was learned of the processor's
    /// instructions. It is learned once for all threads.
    #[must_use]
    pub fn bytes_learned(&self) -> usize {
        self.forms.bytes()
    }
}

impl Told {
    fn conventions(&self) -> Conventions {
        let written =
            |(name, to, count): &(String, usize, usize)| (name.as_str().into(), *to, *count);
        Conventions {
            bigendian: self.bigendian,
            register: self.register,
            unique: self.unique,
            ranks: self.ranks.clone(),
            arguments: places(&self.arguments),
            results: places(&self.results),
            unaffected: places(&self.unaffected),
            pointer: place(self.pointer),
            extra_pop: self.extra_pop,
            integers: places(&self.integers),
            integer_result: self.integer_result.map(place),
            reals: places(&self.reals),
            by_place: self.by_place,
            stack: self.stack_arguments(),
            guards: names(&self.guards),
            writes: self.writes.iter().map(written).collect(),
            memory_bigendian: self.memory_bigendian,
            entered: self
                .entered
                .iter()
                .map(|(at, held)| (place(*at), *held))
                .collect(),
        }
    }

    fn stack_arguments(&self) -> Option<StackArguments> {
        self.stack.map(|(first, word, windows)| StackArguments {
            first,
            word,
            windows,
        })
    }

    fn registers(&self) -> FxHashMap<Place, String> {
        let named = self.registers.iter();
        named
            .map(|(space, offset, size, name)| (place((*space, *offset, *size)), name.clone()))
            .collect()
    }
}

/// The flags among some registers: those of one byte that are part of no other.
fn flags_of(registers: &[Register]) -> Vec<Varnode> {
    let all = registers.iter().map(|(space, offset, size, _)| Varnode {
        space: *space,
        size: *size,
        offset: *offset,
    });
    let all: Vec<_> = all.collect();
    let is_alone = |one: &&Varnode| all.iter().filter(|other| one.overlaps(other)).count() == 1;
    let flags = all.iter().filter(|one| one.size == 1).filter(is_alone);
    flags.copied().collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_register_of_one_byte_that_is_part_of_no_other_is_a_flag() {
        let registers = [(4, 0, 8), (4, 0, 1), (4, 8, 1), (4, 9, 2), (2, 9, 1)];
        let registers = registers.map(|(space, offset, size)| (space, offset, size, String::new()));
        let flags = flags_of(&registers);
        let places = flags.iter().map(|flag| (flag.space, flag.offset));
        assert!(places.eq([(4, 8), (2, 9)]));
    }
}

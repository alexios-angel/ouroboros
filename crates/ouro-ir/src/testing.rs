//! What the tests of more than one module share.

use ouro_core::Opcode;
use rustc_hash::FxHashMap;

use crate::number::{Number, mask};
use crate::{Called, Calls, Conventions, Count, Gives, Host, Place, Runs, Stop};

/// The spaces of the language these tests make their functions in.
pub(crate) const TEMPORARY: u32 = 1;
pub(crate) const REGISTER: u32 = 2;
pub(crate) const MEMORY: u32 = 3;
/// The function that reports an overwritten stack guard.
pub(crate) const GUARD: &str = "__stack_chk_fail";
/// A function that writes where its first argument says as many bytes as
/// its second says.
pub(crate) const WRITER: &str = "snprintf";

/// The names of the spaces, by their numbers.
pub(crate) fn spaces() -> [crate::Name; 4] {
    ["const", "unique", "register", "ram"].map(Into::into)
}

pub(crate) const fn register(offset: u64, size: u32) -> Place {
    Place {
        space: REGISTER,
        offset,
        size,
    }
}

/// Two registers for arguments, the first of them for the result, one a
/// callee keeps, and the stack pointer. The least significant byte comes
/// first, in a register and in memory.
pub(crate) fn conventions() -> Conventions {
    Conventions {
        bigendian: false,
        register: Some(REGISTER),
        unique: Some(TEMPORARY),
        ranks: vec![0, 3, 2, 1],
        arguments: vec![register(0, 8), register(8, 8)],
        results: vec![register(0, 8)],
        unaffected: vec![register(16, 8)],
        pointer: register(32, 8),
        extra_pop: 0,
        integers: vec![register(0, 8), register(8, 8)],
        integer_result: Some(register(0, 8)),
        reals: vec![register(64, 16)],
        guards: vec![GUARD.into()],
        writes: vec![(WRITER.into(), 0, 1)],
        memory_bigendian: false,
        entered: vec![],
    }
}

/// What a test's program says of a callee it does not know.
pub(crate) const NOBODY: Called = Called {
    name: None,
    count: Count::AsSet,
    gives: Gives::Unknown,
};

/// One thing [`Callees`] was asked.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Question {
    At(u64),
    Through(u64),
    Nobody,
    Overwrites(u64),
    Conversions(u64),
    Depth,
}

/// A program as a test says it is: the functions at addresses, what is
/// imported at slots, which registers functions leave changed, and how
/// many values the format texts at addresses ask for. Of anything else it
/// knows nothing. It keeps what it was asked, in order.
#[derive(Default)]
pub(crate) struct Callees {
    pub at: FxHashMap<u64, Called>,
    pub through: FxHashMap<u64, Called>,
    pub overwrites: FxHashMap<u64, Runs>,
    pub formats: FxHashMap<u64, u32>,
    pub depth: i64,
    pub asked: Vec<Question>,
}

impl Calls for Callees {
    fn at(&mut self, target: u64) -> Result<Called, Stop> {
        self.asked.push(Question::At(target));
        Ok(self.at.get(&target).cloned().unwrap_or(NOBODY))
    }

    fn through(&mut self, slot: u64) -> Result<Called, Stop> {
        self.asked.push(Question::Through(slot));
        Ok(self.through.get(&slot).cloned().unwrap_or(NOBODY))
    }

    fn nobody(&mut self) -> Result<Called, Stop> {
        self.asked.push(Question::Nobody);
        Ok(NOBODY)
    }

    fn overwrites(&mut self, target: u64) -> Result<Option<Runs>, Stop> {
        self.asked.push(Question::Overwrites(target));
        Ok(self.overwrites.get(&target).cloned())
    }

    fn conversions(&mut self, address: u64) -> Result<Option<u32>, Stop> {
        self.asked.push(Question::Conversions(address));
        Ok(self.formats.get(&address).copied())
    }

    fn depth(&mut self) -> Result<i64, Stop> {
        self.asked.push(Question::Depth);
        Ok(self.depth)
    }
}

/// A host that can add, take away and multiply, which is all the tests
/// fold. Of any other computation it says what `evaluate` says of one it
/// does not work out.
pub(crate) struct Arithmetic;

impl Host for Arithmetic {
    fn evaluate(
        &mut self,
        opcode: Opcode,
        values: &[Number],
        _: &[u32],
        size: u32,
    ) -> Result<Option<Number>, Stop> {
        let mask = mask(size).ok_or(Stop::NotRepeated("too wide for this test"))?;
        let operate: fn(Number, Number) -> Number = match opcode {
            Opcode::IntAdd => Number::wrapping_add,
            Opcode::IntSub => Number::wrapping_sub,
            Opcode::IntMult => Number::wrapping_mul,
            _ => return Ok(None),
        };
        Ok(values
            .iter()
            .copied()
            .reduce(operate)
            .map(|found| found & mask))
    }

    fn extras(&mut self, _: u32) -> Result<u32, Stop> {
        Ok(0)
    }
}

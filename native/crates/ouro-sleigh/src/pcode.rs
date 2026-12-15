//! The values p-code is made of.
//!
//! These are `Varnode` and `RawPcodeOp` of `src/ouroboros/sleigh/types.py`.

use smallvec::SmallVec;

/// The index of the constant space in every language.
pub const CONST_SPACE: u32 = 0;

/// A run of bytes in an address space, or a constant when the space is zero.
#[derive(Clone, Copy, PartialEq, Eq, Hash, Debug)]
pub struct Varnode {
    /// Index of the address space.
    pub space: u32,
    /// Size in bytes.
    pub size: u32,
    /// Where it starts in its space, or the constant's value.
    pub offset: u64,
}

impl Varnode {
    /// A constant of `size` bytes.
    #[must_use]
    pub const fn constant(value: u64, size: u32) -> Self {
        Self {
            space: CONST_SPACE,
            size,
            offset: value,
        }
    }
}

/// Most operations have at most this many inputs; one with more keeps them on the heap.
pub type Inputs = SmallVec<[Varnode; 4]>;

/// One p-code operation exactly as the instruction's specification wrote it.
#[derive(Clone, PartialEq, Eq, Hash, Debug)]
pub struct PcodeOp {
    /// The operation's number, as `types.OPCODES` names it.
    pub opcode: u32,
    /// Where the result goes, when there is one.
    pub output: Option<Varnode>,
    /// What it reads.
    pub inputs: Inputs,
}

/// The operations the decoder writes itself. All others pass through from the
/// language's templates as numbers.
pub mod opcode {
    /// The instruction has no p-code in its specification.
    pub const UNIMPLEMENTED: u32 = 0;
    /// Read memory through a pointer.
    pub const LOAD: u32 = 2;
    /// Write memory through a pointer.
    pub const STORE: u32 = 3;
    /// Add two integers.
    pub const INT_ADD: u32 = 19;
}

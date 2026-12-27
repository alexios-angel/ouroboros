//! The p-code numbers this crate asks for by name (`sleigh/types.py`, `OPCODES`).

#![allow(missing_docs, reason = "each is the p-code operation of that name")]

pub const COPY: u32 = 1;
pub const LOAD: u32 = 2;
pub const STORE: u32 = 3;
pub const CBRANCH: u32 = 5;
pub const BRANCHIND: u32 = 6;
pub const CALL: u32 = 7;
pub const CALLIND: u32 = 8;
pub const CALLOTHER: u32 = 9;
pub const INT_EQUAL: u32 = 11;
pub const INT_NOTEQUAL: u32 = 12;
pub const INT_SLESS: u32 = 13;
pub const INT_SLESSEQUAL: u32 = 14;
pub const INT_LESS: u32 = 15;
pub const INT_LESSEQUAL: u32 = 16;
pub const INT_ZEXT: u32 = 17;
pub const INT_SEXT: u32 = 18;
pub const INT_ADD: u32 = 19;
pub const INT_SUB: u32 = 20;
pub const INT_CARRY: u32 = 21;
pub const INT_SCARRY: u32 = 22;
pub const INT_SBORROW: u32 = 23;
pub const INT_2COMP: u32 = 24;
pub const INT_NEGATE: u32 = 25;
pub const INT_XOR: u32 = 26;
pub const INT_AND: u32 = 27;
pub const INT_OR: u32 = 28;
pub const INT_LEFT: u32 = 29;
pub const INT_RIGHT: u32 = 30;
pub const INT_SRIGHT: u32 = 31;
pub const INT_MULT: u32 = 32;
pub const INT_DIV: u32 = 33;
pub const INT_SDIV: u32 = 34;
pub const INT_REM: u32 = 35;
pub const INT_SREM: u32 = 36;
pub const BOOL_NEGATE: u32 = 37;
pub const BOOL_XOR: u32 = 38;
pub const BOOL_AND: u32 = 39;
pub const BOOL_OR: u32 = 40;
pub const PIECE: u32 = 62;
pub const SUBPIECE: u32 = 63;
pub const POPCOUNT: u32 = 72;
pub const LZCOUNT: u32 = 73;

/// The names of the numbers above, for a test on the Python side to hold
/// against `sleigh/types.py`.
pub const NAMES: &[(&str, u32)] = &[
    ("COPY", COPY),
    ("LOAD", LOAD),
    ("STORE", STORE),
    ("CBRANCH", CBRANCH),
    ("BRANCHIND", BRANCHIND),
    ("CALL", CALL),
    ("CALLIND", CALLIND),
    ("CALLOTHER", CALLOTHER),
    ("INT_EQUAL", INT_EQUAL),
    ("INT_NOTEQUAL", INT_NOTEQUAL),
    ("INT_SLESS", INT_SLESS),
    ("INT_SLESSEQUAL", INT_SLESSEQUAL),
    ("INT_LESS", INT_LESS),
    ("INT_LESSEQUAL", INT_LESSEQUAL),
    ("INT_ZEXT", INT_ZEXT),
    ("INT_SEXT", INT_SEXT),
    ("INT_ADD", INT_ADD),
    ("INT_SUB", INT_SUB),
    ("INT_CARRY", INT_CARRY),
    ("INT_SCARRY", INT_SCARRY),
    ("INT_SBORROW", INT_SBORROW),
    ("INT_2COMP", INT_2COMP),
    ("INT_NEGATE", INT_NEGATE),
    ("INT_XOR", INT_XOR),
    ("INT_AND", INT_AND),
    ("INT_OR", INT_OR),
    ("INT_LEFT", INT_LEFT),
    ("INT_RIGHT", INT_RIGHT),
    ("INT_SRIGHT", INT_SRIGHT),
    ("INT_MULT", INT_MULT),
    ("INT_DIV", INT_DIV),
    ("INT_SDIV", INT_SDIV),
    ("INT_REM", INT_REM),
    ("INT_SREM", INT_SREM),
    ("BOOL_NEGATE", BOOL_NEGATE),
    ("BOOL_XOR", BOOL_XOR),
    ("BOOL_AND", BOOL_AND),
    ("BOOL_OR", BOOL_OR),
    ("PIECE", PIECE),
    ("SUBPIECE", SUBPIECE),
    ("POPCOUNT", POPCOUNT),
    ("LZCOUNT", LZCOUNT),
];

/// The last number that names an operation.
pub const LAST: u32 = 74;
/// The one number below [`LAST`] that names none.
pub const UNNAMED: u32 = 45;

/// Whether `code` names an operation. The Python fails when it looks up the
/// name of one that does not.
#[must_use]
pub const fn is_named(code: u32) -> bool {
    code <= LAST && code != UNNAMED
}

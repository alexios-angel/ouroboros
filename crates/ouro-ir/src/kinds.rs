//! What an operation is, as a number, and what its class settles of it.
//!
//! `passes/pcode/flat.py` gives every operation a *kind*: the p-code number of a
//! computation (`sleigh/types.py`, `OPCODES`), one of the numbers below for
//! the classes this crate knows by name, or [`OTHER`] and upward for any
//! other class, in the order `flat.py` wrote their facts.

/// The kind of an operation.
pub type Kind = u32;

/// `pcode.const`: a number.
pub const CONST: Kind = 200;
/// `pcode.bool`: whether a flag is set, as one bit.
pub const BOOL: Kind = 201;
/// `pcode.load`: memory read through a pointer.
pub const LOAD: Kind = 202;
/// `cf.br`: go to one block, handing it its arguments.
pub const BRANCH: Kind = 203;
/// `cf.cond_br`: go to one of two blocks by a condition.
pub const SPLIT: Kind = 204;
/// `pcode.read`: what a register or a temporary holds now.
pub const READ: Kind = 205;
/// `pcode.write`: a value put into a register or a temporary.
pub const WRITE: Kind = 206;
/// `pcode.input`: what a register held when the function was entered.
pub const INPUT: Kind = 207;
/// `pcode.undef`: a value nothing is known about.
pub const UNDEF: Kind = 208;
/// `pcode.store`: memory written through a pointer.
pub const STORE: Kind = 209;
/// `pcode.call`: a call of a known address.
pub const CALL: Kind = 210;
/// `pcode.callind`: a call of a computed address, its first operand.
pub const CALLIND: Kind = 211;
/// `pcode.callother`: something the processor does that p-code has no
/// operation for.
pub const CALLOTHER: Kind = 212;
/// `pcode.branch`: go to one block, as decoded. It hands nothing on.
pub const JUMP: Kind = 213;
/// `pcode.cbranch`: go to one of two blocks by a flag, as decoded.
pub const CJUMP: Kind = 214;
/// `pcode.branchind`: a computed jump to one of the blocks it names.
pub const JUMPIND: Kind = 215;
/// `pcode.return`: leave the function.
pub const RETURN: Kind = 216;
/// `high.call`: a call of a function known by name, with the arguments it
/// really takes.
pub const HIGH_CALL: Kind = 217;
/// `high.var`: the address of an object that lives in the stack frame.
pub const HIGH_VAR: Kind = 218;
/// `cf.switch`: go to one of several blocks by a number, or to a default.
/// Structuring makes every branch of its own one of these.
pub const SWITCH: Kind = 219;
/// `scf.if`: one of two regions is run, by a condition.
pub const IF: Kind = 220;
/// `scf.while`: a loop. Its first region says whether to go round again,
/// and its second is run before each further round.
pub const WHILE: Kind = 221;
/// `scf.index_switch`: one of several regions is run, by a number.
pub const INDEX_SWITCH: Kind = 222;
/// `scf.yield`: the end of a region, giving the values the region makes.
pub const YIELD: Kind = 223;
/// `scf.condition`: the end of a loop's first region, saying whether the
/// loop goes round again and with what.
pub const CONDITION: Kind = 224;
/// `arith.constant`: a number that structuring made for itself.
pub const ARITH_CONSTANT: Kind = 225;
/// `arith.trunci`: the low bits of a number.
pub const TRUNCI: Kind = 226;
/// `arith.xori`: exclusive or.
pub const XORI: Kind = 227;
/// `ub.poison`: a value of a way that is never taken.
pub const POISON: Kind = 228;
/// `arith.index_castui`: a number as an index, for `scf.index_switch`.
pub const INDEX_CAST: Kind = 229;
/// `func.return`: the end of a block nothing can reach, after a loop that
/// nothing leaves.
pub const FUNC_RETURN: Kind = 230;
/// The first of the kinds given to classes this crate knows nothing more of.
pub const OTHER: Kind = 1000;

/// The last of the kinds `passes/pcode/flat.py` writes by name. The kinds from
/// there to [`OTHER`] are of structured control flow, which is only made
/// here.
pub const LAST_WRITTEN: Kind = HIGH_VAR;

/// A kind below this is the p-code number of a computation.
const COMPUTATIONS: Kind = 200;

/// The p-code numbers this crate asks for by name.
pub mod opcode {
    #![allow(missing_docs, reason = "each is the p-code operation of that name")]

    // These ten are no computations. Lifting makes of each an operation of a
    // class of its own, or branches by it.
    pub const UNIMPLEMENTED: u32 = 0;
    pub const LOAD: u32 = 2;
    pub const STORE: u32 = 3;
    pub const BRANCH: u32 = 4;
    pub const CBRANCH: u32 = 5;
    pub const BRANCHIND: u32 = 6;
    pub const CALL: u32 = 7;
    pub const CALLIND: u32 = 8;
    pub const CALLOTHER: u32 = 9;
    pub const RETURN: u32 = 10;

    pub const COPY: u32 = 1;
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
    pub const INT_REM: u32 = 35;
    pub const BOOL_NEGATE: u32 = 37;
    pub const BOOL_XOR: u32 = 38;
    pub const BOOL_AND: u32 = 39;
    pub const BOOL_OR: u32 = 40;
    pub const FLOAT_EQUAL: u32 = 41;
    pub const FLOAT_NOTEQUAL: u32 = 42;
    pub const FLOAT_LESS: u32 = 43;
    pub const FLOAT_LESSEQUAL: u32 = 44;
    pub const FLOAT_NAN: u32 = 46;
    pub const ROUND: u32 = 59;
    pub const PIECE: u32 = 62;
    pub const SUBPIECE: u32 = 63;
}

/// The names of the numbers in [`opcode`], for a test on the Python side to
/// hold against `sleigh/types.py`.
pub const OPCODE_NAMES: &[(&str, u32)] = &[
    ("UNIMPLEMENTED", opcode::UNIMPLEMENTED),
    ("LOAD", opcode::LOAD),
    ("STORE", opcode::STORE),
    ("BRANCH", opcode::BRANCH),
    ("CBRANCH", opcode::CBRANCH),
    ("BRANCHIND", opcode::BRANCHIND),
    ("CALL", opcode::CALL),
    ("CALLIND", opcode::CALLIND),
    ("CALLOTHER", opcode::CALLOTHER),
    ("RETURN", opcode::RETURN),
    ("COPY", opcode::COPY),
    ("INT_EQUAL", opcode::INT_EQUAL),
    ("INT_NOTEQUAL", opcode::INT_NOTEQUAL),
    ("INT_SLESS", opcode::INT_SLESS),
    ("INT_SLESSEQUAL", opcode::INT_SLESSEQUAL),
    ("INT_LESS", opcode::INT_LESS),
    ("INT_LESSEQUAL", opcode::INT_LESSEQUAL),
    ("INT_ZEXT", opcode::INT_ZEXT),
    ("INT_SEXT", opcode::INT_SEXT),
    ("INT_ADD", opcode::INT_ADD),
    ("INT_SUB", opcode::INT_SUB),
    ("INT_CARRY", opcode::INT_CARRY),
    ("INT_SCARRY", opcode::INT_SCARRY),
    ("INT_SBORROW", opcode::INT_SBORROW),
    ("INT_2COMP", opcode::INT_2COMP),
    ("INT_NEGATE", opcode::INT_NEGATE),
    ("INT_XOR", opcode::INT_XOR),
    ("INT_AND", opcode::INT_AND),
    ("INT_OR", opcode::INT_OR),
    ("INT_LEFT", opcode::INT_LEFT),
    ("INT_RIGHT", opcode::INT_RIGHT),
    ("INT_SRIGHT", opcode::INT_SRIGHT),
    ("INT_MULT", opcode::INT_MULT),
    ("INT_DIV", opcode::INT_DIV),
    ("INT_REM", opcode::INT_REM),
    ("BOOL_NEGATE", opcode::BOOL_NEGATE),
    ("BOOL_XOR", opcode::BOOL_XOR),
    ("BOOL_AND", opcode::BOOL_AND),
    ("BOOL_OR", opcode::BOOL_OR),
    ("FLOAT_EQUAL", opcode::FLOAT_EQUAL),
    ("FLOAT_NOTEQUAL", opcode::FLOAT_NOTEQUAL),
    ("FLOAT_LESS", opcode::FLOAT_LESS),
    ("FLOAT_LESSEQUAL", opcode::FLOAT_LESSEQUAL),
    ("FLOAT_NAN", opcode::FLOAT_NAN),
    ("ROUND", opcode::ROUND),
    ("PIECE", opcode::PIECE),
    ("SUBPIECE", opcode::SUBPIECE),
];

/// The name xDSL has for the class of each kind above, for a test on the
/// Python side to hold against `_NAMED` of `passes/pcode/flat.py`.
pub const CLASS_NAMES: &[(&str, Kind)] = &[
    ("pcode.const", CONST),
    ("pcode.bool", BOOL),
    ("pcode.load", LOAD),
    ("cf.br", BRANCH),
    ("cf.cond_br", SPLIT),
    ("pcode.read", READ),
    ("pcode.write", WRITE),
    ("pcode.input", INPUT),
    ("pcode.undef", UNDEF),
    ("pcode.store", STORE),
    ("pcode.call", CALL),
    ("pcode.callind", CALLIND),
    ("pcode.callother", CALLOTHER),
    ("pcode.branch", JUMP),
    ("pcode.cbranch", CJUMP),
    ("pcode.branchind", JUMPIND),
    ("pcode.return", RETURN),
    ("high.call", HIGH_CALL),
    ("high.var", HIGH_VAR),
];

/// The name xDSL has for the class of each kind that is only made here, for
/// a test on the Python side to hold against `passes/pcode/flat.py`.
pub const MADE_NAMES: &[(&str, Kind)] = &[
    ("cf.switch", SWITCH),
    ("scf.if", IF),
    ("scf.while", WHILE),
    ("scf.index_switch", INDEX_SWITCH),
    ("scf.yield", YIELD),
    ("scf.condition", CONDITION),
    ("arith.constant", ARITH_CONSTANT),
    ("arith.trunci", TRUNCI),
    ("arith.xori", XORI),
    ("ub.poison", POISON),
    ("arith.index_castui", INDEX_CAST),
    ("func.return", FUNC_RETURN),
];

/// Whether a kind is a computation: it works one value out of its inputs and
/// does nothing else (`Compute` in `dialects/pcode.py`).
#[must_use]
pub const fn is_computation(kind: Kind) -> bool {
    kind < COMPUTATIONS
}

/// Whether the two inputs of a computation may change places: `COMMUTATIVE` of
/// `passes/pcode/rules.py`.
#[must_use]
pub const fn is_commutative(kind: Kind) -> bool {
    use opcode::{
        BOOL_AND, BOOL_OR, BOOL_XOR, INT_ADD, INT_AND, INT_CARRY, INT_EQUAL, INT_MULT,
        INT_NOTEQUAL, INT_OR, INT_SCARRY, INT_XOR,
    };
    matches!(
        kind,
        INT_ADD
            | INT_MULT
            | INT_AND
            | INT_OR
            | INT_XOR
            | INT_EQUAL
            | INT_NOTEQUAL
            | BOOL_AND
            | BOOL_OR
            | BOOL_XOR
            | INT_CARRY
            | INT_SCARRY
    )
}

/// Whether a computation's result can only be zero or one: `TRUTH` of
/// `passes/pcode/rules.py`.
#[must_use]
pub const fn is_truth(kind: Kind) -> bool {
    use opcode::{
        BOOL_AND, BOOL_NEGATE, BOOL_OR, BOOL_XOR, FLOAT_EQUAL, FLOAT_LESS, FLOAT_LESSEQUAL,
        FLOAT_NAN, FLOAT_NOTEQUAL, INT_CARRY, INT_EQUAL, INT_LESS, INT_LESSEQUAL, INT_NOTEQUAL,
        INT_SBORROW, INT_SCARRY, INT_SLESS, INT_SLESSEQUAL,
    };
    matches!(
        kind,
        INT_EQUAL
            | INT_NOTEQUAL
            | INT_LESS
            | INT_LESSEQUAL
            | INT_SLESS
            | INT_SLESSEQUAL
            | INT_CARRY
            | INT_SCARRY
            | INT_SBORROW
            | BOOL_NEGATE
            | BOOL_AND
            | BOOL_OR
            | BOOL_XOR
            | FLOAT_EQUAL
            | FLOAT_NOTEQUAL
            | FLOAT_LESS
            | FLOAT_LESSEQUAL
            | FLOAT_NAN
    )
}

/// What the class of an operation settles of it: `_Facts` of
/// `passes/graph/simplify_regions.py`.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Facts {
    /// How many successors it hands values to: one or two for the two
    /// branches, none for anything else.
    pub hands: u8,
    /// Whether it ends a block.
    pub ends: bool,
    /// Whether it is dead once nothing reads its results.
    pub dead_unread: bool,
}

impl Facts {
    /// A computation, a constant or a flag: it only makes its result.
    pub const COMPUTES: Self = Self {
        hands: 0,
        ends: false,
        dead_unread: true,
    };

    /// It does something besides making its results, so it stays when
    /// nothing reads them.
    pub const ACTS: Self = Self {
        hands: 0,
        ends: false,
        dead_unread: false,
    };

    /// It ends a block and hands nothing on.
    pub const ENDS: Self = Self {
        hands: 0,
        ends: true,
        dead_unread: false,
    };

    /// The facts of a kind this crate knows by name. `flat.py` checks them
    /// against the class's own traits before it writes the kind.
    ///
    /// An operation that holds regions is dead once nothing reads it only
    /// when nothing in its regions acts. That is asked of the operation, and
    /// what is said of its kind here is for one whose regions do act.
    #[must_use]
    pub const fn named(kind: Kind) -> Option<Self> {
        Some(match kind {
            LOAD | READ | WRITE | STORE | CALL | CALLIND | CALLOTHER | HIGH_CALL | IF | WHILE
            | INDEX_SWITCH => Self::ACTS,
            // The Python's clean-ups know only the two branches below for
            // ones that hand values on, so to them a switch hands none.
            JUMP | CJUMP | JUMPIND | RETURN | SWITCH | YIELD | CONDITION | FUNC_RETURN => {
                Self::ENDS
            }
            BRANCH => Self {
                hands: 1,
                ends: true,
                dead_unread: false,
            },
            SPLIT => Self {
                hands: 2,
                ends: true,
                dead_unread: false,
            },
            CONST | BOOL | INPUT | UNDEF | HIGH_VAR | ARITH_CONSTANT | TRUNCI | XORI | POISON
            | INDEX_CAST => Self::COMPUTES,
            _ if is_computation(kind) => Self::COMPUTES,
            _ => return None,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_names_are_of_their_own_numbers() {
        let mut seen = std::collections::HashSet::new();
        for (name, number) in OPCODE_NAMES {
            // A p-code number is below every kind of a class known by name.
            assert!(*number < COMPUTATIONS, "{name}");
            assert!(seen.insert(number), "{name} shares its number");
        }
    }

    #[test]
    fn only_the_two_branches_hand_values_on() {
        assert_eq!(Facts::named(BRANCH).map(|facts| facts.hands), Some(1));
        assert_eq!(Facts::named(SPLIT).map(|facts| facts.hands), Some(2));
        assert_eq!(Facts::named(opcode::INT_ADD), Some(Facts::COMPUTES));
        assert_eq!(
            Facts::named(LOAD).map(|facts| facts.dead_unread),
            Some(false)
        );
        assert_eq!(Facts::named(OTHER), None);
        assert_eq!(Facts::named(FUNC_RETURN + 1), None);
    }

    #[test]
    fn every_class_that_is_only_made_here_has_its_facts() {
        let mut seen = std::collections::HashSet::new();
        for (name, kind) in MADE_NAMES {
            assert!((LAST_WRITTEN + 1..OTHER).contains(kind), "{name}");
            assert!(Facts::named(*kind).is_some(), "{name}");
            assert!(seen.insert(kind), "{name} shares its kind");
        }
        assert_eq!(seen.len() as u32, FUNC_RETURN - LAST_WRITTEN);
        assert_eq!(Facts::named(SWITCH), Some(Facts::ENDS));
        assert_eq!(Facts::named(POISON), Some(Facts::COMPUTES));
    }

    #[test]
    fn every_class_known_by_name_has_its_facts() {
        let mut seen = std::collections::HashSet::new();
        for (name, kind) in CLASS_NAMES {
            assert!(!is_computation(*kind) && *kind <= LAST_WRITTEN, "{name}");
            assert!(Facts::named(*kind).is_some(), "{name}");
            assert!(seen.insert(kind), "{name} shares its kind");
        }
        assert_eq!(Facts::named(INPUT), Some(Facts::COMPUTES));
        assert_eq!(Facts::named(STORE), Some(Facts::ACTS));
        assert_eq!(Facts::named(RETURN), Some(Facts::ENDS));
        // A call by name may do anything, and the address of an object in
        // the frame is only worked out.
        assert_eq!(Facts::named(HIGH_CALL), Some(Facts::ACTS));
        assert_eq!(Facts::named(HIGH_VAR), Some(Facts::COMPUTES));
    }
}

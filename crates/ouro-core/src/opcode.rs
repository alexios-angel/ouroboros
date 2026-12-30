//! The operations of p-code, by their numbers.
//!
//! The numbers are Ghidra's: compiled language files hold them. Every crate
//! that works with p-code asks for an operation by its name here, so a
//! `match` over them is checked for the ones it forgot.

macro_rules! opcodes {
    ($($(#[doc = $doc:literal])+ $variant:ident = $number:literal, $name:literal;)*) => {
        /// What one p-code operation does.
        #[derive(Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Debug)]
        #[repr(u8)]
        pub enum Opcode {
            $($(#[doc = $doc])+ $variant = $number,)*
        }

        impl Opcode {
            /// Every operation, in the order of their numbers.
            pub const ALL: &'static [Self] = &[$(Self::$variant,)*];

            /// The operation with a number, if one has it.
            #[must_use]
            pub const fn from_number(number: u32) -> Option<Self> {
                match number {
                    $($number => Some(Self::$variant),)*
                    _ => None,
                }
            }

            /// Its name, as p-code is written: `INT_ADD`.
            #[must_use]
            pub const fn name(self) -> &'static str {
                match self {
                    $(Self::$variant => $name,)*
                }
            }

            /// Its name in this enum: `IntAdd`.
            #[must_use]
            pub const fn variant(self) -> &'static str {
                match self {
                    $(Self::$variant => stringify!($variant),)*
                }
            }

            /// What it does, in words.
            #[must_use]
            pub const fn about(self) -> &'static str {
                match self {
                    $(Self::$variant => concat!($($doc, "\n"),+),)*
                }
            }
        }
    };
}

opcodes! {
    /// The instruction has no p-code in its specification.
    Unimplemented = 0, "UNIMPLEMENTED";
    /// The input itself.
    Copy = 1, "COPY";
    /// What memory holds at an address.
    Load = 2, "LOAD";
    /// Put a value into memory.
    Store = 3, "STORE";
    /// Go to an address.
    Branch = 4, "BRANCH";
    /// Go to an address if a flag is set.
    CBranch = 5, "CBRANCH";
    /// Go to an address that was worked out.
    BranchInd = 6, "BRANCHIND";
    /// Call the function at an address.
    Call = 7, "CALL";
    /// Call a function whose address was worked out.
    CallInd = 8, "CALLIND";
    /// Something the processor does that p-code has no operation for.
    CallOther = 9, "CALLOTHER";
    /// Leave the function.
    Return = 10, "RETURN";
    /// Whether two numbers are the same.
    IntEqual = 11, "INT_EQUAL";
    /// Whether two numbers differ.
    IntNotEqual = 12, "INT_NOTEQUAL";
    /// Whether the first is less, both taken with a sign.
    IntSLess = 13, "INT_SLESS";
    /// Whether the first is no greater, both taken with a sign.
    IntSLessEqual = 14, "INT_SLESSEQUAL";
    /// Whether the first is less, neither taken with a sign.
    IntLess = 15, "INT_LESS";
    /// Whether the first is no greater, neither taken with a sign.
    IntLessEqual = 16, "INT_LESSEQUAL";
    /// Made wider with zeros.
    IntZExt = 17, "INT_ZEXT";
    /// Made wider with copies of the sign.
    IntSExt = 18, "INT_SEXT";
    /// The sum.
    IntAdd = 19, "INT_ADD";
    /// The difference.
    IntSub = 20, "INT_SUB";
    /// Whether a sum is too large without a sign.
    IntCarry = 21, "INT_CARRY";
    /// Whether a sum is out of range with a sign.
    IntSCarry = 22, "INT_SCARRY";
    /// Whether a difference is out of range with a sign.
    IntSBorrow = 23, "INT_SBORROW";
    /// The number with its sign changed.
    IntNegative = 24, "INT_2COMP";
    /// Every bit turned over.
    IntNot = 25, "INT_NEGATE";
    /// The bits that only one of the two has.
    IntXor = 26, "INT_XOR";
    /// The bits that both have.
    IntAnd = 27, "INT_AND";
    /// The bits that either has.
    IntOr = 28, "INT_OR";
    /// Shifted up.
    IntLeft = 29, "INT_LEFT";
    /// Shifted down, with zeros coming in.
    IntRight = 30, "INT_RIGHT";
    /// Shifted down, with copies of the sign coming in.
    IntSRight = 31, "INT_SRIGHT";
    /// The product.
    IntMult = 32, "INT_MULT";
    /// The quotient, neither taken with a sign.
    IntDiv = 33, "INT_DIV";
    /// The quotient, both taken with a sign.
    IntSDiv = 34, "INT_SDIV";
    /// What a division leaves, neither taken with a sign.
    IntRem = 35, "INT_REM";
    /// What a division leaves, both taken with a sign.
    IntSRem = 36, "INT_SREM";
    /// The other truth value.
    BoolNot = 37, "BOOL_NEGATE";
    /// Whether one of two flags is set, and not both.
    BoolXor = 38, "BOOL_XOR";
    /// Whether both flags are set.
    BoolAnd = 39, "BOOL_AND";
    /// Whether either flag is set.
    BoolOr = 40, "BOOL_OR";
    /// Whether two floating-point numbers are the same.
    FloatEqual = 41, "FLOAT_EQUAL";
    /// Whether two floating-point numbers differ.
    FloatNotEqual = 42, "FLOAT_NOTEQUAL";
    /// Whether the first floating-point number is less.
    FloatLess = 43, "FLOAT_LESS";
    /// Whether the first floating-point number is no greater.
    FloatLessEqual = 44, "FLOAT_LESSEQUAL";
    /// Whether it is no number.
    FloatNan = 46, "FLOAT_NAN";
    /// The floating-point sum.
    FloatAdd = 47, "FLOAT_ADD";
    /// The floating-point quotient.
    FloatDiv = 48, "FLOAT_DIV";
    /// The floating-point product.
    FloatMult = 49, "FLOAT_MULT";
    /// The floating-point difference.
    FloatSub = 50, "FLOAT_SUB";
    /// The floating-point number with its sign changed.
    FloatNeg = 51, "FLOAT_NEG";
    /// The floating-point number without its sign.
    FloatAbs = 52, "FLOAT_ABS";
    /// The square root.
    FloatSqrt = 53, "FLOAT_SQRT";
    /// A whole number as a floating-point one.
    IntToFloat = 54, "INT2FLOAT";
    /// A floating-point number of another width.
    FloatToFloat = 55, "FLOAT2FLOAT";
    /// A floating-point number as a whole one, cut towards zero.
    Trunc = 56, "TRUNC";
    /// Rounded up.
    Ceil = 57, "CEIL";
    /// Rounded down.
    Floor = 58, "FLOOR";
    /// Rounded to the nearest.
    Round = 59, "ROUND";
    /// The value of the way that was taken. Only Ghidra's own passes make one.
    MultiEqual = 60, "MULTIEQUAL";
    /// A value that something else may have changed. Only Ghidra's own passes make one.
    Indirect = 61, "INDIRECT";
    /// Two numbers side by side: the high part first.
    Piece = 62, "PIECE";
    /// Some bytes of a number, from a given one up.
    SubPiece = 63, "SUBPIECE";
    /// The same bits as another type.
    Cast = 64, "CAST";
    /// A pointer some elements further on.
    PtrAdd = 65, "PTRADD";
    /// A pointer to a field.
    PtrSub = 66, "PTRSUB";
    /// An address from a segment and an offset.
    SegmentOp = 67, "SEGMENTOP";
    /// Something in the constant pool.
    CPoolRef = 68, "CPOOLREF";
    /// Memory for a new object.
    New = 69, "NEW";
    /// Some bits put into a number.
    Insert = 70, "INSERT";
    /// Some bits taken out of a number, made wider with zeros.
    ZPull = 71, "ZPULL";
    /// How many bits are set.
    PopCount = 72, "POPCOUNT";
    /// How many zeros there are above the highest bit that is set.
    LzCount = 73, "LZCOUNT";
    /// Some bits taken out of a number, made wider with copies of the sign.
    SPull = 74, "SPULL";
}

impl Opcode {
    /// Its number in a compiled language file.
    #[must_use]
    pub const fn number(self) -> u32 {
        self as u32
    }

    /// Whether it works one value out of its inputs and does nothing else.
    #[must_use]
    pub const fn is_computation(self) -> bool {
        !matches!(
            self,
            Self::Unimplemented
                | Self::Load
                | Self::Store
                | Self::Branch
                | Self::CBranch
                | Self::BranchInd
                | Self::Call
                | Self::CallInd
                | Self::CallOther
                | Self::Return
                | Self::MultiEqual
                | Self::Indirect
        )
    }

    /// What each input of a computation is, in order. `*` before a name says
    /// any number of them.
    #[must_use]
    pub const fn inputs(self) -> &'static [&'static str] {
        match self {
            Self::Piece => &["high", "low"],
            Self::SubPiece => &["input", "skipped"],
            Self::Insert
            | Self::ZPull
            | Self::SPull
            | Self::PtrAdd
            | Self::PtrSub
            | Self::SegmentOp
            | Self::CPoolRef
            | Self::New => &["*inputs"],
            Self::Copy
            | Self::IntZExt
            | Self::IntSExt
            | Self::IntNegative
            | Self::IntNot
            | Self::BoolNot
            | Self::FloatNan
            | Self::FloatNeg
            | Self::FloatAbs
            | Self::FloatSqrt
            | Self::IntToFloat
            | Self::FloatToFloat
            | Self::Trunc
            | Self::Ceil
            | Self::Floor
            | Self::Round
            | Self::Cast
            | Self::PopCount
            | Self::LzCount => &["input"],
            _ => &["left", "right"],
        }
    }

    /// Whether the two inputs of a computation are of one width.
    #[must_use]
    pub const fn reads_one_width(self) -> bool {
        self.inputs().len() == 2
            && !matches!(
                self,
                Self::Piece | Self::SubPiece | Self::IntLeft | Self::IntRight | Self::IntSRight
            )
    }

    /// How wide what a computation makes is, where that needs no telling: as
    /// its `first` input, as `all` of them side by side, or a `flag`, which
    /// is a byte. Else nothing.
    #[must_use]
    pub const fn width(self) -> &'static str {
        match self {
            Self::Piece => "all",
            Self::IntEqual
            | Self::IntNotEqual
            | Self::IntLess
            | Self::IntLessEqual
            | Self::IntSLess
            | Self::IntSLessEqual
            | Self::IntCarry
            | Self::IntSCarry
            | Self::IntSBorrow
            | Self::FloatEqual
            | Self::FloatNotEqual
            | Self::FloatLess
            | Self::FloatLessEqual
            | Self::FloatNan => "flag",
            _ if self.keeps_width() => "first",
            _ => "",
        }
    }

    /// Whether what a computation makes is as wide as its first input.
    #[must_use]
    pub const fn keeps_width(self) -> bool {
        matches!(
            self,
            Self::Copy
                | Self::IntAdd
                | Self::IntSub
                | Self::IntNegative
                | Self::IntNot
                | Self::IntXor
                | Self::IntAnd
                | Self::IntOr
                | Self::IntLeft
                | Self::IntRight
                | Self::IntSRight
                | Self::IntMult
                | Self::IntDiv
                | Self::IntSDiv
                | Self::IntRem
                | Self::IntSRem
                | Self::BoolNot
                | Self::BoolXor
                | Self::BoolAnd
                | Self::BoolOr
                | Self::FloatAdd
                | Self::FloatDiv
                | Self::FloatMult
                | Self::FloatSub
                | Self::FloatNeg
                | Self::FloatAbs
                | Self::FloatSqrt
                | Self::Ceil
                | Self::Floor
                | Self::Round
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_operation_is_found_by_its_number() {
        for opcode in Opcode::ALL {
            assert_eq!(Opcode::from_number(opcode.number()), Some(*opcode));
        }
        assert_eq!(Opcode::IntAdd.number(), 19);
        assert_eq!(Opcode::IntAdd.name(), "INT_ADD");
        // One number between two others has no operation, and neither has any past the last.
        assert_eq!(Opcode::from_number(45), None);
        assert_eq!(Opcode::from_number(75), None);
    }
}

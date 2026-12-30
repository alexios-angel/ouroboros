//! What is known of a computation by its opcode alone: which inputs it has,
//! and how wide what it makes is.

use super::Opcode;

impl Opcode {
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

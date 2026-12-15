//! The operations an expression node can be.

/// One operation.
///
/// The numbers are how Python names an operation when it hands a node over:
/// `OPS` in `src/ouroboros/solver/native.py` lists the same names in the same
/// order. A new operation is added at the end of both.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[repr(u8)]
pub(crate) enum Op {
    Const = 0,
    Var = 1,
    Not = 2,
    And = 3,
    Or = 4,
    Xor = 5,
    Add = 6,
    Sub = 7,
    Mul = 8,
    Shl = 9,
    Lshr = 10,
    Ashr = 11,
    Udiv = 12,
    Urem = 13,
    Eq = 14,
    Ult = 15,
    Slt = 16,
    Ite = 17,
    Extract = 18,
    Concat = 19,
    Zext = 20,
    Sext = 21,
}

impl Op {
    /// Every operation, each at the place of its number.
    const ALL: [Op; 22] = [
        Op::Const,
        Op::Var,
        Op::Not,
        Op::And,
        Op::Or,
        Op::Xor,
        Op::Add,
        Op::Sub,
        Op::Mul,
        Op::Shl,
        Op::Lshr,
        Op::Ashr,
        Op::Udiv,
        Op::Urem,
        Op::Eq,
        Op::Ult,
        Op::Slt,
        Op::Ite,
        Op::Extract,
        Op::Concat,
        Op::Zext,
        Op::Sext,
    ];

    /// The operation Python gave this number, if it gave it to one.
    pub(crate) fn numbered(number: u8) -> Option<Op> {
        Self::ALL.get(usize::from(number)).copied()
    }

    /// How many operands the operation takes.
    pub(crate) fn operands(self) -> usize {
        match self {
            Op::Const | Op::Var => 0,
            Op::Not | Op::Extract | Op::Zext | Op::Sext => 1,
            Op::And
            | Op::Or
            | Op::Xor
            | Op::Add
            | Op::Sub
            | Op::Mul
            | Op::Shl
            | Op::Lshr
            | Op::Ashr
            | Op::Udiv
            | Op::Urem
            | Op::Eq
            | Op::Ult
            | Op::Slt
            | Op::Concat => 2,
            Op::Ite => 3,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::Op;

    #[test]
    fn an_operation_is_found_by_its_own_number() {
        for (number, &op) in Op::ALL.iter().enumerate() {
            assert_eq!(op as usize, number, "{op:?} is out of place in `ALL`");
            assert_eq!(Op::numbered(number as u8), Some(op));
        }
    }

    #[test]
    fn a_number_past_the_last_is_no_operation() {
        assert_eq!(Op::numbered(Op::ALL.len() as u8), None);
        assert_eq!(Op::numbered(u8::MAX), None);
    }
}

//! The expression nodes Python has handed over, kept from one question to the
//! next.
//!
//! A node is known by its place here. Its operands were handed over before it,
//! so they lie at lower places, and going up the places meets every node after
//! its operands.

use crate::Refused;
use crate::ops::Op;
use crate::words::bytes_for;

/// In a node's operand places: it has no operand here.
pub(crate) const NO_OPERAND: i32 = -1;

/// Nodes as Python hands them over. `ops`, `widths` and `values` have one
/// entry a node, `args` has three, and `values` of a constant counts into
/// `consts`.
pub(crate) struct Incoming<'a> {
    pub(crate) ops: &'a [u8],
    pub(crate) widths: &'a [u32],
    pub(crate) args: &'a [i32],
    pub(crate) values: &'a [i64],
    pub(crate) consts: &'a [u8],
}

/// Every node that is kept.
#[derive(Default)]
pub(crate) struct Store {
    pub(crate) ops: Vec<Op>,
    widths: Vec<u32>,
    /// A node's operands by their places, and `NO_OPERAND` where it has none.
    pub(crate) args: Vec<[i32; 3]>,
    /// For a constant, where its bytes start in `consts`; for a slice, its
    /// lowest bit; for anything else, nothing.
    pub(crate) values: Vec<i64>,
    /// The bytes of every constant, the lowest byte first.
    pub(crate) consts: Vec<u8>,
}

impl Store {
    /// How many nodes are kept.
    pub(crate) fn len(&self) -> usize {
        self.ops.len()
    }

    /// The width of the node at `at`, in bits.
    pub(crate) fn width(&self, at: usize) -> usize {
        self.widths[at] as usize
    }

    /// The constant at `at` as a number. It is 128 bits wide at most.
    pub(crate) fn constant(&self, at: usize) -> u128 {
        let start = self.values[at] as usize;
        let size = bytes_for(self.width(at));
        let mut bytes = [0_u8; 16];
        bytes[..size].copy_from_slice(&self.consts[start..start + size]);
        u128::from_le_bytes(bytes)
    }

    /// Take in nodes that are to lie from `base` on. One malformed node, and
    /// none is taken.
    pub(crate) fn extend(&mut self, base: usize, new: &Incoming) -> Result<(), Refused> {
        let count = new.ops.len();
        let whole =
            new.widths.len() == count && new.values.len() == count && new.args.len() == 3 * count;
        if base != self.len() || !whole {
            return Err(Refused);
        }
        for at in 0..count {
            match well_formed(new, base, at) {
                Ok(op) => self.ops.push(op),
                Err(refused) => {
                    self.ops.truncate(base);
                    return Err(refused);
                }
            }
        }
        // The new constants go after those that are kept, so their places move by that much.
        let moved = self.consts.len() as i64;
        self.widths.extend_from_slice(new.widths);
        // Three operand places a node; `whole` above says none is left over.
        self.args.extend_from_slice(new.args.as_chunks::<3>().0);
        self.values.extend(
            new.values
                .iter()
                .zip(&self.ops[base..])
                .map(|(&value, &op)| {
                    if op == Op::Const {
                        value + moved
                    } else {
                        value
                    }
                }),
        );
        self.consts.extend_from_slice(new.consts);
        Ok(())
    }
}

/// The operation of the new node at `at`, when the node is one the layers can
/// work on without checking it again: a known operation of some width, each
/// operand it takes lying before it, and a value that fits what it is.
fn well_formed(new: &Incoming, base: usize, at: usize) -> Result<Op, Refused> {
    let op = Op::numbered(new.ops[at]).ok_or(Refused)?;
    let used = op.operands();
    for (place, &arg) in new.args[3 * at..3 * at + 3].iter().enumerate() {
        let fine = if place < used {
            usize::try_from(arg).is_ok_and(|arg| arg < base + at)
        } else {
            arg == NO_OPERAND
        };
        if !fine {
            return Err(Refused);
        }
    }
    let width = new.widths[at] as usize;
    let value = new.values[at];
    let fits = match op {
        Op::Const => usize::try_from(value)
            .is_ok_and(|start| start.saturating_add(bytes_for(width)) <= new.consts.len()),
        Op::Extract => value >= 0,
        _ => true,
    };
    if width == 0 || !fits {
        Err(Refused)
    } else {
        Ok(op)
    }
}

#[cfg(test)]
mod tests {
    use super::{Incoming, NO_OPERAND, Store};
    use crate::Refused;
    use crate::ops::Op;

    const NONE: i32 = NO_OPERAND;

    /// A constant of one byte, then an unknown, then their sum.
    fn three_nodes() -> Incoming<'static> {
        Incoming {
            ops: &[Op::Const as u8, Op::Var as u8, Op::Add as u8],
            widths: &[8, 8, 8],
            args: &[NONE, NONE, NONE, NONE, NONE, NONE, 0, 1, NONE],
            values: &[0, 0, 0],
            consts: &[0x2a],
        }
    }

    #[test]
    fn nodes_are_kept_in_the_order_they_come() {
        let mut store = Store::default();
        assert_eq!(store.extend(0, &three_nodes()), Ok(()));
        assert_eq!(store.len(), 3);
        assert_eq!(store.ops, [Op::Const, Op::Var, Op::Add]);
        assert_eq!(store.constant(0), 0x2a);
        assert_eq!(store.args[2], [0, 1, NONE]);
    }

    #[test]
    fn a_later_constant_finds_its_own_bytes() {
        let mut store = Store::default();
        store.extend(0, &three_nodes()).unwrap();
        let more = Incoming {
            ops: &[Op::Const as u8],
            widths: &[16],
            args: &[NONE; 3],
            values: &[0],
            consts: &[0x34, 0x12],
        };
        assert_eq!(store.extend(3, &more), Ok(()));
        assert_eq!(store.constant(3), 0x1234);
        assert_eq!(store.constant(0), 0x2a);
    }

    #[test]
    fn nodes_for_another_place_are_refused() {
        let mut store = Store::default();
        assert_eq!(store.extend(1, &three_nodes()), Err(Refused));
        assert_eq!(store.len(), 0);
    }

    /// Each way a node can be malformed, alone: the well-formed nodes before it are not kept either.
    #[test]
    fn one_malformed_node_and_none_is_taken() {
        let good = three_nodes();
        let unknown_operation = Incoming {
            ops: &[0, 1, 22],
            ..three_nodes()
        };
        let operand_not_before_it = Incoming {
            args: &[NONE, NONE, NONE, NONE, NONE, NONE, 0, 2, NONE],
            ..three_nodes()
        };
        let operand_missing = Incoming {
            args: &[NONE, NONE, NONE, NONE, NONE, NONE, 0, NONE, NONE],
            ..three_nodes()
        };
        let operand_too_many = Incoming {
            args: &[NONE, NONE, NONE, NONE, NONE, NONE, 0, 1, 1],
            ..three_nodes()
        };
        let no_width = Incoming {
            widths: &[8, 8, 0],
            ..three_nodes()
        };
        let constant_past_the_bytes = Incoming {
            widths: &[9, 8, 8],
            ..three_nodes()
        };
        let constant_before_the_bytes = Incoming {
            values: &[-1, 0, 0],
            ..three_nodes()
        };
        for (name, bad) in [
            ("an unknown operation", unknown_operation),
            (
                "an operand that is not before its node",
                operand_not_before_it,
            ),
            ("an operand that is missing", operand_missing),
            ("an operand too many", operand_too_many),
            ("no width", no_width),
            ("a constant past the bytes", constant_past_the_bytes),
            ("a constant before the bytes", constant_before_the_bytes),
        ] {
            let mut store = Store::default();
            assert_eq!(store.extend(0, &bad), Err(Refused), "{name} was taken");
            assert_eq!(store.len(), 0, "{name} left nodes behind");
            assert_eq!(store.extend(0, &good), Ok(()), "{name} spoiled the store");
        }
    }

    #[test]
    fn a_slice_may_not_start_below_bit_zero() {
        let slice = |low| Incoming {
            ops: &[Op::Var as u8, Op::Extract as u8],
            widths: &[8, 4],
            args: &[NONE, NONE, NONE, 0, NONE, NONE],
            values: if low { &[0, -1] } else { &[0, 4] },
            consts: &[],
        };
        assert_eq!(Store::default().extend(0, &slice(true)), Err(Refused));
        assert_eq!(Store::default().extend(0, &slice(false)), Ok(()));
    }
}

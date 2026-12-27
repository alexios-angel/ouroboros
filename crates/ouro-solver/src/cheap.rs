//! The answers that need no search: the cheap layers of `check` in `solve.py`.
//!
//! First its four guesses: give every unknown a likely value and see whether
//! every condition holds (`evaluate` of `expr.py`). Then `known_bits`: follow
//! which single bits are surely zero or surely one, and see whether that
//! alone rules a condition out.
//!
//! Both work on words of 128 bits; a question with a wider value is refused.

use crate::Refused;
use crate::layout::Layout;
use crate::ops::Op;
use crate::store::Store;
use crate::words::{WORD, bytes_for, fold, mask, signed};

/// What every unknown is worth while the conditions are weighed.
pub(crate) enum Given<'a> {
    /// Zero.
    Zero,
    /// Every bit set.
    Full,
    /// One.
    One,
    /// Each unknown something else: its place among the names, and two.
    Place,
    /// The values handed over, one for each name.
    Told(&'a [u128]),
}

/// The four guesses of `_guesses` in `solve.py`, in its order.
const GUESSES: [Given; 4] = [Given::Zero, Given::Full, Given::One, Given::Place];

/// What the cheap layers found.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Cheaply {
    /// Nothing: the question needs a search.
    Nothing,
    /// The conditions all hold under the guess of this number, counted from 1.
    Guess(u8),
    /// Single bits rule the conditions out.
    RuledOut,
}

/// The bits of a value that are surely zero, and those that are surely one.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
struct Known {
    zeros: u128,
    ones: u128,
}

/// Nothing is known.
const UNKNOWN: Known = Known { zeros: 0, ones: 0 };

/// The cheap layers, and what they keep by node from one question to the next.
#[derive(Default)]
pub(crate) struct Cheap {
    /// By node: what it is worth under the values now given.
    worth: Vec<u128>,
    /// By node: the bits of it that are known.
    known: Vec<Known>,
}

impl Cheap {
    /// The guesses and then the known bits, as `check` tries them.
    pub(crate) fn answer(&mut self, store: &Store, layout: &Layout) -> Result<Cheaply, Refused> {
        if layout.wide() {
            return Err(Refused);
        }
        for (number, guess) in (1..).zip(&GUESSES) {
            if self.weigh(store, layout, guess) {
                return Ok(Cheaply::Guess(number));
            }
        }
        Ok(if self.ruled_out(store, layout) {
            Cheaply::RuledOut
        } else {
            Cheaply::Nothing
        })
    }

    /// Whether every condition holds when the named unknowns have the values
    /// in `told`: little-endian, each as many whole bytes as its width needs.
    pub(crate) fn fits(
        &mut self,
        store: &Store,
        layout: &Layout,
        told: &[u8],
    ) -> Result<bool, Refused> {
        if layout.wide() {
            return Err(Refused);
        }
        let mut values = Vec::with_capacity(layout.named().len());
        let mut rest = told;
        for &named in layout.named() {
            let (bytes, after) = rest
                .split_at_checked(bytes_for(store.width(named as usize)))
                .ok_or(Refused)?;
            let mut whole = [0_u8; 16];
            whole[..bytes.len()].copy_from_slice(bytes);
            values.push(u128::from_le_bytes(whole));
            rest = after;
        }
        if !rest.is_empty() {
            return Err(Refused);
        }
        Ok(self.weigh(store, layout, &Given::Told(&values)))
    }

    /// Whether every condition is one when the unknowns are worth what `given`
    /// says. This is `evaluate` of `expr.py` over the nodes of the question.
    fn weigh(&mut self, store: &Store, layout: &Layout, given: &Given) -> bool {
        if self.worth.len() < store.len() {
            self.worth.resize(store.len(), 0);
        }
        for (root, nodes) in layout.conditions() {
            for &at in nodes {
                let node = at as usize;
                self.worth[node] =
                    self.worth_of(store, layout, node, given) & mask(store.width(node));
            }
            if self.worth[root] != 1 {
                return false;
            }
        }
        true
    }

    /// What the node at `node` is worth, before it is cut to its width. Its
    /// operands are worked out already.
    fn worth_of(&self, store: &Store, layout: &Layout, node: usize, given: &Given) -> u128 {
        let args = &store.args[node];
        let got = |which: usize| self.worth[args[which] as usize];
        let width_of = |which: usize| store.width(args[which] as usize);
        match store.ops[node] {
            Op::Const => store.constant(node),
            Op::Var => match given {
                Given::Zero => 0,
                Given::Full => u128::MAX,
                Given::One => 1,
                Given::Place => layout.place(node) as u128 + 2,
                Given::Told(values) => values[layout.place(node)],
            },
            Op::Not => !got(0),
            Op::Ite => {
                if got(0) != 0 {
                    got(1)
                } else {
                    got(2)
                }
            }
            Op::Extract => got(0).checked_shr(lowest_bit(store, node)).unwrap_or(0),
            // The first operand is the high part. It is shifted out when the low part fills the word.
            Op::Concat => got(0).checked_shl(width_of(1) as u32).unwrap_or(0) | got(1),
            Op::Zext => got(0),
            Op::Sext => signed(got(0), width_of(0)) as u128,
            op @ (Op::And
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
            | Op::Slt) => fold(op, got(0), got(1), width_of(0)),
        }
    }

    /// Whether the lowest bit of some condition is surely zero: `known_bits`
    /// of `solve.py`.
    fn ruled_out(&mut self, store: &Store, layout: &Layout) -> bool {
        if self.known.len() < store.len() {
            self.known.resize(store.len(), UNKNOWN);
        }
        for (root, nodes) in layout.conditions() {
            for &at in nodes {
                let node = at as usize;
                let full = mask(store.width(node));
                let Known { zeros, ones } = self.known_of(store, node, full);
                self.known[node] = Known {
                    zeros: zeros & full,
                    ones: ones & full,
                };
            }
            if self.known[root].zeros & 1 == 1 {
                return true;
            }
        }
        false
    }

    /// The bits known of the node at `node`, before they are cut to its
    /// width. `full` is a word of that width, all ones.
    fn known_of(&self, store: &Store, node: usize, full: u128) -> Known {
        let args = &store.args[node];
        let got = |which: usize| self.known[args[which] as usize];
        let width_of = |which: usize| store.width(args[which] as usize);
        let op = store.ops[node];
        match op {
            Op::Const => {
                let value = store.constant(node);
                Known {
                    zeros: !value,
                    ones: value,
                }
            }
            Op::And => Known {
                zeros: got(0).zeros | got(1).zeros,
                ones: got(0).ones & got(1).ones,
            },
            Op::Or => Known {
                zeros: got(0).zeros & got(1).zeros,
                ones: got(0).ones | got(1).ones,
            },
            Op::Xor => {
                let (a, b) = (got(0), got(1));
                Known {
                    zeros: (a.zeros & b.zeros) | (a.ones & b.ones),
                    ones: (a.zeros & b.ones) | (a.ones & b.zeros),
                }
            }
            Op::Not => Known {
                zeros: got(0).ones,
                ones: got(0).zeros,
            },
            // A shift by a known amount moves what is known, and what comes in is zero.
            Op::Shl | Op::Lshr if store.ops[args[1] as usize] == Op::Const => {
                let (a, by) = (got(0), store.constant(args[1] as usize));
                if by >= WORD as u128 {
                    Known {
                        zeros: full,
                        ones: 0,
                    }
                } else if op == Op::Shl {
                    Known {
                        zeros: a.zeros << by | mask(by as usize),
                        ones: a.ones << by,
                    }
                } else {
                    Known {
                        zeros: a.zeros >> by | (full & !(full >> by)),
                        ones: a.ones >> by,
                    }
                }
            }
            Op::Add | Op::Sub | Op::Mul => {
                // The low bits that are zero in both stay zero.
                let low = (got(0).zeros & got(1).zeros).trailing_ones() as usize;
                Known {
                    zeros: mask(low.min(store.width(node))),
                    ones: 0,
                }
            }
            Op::Ite => Known {
                zeros: got(1).zeros & got(2).zeros,
                ones: got(1).ones & got(2).ones,
            },
            Op::Extract => {
                let low = lowest_bit(store, node);
                let a = got(0);
                Known {
                    zeros: a.zeros.checked_shr(low).unwrap_or(0),
                    ones: a.ones.checked_shr(low).unwrap_or(0),
                }
            }
            Op::Concat => {
                // The first operand is the high part, as in `worth_of`.
                let (high, low, by) = (got(0), got(1), width_of(1) as u32);
                Known {
                    zeros: high.zeros.checked_shl(by).unwrap_or(0) | low.zeros,
                    ones: high.ones.checked_shl(by).unwrap_or(0) | low.ones,
                }
            }
            Op::Zext => Known {
                zeros: got(0).zeros | (full & !mask(width_of(0))),
                ones: got(0).ones,
            },
            Op::Eq => {
                // A bit known to differ between the two says they are not equal.
                let (a, b) = (got(0), got(1));
                Known {
                    zeros: u128::from((a.zeros & b.ones) | (a.ones & b.zeros) != 0),
                    ones: 0,
                }
            }
            // The Python follows no bits through these, nor through a shift by an unknown amount.
            Op::Var
            | Op::Shl
            | Op::Lshr
            | Op::Ashr
            | Op::Udiv
            | Op::Urem
            | Op::Ult
            | Op::Slt
            | Op::Sext => UNKNOWN,
        }
    }
}

/// The lowest bit a slice takes, as an amount to shift by. One that no word
/// has is more than any shift can be.
fn lowest_bit(store: &Store, node: usize) -> u32 {
    u32::try_from(store.values[node]).unwrap_or(u32::MAX)
}

#[cfg(test)]
mod tests {
    use super::{Cheap, Given};
    use crate::layout::Layout;
    use crate::ops::Op;
    use crate::testing::{Dice, Nodes, random_condition};

    /// A bit said to be known must be that bit of the value whatever the
    /// unknowns are worth. Here they are worth everything they can be: two
    /// unknowns of four bits make 256 pairs.
    #[test]
    fn a_known_bit_is_that_bit_of_the_value_whatever_the_unknowns_are() {
        let mut dice = Dice::new(9);
        let mut known_bits = 0;
        for case in 0..300 {
            let mut nodes = Nodes::default();
            let (condition, unknowns) = random_condition(&mut dice, &mut nodes);
            let store = nodes.store();
            let mut layout = Layout::default();
            layout
                .lay_out(&store, &[condition], &unknowns)
                .expect("the question is well formed");
            let mut cheap = Cheap::default();
            cheap.ruled_out(&store, &layout);
            let reached: Vec<usize> = layout
                .conditions()
                .flat_map(|(_, nodes)| nodes)
                .map(|&node| node as usize)
                .collect();
            for pair in 0..=255_u128 {
                // One condition, so every node is weighed whether it holds or not.
                cheap.weigh(&store, &layout, &Given::Told(&[pair & 15, pair >> 4]));
                for &node in &reached {
                    let (worth, known) = (cheap.worth[node], cheap.known[node]);
                    assert_eq!(
                        worth & known.zeros,
                        0,
                        "case {case}, node {node}: a bit said to be zero is one"
                    );
                    assert_eq!(
                        !worth & known.ones,
                        0,
                        "case {case}, node {node}: a bit said to be one is zero"
                    );
                }
            }
            // What is known of a number written out proves nothing.
            let built = reached.iter().filter(|&&node| store.ops[node] != Op::Const);
            known_bits += built
                .map(|&node| (cheap.known[node].zeros | cheap.known[node].ones).count_ones())
                .sum::<u32>();
        }
        assert!(
            known_bits > 500,
            "only {known_bits} bits were known: the rules are hardly tried"
        );
    }
}

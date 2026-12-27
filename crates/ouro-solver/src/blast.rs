//! Expressions turned into clauses, one variable a bit: `blast.py`, step for
//! step.
//!
//! A *gate* is a variable that clauses tie to two others: it is true exactly
//! when both are (`and2`), or when they differ (`xor2`). Everything wider is
//! built of those, and a gate asked for twice is built once. The order in
//! which gates are made is the order of the Python, so both number their
//! variables alike.

use indexmap::IndexMap;
use rustc_hash::FxBuildHasher;

use crate::ops::Op;
use crate::sat::{Extent, Sat};
use crate::words::bytes_for;
use crate::{Bits, Lit, Refused};

/// What was made, by what it was made of, in the order it was made: the
/// latest can be taken out again.
type Made<K, V> = IndexMap<K, V, FxBuildHasher>;

/// The gates made so far, by their two inputs, the lower first.
type Gates = Made<(Lit, Lit), Lit>;

/// One of `and2`, `or2` and `xor2`.
type Gate = fn(&mut Blaster, Lit, Lit) -> Lit;

/// One expression node, as [`Blaster::build`] reads it.
pub(crate) struct Node<'a> {
    pub(crate) op: Op,
    /// How many bits the node has.
    pub(crate) width: usize,
    /// Its operands, by their places in the store.
    pub(crate) args: &'a [i32; 3],
    /// A constant's place among the constants' bytes; a slice's lowest bit.
    pub(crate) value: i64,
}

/// Every bit negated.
fn flipped(bits: &[Lit]) -> Bits {
    bits.iter().map(|&bit| -bit).collect()
}

/// A [`Blaster`] at one moment: how much it had built. See [`Blaster::rewind`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Mark {
    sat: Extent,
    ands: usize,
    xors: usize,
    divisions: usize,
}

/// Builds the clauses of expressions in a [`Sat`]. Bit 0 of a word is the lowest.
#[derive(Default)]
pub(crate) struct Blaster {
    pub(crate) sat: Sat,
    /// The literal that is always true.
    truth: Lit,
    ands: Gates,
    xors: Gates,
    /// A quotient and its remainder are one division, built once. By the
    /// places of the two operands.
    divisions: Made<(i32, i32), (Bits, Bits)>,
}

impl Blaster {
    /// Forget every clause and gate, and begin with the one variable that is
    /// always true.
    pub(crate) fn reset(&mut self) {
        self.sat.reset();
        self.truth = self.sat.fresh();
        self.sat.add(&[self.truth]);
        self.ands.clear();
        self.xors.clear();
        self.divisions.clear();
    }

    /// How much is built now.
    pub(crate) fn mark(&self) -> Mark {
        Mark {
            sat: self.sat.extent(),
            ands: self.ands.len(),
            xors: self.xors.len(),
            divisions: self.divisions.len(),
        }
    }

    /// Forget what was built after `mark` was taken: its clauses, variables,
    /// gates and divisions. What is left is what a blaster holds that built
    /// the same things up to there and no more, so what is built next comes
    /// out as it would from that one.
    pub(crate) fn rewind(&mut self, mark: &Mark) {
        self.sat.cut_back(mark.sat);
        self.ands.truncate(mark.ands);
        self.xors.truncate(mark.xors);
        self.divisions.truncate(mark.divisions);
    }

    // Gates

    /// A literal that is true exactly when `a` and `b` both are.
    fn and2(&mut self, a: Lit, b: Lit) -> Lit {
        let truth = self.truth;
        if a == -truth || b == -truth || a == -b {
            return -truth;
        }
        if a == truth || a == b {
            return b;
        }
        if b == truth {
            return a;
        }
        let key = (a.min(b), a.max(b));
        if let Some(&out) = self.ands.get(&key) {
            return out;
        }
        // Neither is the constant and they are of different variables, and
        // `out` is new, so it is the last of each clause.
        let out = self.sat.fresh();
        self.ands.insert(key, out);
        self.sat.put(&[a, -out]);
        self.sat.put(&[b, -out]);
        if a.abs() < b.abs() {
            self.sat.put(&[-a, -b, out]);
        } else {
            self.sat.put(&[-b, -a, out]);
        }
        out
    }

    /// A literal that is true exactly when `a` or `b` is.
    fn or2(&mut self, a: Lit, b: Lit) -> Lit {
        -self.and2(-a, -b)
    }

    /// A literal that is true exactly when `a` and `b` differ.
    fn xor2(&mut self, a: Lit, b: Lit) -> Lit {
        let truth = self.truth;
        if a == truth {
            return -b;
        }
        if a == -truth {
            return b;
        }
        if b == truth {
            return -a;
        }
        if b == -truth {
            return a;
        }
        if a == b {
            return -truth;
        }
        if a == -b {
            return truth;
        }
        // One gate serves a pair whatever the signs: the sign moves to the output.
        let out = self.xor_gate(a.abs(), b.abs());
        if (a < 0) == (b < 0) { out } else { -out }
    }

    /// The gate that says whether the variables `a` and `b` differ, made the
    /// first time it is asked for.
    fn xor_gate(&mut self, a: Lit, b: Lit) -> Lit {
        let (low, high) = (a.min(b), a.max(b));
        if let Some(&out) = self.xors.get(&(low, high)) {
            return out;
        }
        let out = self.sat.fresh();
        self.xors.insert((low, high), out);
        self.sat.put(&[low, high, -out]);
        self.sat.put(&[-low, -high, -out]);
        // The Python writes the clause that negates `a` before the one that negates `b`.
        if a < b {
            self.sat.put(&[-low, high, out]);
            self.sat.put(&[low, -high, out]);
        } else {
            self.sat.put(&[low, -high, out]);
            self.sat.put(&[-low, high, out]);
        }
        out
    }

    /// `then` where `test` is true, and `other` where it is not.
    fn mux(&mut self, test: Lit, then: Lit, other: Lit) -> Lit {
        if then == other {
            return then;
        }
        let left = self.and2(test, then);
        let right = self.and2(-test, other);
        self.or2(left, right)
    }

    /// A literal that is true exactly when some bit is.
    fn any_of(&mut self, bits: &[Lit]) -> Lit {
        let mut found = -self.truth;
        for &bit in bits {
            found = self.or2(found, bit);
        }
        found
    }

    // Words

    /// The bits of the number `value`, `width` of them.
    fn number(&self, value: u64, width: usize) -> Bits {
        let bit = |at: usize| {
            if at < 64 && value >> at & 1 == 1 {
                self.truth
            } else {
                -self.truth
            }
        };
        (0..width).map(bit).collect()
    }

    /// The sum of two words and a carry in, and the carry out.
    fn add(&mut self, a: &[Lit], b: &[Lit], mut carry: Lit) -> Result<(Bits, Lit), Refused> {
        if a.len() != b.len() {
            return Err(Refused);
        }
        let mut out = Vec::with_capacity(a.len());
        for (&x, &y) in a.iter().zip(b) {
            let both = self.xor2(x, y);
            out.push(self.xor2(both, carry));
            let left = self.and2(x, y);
            let right = self.and2(both, carry);
            carry = self.or2(left, right);
        }
        Ok((out, carry))
    }

    /// Whether `a` is below `b`, unsigned: subtracting `b` from `a` borrows.
    fn less(&mut self, a: &[Lit], b: &[Lit]) -> Result<Lit, Refused> {
        let (_, carry) = self.add(a, &flipped(b), self.truth)?;
        Ok(-carry)
    }

    /// The low bits of the product of two words, as many as the shorter has.
    fn mul(&mut self, a: &[Lit], b: &[Lit]) -> Result<Bits, Refused> {
        // One order for both ways round, so a product and its mirror are the same gates.
        let (a, b) = if b < a { (b, a) } else { (a, b) };
        let width = a.len();
        if b.len() > width {
            return Err(Refused);
        }
        let mut total = self.number(0, width);
        for (at, &bit) in b.iter().enumerate() {
            let mut row = self.number(0, at);
            for &x in &a[..width - at] {
                row.push(self.and2(x, bit));
            }
            total = self.add(&total, &row, -self.truth)?.0;
        }
        Ok(total)
    }

    /// A barrel shifter: one stage per bit of the amount, and zero or sign past the width.
    fn shift(&mut self, a: &[Lit], by: &[Lit], op: Op) -> Result<Bits, Refused> {
        let width = a.len();
        let Some(&top) = a.last() else {
            return Err(Refused);
        };
        let fill = if op == Op::Ashr { top } else { -self.truth };
        // The stages that can move a bit and still leave some of the word.
        let stages = ((usize::BITS - (width - 1).leading_zeros()) as usize).max(1);
        let (staged, beyond) = by.split_at(stages.min(by.len()));
        let mut out: Bits = a.to_vec();
        for (stage, &test) in staged.iter().enumerate() {
            let step = (1_usize << stage).min(width);
            let mut moved: Bits = Vec::with_capacity(width);
            if op == Op::Shl {
                moved.resize(step, -self.truth);
                moved.extend_from_slice(&out[..width - step]);
            } else {
                moved.extend_from_slice(&out[step..]);
                moved.resize(width, fill);
            }
            for (bit, &from) in out.iter_mut().zip(&moved) {
                *bit = self.mux(test, from, *bit);
            }
        }
        // An amount of the width or more leaves only the fill.
        let mut over = self.any_of(beyond);
        if (1_usize << stages) > width {
            let limit = self.number(width as u64, stages);
            let below = self.less(staged, &limit)?;
            over = self.or2(over, -below);
        }
        for bit in &mut out {
            *bit = self.mux(over, fill, *bit);
        }
        Ok(out)
    }

    /// Quotient and remainder, fixed by: a = q * b + r with r below b, when b is not zero.
    fn divide(&mut self, a: &[Lit], b: &[Lit]) -> Result<(Bits, Bits), Refused> {
        let width = a.len();
        let quotient: Bits = (0..width).map(|_| self.sat.fresh()).collect();
        let remainder: Bits = (0..width).map(|_| self.sat.fresh()).collect();
        let zero = -self.any_of(b);
        // Twice as wide, so that the product and the sum lose nothing.
        let pad = self.number(0, width);
        let padded = |word: &[Lit]| -> Bits { word.iter().chain(&pad).copied().collect() };
        let product = self.mul(&padded(&quotient), &padded(b))?;
        let (total, _) = self.add(&product, &padded(&remainder), -self.truth)?;
        let wanted = padded(a);
        if total.len() != wanted.len() {
            return Err(Refused);
        }
        for (&got, &want) in total.iter().zip(&wanted) {
            let differs = self.xor2(got, want);
            self.sat.add(&[zero, -differs]);
        }
        let below = self.less(&remainder, b)?;
        self.sat.add(&[zero, below]);
        // By zero: the quotient is all ones and the remainder is the dividend.
        for &bit in &quotient {
            self.sat.add(&[-zero, bit]);
        }
        for (&kept, &bit) in remainder.iter().zip(a) {
            let differs = self.xor2(kept, bit);
            self.sat.add(&[-zero, -differs]);
        }
        Ok((quotient, remainder))
    }

    // Nodes

    /// The bits of one node. `done` holds the bits of every node built before
    /// it, by place, and `consts` the bytes of the constants. This is one turn
    /// of the loop of `Blaster.bits` in the Python.
    pub(crate) fn build(
        &mut self,
        node: &Node,
        done: &[Bits],
        consts: &[u8],
    ) -> Result<Bits, Refused> {
        let arg = |at: usize| -> Result<&Bits, Refused> {
            usize::try_from(node.args[at])
                .ok()
                .and_then(|place| done.get(place))
                .ok_or(Refused)
        };
        let width = node.width;
        let truth = self.truth;
        let out: Bits = match node.op {
            Op::Const => {
                let start = node.value as usize;
                let bytes = consts.get(start..start + bytes_for(width)).ok_or(Refused)?;
                (0..width)
                    .map(|at| {
                        if bytes[at / 8] >> (at % 8) & 1 == 1 {
                            truth
                        } else {
                            -truth
                        }
                    })
                    .collect()
            }
            Op::Var => (0..width).map(|_| self.sat.fresh()).collect(),
            Op::Not => flipped(arg(0)?),
            Op::And => self.bit_by_bit(Self::and2, arg(0)?, arg(1)?)?,
            Op::Or => self.bit_by_bit(Self::or2, arg(0)?, arg(1)?)?,
            Op::Xor => self.bit_by_bit(Self::xor2, arg(0)?, arg(1)?)?,
            Op::Add => self.add(arg(0)?, arg(1)?, -truth)?.0,
            Op::Sub => self.add(arg(0)?, &flipped(arg(1)?), truth)?.0,
            Op::Mul => self.mul(arg(0)?, arg(1)?)?,
            Op::Shl | Op::Lshr | Op::Ashr => self.shift(arg(0)?, arg(1)?, node.op)?,
            Op::Udiv | Op::Urem => {
                let pair = (node.args[0], node.args[1]);
                if !self.divisions.contains_key(&pair) {
                    let made = self.divide(arg(0)?, arg(1)?)?;
                    self.divisions.insert(pair, made);
                }
                let (quotient, remainder) = &self.divisions[&pair];
                if node.op == Op::Urem {
                    remainder.clone()
                } else {
                    quotient.clone()
                }
            }
            Op::Eq => {
                let differ = self.bit_by_bit(Self::xor2, arg(0)?, arg(1)?)?;
                vec![-self.any_of(&differ)]
            }
            Op::Ult => vec![self.less(arg(0)?, arg(1)?)?],
            Op::Slt => {
                // Signed order is unsigned order with the top bits flipped.
                let (mut a, mut b) = (arg(0)?.clone(), arg(1)?.clone());
                *a.last_mut().ok_or(Refused)? *= -1;
                *b.last_mut().ok_or(Refused)? *= -1;
                vec![self.less(&a, &b)?]
            }
            Op::Ite => {
                let test = *arg(0)?.first().ok_or(Refused)?;
                let (then, other) = (arg(1)?, arg(2)?);
                if then.len() != other.len() {
                    return Err(Refused);
                }
                then.iter()
                    .zip(other)
                    .map(|(&x, &y)| self.mux(test, x, y))
                    .collect()
            }
            Op::Extract => {
                let (from, low) = (arg(0)?, node.value as usize);
                let stop = low.saturating_add(width).min(from.len());
                from.get(low..stop).ok_or(Refused)?.to_vec()
            }
            Op::Concat => arg(1)?.iter().chain(arg(0)?).copied().collect(),
            Op::Zext => widened(arg(0)?, width, -truth)?,
            Op::Sext => {
                let from = arg(0)?;
                widened(from, width, *from.last().ok_or(Refused)?)?
            }
        };
        if out.len() == width {
            Ok(out)
        } else {
            Err(Refused)
        }
    }

    /// `gate` of each bit of `a` with the same bit of `b`.
    fn bit_by_bit(&mut self, gate: Gate, a: &[Lit], b: &[Lit]) -> Result<Bits, Refused> {
        if a.len() != b.len() {
            return Err(Refused);
        }
        Ok(a.iter().zip(b).map(|(&x, &y)| gate(self, x, y)).collect())
    }
}

/// `bits` made `width` wide by adding `fill` above them.
fn widened(bits: &[Lit], width: usize, fill: Lit) -> Result<Bits, Refused> {
    if width < bits.len() {
        return Err(Refused);
    }
    let mut out = bits.to_vec();
    out.resize(width, fill);
    Ok(out)
}

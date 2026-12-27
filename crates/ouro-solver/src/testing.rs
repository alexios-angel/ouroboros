//! What the tests of several modules share.

use crate::ops::Op;
use crate::store::{Incoming, NO_OPERAND, Store};
use crate::words::mask;

/// Numbers that look random and are the same on every run.
pub(crate) struct Dice(u64);

impl Dice {
    /// Dice that give the series this (non-zero) seed stands for.
    pub(crate) fn new(seed: u64) -> Self {
        Self(seed)
    }

    /// A number from 0 to one below `sides`.
    pub(crate) fn roll(&mut self, sides: usize) -> usize {
        (self.bits() % sides as u64) as usize
    }

    /// 64 bits.
    pub(crate) fn bits(&mut self) -> u64 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        self.0
    }
}

/// Expression nodes written the way Python hands them over. Each method that
/// makes a node gives its place.
#[derive(Default)]
pub(crate) struct Nodes {
    ops: Vec<u8>,
    widths: Vec<u32>,
    args: Vec<i32>,
    values: Vec<i64>,
    consts: Vec<u8>,
}

impl Nodes {
    fn node(&mut self, op: Op, width: u32, args: &[u32], value: i64) -> u32 {
        self.ops.push(op as u8);
        self.widths.push(width);
        let places = args.iter().map(|&arg| arg as i32);
        self.args
            .extend(places.chain(std::iter::repeat(NO_OPERAND)).take(3));
        self.values.push(value);
        (self.ops.len() - 1) as u32
    }

    /// An unknown of `width` bits.
    pub(crate) fn var(&mut self, width: u32) -> u32 {
        self.node(Op::Var, width, &[], 0)
    }

    /// The number `value`, `width` bits wide.
    pub(crate) fn constant(&mut self, width: u32, value: u128) -> u32 {
        let start = self.consts.len() as i64;
        // A width past 128 bits is filled out with zeros.
        let bytes = value.to_le_bytes();
        let count = width.div_ceil(8) as usize;
        self.consts
            .extend((0..count).map(|at| bytes.get(at).copied().unwrap_or(0)));
        self.node(Op::Const, width, &[], start)
    }

    /// `op` of the nodes at `args`, `width` bits wide.
    pub(crate) fn op(&mut self, op: Op, width: u32, args: &[u32]) -> u32 {
        self.node(op, width, args, 0)
    }

    /// The `width` bits of the node at `from` that start at its bit `low`.
    pub(crate) fn extract(&mut self, from: u32, low: i64, width: u32) -> u32 {
        self.node(Op::Extract, width, &[from], low)
    }

    /// Whether the nodes at `a` and `b` are equal: one bit.
    pub(crate) fn eq(&mut self, a: u32, b: u32) -> u32 {
        self.op(Op::Eq, 1, &[a, b])
    }

    /// The nodes, as Python hands them over.
    pub(crate) fn incoming(&self) -> Incoming<'_> {
        Incoming {
            ops: &self.ops,
            widths: &self.widths,
            args: &self.args,
            values: &self.values,
            consts: &self.consts,
        }
    }

    /// A store that keeps the nodes.
    pub(crate) fn store(&self) -> Store {
        let mut store = Store::default();
        store
            .extend(0, &self.incoming())
            .expect("the nodes are well formed");
        store
    }
}

const SAME_WIDTH: [Op; 11] = [
    Op::Add,
    Op::Sub,
    Op::Mul,
    Op::And,
    Op::Or,
    Op::Xor,
    Op::Shl,
    Op::Lshr,
    Op::Ashr,
    Op::Udiv,
    Op::Urem,
];
const COMPARES: [Op; 3] = [Op::Eq, Op::Ult, Op::Slt];

/// A condition the dice build over two unknowns of four bits each, out of
/// every operation there is. Gives the condition and the unknowns.
pub(crate) fn random_condition(dice: &mut Dice, nodes: &mut Nodes) -> (u32, [u32; 2]) {
    let unknowns = [nodes.var(4), nodes.var(4)];
    // What has been built so far: a place and a width each.
    let mut values: Vec<(u32, u32)> = unknowns.iter().map(|&place| (place, 4)).collect();
    // A number among them, so that some bits are known from the start.
    values.push((nodes.constant(4, u128::from(dice.bits()) & 15), 4));
    for _ in 0..3 + dice.roll(6) {
        let (a, width) = values[dice.roll(values.len())];
        let number = nodes.constant(width, u128::from(dice.bits()) & mask(width as usize));
        // A second value as wide as the first: a number, or one built before.
        let as_wide: Vec<u32> = values
            .iter()
            .filter(|value| value.1 == width)
            .map(|value| value.0)
            .collect();
        let b = if dice.roll(2) == 0 {
            number
        } else {
            as_wide[dice.roll(as_wide.len())]
        };
        let (other, other_width) = values[dice.roll(values.len())];
        let made = match dice.roll(9) {
            0..=2 => (
                nodes.op(SAME_WIDTH[dice.roll(SAME_WIDTH.len())], width, &[a, b]),
                width,
            ),
            3 => (nodes.op(COMPARES[dice.roll(COMPARES.len())], 1, &[a, b]), 1),
            4 => {
                let low = dice.roll(width as usize);
                let kept = 1 + dice.roll(width as usize - low) as u32;
                (nodes.extract(a, low as i64, kept), kept)
            }
            5 => {
                let wider = width + 1 + dice.roll(3) as u32;
                let op = if dice.roll(2) == 0 {
                    Op::Zext
                } else {
                    Op::Sext
                };
                (nodes.op(op, wider, &[a]), wider)
            }
            6 if width + other_width <= 24 => (
                nodes.op(Op::Concat, width + other_width, &[a, other]),
                width + other_width,
            ),
            7 => {
                let test = nodes.op(Op::Ult, 1, &[a, number]);
                (nodes.op(Op::Ite, width, &[test, a, b]), width)
            }
            _ => (nodes.op(Op::Not, width, &[a]), width),
        };
        values.push(made);
    }
    let (last, width) = values[values.len() - 1];
    let number = nodes.constant(width, u128::from(dice.bits()) & mask(width as usize));
    let condition = nodes.op(COMPARES[dice.roll(COMPARES.len())], 1, &[last, number]);
    (condition, unknowns)
}

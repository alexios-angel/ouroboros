//! Functions made up from chance, of what the rules and the clean-ups look for.

use proptest::prelude::*;

use crate::function::testing::Build;
use crate::function::{BlockId, Function, NewOp, ValueId};
use crate::kinds::Pcode;
use ouro_core::Opcode::{
    self, BoolAnd, BoolNot, BoolOr, Copy, IntAdd, IntAnd, IntCarry, IntEqual, IntLess,
    IntLessEqual, IntMult, IntNotEqual, IntSBorrow, IntSLess, IntSLessEqual, IntSub, IntXor,
    IntZExt, Piece, SubPiece,
};

/// The types of their values, by their places: a number, a truth and a number
/// twice as wide.
const NUMBER: usize = 0;
const TRUTH: usize = 1;
const WIDE: usize = 2;
const TYPES: [usize; 3] = [NUMBER, TRUTH, WIDE];

const OF_NUMBERS: [Opcode; 5] = [IntAdd, IntSub, IntXor, IntAnd, IntMult];
const COMPARISONS: [Opcode; 6] = [
    IntEqual,
    IntNotEqual,
    IntLess,
    IntLessEqual,
    IntSLess,
    IntSLessEqual,
];

/// What chance says of a function: each step of it, and how each block ends.
pub(crate) type Chances = (Vec<[u8; 3]>, [[u8; 5]; 5]);

pub(crate) fn chances() -> impl Strategy<Value = Chances> {
    (
        prop::collection::vec(any::<[u8; 3]>(), 10..60),
        any::<[[u8; 5]; 5]>(),
    )
}

/// The function that chance says: a first block, and others that take a value of
/// each type. An operation reads what the first block makes or its own does.
pub(crate) fn made_up((steps, ends): &Chances) -> Function {
    let mut build = Build::new(&[32, 8, 64]);
    let first = build.block(&[NUMBER, NUMBER, TRUTH, WIDE]);
    let others = [(); 4].map(|()| build.block(&TYPES));
    let mut making = Making {
        build,
        block: first,
        known: [vec![], vec![], vec![]],
    };
    making.enter(first, &[NUMBER, NUMBER, TRUTH, WIDE]);
    let mut turns = steps.chunks(steps.len().div_ceil(ends.len()));
    let mut known = None;
    for (block, end) in [first].into_iter().chain(others).zip(ends) {
        if let Some(known) = &known {
            making.known = Clone::clone(known);
            making.enter(block, &TYPES);
        }
        for step in turns.next().unwrap_or_default() {
            making.step(*step);
        }
        making.end(*end, others);
        known.get_or_insert_with(|| making.known.clone());
    }
    making.build.done()
}

/// A function while it is made up.
struct Making {
    build: Build,
    /// The block the next operation goes to.
    block: BlockId,
    /// What can be read there, by its type.
    known: [Vec<ValueId>; 3],
}

impl Making {
    /// Go on in another block, which takes arguments of these types.
    fn enter(&mut self, block: BlockId, types: &[usize]) {
        self.block = block;
        for (index, ty) in types.iter().enumerate() {
            self.known[*ty].push(self.build.argument(block, index));
        }
    }

    /// One of the values of a type, more often a late one.
    fn any(&self, ty: usize, chance: u8) -> ValueId {
        let known = &self.known[ty];
        let back = usize::from(chance) * usize::from(chance) / 256 * known.len() / 256;
        known[known.len() - 1 - back]
    }

    fn op(&mut self, opcode: Opcode, reads: &[ValueId], ty: usize) -> ValueId {
        let made = self.build.op(self.block, opcode, reads, ty);
        self.known[ty].push(made);
        made
    }

    fn constant(&mut self, number: u8, ty: usize) -> ValueId {
        let made = self.build.constant(self.block, number.into(), ty);
        self.known[ty].push(made);
        made
    }

    /// The next operation, or a few that a rule takes for another.
    fn step(&mut self, [kind, one, other]: [u8; 3]) {
        let [x, y] = [one, other].map(|chance| self.any(NUMBER, chance));
        let [p, q] = [one, other].map(|chance| self.any(TRUTH, chance));
        let wide = self.any(WIDE, one);
        let one_of = |from: &[Opcode]| from[usize::from(other) % from.len()];
        if kind % 16 == 15 {
            return self.store(wide, x);
        }
        match kind % 16 {
            0..3 => self.op(one_of(&OF_NUMBERS), &[x, y], NUMBER),
            3..5 => self.op(one_of(&COMPARISONS), &[x, y], TRUTH),
            5..7 => self.constant([0, 0, 1, 4, 5][usize::from(one) % 5], NUMBER),
            7 => self.op(one_of(&[BoolAnd, BoolOr]), &[p, q], TRUTH),
            8 => self.op(BoolNot, &[p], TRUTH),
            9 => self.op(one_of(&[Copy, IntZExt]), &[p], TRUTH),
            10 => self.op(Piece, &[x, y], WIDE),
            11 => self.part(wide, one_of(&[Copy, Piece]) == Copy),
            12 => self.less(x, y),
            13 => self.wide_sum([x, y], [one, other]),
            _ => self.build.op(self.block, Pcode::Load, &[wide], NUMBER),
        };
    }

    /// The low half of a wide number, or its high half.
    fn part(&mut self, wide: ValueId, low: bool) -> ValueId {
        let skipped = self.constant(if low { 0 } else { 4 }, NUMBER);
        self.op(SubPiece, &[wide, skipped], NUMBER)
    }

    /// Whether one number is less than another, as a processor tells: by the
    /// sign of the difference and whether that overflowed.
    fn less(&mut self, x: ValueId, y: ValueId) -> ValueId {
        let difference = self.op(IntSub, &[x, y], NUMBER);
        let nothing = self.constant(0, NUMBER);
        let sign = self.op(IntSLess, &[difference, nothing], TRUTH);
        let over = self.op(IntSBorrow, &[x, y], TRUTH);
        self.op(IntNotEqual, &[sign, over], TRUTH)
    }

    /// The sum of two wide numbers, made of its halves.
    fn wide_sum(&mut self, low: [ValueId; 2], chances: [u8; 2]) -> ValueId {
        let high = chances.map(|chance| self.any(NUMBER, !chance));
        let bottom = self.op(IntAdd, &low, NUMBER);
        let carry = self.op(IntCarry, &low, TRUTH);
        let carried = self.op(IntZExt, &[carry], NUMBER);
        let sum = self.op(IntAdd, &high, NUMBER);
        let top = self.op(IntAdd, &[sum, carried], NUMBER);
        self.op(Piece, &[top, bottom], WIDE)
    }

    fn store(&mut self, to: ValueId, value: ValueId) {
        let reads = [to, value];
        let store = NewOp::reading(Pcode::Store, &reads);
        self.build.append(self.block, store);
    }

    /// How the block ends: it goes on to one of the others or to two, or leaves.
    fn end(&mut self, [kind, one, other, number, truth]: [u8; 5], others: [BlockId; 4]) {
        let handed = TYPES.map(|ty| self.any(ty, number));
        let also = TYPES.map(|ty| self.any(ty, truth));
        let [to, or] = [one, other].map(|chance| others[usize::from(chance) % 4]);
        match kind % 5 {
            0 | 1 => self.build.branch(self.block, to, &handed),
            2 | 3 => {
                let asked = self.any(TRUTH, one);
                self.build
                    .split(self.block, asked, (to, &handed), (or, &also))
            }
            _ => {
                let leave = NewOp::reading(Pcode::RETURN, &handed);
                self.build.append(self.block, leave)
            }
        };
    }
}

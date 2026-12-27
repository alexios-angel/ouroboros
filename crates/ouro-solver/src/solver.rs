//! Everything that is kept between calls, and the questions it answers.

use crate::Refused;
use crate::cheap::{Cheap, Cheaply};
use crate::layout::Layout;
use crate::sat::Found;
use crate::search::Search;
use crate::store::{Incoming, Store};

/// The nodes handed over, the question now asked about, and the layers that
/// answer it. One question is asked of several layers in turn: [`ask`] names
/// it, and the other methods are about the question last named.
///
/// [`ask`]: Solver::ask
#[derive(Default)]
pub(crate) struct Solver {
    store: Store,
    layout: Layout,
    cheap: Cheap,
    search: Search,
}

impl Solver {
    /// Take in nodes that are to lie from `base` on.
    pub(crate) fn extend(&mut self, base: usize, new: &Incoming) -> Result<(), Refused> {
        self.store.extend(base, new)
    }

    /// The question is: can the conditions at `roots` all be one at once?
    /// The unknowns under them are at `named`.
    pub(crate) fn ask(&mut self, roots: &[u32], named: &[u32]) -> Result<(), Refused> {
        self.layout.lay_out(&self.store, roots, named)
    }

    /// What the layers that need no search make of the question.
    pub(crate) fn cheap(&mut self) -> Result<Cheaply, Refused> {
        self.cheap.answer(&self.store, &self.layout)
    }

    /// Whether the conditions hold when the unknowns have the values in `told`.
    pub(crate) fn fits(&mut self, told: &[u8]) -> Result<bool, Refused> {
        self.cheap.fits(&self.store, &self.layout, told)
    }

    /// Search for values that make the conditions hold, and write them to `model`.
    pub(crate) fn search(&mut self, budget: u64, model: &mut [u8]) -> Result<Found, Refused> {
        self.search.run(&self.store, &self.layout, budget, model)
    }

    /// Clauses looked at by the last search.
    pub(crate) fn steps(&self) -> u64 {
        self.search.steps()
    }
}

#[cfg(test)]
mod tests {
    use super::Solver;
    use crate::Refused;
    use crate::cheap::Cheaply;
    use crate::ops::Op;
    use crate::sat::Found;
    use crate::testing::{Dice, Nodes, random_condition};
    use crate::words::{bytes_for, fold, mask, signed};

    /// A solver that keeps `nodes`.
    fn solver(nodes: &Nodes) -> Solver {
        let mut solver = Solver::default();
        solver
            .extend(0, &nodes.incoming())
            .expect("the nodes are well formed");
        solver
    }

    /// `value` as Python hands a value of `width` bits over.
    fn bytes(width: u32, value: u128) -> Vec<u8> {
        value.to_le_bytes()[..bytes_for(width as usize)].to_vec()
    }

    /// Pins an unknown to each of `inputs` (a width and a value), builds a
    /// node over those unknowns with `build`, and asks whether that node,
    /// `out` bits wide, can be `claimed`. Two layers answer, each in its own
    /// way: the search, and the weighing of values handed over.
    fn can_be(
        inputs: &[(u32, u128)],
        out: u32,
        claimed: u128,
        build: impl Fn(&mut Nodes, &[u32]) -> u32,
    ) -> (Found, bool) {
        let mut nodes = Nodes::default();
        let unknowns: Vec<u32> = inputs.iter().map(|&(width, _)| nodes.var(width)).collect();
        let mut roots = Vec::new();
        for (&unknown, &(width, value)) in unknowns.iter().zip(inputs) {
            let pinned = nodes.constant(width, value);
            roots.push(nodes.eq(unknown, pinned));
        }
        let result = build(&mut nodes, &unknowns);
        let claim = nodes.constant(out, claimed);
        roots.push(nodes.eq(result, claim));

        let mut solver = solver(&nodes);
        solver
            .ask(&roots, &unknowns)
            .expect("the question is well formed");
        let told: Vec<u8> = inputs
            .iter()
            .flat_map(|&(width, value)| bytes(width, value))
            .collect();
        let mut model = vec![0xff; told.len()];
        let found = solver
            .search(u64::MAX, &mut model)
            .expect("the search takes the question");
        if found == Found::Model {
            assert_eq!(model, told, "the values found are not the values pinned");
        }
        (
            found,
            solver.fits(&told).expect("the weighing takes the question"),
        )
    }

    /// The node `build` makes over unknowns pinned to `inputs` is `expected`,
    /// and nothing else, to both layers.
    fn assert_is(
        what: &str,
        inputs: &[(u32, u128)],
        out: u32,
        expected: u128,
        build: impl Fn(&mut Nodes, &[u32]) -> u32,
    ) {
        assert_eq!(
            can_be(inputs, out, expected, &build),
            (Found::Model, true),
            "{what} of {inputs:x?} is not {expected:#x}"
        );
        let other = expected ^ 1;
        assert_eq!(
            can_be(inputs, out, other, &build),
            (Found::Nothing, false),
            "{what} of {inputs:x?} can be {other:#x}"
        );
    }

    /// What the blaster builds for an operation is what the words compute for
    /// it. The two are written apart, so each checks the other.
    #[test]
    fn every_two_operand_operation_blasts_to_what_it_folds_to() {
        const OPS: [Op; 14] = [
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
            Op::Eq,
            Op::Ult,
            Op::Slt,
        ];
        let mut dice = Dice::new(11);
        for op in OPS {
            for width in [1_u32, 3, 8] {
                let full = mask(width as usize);
                let top = 1 << (width - 1);
                // The edges: nothing, everything, the sign alone, and amounts around the width.
                let mut pairs = vec![
                    (0, 0),
                    (full, 0),
                    (full, full),
                    (top, 1),
                    (1, top),
                    (full, u128::from(width) & full),
                ];
                pairs.extend((0..6).map(|_| {
                    (
                        u128::from(dice.bits()) & full,
                        u128::from(dice.bits()) & full,
                    )
                }));
                pairs.extend((0..4).map(|_| {
                    (
                        u128::from(dice.bits()) & full,
                        dice.roll(width as usize + 2) as u128 & full,
                    )
                }));
                for (a, b) in pairs {
                    let out = if matches!(op, Op::Eq | Op::Ult | Op::Slt) {
                        1
                    } else {
                        width
                    };
                    let expected = fold(op, a, b, width as usize) & mask(out as usize);
                    assert_is(
                        &format!("{op:?}"),
                        &[(width, a), (width, b)],
                        out,
                        expected,
                        |nodes, unknowns| nodes.op(op, out, unknowns),
                    );
                }
            }
        }
    }

    #[test]
    fn the_operations_that_reshape_a_value_blast_to_what_they_are() {
        let mut dice = Dice::new(5);
        for _ in 0..12 {
            let (a, b) = (
                u128::from(dice.bits()) & 0xff,
                u128::from(dice.bits()) & 0xff,
            );
            let (low, width) = (dice.roll(8), 1 + dice.roll(4) as u32);
            let width = width.min(8 - low as u32);
            let (x, y) = ((8, a), (8, b));
            assert_is("not", &[x], 8, !a & 0xff, |nodes, unknowns| {
                nodes.op(Op::Not, 8, unknowns)
            });
            assert_is(
                "a slice",
                &[x],
                width,
                a >> low & mask(width as usize),
                |nodes, unknowns| nodes.extract(unknowns[0], low as i64, width),
            );
            assert_is("two joined", &[x, y], 16, a << 8 | b, |nodes, unknowns| {
                nodes.op(Op::Concat, 16, unknowns)
            });
            assert_is("zeros added", &[x], 13, a, |nodes, unknowns| {
                nodes.op(Op::Zext, 13, unknowns)
            });
            assert_is(
                "the sign added",
                &[x],
                13,
                signed(a, 8) as u128 & mask(13),
                |nodes, unknowns| nodes.op(Op::Sext, 13, unknowns),
            );
            for test in [0, 1] {
                let chosen = if test == 1 { a } else { b };
                assert_is(
                    "a choice",
                    &[(1, test), x, y],
                    8,
                    chosen,
                    |nodes, unknowns| nodes.op(Op::Ite, 8, unknowns),
                );
            }
        }
    }

    /// The layers answer one question in three ways: the cheap ones by known
    /// bits and guesses, the weighing by computing with words, the search bit
    /// by bit. Sixteen values an unknown make 256 pairs, few enough to weigh
    /// them all, so each layer is checked against the others.
    #[test]
    fn the_layers_agree_on_conditions_built_by_the_dice() {
        let mut dice = Dice::new(3);
        let (mut with_values, mut without, mut guessed, mut ruled_out) = (0, 0, 0, 0);
        for case in 0..300 {
            let mut nodes = Nodes::default();
            let (condition, unknowns) = random_condition(&mut dice, &mut nodes);
            let mut solver = solver(&nodes);
            solver
                .ask(&[condition], &unknowns)
                .expect("the question is well formed");

            let cheaply = solver.cheap().expect("the cheap layers take the question");
            let mut model = [0xff; 2];
            let found = solver
                .search(u64::MAX, &mut model)
                .expect("the search takes the question");
            let fitting = (0..=255_u8)
                .filter(|pair| solver.fits(&[pair & 15, pair >> 4]) == Ok(true))
                .count();

            match found {
                Found::Model => {
                    with_values += 1;
                    assert_eq!(
                        solver.fits(&model),
                        Ok(true),
                        "case {case}: the values found, {model:x?}, do not fit"
                    );
                }
                Found::Nothing => {
                    without += 1;
                    assert_eq!(
                        fitting, 0,
                        "case {case}: {fitting} pairs of values fit, and none was found"
                    );
                }
                Found::Spent => panic!("case {case}: a search with no limit ran out of budget"),
            }
            match cheaply {
                Cheaply::Guess(_) => {
                    guessed += 1;
                    assert_eq!(
                        found,
                        Found::Model,
                        "case {case}: a guess fits, and the search finds nothing"
                    );
                }
                Cheaply::RuledOut => {
                    ruled_out += 1;
                    assert_eq!(
                        found,
                        Found::Nothing,
                        "case {case}: ruled out, and the search finds values"
                    );
                }
                Cheaply::Nothing => {}
            }
        }
        assert!(
            with_values > 100 && without > 50 && guessed > 50 && ruled_out > 5,
            "{with_values} with values, {without} without, {guessed} guessed, {ruled_out} ruled out: one kind is hardly tried"
        );
    }

    /// One unknown `x` of 8 bits, and one condition that `build` makes over it.
    fn about_x(build: impl Fn(&mut Nodes, u32) -> u32) -> (Solver, u32) {
        let mut nodes = Nodes::default();
        let x = nodes.var(8);
        let condition = build(&mut nodes, x);
        let mut solver = solver(&nodes);
        solver
            .ask(&[condition], &[x])
            .expect("the question is well formed");
        (solver, x)
    }

    /// `x * x == 9`: no guess fits it and no single bit rules it out.
    fn square_is_nine(nodes: &mut Nodes, x: u32) -> u32 {
        let square = nodes.op(Op::Mul, 8, &[x, x]);
        let nine = nodes.constant(8, 9);
        nodes.eq(square, nine)
    }

    #[test]
    fn a_guess_that_fits_answers_without_a_search() {
        for (number, value) in [(1, 0), (2, 0xff), (3, 1), (4, 2)] {
            let (mut solver, _) = about_x(|nodes, x| {
                let wanted = nodes.constant(8, value);
                nodes.eq(x, wanted)
            });
            assert_eq!(
                solver.cheap(),
                Ok(Cheaply::Guess(number)),
                "x == {value:#x}"
            );
        }
    }

    #[test]
    fn the_fourth_guess_gives_each_unknown_a_value_of_its_own() {
        let mut nodes = Nodes::default();
        let (x, y) = (nodes.var(8), nodes.var(8));
        let (two, three) = (nodes.constant(8, 2), nodes.constant(8, 3));
        let roots = [nodes.eq(x, two), nodes.eq(y, three)];
        let mut solver = solver(&nodes);
        solver.ask(&roots, &[x, y]).unwrap();
        assert_eq!(solver.cheap(), Ok(Cheaply::Guess(4)));
        // The values go by the order of the names, not of the nodes.
        solver.ask(&roots, &[y, x]).unwrap();
        assert_eq!(solver.cheap(), Ok(Cheaply::Nothing));
    }

    #[test]
    fn single_bits_can_rule_a_question_out() {
        // The low bit of `x & 0xf0` is zero, and the low bit of one is not.
        let (mut solver, _) = about_x(|nodes, x| {
            let (high, one) = (nodes.constant(8, 0xf0), nodes.constant(8, 1));
            let even = nodes.op(Op::And, 8, &[x, high]);
            nodes.eq(even, one)
        });
        assert_eq!(solver.cheap(), Ok(Cheaply::RuledOut));
        let mut model = [0];
        assert_eq!(
            solver.search(u64::MAX, &mut model),
            Ok(Found::Nothing),
            "the search must agree"
        );
    }

    #[test]
    fn what_the_cheap_layers_leave_is_searched() {
        let (mut solver, _) = about_x(square_is_nine);
        assert_eq!(solver.cheap(), Ok(Cheaply::Nothing));
        let mut model = [0];
        assert_eq!(solver.search(u64::MAX, &mut model), Ok(Found::Model));
        assert_eq!(model[0].wrapping_mul(model[0]), 9, "x is {:#x}", model[0]);
        assert!(solver.steps() > 0);
        assert_eq!(solver.fits(&model), Ok(true));
        assert_eq!(solver.fits(&[model[0] ^ 2]), Ok(false));
    }

    #[test]
    fn a_search_stops_when_its_budget_is_spent_and_counts_the_same_each_time() {
        let (mut solver, _) = about_x(square_is_nine);
        let mut model = [0];
        assert_eq!(solver.search(u64::MAX, &mut model), Ok(Found::Model));
        let steps = solver.steps();
        assert_eq!(solver.search(steps - 1, &mut model), Ok(Found::Spent));
        assert_eq!(solver.search(steps, &mut model), Ok(Found::Model));
        assert_eq!(solver.steps(), steps);
    }

    #[test]
    fn an_unknown_under_no_condition_is_zero() {
        let mut nodes = Nodes::default();
        let (x, idle) = (nodes.var(8), nodes.var(16));
        let seven = nodes.constant(8, 7);
        let condition = nodes.eq(x, seven);
        let mut solver = solver(&nodes);
        solver.ask(&[condition], &[idle, x]).unwrap();
        let mut model = [0xff; 3];
        assert_eq!(solver.search(u64::MAX, &mut model), Ok(Found::Model));
        assert_eq!(model, [0, 0, 7]);
    }

    #[test]
    fn values_that_are_not_laid_out_as_the_names_are_refused() {
        let (mut solver, _) = about_x(square_is_nine);
        assert_eq!(solver.fits(&[]), Err(Refused), "too few bytes");
        assert_eq!(solver.fits(&[3, 0]), Err(Refused), "too many bytes");
        assert_eq!(
            solver.search(u64::MAX, &mut []),
            Err(Refused),
            "no room for the values"
        );
        assert_eq!(
            solver.search(u64::MAX, &mut [0, 0]),
            Err(Refused),
            "too much room for the values"
        );
    }

    #[test]
    fn a_question_too_wide_for_the_cheap_layers_is_still_searched() {
        let mut nodes = Nodes::default();
        let x = nodes.var(130);
        let wanted = nodes.constant(130, 5 << 120);
        let condition = nodes.eq(x, wanted);
        let mut solver = solver(&nodes);
        solver.ask(&[condition], &[x]).unwrap();
        assert_eq!(solver.cheap(), Err(Refused));
        assert_eq!(solver.fits(&[0; 17]), Err(Refused));
        let mut model = [0; 17];
        assert_eq!(solver.search(u64::MAX, &mut model), Ok(Found::Model));
        let mut wanted = [0; 17];
        wanted[15] = 5;
        assert_eq!(model, wanted);
    }
}

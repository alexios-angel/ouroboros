//! Which blocks of a function can run, and which of its values are one
//! number whichever way they are reached: the two analyses of
//! `passes/pcode/dataflow.py`.
//!
//! The Python asks xDSL's solver two things that feed each other: which
//! blocks and edges can run, and which values are one number over the edges
//! that can. The solver keeps a list of what to ask again, and what it ends
//! with does not hang on the order of that list: a rule only ever lets more
//! run, or takes a value from nothing known to one number to no constant, so
//! there is one answer that every order comes to. Here the rules are asked
//! block after block, until a whole round changes nothing.
//!
//! Nothing is written into the function here. `propagate_constants` of the
//! Python does that, from what [`Constants::of`] found.

use rustc_hash::FxHashSet;
use smallvec::SmallVec;

use crate::Stop;
use crate::function::{BlockId, Function, OpId, ValueId};
use crate::kinds::{Cf, Kind, Pcode};
use ouro_core::evaluate;
use ouro_core::number::{Number, ONE, ZERO, as_bits, low_ones};

/// What is known of a value: `Constant.value` of `passes/pcode/dataflow.py`.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Seen {
    /// Nothing: no way that can run has given it anything (`UNSEEN`).
    Nothing,
    /// One number, on every way that can run.
    One(Number),
    /// No constant (`None`).
    Many,
}

impl Seen {
    /// `Constant.join`: take in what one more way gives. True if this changed.
    fn join(&mut self, given: Self) -> bool {
        let joined = match (*self, given) {
            (Self::Nothing, other) | (other, Self::Nothing) => other,
            (Self::One(held), Self::One(new)) if held == new => *self,
            _ => Self::Many,
        };
        let changed = joined != *self;
        *self = joined;
        changed
    }
}

/// What the dead-code analysis and the constant propagation of
/// `passes/pcode/dataflow.py` end with for one function.
pub(crate) struct Constants<'a> {
    function: &'a Function,
    /// What is known of each value, by the value's number.
    pub seen: Vec<Seen>,
    /// Whether a block can run, by the block's number.
    pub runs: Vec<bool>,
    /// The edges that can be taken, each as the block it leaves and the
    /// block it enters. Two ways from one block to another are one edge, as
    /// they are one `CFGEdge` to the Python.
    taken: FxHashSet<(BlockId, BlockId)>,
}

impl<'a> Constants<'a> {
    /// `run` of `passes/pcode/dataflow.py`.
    ///
    /// Stops where the Python would go by something this crate does not
    /// know: a block left by an operation of a class nothing more is known
    /// of, a computation whose answer the Python does not give.
    pub(crate) fn of(function: &'a Function) -> Result<Self, Stop> {
        let mut found = Self {
            function,
            seen: vec![Seen::Nothing; function.values.len()],
            runs: vec![false; function.blocks.len()],
            taken: FxHashSet::default(),
        };
        let Some(entry) = function.entry() else {
            return Ok(found);
        };
        // The first block runs, and nobody knows what it is entered with.
        found.runs[entry.index()] = true;
        for argument in &function[entry].args {
            found.seen[argument.index()] = Seen::Many;
        }
        while found.round()? {}
        Ok(found)
    }

    /// Ask every rule of every block that can run. True if one of them
    /// changed what is known.
    fn round(&mut self) -> Result<bool, Stop> {
        let function = self.function;
        let mut changed = false;
        for block in function.blocks_in_order() {
            if !self.runs[block.index()] {
                continue;
            }
            changed |= self.enter(block)?;
            for op in function.ops_of(block) {
                if !function[op].successors.is_empty() && function[block].last_op != Some(op) {
                    return Err(Stop::NotRepeated(
                        "an operation that leads on from the middle of a block",
                    ));
                }
                changed |= self.compute(op)?;
            }
            changed |= self.leave(block)?;
        }
        Ok(changed)
    }

    /// `ConstantPropagation._visit_block`: a block's arguments are what the
    /// edges that can be taken hand it. The first block has no such edge to
    /// go by.
    fn enter(&mut self, block: BlockId) -> Result<bool, Stop> {
        let function = self.function;
        let arguments = &function[block].args;
        if arguments.is_empty() || function.entry() == Some(block) {
            return Ok(false);
        }
        let mut changed = false;
        for branch in function.branches_to(block) {
            let from = function[branch.op].block.ok_or(Stop::NotRepeated(
                "an operation in no block leads to a block",
            ))?;
            if !self.taken.contains(&(from, block)) {
                continue;
            }
            // The Python goes by the last operation of the block the branch
            // is in, and by every way it has into this block.
            let last = function[from]
                .last_op
                .ok_or(Stop::NotRepeated("an edge out of an empty block"))?;
            let Some(spans) = function.spans(last) else {
                // A jump that hands nothing on says nothing of the arguments.
                return Ok(changed | self.know_no_constant(arguments));
            };
            let held = &function[last];
            for (index, _) in held
                .successors
                .iter()
                .enumerate()
                .filter(|way| *way.1 == block)
            {
                let (first, count) = *spans
                    .get(index)
                    .ok_or(Stop::NotRepeated("an edge its branch does not have"))?;
                let handed = held
                    .operands
                    .get(first..first + count)
                    .filter(|handed| handed.len() == arguments.len())
                    .ok_or(Stop::NotRepeated(
                        "a branch that hands on other than its block takes",
                    ))?;
                for (argument, value) in arguments.iter().zip(handed) {
                    let given = self.seen[value.index()];
                    changed |= self.seen[argument.index()].join(given);
                }
            }
        }
        Ok(changed)
    }

    /// `ConstantPropagation._unknown`: none of `values` is a constant. True
    /// if that is news of one of them.
    fn know_no_constant(&mut self, values: &[ValueId]) -> bool {
        let mut changed = false;
        for value in values {
            changed |= self.seen[value.index()].join(Seen::Many);
        }
        changed
    }

    /// Those of `values` that are one number each, as these. None while
    /// nothing is known yet of one of them.
    fn numbers_among(&self, values: &[ValueId]) -> Option<SmallVec<[Number; 2]>> {
        let mut numbers = SmallVec::new();
        for value in values {
            match self.seen[value.index()] {
                Seen::Nothing => return None,
                Seen::One(number) => numbers.push(number),
                Seen::Many => {}
            }
        }
        Some(numbers)
    }

    /// `ConstantPropagation._visit_operation`: what an operation makes of
    /// what it reads, once all it reads was given something.
    fn compute(&mut self, op: OpId) -> Result<bool, Stop> {
        let function = self.function;
        let held = &function[op];
        let results: SmallVec<[ValueId; 1]> = function.results(op).collect();
        // What is no constant stays none, whatever more is learnt.
        if results
            .iter()
            .all(|result| self.seen[result.index()] == Seen::Many)
        {
            return Ok(false);
        }
        let Some(numbers) = self.numbers_among(&held.operands) else {
            return Ok(false);
        };
        let folded = match held.kind {
            Kind::Pcode(Pcode::Const { value }) => Some(value),
            _ if numbers.len() < held.operands.len() => None,
            Kind::Pcode(Pcode::Bool) => {
                let flag = numbers
                    .first()
                    .ok_or(Stop::NotRepeated("a flag of nothing"))?;
                Some(if *flag == ZERO { ZERO } else { ONE })
            }
            Kind::Compute(opcode) => {
                if matches!(self.seen[results[0].index()], Seen::One(_)) {
                    // It was worked out from these same numbers before: one
                    // that is read has not changed while it is still one number.
                    return Ok(false);
                }
                let sizes = held
                    .operands
                    .iter()
                    .map(|operand| function.size_of(*operand))
                    .collect::<Result<SmallVec<[u32; 2]>, Stop>>()?;
                evaluate(opcode, &numbers, &sizes, function.size_of(results[0])?)
            }
            _ => None,
        };
        Ok(match folded {
            Some(number) => self.seen[results[0].index()].join(Seen::One(number)),
            None => self.know_no_constant(&results),
        })
    }

    /// `DeadCode.visit`: the blocks that a block's last operation can lead
    /// to run, and the edges to them can be taken. Nothing is said until all
    /// that the operation reads was given something.
    fn leave(&mut self, block: BlockId) -> Result<bool, Stop> {
        let Some(last) = self.function[block].last_op else {
            return Ok(false);
        };
        let held = &self.function[last];
        let nothing_yet = |operand: &ValueId| self.seen[operand.index()] == Seen::Nothing;
        if held.successors.is_empty() || held.operands.iter().any(nothing_yet) {
            return Ok(false);
        }
        let mut changed = false;
        for way in self.ways_from(last)? {
            self.runs[way.index()] = true;
            changed |= self.taken.insert((block, *way));
        }
        Ok(changed)
    }

    /// `taken_successors`: where an operation can lead. A branch that goes by
    /// one number has one way: that of the number's lowest bit, or of the
    /// case that has it.
    fn ways_from(&self, op: OpId) -> Result<&'a [BlockId], Stop> {
        let function = self.function;
        let held = &function[op];
        let by = held.operands.first();
        let known = by.and_then(|by| match self.seen[by.index()] {
            Seen::One(number) => Some((*by, number)),
            Seen::Nothing | Seen::Many => None,
        });
        let way = match (&held.kind, known) {
            (Kind::Cf(Cf::CondBranch { .. }), Some((_, number))) => {
                usize::from((number & ONE) == ZERO)
            }
            (Kind::Cf(Cf::Switch { cases, .. }), Some((by, number))) => {
                case_of(cases, number, 8 * function.size_of(by)?)
            }
            (
                Kind::Cf(_) | Kind::Pcode(Pcode::Branch | Pcode::CBranch | Pcode::BranchInd { .. }),
                _,
            ) => return Ok(&held.successors),
            _ => {
                return Err(Stop::NotRepeated(
                    "where an operation of a class nothing more is known of leads",
                ));
            }
        };
        held.successors
            .get(way..=way)
            .ok_or(Stop::NotRepeated("a branch that has not the way it takes"))
    }

    /// Whether `propagate_constants` would write anything: a constant in
    /// place of a value, or a jump in place of a branch whose way is settled.
    pub(crate) fn would_be_written(&self) -> bool {
        let function = self.function;
        function
            .blocks_in_order()
            .filter(|block| self.runs[block.index()])
            .any(|block| {
                let arguments = function[block].args.iter().copied();
                let results = function.ops_of(block).flat_map(|op| function.results(op));
                arguments
                    .chain(results)
                    .any(|value| self.is_a_constant_to_write(value))
                    || self.settles_its_branch(block)
            })
    }

    /// Whether a value is one number that the Python would write as a
    /// constant: one that is read, is not a constant already, and is whole
    /// bytes wide. A type that is no plain integer may still be an integer
    /// to the Python, so it is taken for one that would be written.
    fn is_a_constant_to_write(&self, value: ValueId) -> bool {
        let function = self.function;
        let width = function.widths[function[value].ty.index()];
        matches!(self.seen[value.index()], Seen::One(_))
            && function.constant(value).is_none()
            && (width < 0 || width % 8 == 0)
            && function.is_read(value)
    }

    /// Whether a block ends in a branch two ways whose condition is one
    /// number, and whose ways are not one block.
    fn settles_its_branch(&self, block: BlockId) -> bool {
        let function = self.function;
        function[block].last_op.is_some_and(|last| {
            let held = &function[last];
            let settled = held
                .operands
                .first()
                .is_some_and(|condition| matches!(self.seen[condition.index()], Seen::One(_)));
            let one_way = held.successors.len() == 2 && held.successors[0] == held.successors[1];
            matches!(held.kind, Kind::Cf(Cf::CondBranch { .. })) && settled && !one_way
        })
    }
}

/// Which way a switch goes by a number `bits` wide: to the first case of that
/// number, or to the default, which comes before them all.
fn case_of(cases: &[i64], number: Number, bits: u32) -> usize {
    let wide = low_ones(bits);
    cases
        .iter()
        .position(|case| as_bits(*case) & wide == number & wide)
        .map_or(0, |place| place + 1)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::Build;
    use crate::testing::register;
    use ouro_core::Opcode::{IntAdd, IntDiv};

    /// The types of these tests, by their place: a word, a flag, and one
    /// that is no plain integer.
    const WIDTHS: &[i32] = &[32, 1, -1];
    const WORD: usize = 0;
    const FLAG: usize = 1;
    const NO_INTEGER: usize = 2;

    fn found(function: &Function) -> Constants<'_> {
        Constants::of(function).unwrap()
    }

    /// Whether constant propagation would write nothing into a function.
    fn writes_nothing(function: &Function) -> bool {
        !found(function).would_be_written()
    }

    fn five() -> Seen {
        Seen::One(Number::from(5_u32))
    }

    #[test]
    fn a_settled_branch_whose_ways_are_one_block_is_left() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[]);
        let end = build.block(&[]);
        let one = build.constant(entry, 1, WORD);
        let flag = build.op(entry, Pcode::Bool, &[one], FLAG);
        build.split(entry, flag, (end, &[]), (end, &[]));
        build.other(end, &[], &[]);
        assert!(writes_nothing(&build.done()));
    }

    /// Two blocks hand `first` and `second` to a third, which stores what it
    /// is handed. The number `tested` is the condition that says which of
    /// the two runs, and with none it is the flag of a number nobody knows.
    fn joined(tested: Option<u64>, first: u64, second: u64) -> (Function, [BlockId; 2], ValueId) {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let (left, right, meet) = (build.block(&[]), build.block(&[]), build.block(&[WORD]));
        let x = build.argument(entry, 0);
        let flag = match tested {
            Some(number) => build.constant(entry, number, WORD),
            None => build.op(entry, Pcode::Bool, &[x], FLAG),
        };
        build.split(entry, flag, (left, &[]), (right, &[]));
        let one = build.constant(left, first, WORD);
        build.branch(left, meet, &[one]);
        let other = build.constant(right, second, WORD);
        build.branch(right, meet, &[other]);
        let met = build.argument(meet, 0);
        build.op(meet, Pcode::Store, &[x, met], WORD);
        build.other(meet, &[], &[]);
        (build.done(), [left, right], met)
    }

    /// A switch with a default, a case for -1 and one for 5, which hands their
    /// blocks 7, 8 and 9. It goes by `number`, or by what nobody knows.
    fn chosen(number: Option<u64>) -> (Function, [BlockId; 3]) {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let ways = [(); 3].map(|()| build.block(&[WORD]));
        let by = match number {
            Some(number) => build.constant(entry, number, WORD),
            None => build.argument(entry, 0),
        };
        let handed = [7, 8, 9].map(|number| build.constant(entry, number, WORD));
        let cases = [
            (-1, ways[1], vec![handed[1]]),
            (5, ways[2], vec![handed[2]]),
        ];
        build.switch(entry, by, (ways[0], &[handed[0]]), &cases);
        for way in ways {
            build.other(way, &[], &[]);
        }
        (build.done(), ways)
    }

    /// What the blocks of that switch are known to be handed, where they run.
    fn reached(number: Option<u64>) -> [Option<Seen>; 3] {
        let (function, ways) = chosen(number);
        let found = found(&function);
        ways.map(|way| {
            let handed = found.seen[function[way].args[0].index()];
            assert_eq!(found.runs[way.index()], handed != Seen::Nothing);
            found.runs[way.index()].then_some(handed)
        })
    }

    #[test]
    fn a_switch_on_a_known_number_goes_one_way() {
        let [seven, eight, nine] =
            [7_u32, 8, 9].map(|number| Some(Seen::One(Number::from(number))));
        assert_eq!(reached(None), [seven, eight, nine]);
        assert_eq!(reached(Some(5)), [None, None, nine]);
        // A case is read with its sign, and the number as the bits it has.
        assert_eq!(reached(Some(0xffff_ffff)), [None, eight, None]);
        assert_eq!(reached(Some(6)), [seven, None, None]);
        // Every bit of the number counts.
        assert_eq!(reached(Some(0x1_0005)), [seven, None, None]);
    }

    #[test]
    fn a_way_is_followed_in_whatever_order_its_blocks_stand() {
        // Every round comes one block further, and no value says that it did.
        let mut build = Build::new(WIDTHS);
        let [entry, last, middle, first] = [(); 4].map(|()| build.block(&[]));
        build.branch(entry, first, &[]);
        build.branch(first, middle, &[]);
        build.branch(middle, last, &[]);
        build.other(last, &[], &[]);
        assert_eq!(found(&build.done()).runs, [true; 4]);
    }

    #[test]
    fn an_argument_handed_one_number_on_every_way_is_that_number() {
        let (function, _, met) = joined(None, 5, 5);
        assert_eq!(found(&function).seen[met.index()], five());
        assert!(!writes_nothing(&function));

        let (function, _, met) = joined(None, 5, 6);
        assert_eq!(found(&function).seen[met.index()], Seen::Many);
        assert!(writes_nothing(&function));
    }

    #[test]
    fn a_way_that_cannot_be_taken_hands_nothing() {
        // The lowest bit of the condition's number says which way: an odd
        // number takes the first, and an even one the second.
        for (tested, runs, handed) in [(3, [true, false], 5_u32), (2, [false, true], 6)] {
            let (function, [left, right], met) = joined(Some(tested), 5, 6);
            let found = found(&function);
            assert_eq!([found.runs[left.index()], found.runs[right.index()]], runs);
            assert_eq!(found.seen[met.index()], Seen::One(Number::from(handed)));
        }
    }

    #[test]
    fn a_way_that_cannot_be_taken_hands_nothing_though_what_it_hands_is_known() {
        // Both numbers are made in the first block, which runs, so the block
        // that never runs hands on a number that is known.
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let (left, right, meet) = (build.block(&[]), build.block(&[]), build.block(&[WORD]));
        let x = build.argument(entry, 0);
        let (one, other) = (
            build.constant(entry, 5, WORD),
            build.constant(entry, 6, WORD),
        );
        let tested = build.constant(entry, 1, WORD);
        build.split(entry, tested, (left, &[]), (right, &[]));
        build.branch(left, meet, &[one]);
        build.branch(right, meet, &[other]);
        let met = build.argument(meet, 0);
        build.op(meet, Pcode::Store, &[x, met], WORD);
        build.other(meet, &[], &[]);
        let function = build.done();
        let found = found(&function);
        assert_eq!(found.runs, [true, true, false, true]);
        assert_eq!(found.seen[met.index()], five());
    }

    #[test]
    fn both_ways_of_one_branch_into_a_block_hand_it_their_values() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let meet = build.block(&[WORD]);
        let x = build.argument(entry, 0);
        let flag = build.op(entry, Pcode::Bool, &[x], FLAG);
        let (one, other) = (
            build.constant(entry, 5, WORD),
            build.constant(entry, 6, WORD),
        );
        build.split(entry, flag, (meet, &[one]), (meet, &[other]));
        let met = build.argument(meet, 0);
        build.op(meet, Pcode::Store, &[x, met], WORD);
        build.other(meet, &[], &[]);
        let function = build.done();
        assert_eq!(found(&function).seen[met.index()], Seen::Many);
    }

    #[test]
    fn what_reads_a_value_nothing_is_known_of_yet_waits_for_it() {
        // The block that makes the number stands after the one that reads
        // it, so the sum is asked for before its input was given anything.
        // Taken for no constant then, it would stay none.
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let (early, reads, makes) = (build.block(&[]), build.block(&[]), build.block(&[]));
        let x = build.argument(entry, 0);
        let flag = build.op(entry, Pcode::Bool, &[x], FLAG);
        build.split(entry, flag, (makes, &[]), (early, &[]));
        build.branch(early, reads, &[]);
        let made = build.constant(makes, 5, WORD);
        build.branch(makes, reads, &[]);
        let sum = build.op(reads, IntAdd, &[made, made], WORD);
        build.op(reads, Pcode::Store, &[x, sum], WORD);
        build.other(reads, &[], &[]);
        let function = build.done();
        assert_eq!(
            found(&function).seen[sum.index()],
            Seen::One(Number::from(10_u32))
        );
    }

    #[test]
    fn what_is_worked_out_of_constants_is_a_constant() {
        // The sum is of an argument that is 2 on its one way in, so nothing
        // in its own block says what it comes to.
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let after = build.block(&[WORD]);
        let x = build.argument(entry, 0);
        let two = build.constant(entry, 2, WORD);
        build.branch(entry, after, &[two]);
        let handed = build.argument(after, 0);
        let three = build.constant(after, 3, WORD);
        let sum = build.op(after, IntAdd, &[handed, three], WORD);
        build.op(after, Pcode::Store, &[x, sum], WORD);
        build.other(after, &[], &[]);
        let function = build.done();
        assert_eq!(found(&function).seen[sum.index()], five());
        assert!(!writes_nothing(&function));
    }

    /// A block handed a constant of type `ty` on its one way in, which reads
    /// it if `read`.
    fn handed_on(ty: usize, read: bool) -> Function {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let after = build.block(&[ty]);
        let x = build.argument(entry, 0);
        let handed = build.constant(entry, 1, ty);
        build.branch(entry, after, &[handed]);
        let taken = build.argument(after, 0);
        if read {
            build.op(after, Pcode::Store, &[x, taken], WORD);
        }
        build.other(after, &[], &[]);
        build.done()
    }

    #[test]
    fn only_a_constant_that_is_read_and_whole_bytes_wide_is_written() {
        assert!(!writes_nothing(&handed_on(WORD, true)));
        assert!(writes_nothing(&handed_on(WORD, false)));
        // A flag is one bit, and no constant is written for it.
        assert!(writes_nothing(&handed_on(FLAG, true)));
        // A type that is no plain integer may be one the Python writes.
        assert!(!writes_nothing(&handed_on(NO_INTEGER, true)));
    }

    #[test]
    fn a_constant_is_not_written_in_place_of_a_constant() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let x = build.argument(entry, 0);
        let one = build.constant(entry, 1, WORD);
        build.op(entry, Pcode::Store, &[x, one], WORD);
        build.other(entry, &[], &[]);
        let function = build.done();
        assert_eq!(
            found(&function).seen[one.index()],
            Seen::One(Number::from(1_u32))
        );
        assert!(writes_nothing(&function));
    }

    #[test]
    fn a_computation_that_comes_to_no_number_is_no_constant() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let x = build.argument(entry, 0);
        let (two, zero) = (
            build.constant(entry, 2, WORD),
            build.constant(entry, 0, WORD),
        );
        let parts = build.op(entry, IntDiv, &[two, zero], WORD);
        build.op(entry, Pcode::Store, &[x, parts], WORD);
        build.other(entry, &[], &[]);
        let function = build.done();
        assert_eq!(found(&function).seen[parts.index()], Seen::Many);
        assert!(writes_nothing(&function));
    }

    #[test]
    fn a_flag_is_whether_its_number_is_anything_but_zero() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[]);
        let (zero, six) = (
            build.constant(entry, 0, WORD),
            build.constant(entry, 6, WORD),
        );
        let unset = build.op(entry, Pcode::Bool, &[zero], FLAG);
        let set = build.op(entry, Pcode::Bool, &[six], FLAG);
        build.other(entry, &[unset, set], &[]);
        let function = build.done();
        let found = found(&function);
        assert_eq!(found.seen[unset.index()], Seen::One(ZERO));
        assert_eq!(found.seen[set.index()], Seen::One(ONE));
    }

    #[test]
    fn a_block_only_runs_once_something_leads_to_it() {
        // The loop's own argument is handed only itself, so nothing is ever
        // known of it, and nothing leads to the loop.
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let (around, after) = (build.block(&[WORD]), build.block(&[WORD]));
        let x = build.argument(entry, 0);
        let unseen = build.argument(around, 0);
        build.branch(around, around, &[unseen]);
        let handed_on = build.constant(entry, 5, WORD);
        build.branch(entry, after, &[handed_on]);
        let handed = build.argument(after, 0);
        build.op(after, Pcode::Store, &[x, handed], WORD);
        build.other(after, &[], &[]);
        let function = build.done();
        let found = found(&function);
        assert_eq!(found.runs, [true, false, true]);
        assert_eq!(found.seen[unseen.index()], Seen::Nothing);
        assert_eq!(found.seen[handed.index()], five());
    }

    #[test]
    fn a_jump_that_waits_for_what_it_hands_on_leads_nowhere_yet() {
        // The entry hands on the result of an operation that reads an
        // argument of a block that never runs: nothing is known of it.
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[]);
        let (never, after) = (build.block(&[WORD]), build.block(&[WORD]));
        let unseen = build.argument(never, 0);
        let sum = build.op(never, IntAdd, &[unseen, unseen], WORD);
        build.branch(never, after, &[sum]);
        build.branch(entry, never, &[sum]);
        build.other(after, &[], &[]);
        let function = build.done();
        assert_eq!(found(&function).runs, [true, false, false]);
        assert!(writes_nothing(&function));
    }

    #[test]
    fn a_computed_jump_says_nothing_of_what_its_blocks_are_handed() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[WORD]);
        let after = build.block(&[WORD]);
        let x = build.argument(entry, 0);
        let handed_on = build.constant(entry, 5, WORD);
        // A branch from a block that never runs hands the same block a 5.
        let never = build.block(&[]);
        build.branch(never, after, &[handed_on]);
        build.computed_jump(entry, x, &[after]);
        let handed = build.argument(after, 0);
        build.op(after, Pcode::Store, &[x, handed], WORD);
        build.other(after, &[], &[]);
        let function = build.done();
        let found = found(&function);
        assert_eq!(found.runs, [true, true, false]);
        assert_eq!(found.seen[handed.index()], Seen::Many);
        assert!(!found.would_be_written());
    }

    #[test]
    fn a_block_left_in_a_way_nothing_more_is_known_of_stops_the_asking() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[]);
        let after = build.block(&[]);
        build.other(entry, &[], &[after]);
        build.other(after, &[], &[]);
        assert!(Constants::of(&build.done()).is_err());
    }

    #[test]
    fn an_operation_that_leads_on_from_the_middle_of_a_block_stops_the_asking() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[]);
        let after = build.block(&[]);
        build.branch(entry, after, &[]);
        build.other(entry, &[], &[]);
        build.other(after, &[], &[]);
        assert_eq!(
            Constants::of(&build.done()).err(),
            Some(Stop::NotRepeated(
                "an operation that leads on from the middle of a block"
            ))
        );
    }

    #[test]
    fn what_an_operation_only_reads_in_is_no_constant() {
        let mut build = Build::new(WIDTHS);
        let entry = build.block(&[]);
        let varnode = register(0, 4);
        let read = build.op(entry, Pcode::Input { varnode }, &[], WORD);
        let one = build.constant(entry, 1, WORD);
        let sum = build.op(entry, IntAdd, &[read, one], WORD);
        build.op(entry, Pcode::Store, &[read, sum], WORD);
        build.other(entry, &[], &[]);
        let function = build.done();
        let found = found(&function);
        assert_eq!(found.seen[read.index()], Seen::Many);
        assert_eq!(found.seen[sum.index()], Seen::Many);
        assert!(!found.would_be_written());
    }

    #[test]
    fn joining_keeps_one_number_only_while_every_way_gives_it() {
        let six = Seen::One(Number::from(6_u32));
        let mut seen = Seen::Nothing;
        assert!(!seen.join(Seen::Nothing));
        assert!(seen.join(five()));
        assert!(!seen.join(five()));
        assert!(!seen.join(Seen::Nothing));
        assert_eq!(seen, five());
        assert!(seen.join(six));
        assert_eq!(seen, Seen::Many);
        assert!(!seen.join(five()));
        assert!(!seen.join(Seen::Nothing));
        assert_eq!(seen, Seen::Many);
    }
}

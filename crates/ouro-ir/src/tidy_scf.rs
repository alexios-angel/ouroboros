//! The clearing away of the bookkeeping that lifting to structured control
//! flow leaves.
//!
//! The lifting gives every way out of a loop or a branch a number and a
//! flag, and hands back a value from every arm even where one arm has none
//! to give. Most of that is never read, and goes here.

use smallvec::{SmallVec, smallvec};

use crate::Stop;
use crate::function::{BlockId, Def, Function, NewOp, OpId, Operands, RegionId, TypeId, ValueId};
use crate::kinds::{Kind, Pcode, Scf, Upstream};
use crate::liveness::{Liveness, delete_dead};
use crate::nested::{Flag, arith_flag, walk};

/// How many times [`tidy`] goes over a function at the most.
const ROUNDS: usize = 32;

/// Go over the function until a round changes nothing.
pub(crate) fn tidy(function: &mut Function) -> Result<(), Stop> {
    for _ in 0..ROUNDS {
        let mut changed = false;
        // Innermost first, so that an outer operation sees its inner ones
        // tidied. An operation that went meanwhile is in no block.
        for op in walk(function, RegionId::TOP, false).into_iter().rev() {
            if function.is_in_a_block(op) {
                changed |= tidy_one(function, op)?;
            }
        }
        let live = Liveness::of(function)?;
        changed |= delete_dead(function, &live)?.erased;
        if !changed {
            break;
        }
    }
    Ok(())
}

/// Tidy an operation that is a branch or a loop. True if something changed.
fn tidy_one(function: &mut Function, op: OpId) -> Result<bool, Stop> {
    match function[op].kind {
        Kind::Scf(Scf::If | Scf::IndexSwitch { .. }) => tidy_branch(function, op),
        Kind::Scf(Scf::While) => {
            let held = Loop::of(function, op)?;
            Ok(held.drop_unread(function)? || held.read_directly(function)?)
        }
        _ => Ok(false),
    }
}

/// The `scf.yield` a region ends in.
fn yield_of(function: &Function, region: RegionId) -> Result<OpId, Stop> {
    function[region]
        .last_block
        .and_then(|block| function[block].last_op)
        .filter(|last| function[*last].kind == Scf::Yield)
        .ok_or(Stop::NotRepeated("a region that does not end in a yield"))
}

/// The value a branch or a loop's test goes by: its first operand.
fn decides(function: &Function, op: OpId) -> Result<ValueId, Stop> {
    function.operand_of(op, 0)
}

/// Whether a value stands in for one that is not there.
fn is_poison(function: &Function, value: ValueId) -> bool {
    function
        .maker(value)
        .is_some_and(|maker| function[maker].kind == Upstream::Poison)
}

/// Whether a region is one block that only ends.
fn only_yields(function: &Function, region: RegionId) -> bool {
    function[region].first_block.is_some_and(|block| {
        function[block].next.is_none() && function[block].first_op == function[block].last_op
    })
}

/// An operation, and those of its results that stay when it is made anew.
struct Kept {
    op: OpId,
    results: Vec<ValueId>,
}

impl Kept {
    /// Put an operation that gives only these results in the place of the old
    /// one. `new` says all else of it.
    fn rebuild(self, function: &mut Function, new: NewOp<'_>) -> Result<OpId, Stop> {
        let kinds = self.results.iter().map(|old| function[*old].ty);
        let kinds: Vec<TypeId> = kinds.collect();
        let made = function.create(new.making(&kinds));
        function.insert_before(made, self.op)?;
        for (old, new) in self.results.into_iter().zip(function.results(made)) {
            function.replace_all_uses_with(old, new);
        }
        function.erase_op(self.op, true)?;
        Ok(made)
    }
}

/// An `scf.if` or an `scf.index_switch`.
struct Branch {
    op: OpId,
    /// The `scf.yield` that each of its arms ends in.
    yields: SmallVec<[OpId; 4]>,
}

impl Branch {
    fn of(function: &Function, op: OpId) -> Result<Self, Stop> {
        let regions = function[op].regions.iter();
        let yields = regions.map(|region| yield_of(function, *region));
        let yields: SmallVec<[OpId; 4]> = yields.collect::<Result<_, _>>()?;
        if function[op].kind == Scf::If && yields.len() != 2 {
            return Err(Stop::NotRepeated("an `scf.if` without its two regions"));
        }
        Ok(Self { op, yields })
    }

    /// The one value every arm gives for a result, where it can be read from
    /// here. An arm that has none to give is not asked.
    fn one_value(&self, function: &Function, index: usize) -> Result<Option<ValueId>, Stop> {
        let given = self.yields.iter();
        let given = given.map(|end| function.operand_of(*end, index));
        let given: SmallVec<[ValueId; 4]> = given.collect::<Result<_, _>>()?;
        let mut real = given.iter().filter(|value| !is_poison(function, **value));
        let Some(first) = real.next() else {
            // None of them has one, so it does not matter which is read.
            let any = given.first().copied();
            return any
                .map(Some)
                .ok_or(Stop::NotRepeated("a branch without an arm"));
        };
        let is_only = real.all(|other| other == first);
        Ok((is_only && !function.is_made_within(*first, self.op)).then_some(*first))
    }

    /// Have what reads a result read the one value every arm gives for it.
    /// True if something changed.
    fn read_directly(&self, function: &mut Function) -> Result<bool, Stop> {
        let mut changed = false;
        for (index, result) in function.results(self.op).enumerate() {
            if !function.is_read(result) {
                continue;
            }
            if let Some(value) = self.one_value(function, index)? {
                function.replace_all_uses_with(result, value);
                changed = true;
            }
        }
        Ok(changed)
    }

    /// Whether a result of an `scf.if` is a flag for the opposite of its
    /// condition, or for the condition itself. None for what is no flag: one that
    /// is one in one arm and zero in the other.
    fn is_opposite(&self, function: &Function, index: usize) -> Result<Option<bool>, Stop> {
        let mut flags: SmallVec<[Option<Flag>; 2]> = SmallVec::new();
        for end in &self.yields {
            flags.push(arith_flag(function, function.operand_of(*end, index)?));
        }
        Ok(match flags[..] {
            [Some(Flag::One), Some(Flag::Zero)] => Some(false),
            [Some(Flag::Zero), Some(Flag::One)] => Some(true),
            _ => None,
        })
    }

    /// Have what reads a flag cut down to one bit read the condition of the
    /// `scf.if` instead, or its opposite. True if something changed.
    fn read_condition(&self, function: &mut Function) -> Result<bool, Stop> {
        let mut changed = false;
        for (index, result) in function.results(self.op).enumerate() {
            let Some(is_opposite) = self.is_opposite(function, index)? else {
                continue;
            };
            for cut in cuts_of(function, result) {
                let condition = self.condition(function, is_opposite)?;
                function.replace_all_uses_with(cut, condition);
                changed = true;
            }
        }
        Ok(changed)
    }

    /// What the `scf.if` goes by, or the opposite of it, made before it.
    fn condition(&self, function: &mut Function, opposite: bool) -> Result<ValueId, Stop> {
        let condition = decides(function, self.op)?;
        if !opposite {
            return Ok(condition);
        }
        let truth = function.make_true();
        let reads = [condition, function.result(truth)];
        let inverse = function.make(Upstream::XOrI, &reads, function[condition].ty);
        function.insert_all_before(&[truth, inverse], self.op)?;
        Ok(function.result(inverse))
    }

    /// Hand back no more what nothing reads. Gives the branch as it then is:
    /// this one, or the one made in its place.
    fn drop_unread(&self, function: &mut Function) -> Result<OpId, Stop> {
        let results: Vec<ValueId> = function.results(self.op).collect();
        let is_read = |index: &usize| function.is_read(results[*index]);
        let keep: Vec<usize> = (0..results.len()).filter(is_read).collect();
        if keep.len() == results.len() {
            return Ok(self.op);
        }
        let regions = function.detach_regions(self.op);
        for end in &self.yields {
            let kept = keep.iter().map(|index| function.operand_of(*end, *index));
            let kept: Operands = kept.collect::<Result<_, _>>()?;
            let forward = function.create(NewOp::reading(Scf::Yield, &kept));
            function.replace_op(*end, forward)?;
        }
        let kept = Kept {
            op: self.op,
            results: keep.iter().map(|index| results[*index]).collect(),
        };
        let reads = [decides(function, self.op)?];
        let new = NewOp::reading(function[self.op].kind.clone(), &reads);
        kept.rebuild(function, new.holding(&regions))
    }
}

/// The values that are a flag cut down to one bit.
fn cuts_of(function: &Function, flag: ValueId) -> SmallVec<[ValueId; 8]> {
    let readers = function.readers(flag).map(|reader| reader.op);
    let cuts = readers.filter(|user| function[*user].kind == Upstream::TruncI);
    cuts.map(|cut| function.result(cut))
        .filter(|cut| function.is_one_bit(*cut))
        .collect()
}

/// Have what reads a result read the one value every arm gives for it, drop
/// the results nothing reads, and drop a branch that is left with nothing in
/// it. True if something changed.
fn tidy_branch(function: &mut Function, op: OpId) -> Result<bool, Stop> {
    let branch = Branch::of(function, op)?;
    let mut changed = branch.read_directly(function)?;
    if function[op].kind == Scf::If {
        changed |= branch.read_condition(function)?;
    }
    let left = branch.drop_unread(function)?;
    let mut regions = function[left].regions.iter();
    let does_nothing = regions.all(|region| only_yields(function, *region));
    if function[left].results == 0 && does_nothing {
        function.erase_op(left, true)?;
        return Ok(true);
    }
    Ok(changed || left != op)
}

/// A loop, its two blocks and what they end in.
struct Loop {
    op: OpId,
    /// The block of its test, which ends in the `scf.condition`.
    before: BlockId,
    condition: OpId,
    /// The block of its body, which ends in the `scf.yield`.
    after: BlockId,
    forward: OpId,
}

/// What a loop carries round at one place.
struct Carried {
    /// The number of the place.
    index: usize,
    /// What the test takes, and what it hands on.
    taken: ValueId,
    passed: ValueId,
    /// What the body takes.
    returned: ValueId,
    /// What the loop gives.
    result: ValueId,
}

impl Loop {
    fn of(function: &Function, op: OpId) -> Result<Self, Stop> {
        let blocks = function[op].regions.iter();
        let blocks: SmallVec<[Option<BlockId>; 2]> =
            blocks.map(|region| function[*region].first_block).collect();
        let [Some(before), Some(after)] = blocks[..] else {
            return Err(Stop::NotRepeated("a loop without its two blocks"));
        };
        let condition = function[before]
            .last_op
            .filter(|last| function[*last].kind == Scf::Condition)
            .ok_or(Stop::NotRepeated("a loop whose test does not end in one"))?;
        let forward = function[after]
            .last_op
            .filter(|last| function[*last].kind == Scf::Yield)
            .ok_or(Stop::NotRepeated(
                "a loop whose body does not end in a yield",
            ))?;
        decides(function, condition)?;
        Ok(Self {
            op,
            before,
            condition,
            after,
            forward,
        })
    }

    /// What the test hands on, to the body and to what follows the loop.
    fn handed_on(&self, function: &Function) -> Operands {
        function[self.condition].operands[1..].into()
    }

    /// What goes round at each place. None for a loop that hands on more or less
    /// than it is given: dropping a result must not move what the remaining
    /// results are tied to, so only the carried values and results at the same
    /// position go together.
    fn carried(&self, function: &Function) -> Result<Option<Vec<Carried>>, Stop> {
        let count = function[self.op].operands.len();
        let passed = self.handed_on(function);
        let back = function[self.forward].operands.len();
        let results: Vec<ValueId> = function.results(self.op).collect();
        if [results.len(), passed.len(), back] != [count; 3] {
            return Ok(None);
        }
        let (taken, returned) = (&function[self.before].args, &function[self.after].args);
        if [taken.len(), returned.len()] != [count; 2] {
            return Err(Stop::NotRepeated(
                "a loop whose blocks take other than it carries",
            ));
        }
        let at = |index| Carried {
            index,
            taken: taken[index],
            passed: passed[index],
            returned: returned[index],
            result: results[index],
        };
        Ok(Some((0..count).map(at).collect()))
    }

    /// Whether a value goes round only to be handed round again, in its own
    /// place: handed on in another place, it is what that place reads.
    fn is_dead(&self, function: &Function, carried: &Carried) -> bool {
        let is_only_at = |value: ValueId, op: OpId, index: usize| {
            let mut readers = function.readers(value);
            readers.all(|reader| reader.op == op && reader.index as usize == index)
        };
        !function.is_read(carried.result)
            && is_only_at(carried.returned, self.forward, carried.index)
            && is_only_at(carried.taken, self.condition, carried.index + 1)
    }

    /// Drop the values the loop carries round that nothing reads. True if one
    /// went.
    fn drop_unread(&self, function: &mut Function) -> Result<bool, Stop> {
        let Some(carried) = self.carried(function)? else {
            return Ok(false);
        };
        share_results(function, &carried);
        let is_dead = |each: &Carried| self.is_dead(function, each);
        let (dropped, kept): (Vec<_>, Vec<_>) = carried.into_iter().partition(is_dead);
        if dropped.is_empty() {
            return Ok(false);
        }
        self.hand_round(function, &kept)?;
        for each in dropped.iter().rev() {
            function.erase_arg(each.taken, true)?;
            function.erase_arg(each.returned, true)?;
        }
        let regions = function.detach_regions(self.op);
        let given = kept.iter().map(|each| each.index);
        let given = given.map(|index| function[self.op].operands[index]);
        let given: Operands = given.collect();
        let kept = Kept {
            op: self.op,
            results: kept.iter().map(|each| each.result).collect(),
        };
        let new = NewOp::reading(Scf::While, &given).holding(&regions);
        kept.rebuild(function, new)?;
        Ok(true)
    }

    /// Have the test hand on only these, and the body hand back only these.
    fn hand_round(&self, function: &mut Function, kept: &[Carried]) -> Result<(), Stop> {
        let mut closes: Operands = smallvec![decides(function, self.condition)?];
        closes.extend(kept.iter().map(|each| each.passed));
        let closing = function.create(NewOp::reading(Scf::Condition, &closes));
        function.replace_op(self.condition, closing)?;
        let back = &function[self.forward].operands;
        let back: Operands = kept.iter().map(|each| back[each.index]).collect();
        let yielding = function.create(NewOp::reading(Scf::Yield, &back));
        function.replace_op(self.forward, yielding)
    }

    /// Let the work of the loop, and what follows it, read directly what the
    /// test only hands on: a value from outside the loop, or a constant. True if
    /// something changed.
    fn read_directly(&self, function: &mut Function) -> Result<bool, Stop> {
        let mut changed = false;
        for (index, handed) in self.handed_on(function).into_iter().enumerate() {
            let targets = self.read_at(function, index)?;
            if targets.is_empty() || !self.is_known_outside(function, handed) {
                continue;
            }
            for target in targets {
                let value = function.at_hand(handed, target)?;
                function.replace_all_uses_with(target, value);
            }
            changed = true;
        }
        Ok(changed)
    }

    /// What the body and what follows the loop know as the value that the test
    /// hands on at a place, where something reads it.
    fn read_at(&self, function: &Function, index: usize) -> Result<SmallVec<[ValueId; 2]>, Stop> {
        let argument = function[self.after].args.get(index).copied();
        let result = function.results(self.op).nth(index);
        let (Some(argument), Some(result)) = (argument, result) else {
            return Err(Stop::NotRepeated("a loop hands on more than it gives back"));
        };
        let known = [argument, result].into_iter();
        Ok(known.filter(|value| function.is_read(*value)).collect())
    }

    /// Whether a value can be read outside the loop too: it is a constant, or
    /// made before the loop.
    fn is_known_outside(&self, function: &Function, value: ValueId) -> bool {
        constant_that_makes(function, value).is_some() || !function.is_made_within(value, self.op)
    }
}

/// Two places are handed the same value each turn, one of them never read
/// inside the loop: its result is the other's.
fn share_results(function: &mut Function, carried: &[Carried]) {
    for each in carried {
        let mut before = carried[..each.index].iter();
        let same = before.find(|other| other.passed == each.passed);
        let is_read_inside = function.is_read(each.taken) || function.is_read(each.returned);
        if let Some(same) = same
            && !is_read_inside
        {
            function.replace_all_uses_with(each.result, same.result);
        }
    }
}

/// The `pcode.const` that makes a value, when one does.
fn constant_that_makes(function: &Function, value: ValueId) -> Option<OpId> {
    let maker = function.maker(value)?;
    matches!(function[maker].kind, Kind::Pcode(Pcode::Const { .. })).then_some(maker)
}

impl Function {
    /// What is read instead of `target`, where that is always `value`: a constant
    /// is made anew where `target` is made, and any other value is read as it is.
    fn at_hand(&mut self, value: ValueId, target: ValueId) -> Result<ValueId, Stop> {
        let Some(constant) = constant_that_makes(self, value) else {
            return Ok(value);
        };
        let copy = self.copy_of_constant(constant);
        match self[target].def {
            Def::Result { op, .. } => self.insert_after(copy, op)?,
            Def::Argument { block, .. } => {
                let first = self[block].first_op;
                let first = first.ok_or(Stop::NotRepeated("a loop whose body is empty"))?;
                self.insert_before(copy, first)?;
            }
        }
        Ok(self.result(copy))
    }

    /// A constant like this one, with all it carries, in no block yet.
    fn copy_of_constant(&mut self, constant: OpId) -> OpId {
        let held = &self[constant];
        let ty = self[held.first_result].ty;
        let copy = NewOp::reading(held.kind.clone(), &[]);
        let copy = copy.from(held.at).carrying(held.more);
        self.create(copy.making(&[ty]))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::testing::{Build, OTHER, text};
    use crate::nested::testing::{add, number, plain, region, structured, value};
    use ouro_core::Opcode::IntAdd;

    const WORD: TypeId = TypeId(0);
    const BIT: TypeId = TypeId(1);

    /// A function of one block that takes a number, with a flag made of it.
    fn begun() -> (Function, BlockId, ValueId, ValueId) {
        let mut build = Build::new(&[32, 1]);
        let entry = build.block(&[0]);
        let given = build.argument(entry, 0);
        let flag = build.op(entry, Pcode::Bool, &[given], 1);
        (build.done(), entry, given, flag)
    }

    /// An `scf.if` on `flag` at the end of `block`, each arm of which yields
    /// what `arms` says of it.
    fn branch(
        function: &mut Function,
        block: BlockId,
        flag: ValueId,
        makes: &[TypeId],
        mut arms: impl FnMut(&mut Function, BlockId, bool) -> Vec<ValueId>,
    ) -> OpId {
        let mut regions = Vec::new();
        for then in [true, false] {
            let (arm, inside) = region(function, &[]);
            let yielded = arms(function, inside, then);
            add(function, inside, Scf::Yield, &yielded, &[], &[]);
            regions.push(arm);
        }
        add(function, block, Scf::If, &[flag], makes, &regions)
    }

    /// What `tidy` leaves of a function that is ended here.
    fn tidied(mut function: Function, entry: BlockId) -> Vec<String> {
        add(&mut function, entry, OTHER, &[], &[], &[]);
        tidy(&mut function).unwrap();
        text(&function)
    }

    #[test]
    fn the_one_value_every_arm_gives_is_read_directly() {
        let (mut function, entry, given, flag) = begun();
        let poison = value(&mut function, entry, Upstream::Poison, &[], WORD);
        let held = branch(&mut function, entry, flag, &[WORD, WORD], |_, _, then| {
            // The first result is the number given, whichever arm ran. The
            // second is that number in one arm and nothing in the other.
            vec![given, if then { given } else { poison }]
        });
        let results: Vec<ValueId> = function.results(held).collect();
        add(&mut function, entry, Pcode::Store, &results, &[], &[]);
        assert_eq!(tidied(function, entry), ["^0(v0): store(v0, v0); other0()"]);
    }

    #[test]
    fn a_value_made_in_an_arm_stays_a_result() {
        let (mut function, entry, given, flag) = begun();
        let held = branch(
            &mut function,
            entry,
            flag,
            &[WORD, WORD],
            |function, inside, _| {
                let sum = value(function, inside, IntAdd, &[given, given], WORD);
                vec![sum, given]
            },
        );
        let results: Vec<ValueId> = function.results(held).collect();
        add(&mut function, entry, Pcode::Store, &results, &[], &[]);
        // The second result is the number given and goes. The first is a sum
        // of either arm, and stays the one result of a branch made anew.
        assert_eq!(
            tidied(function, entry),
            ["^0(v0): v1 = bool(v0); \
              v6 = scf.if(v1) { ^1(): v2 = INT_ADD(v0, v0); scf.yield(v2) } \
              { ^2(): v3 = INT_ADD(v0, v0); scf.yield(v3) }; store(v6, v0); other0()"]
        );
    }

    #[test]
    fn a_flag_of_one_and_zero_is_the_condition() {
        for inverted in [false, true] {
            let (mut function, entry, given, flag) = begun();
            let one = number(&mut function, entry, structured, 1, WORD);
            let zero = number(&mut function, entry, structured, 0, WORD);
            let held = branch(
                &mut function,
                entry,
                flag,
                &[WORD],
                |function, inside, then| {
                    add(function, inside, Pcode::Store, &[given, given], &[], &[]);
                    vec![if then == inverted { zero } else { one }]
                },
            );
            let result = function.result(held);
            let cut = value(&mut function, entry, Upstream::TruncI, &[result], BIT);
            add(&mut function, entry, Pcode::Store, &[given, cut], &[], &[]);
            let arms = "scf.if(v1) { ^1(): store(v0, v0); scf.yield() } \
                        { ^2(): store(v0, v0); scf.yield() }";
            let expected = if inverted {
                // The opposite of the condition is made before the branch.
                format!(
                    "^0(v0): v1 = bool(v0); v6 = arith.constant 1; v7 = arith.xori(v1, v6); \
                     {arms}; store(v0, v7); other0()"
                )
            } else {
                format!("^0(v0): v1 = bool(v0); {arms}; store(v0, v1); other0()")
            };
            assert_eq!(tidied(function, entry), [expected]);
        }
    }

    /// A loop at the end of `block` that carries `initial` round. Its test
    /// ends in a condition on `flag` that hands on what `passes` says of the
    /// values it takes, and its body hands back what it takes.
    fn carrying(
        function: &mut Function,
        block: BlockId,
        flag: ValueId,
        initial: &[ValueId],
        passes: impl FnOnce(&mut Function, BlockId, &[ValueId]) -> Vec<ValueId>,
    ) -> OpId {
        let kinds: Vec<TypeId> = initial.iter().map(|value| function[*value].ty).collect();
        let (test, before) = region(function, &kinds);
        let taken = function[before].args.clone();
        let mut closes = vec![flag];
        closes.extend(passes(function, before, &taken));
        add(function, before, Scf::Condition, &closes, &[], &[]);
        let (body, after) = region(function, &kinds);
        let back = function[after].args.clone();
        add(function, after, Scf::Yield, &back, &[], &[]);
        add(function, block, Scf::While, initial, &kinds, &[test, body])
    }

    #[test]
    fn a_value_that_only_goes_round_is_dropped() {
        let (mut function, entry, given, flag) = begun();
        let sum = value(&mut function, entry, IntAdd, &[given, given], WORD);
        // The first place is stored in the test, so it stays. The second only
        // goes round, and nothing reads what the loop gives back for it.
        let held = carrying(
            &mut function,
            entry,
            flag,
            &[given, sum],
            |function, before, taken| {
                add(
                    function,
                    before,
                    Pcode::Store,
                    &[taken[0], taken[0]],
                    &[],
                    &[],
                );
                taken.to_vec()
            },
        );
        assert_eq!(function[held].results, 2);
        assert_eq!(
            tidied(function, entry),
            ["^0(v0): v1 = bool(v0); \
              v9 = scf.while(v0) { ^1(v3): store(v3, v3); scf.condition(v1, v3) } \
              { ^2(v5): scf.yield(v5) }; other0()"]
        );
    }

    #[test]
    fn what_a_test_only_hands_on_is_read_directly() {
        let (mut function, entry, given, flag) = begun();
        let five = number(&mut function, entry, plain, 5, WORD);
        // The test hands on a constant and a value from outside the loop,
        // whatever it was given. The body stores both, and so does what
        // follows the loop.
        let held = carrying(&mut function, entry, flag, &[given, given], |_, _, _| {
            vec![five, given]
        });
        let after = function.only_block(function[held].regions[1]).unwrap();
        let back = function[after].args.clone();
        let ending = function[after].last_op.unwrap();
        let stored = function.create(NewOp::reading(Pcode::Store, &back));
        function.insert_before(stored, ending).unwrap();
        let results: Vec<ValueId> = function.results(held).collect();
        add(&mut function, entry, Pcode::Store, &results, &[], &[]);
        // Each reader of the constant gets a copy of its own. With nothing
        // read of what the loop carries, it carries nothing.
        assert_eq!(
            tidied(function, entry),
            ["^0(v0): v1 = bool(v0); \
              scf.while() { ^1(): scf.condition(v1) } \
              { ^2(): v9 = const 5; store(v9, v0); scf.yield() }; \
              v10 = const 5; store(v10, v0); other0()"]
        );
    }

    #[test]
    fn a_copy_of_a_constant_carries_all_the_constant_does() {
        let (mut function, entry, given, flag) = begun();
        let five = number(&mut function, entry, plain, 5, WORD);
        let constant = function.maker(five).unwrap();
        function[constant].at = Some(0x1000);
        function[constant].more = 7;
        let held = carrying(&mut function, entry, flag, &[given], |_, _, _| vec![five]);
        let reads = [given, function.result(held)];
        let store = add(&mut function, entry, Pcode::Store, &reads, &[], &[]);
        add(&mut function, entry, OTHER, &[], &[], &[]);
        tidy(&mut function).unwrap();
        let copy = function.maker(function[store].operands[1]).unwrap();
        assert_ne!(copy, constant);
        let (copy, constant) = (&function[copy], &function[constant]);
        assert_eq!(copy.kind, constant.kind);
        assert_eq!((copy.at, copy.more), (Some(0x1000), 7));
    }

    #[test]
    fn a_branch_left_with_nothing_goes() {
        let (mut function, entry, _, flag) = begun();
        branch(&mut function, entry, flag, &[], |_, _, _| Vec::new());
        assert_eq!(tidied(function, entry), ["^0(v0): other0()"]);
    }

    #[test]
    fn a_switch_keeps_its_cases_when_it_is_made_anew() {
        let (mut function, entry, given, _) = begun();
        let index_type = function.index_type();
        let index = value(
            &mut function,
            entry,
            Upstream::IndexCast,
            &[given],
            index_type,
        );
        let mut regions = Vec::new();
        for _ in 0..2 {
            let (arm, inside) = region(&mut function, &[]);
            let sum = value(&mut function, inside, IntAdd, &[given, given], WORD);
            add(&mut function, inside, Pcode::Store, &[given, sum], &[], &[]);
            add(&mut function, inside, Scf::Yield, &[sum, sum], &[], &[]);
            regions.push(arm);
        }
        let held = add(
            &mut function,
            entry,
            Scf::IndexSwitch { cases: vec![7] },
            &[index],
            &[WORD, WORD],
            &regions,
        );
        let first = function.result(held);
        add(
            &mut function,
            entry,
            Pcode::Store,
            &[given, first],
            &[],
            &[],
        );
        let left = tidied(function, entry);
        assert!(left[0].contains("= scf.index_switch[7](v2)"), "{left:?}");
        assert!(left[0].contains("scf.yield(v3) }"), "{left:?}");
    }
}

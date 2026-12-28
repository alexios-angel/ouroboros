//! What the steps after the lifting ask of a function that holds regions.
//!
//! A function the lifting raised whole has one block in every region, and no
//! operation of it leads to a block. The loops' guards and the clearing away
//! keep it so. That makes the clean-ups of `passes/graph/simplify_regions.py` short
//! here: no block is out of reach, and no branch hands a block its arguments.
//!
//! | Here                | Repeats                                           |
//! |---------------------|---------------------------------------------------|
//! | [`walk`]            | `Region.walk` of `xdsl/ir/core.py`                |
//! | `Function::…`       | `Region.block`, `parent_region`, `is_ancestor`    |
//! | [`only_computes`]   | `_would_be_trivially_dead`, `is_side_effect_free` |
//! | [`is_trivially_dead`] | the function of that name                       |
//! | [`delete_dead`]     | `run_region_dce`                                  |

use crate::Stop;
use crate::function::{BlockId, Def, Function, OpId, RegionId, TypeId, ValueId};
use crate::kinds::{Does, Kind, Scf, Upstream};
use ouro_core::number::{ONE, ZERO};

/// What is said of a function in which the lifting left a branch.
pub(crate) const BRANCH_LEFT: &str = "a branch is left among structured control flow";

/// How deep operations may hold regions within regions here. The walks
/// below call themselves once a level, as xDSL's do, and the Python gives up
/// near three hundred levels. A function nested deeper than this is left to
/// it.
const DEEPEST: usize = 200;

/// Check that a function is as the lifting leaves one it raised whole: no
/// operation leads to a block, every region is one block, regions are held
/// no deeper than the walks here follow them, and nothing reads a value
/// that was erased.
pub(crate) fn check_lifted(function: &Function) -> Result<(), Stop> {
    if function.erased_reads != 0 {
        return Err(Stop::NotRepeated("a value that was erased is still read"));
    }
    let mut regions = vec![(RegionId::TOP, 0)];
    let mut several_blocks = false;
    while let Some((region, depth)) = regions.pop() {
        if depth > DEEPEST {
            return Err(Stop::NotRepeated(
                "regions are held deeper than the twin follows them",
            ));
        }
        several_blocks |= function.only_block(region).is_err();
        for block in function.blocks_of(region) {
            for op in function.ops_of(block) {
                if !function[op].successors.is_empty() {
                    return Err(Stop::NotRepeated(BRANCH_LEFT));
                }
                let held = function[op].regions.iter();
                regions.extend(held.map(|inner| (*inner, depth + 1)));
            }
        }
    }
    if several_blocks {
        return Err(Stop::NotRepeated(
            "a region of other than one block is left by the lifting",
        ));
    }
    Ok(())
}

/// `region.walk(region_first=...)`: every operation in a region, at any
/// depth. An operation comes before what its regions hold, or after it when
/// `region_first` is set.
pub(crate) fn walk(function: &Function, region: RegionId, region_first: bool) -> Vec<OpId> {
    let mut found = Vec::new();
    walk_into(function, region, region_first, &mut found);
    found
}

fn walk_into(function: &Function, region: RegionId, region_first: bool, found: &mut Vec<OpId>) {
    for block in function.blocks_of(region) {
        for op in function.ops_of(block) {
            if !region_first {
                found.push(op);
            }
            for inner in &function[op].regions {
                walk_into(function, *inner, region_first, found);
            }
            if region_first {
                found.push(op);
            }
        }
    }
}

/// Where things are in a function that holds regions.
impl Function {
    /// `region.block`: the one block of a region. It fails for a region of
    /// no block or of several, as the Python does.
    pub(crate) fn only_block(&self, region: RegionId) -> Result<BlockId, Stop> {
        match (self[region].first_block, self[region].last_block) {
            (Some(first), Some(last)) if first == last => Ok(first),
            _ => Err(Stop::NotRepeated("a region that is not one block")),
        }
    }

    /// `op.parent_region()`: the region whose block an operation is in.
    pub(crate) fn region_around(&self, op: OpId) -> Option<RegionId> {
        self[self[op].block?].region
    }

    /// `_region_of` of `passes/graph/loop_guards.py`: the region a value is made
    /// directly in.
    pub(crate) fn made_in(&self, value: ValueId) -> Option<RegionId> {
        self[self.home(value)?].region
    }

    /// `ancestor.is_ancestor(op)`: whether an operation is `ancestor`, or
    /// anywhere in the regions it holds.
    pub(crate) fn is_within(&self, op: OpId, ancestor: OpId) -> bool {
        let mut at = op;
        while at != ancestor {
            let holder = self
                .region_around(at)
                .and_then(|region| self[region].holder);
            let Some(holder) = holder else {
                return false;
            };
            at = holder;
        }
        true
    }

    /// `ancestor.is_ancestor(value.owner)`: whether what makes a value is
    /// `ancestor`, or anywhere in the regions it holds.
    pub(crate) fn is_made_within(&self, value: ValueId, ancestor: OpId) -> bool {
        match self[value].def {
            Def::Result { op, .. } => self.is_within(op, ancestor),
            Def::Argument { block, .. } => self[block]
                .region
                .and_then(|region| self[region].holder)
                .is_some_and(|holder| self.is_within(holder, ancestor)),
        }
    }

    /// `op.operands[index]`, which fails for an operation that reads fewer
    /// values than that, as the Python does.
    pub(crate) fn operand_of(&self, op: OpId, index: usize) -> Result<ValueId, Stop> {
        let found = self[op].operands.get(index).copied();
        found.ok_or(Stop::NotRepeated(
            "an operation reads fewer values than is asked of it",
        ))
    }

    /// A new `arith.constant` that is true, in no block yet: the one bit, set.
    pub(crate) fn make_true(&mut self) -> OpId {
        let bit = self.type_of_width(1);
        self.make(Upstream::Constant { value: ONE }, &[], bit)
    }

    /// `Region(Block(arg_types=takes))`: a new region of one block, which
    /// takes values of these types. No operation holds it yet.
    pub(crate) fn new_region_of(&mut self, takes: &[TypeId]) -> (RegionId, BlockId) {
        let region = self.new_region();
        let block = self.new_block();
        for ty in takes {
            self.add_arg(block, *ty);
        }
        self.add_block(region, block);
        (region, block)
    }

    /// `_inside` of `passes/graph/loop_guards.py`: whether an operation is anywhere
    /// within a region.
    pub(crate) fn is_inside(&self, op: OpId, region: RegionId) -> bool {
        let mut around = self.region_around(op);
        while let Some(at) = around {
            if at == region {
                return true;
            }
            around = self[at]
                .holder
                .and_then(|holder| self.region_around(holder));
        }
        false
    }
}

/// What an `arith.constant` holds, as far as the Python asks: zero, one, or
/// anything else.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Flag {
    Zero,
    One,
    Other,
}

/// The number a value is when an `arith.constant` makes it, as the Python
/// reads it: `owner.value.value.data`. None for any other value.
///
/// xDSL keeps the number of a plain integer type as a signed one, so the one
/// bit that is set reads as minus one there, and is no one.
pub(crate) fn arith_flag(function: &Function, value: ValueId) -> Option<Flag> {
    let Kind::Upstream(Upstream::Constant { value: number }) =
        function[function.maker(value)?].kind
    else {
        return None;
    };
    let one_bit = function.widths[function[value].ty.index()] == 1;
    Some(if number == ZERO {
        Flag::Zero
    } else if number == ONE && !one_bit {
        Flag::One
    } else {
        Flag::Other
    })
}

/// Whether nothing an operation holds in its regions does anything but make
/// values: what `RecursiveMemoryEffect` has `is_side_effect_free` say of an
/// `scf.if`, an `scf.while` and an `scf.index_switch`.
fn holds_no_effect(function: &Function, op: OpId) -> Result<bool, Stop> {
    for region in &function[op].regions {
        for block in function.blocks_of(*region) {
            for inner in function.ops_of(block) {
                let harmless = match function[inner].kind {
                    // Both end a region and are pure.
                    Kind::Scf(Scf::Yield | Scf::Condition) => true,
                    Kind::Scf(Scf::If | Scf::While | Scf::IndexSwitch { .. }) => {
                        holds_no_effect(function, inner)?
                    }
                    ref other => match other.does() {
                        Does::Computes => true,
                        Does::Acts => false,
                        // What its class settles is said of an operation that
                        // ends a block without regard to its effects.
                        Does::Ends => {
                            return Err(Stop::NotRepeated(
                                "a way out of the function inside structured control flow",
                            ));
                        }
                    },
                };
                if !harmless {
                    return Ok(false);
                }
            }
        }
    }
    Ok(true)
}

/// `_would_be_trivially_dead`: whether an operation neither ends a block nor
/// does anything besides making its results.
pub(crate) fn only_computes(function: &Function, op: OpId) -> Result<bool, Stop> {
    match &function[op].kind {
        Kind::Scf(Scf::If | Scf::While | Scf::IndexSwitch { .. }) => holds_no_effect(function, op),
        other => Ok(other.does() == Does::Computes),
    }
}

/// `is_trivially_dead`: whether nothing reads an operation's results and it
/// does nothing else.
pub(crate) fn is_trivially_dead(function: &Function, op: OpId) -> Result<bool, Stop> {
    if function.results(op).any(|result| function.is_read(result)) {
        return Ok(false);
    }
    only_computes(function, op)
}

/// The finding of what is live: `_Liveness`, where every region is one block.
///
/// An operation is live when it ends a block, when it does something besides
/// making its results, or when something live reads one of them. The one
/// block of a region is the block the region is entered by, and what such a
/// block takes is handed over by nobody, so no argument is followed.
struct Marking<'a> {
    function: &'a Function,
    /// Whether an operation is live, by its number.
    live: Vec<bool>,
    /// Whether a block is one of those the function holds, by its number.
    reached: Vec<bool>,
    /// What was found live and has not yet passed the word on.
    work: Vec<OpId>,
}

impl Marking<'_> {
    /// `_live`.
    fn mark(&mut self, op: OpId) {
        if !std::mem::replace(&mut self.live[op.index()], true) {
            self.work.push(op);
        }
    }

    /// `_roots`: mark what is live whatever reads it.
    fn roots(&mut self, region: RegionId) -> Result<(), Stop> {
        let function = self.function;
        let block = function.only_block(region)?;
        self.reached[block.index()] = true;
        for op in function.ops_of(block) {
            for inner in &function[op].regions {
                self.roots(*inner)?;
            }
            if !only_computes(function, op)? {
                self.mark(op);
            }
        }
        Ok(())
    }

    /// `_operation` and `_read`: a live operation reads its operands, and
    /// what makes each is live when it is in the function.
    fn pass_on(&mut self, op: OpId) -> Result<(), Stop> {
        let function = self.function;
        for value in &function[op].operands {
            if *value == ValueId::ERASED {
                return Err(Stop::NotRepeated(
                    "something live reads a value that was erased",
                ));
            }
            let Def::Result { op: maker, .. } = function[*value].def else {
                continue;
            };
            let in_reach = function[maker]
                .block
                .is_some_and(|block| self.reached[block.index()]);
            if in_reach {
                self.mark(maker);
            }
        }
        Ok(())
    }
}

/// `_delete_dead`, for one region of one block: its operations from the last
/// to the first, each erased when it is not live, and gone into when it is.
fn delete_from(function: &mut Function, region: RegionId, live: &[bool]) -> Result<bool, Stop> {
    let mut erased = false;
    let block = function.only_block(region)?;
    let mut at = function[block].last_op;
    while let Some(op) = at {
        at = function[op].prev;
        if live[op.index()] {
            for inner in function[op].regions.clone() {
                erased |= delete_from(function, inner, live)?;
            }
        } else {
            erased = true;
            function.erase_op(op, false)?;
        }
    }
    Ok(erased)
}

/// `run_region_dce`, for the function's own region: take away every
/// operation that nothing with an effect depends on. True if one went.
pub(crate) fn delete_dead(function: &mut Function) -> Result<bool, Stop> {
    let mut marking = Marking {
        function,
        live: vec![false; function.ops.len()],
        reached: vec![false; function.blocks.len()],
        work: Vec::new(),
    };
    marking.roots(RegionId::TOP)?;
    // Each operation found live passes the word to what it reads, once.
    // Marking only ever adds, so any order of work ends with the same set.
    while let Some(op) = marking.work.pop() {
        marking.pass_on(op)?;
    }
    let live = marking.live;
    let erased = delete_from(function, RegionId::TOP, &live)?;
    if function.erased_reads != 0 {
        return Err(Stop::NotRepeated("something live reads what is not"));
    }
    Ok(erased)
}

/// What the tests of the steps after the lifting build their functions with.
#[cfg(test)]
pub(crate) mod testing {
    use crate::function::{BlockId, Function, NewOp, OpId, RegionId, TypeId, ValueId};
    use crate::kinds::{Kind, Pcode, Upstream};
    use ouro_core::number::Number;

    /// A new region of one block, which takes values of these types. Gives
    /// the region and its block.
    pub(crate) fn region(function: &mut Function, takes: &[TypeId]) -> (RegionId, BlockId) {
        function.new_region_of(takes)
    }

    /// A new last operation of a block, which makes values of these types
    /// and holds these regions.
    pub(crate) fn add(
        function: &mut Function,
        block: BlockId,
        kind: impl Into<Kind>,
        reads: &[ValueId],
        makes: &[TypeId],
        holds: &[RegionId],
    ) -> OpId {
        let op = function.create(NewOp::reading(kind, reads).making(makes).holding(holds));
        function.add_last(block, op);
        op
    }

    /// A new last operation of a block that makes one value, which is given.
    pub(crate) fn value(
        function: &mut Function,
        block: BlockId,
        kind: impl Into<Kind>,
        reads: &[ValueId],
        ty: TypeId,
    ) -> ValueId {
        let op = add(function, block, kind, reads, &[ty], &[]);
        function.result(op)
    }

    /// A number as structuring makes one.
    pub(crate) fn structured(value: Number) -> Kind {
        Upstream::Constant { value }.into()
    }

    /// A number as every step before structuring makes one.
    pub(crate) fn plain(value: Number) -> Kind {
        Pcode::Const { value }.into()
    }

    /// A new last operation of a block that makes a number, as `kind` does.
    pub(crate) fn number(
        function: &mut Function,
        block: BlockId,
        kind: fn(Number) -> Kind,
        number: u64,
        ty: TypeId,
    ) -> ValueId {
        value(function, block, kind(Number::from(number)), &[], ty)
    }
}

#[cfg(test)]
mod tests {
    use super::testing::{add, number, plain, region, structured, value};
    use super::*;
    use crate::function::testing::{Build, OTHER, text};
    use crate::kinds::Pcode;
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
    /// what `arms` makes in it.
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

    #[test]
    fn a_walk_meets_an_operation_before_what_it_holds_or_after() {
        let (mut function, entry, given, flag) = begun();
        let held = branch(&mut function, entry, flag, &[], |function, inside, _| {
            value(function, inside, IntAdd, &[given, given], WORD);
            Vec::new()
        });
        let last = add(&mut function, entry, OTHER, &[], &[], &[]);
        let names = |ops: Vec<OpId>| -> Vec<u32> { ops.iter().map(|op| op.0).collect() };
        // 0 is the flag; 1 and 2 are the sum and the yield of one arm, 3 and
        // 4 those of the other, and 5 is the `scf.if`.
        assert_eq!(held.0, 5);
        assert_eq!(
            names(walk(&function, RegionId::TOP, false)),
            [0, 5, 1, 2, 3, 4, last.0]
        );
        assert_eq!(
            names(walk(&function, RegionId::TOP, true)),
            [0, 1, 2, 3, 4, 5, last.0]
        );
    }

    #[test]
    fn who_is_inside_what_is_told_by_the_regions() {
        let (mut function, entry, given, flag) = begun();
        let mut sums = Vec::new();
        let held = branch(&mut function, entry, flag, &[], |function, inside, _| {
            sums.push(value(function, inside, IntAdd, &[given, given], WORD));
            Vec::new()
        });
        let sum = function.maker(sums[0]).unwrap();
        let arm = function[held].regions[0];
        assert!(function.is_within(sum, held) && function.is_within(held, held));
        assert!(!function.is_within(held, sum));
        assert!(function.is_made_within(sums[0], held));
        assert!(!function.is_made_within(given, held) && !function.is_made_within(flag, held));
        assert!(function.is_inside(sum, arm) && !function.is_inside(held, arm));
        assert!(!function.is_inside(sum, function[held].regions[1]));
        assert_eq!(function.made_in(sums[0]), Some(arm));
        assert_eq!(function.made_in(given), Some(RegionId::TOP));
        assert_eq!(function.region_around(held), Some(RegionId::TOP));
    }

    #[test]
    fn an_operation_that_holds_regions_computes_only_when_all_in_them_does() {
        let (mut function, entry, given, flag) = begun();
        let quiet = branch(
            &mut function,
            entry,
            flag,
            &[WORD],
            |function, inside, _| vec![value(function, inside, IntAdd, &[given, given], WORD)],
        );
        let loud = branch(&mut function, entry, flag, &[], |function, inside, then| {
            if then {
                add(function, inside, Pcode::Store, &[given, given], &[], &[]);
            }
            Vec::new()
        });
        assert_eq!(only_computes(&function, quiet), Ok(true));
        assert_eq!(only_computes(&function, loud), Ok(false));
        assert_eq!(is_trivially_dead(&function, quiet), Ok(true));
        // The end of a region is no computation, though it is pure.
        let ending = function[function.only_block(function[quiet].regions[0]).unwrap()].last_op;
        assert_eq!(only_computes(&function, ending.unwrap()), Ok(false));
        // Read, the quiet one is not dead.
        let result = function.result(quiet);
        add(
            &mut function,
            entry,
            Pcode::Store,
            &[given, result],
            &[],
            &[],
        );
        assert_eq!(is_trivially_dead(&function, quiet), Ok(false));
    }

    #[test]
    fn a_way_out_inside_a_region_is_not_guessed_at() {
        let (mut function, entry, _, flag) = begun();
        let (arm, inside) = region(&mut function, &[]);
        add(&mut function, inside, OTHER, &[], &[], &[]);
        let held = add(&mut function, entry, Scf::If, &[flag], &[], &[arm]);
        assert!(only_computes(&function, held).is_err());
    }

    #[test]
    fn what_nothing_with_an_effect_reads_goes_at_every_depth() {
        let (mut function, entry, given, flag) = begun();
        // Nobody reads the first `scf.if`, and it only computes: it goes
        // whole. The second stores in one arm, so it stays, without the sum
        // that nothing in it reads.
        branch(
            &mut function,
            entry,
            flag,
            &[WORD],
            |function, inside, _| vec![value(function, inside, IntAdd, &[given, given], WORD)],
        );
        branch(&mut function, entry, flag, &[], |function, inside, then| {
            let sum = value(function, inside, IntAdd, &[given, given], WORD);
            value(function, inside, IntAdd, &[sum, sum], WORD);
            if then {
                add(function, inside, Pcode::Store, &[given, sum], &[], &[]);
            }
            Vec::new()
        });
        add(&mut function, entry, OTHER, &[], &[], &[]);
        assert_eq!(delete_dead(&mut function), Ok(true));
        assert_eq!(
            text(&function),
            ["^0(v0): v1 = bool(v0); \
              scf.if(v1) { ^3(): v5 = INT_ADD(v0, v0); store(v0, v5); scf.yield() } \
              { ^4(): scf.yield() }; other0()"]
        );
        // What the sums read is read by nobody else any more.
        assert_eq!(function.readers(given).count(), 4);
        assert_eq!(delete_dead(&mut function), Ok(false));
    }

    #[test]
    fn a_constant_of_one_bit_is_no_one() {
        let (mut function, entry, given, _) = begun();
        let read = |function: &Function, value| arith_flag(function, value);
        let zero = number(&mut function, entry, structured, 0, WORD);
        let one = number(&mut function, entry, structured, 1, WORD);
        let two = number(&mut function, entry, structured, 2, WORD);
        let truth = number(&mut function, entry, structured, 1, BIT);
        let lie = number(&mut function, entry, structured, 0, BIT);
        let other = number(&mut function, entry, plain, 1, WORD);
        assert_eq!(read(&function, zero), Some(Flag::Zero));
        assert_eq!(read(&function, one), Some(Flag::One));
        assert_eq!(read(&function, two), Some(Flag::Other));
        assert_eq!(read(&function, truth), Some(Flag::Other));
        assert_eq!(read(&function, lie), Some(Flag::Zero));
        assert_eq!(read(&function, other), None);
        assert_eq!(read(&function, given), None);
    }

    #[test]
    fn a_function_the_lifting_left_a_branch_in_is_told() {
        let mut build = Build::new(&[32]);
        let (entry, after) = (build.block(&[]), build.block(&[]));
        build.branch(entry, after, &[]);
        build.other(after, &[], &[]);
        assert_eq!(
            check_lifted(&build.done()),
            Err(Stop::NotRepeated(BRANCH_LEFT))
        );

        let mut build = Build::new(&[32]);
        let (entry, after) = (build.block(&[]), build.block(&[]));
        build.other(entry, &[], &[]);
        build.other(after, &[], &[]);
        assert!(check_lifted(&build.done()).is_err());

        let (mut function, entry, _, flag) = begun();
        branch(&mut function, entry, flag, &[], |_, _, _| Vec::new());
        assert_eq!(check_lifted(&function), Ok(()));
    }

    #[test]
    fn regions_held_too_deep_are_left_to_the_python() {
        let (mut function, entry, _, flag) = begun();
        let mut block = entry;
        for _ in 0..=DEEPEST {
            let (arm, inside) = region(&mut function, &[]);
            add(&mut function, block, Scf::If, &[flag], &[], &[arm]);
            block = inside;
        }
        assert!(check_lifted(&function).is_err());
    }
}

//! What the steps after the lifting ask of a function that holds regions.
//!
//! The lifting leaves one block in every region that an operation holds, and
//! nothing in it leads to a block. The function's own region may keep several,
//! where a branch is left. A program decides how deep regions are held, so no
//! walk here calls itself.

use smallvec::{SmallVec, smallvec};

use crate::Stop;
use crate::function::{BlockId, Def, Function, OpId, RegionId, TypeId, ValueId};
use crate::kinds::{Does, Kind, Scf, Upstream};
use ouro_core::number::{ONE, ZERO};

/// The operations of a region's blocks, without what they hold.
fn ops_in(function: &Function, region: RegionId) -> impl Iterator<Item = OpId> {
    function
        .blocks_of(region)
        .flat_map(|block| function.ops_of(block))
}

/// Every operation in a region, at any depth. An operation comes before what
/// its regions hold, or after it when `region_first` is set.
pub(crate) fn walk(function: &Function, region: RegionId, region_first: bool) -> Vec<OpId> {
    walk_from(function, ops_in(function, region), region_first)
}

/// [`walk`], for these operations and all they hold.
pub(crate) fn walk_from(
    function: &Function,
    roots: impl Iterator<Item = OpId>,
    region_first: bool,
) -> Vec<OpId> {
    let mut found = Vec::new();
    // What is still to be met, the next one last, and whether what it holds
    // was met before it.
    let mut waiting: Vec<(OpId, bool)> = roots.map(|op| (op, false)).collect();
    waiting.reverse();
    while let Some((op, met_inside)) = waiting.pop() {
        if met_inside || function[op].regions.is_empty() {
            found.push(op);
            continue;
        }
        if region_first {
            waiting.push((op, true));
        } else {
            found.push(op);
        }
        let next = waiting.len();
        let regions = function[op].regions.iter();
        waiting.extend(regions.flat_map(|inner| ops_in(function, *inner).map(|op| (op, false))));
        waiting[next..].reverse();
    }
    found
}

/// Where things are in a function that holds regions.
impl Function {
    /// The one block of a region. It fails for a region of no block or of
    /// several.
    pub(crate) fn only_block(&self, region: RegionId) -> Result<BlockId, Stop> {
        match (self[region].first_block, self[region].last_block) {
            (Some(first), Some(last)) if first == last => Ok(first),
            _ => Err(Stop::NotRepeated("a region that is not one block")),
        }
    }

    /// The region whose block an operation is in.
    pub(crate) fn region_around(&self, op: OpId) -> Option<RegionId> {
        self[self[op].block?].region
    }

    /// The region a value is made directly in.
    pub(crate) fn made_in(&self, value: ValueId) -> Option<RegionId> {
        self[self.home(value)?].region
    }

    /// The block of `region` that holds `block`, however deeply, or `block`
    /// itself where that is in the region.
    pub(crate) fn block_in(&self, region: RegionId, block: Option<BlockId>) -> Option<BlockId> {
        let mut around = block;
        while let Some(at) = around.filter(|at| self[*at].region != Some(region)) {
            around = self.block_around(at);
        }
        around
    }

    /// Whether an operation is `ancestor`, or anywhere in the regions it
    /// holds.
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

    /// Whether what makes a value is `ancestor`, or anywhere in the regions
    /// it holds.
    pub(crate) fn is_made_within(&self, value: ValueId, ancestor: OpId) -> bool {
        match self[value].def {
            Def::Result { op, .. } => self.is_within(op, ancestor),
            Def::Argument { block, .. } => self[block]
                .region
                .and_then(|region| self[region].holder)
                .is_some_and(|holder| self.is_within(holder, ancestor)),
        }
    }

    /// The value an operation reads at a place. It fails for one that reads
    /// fewer values than that.
    pub(crate) fn operand_of(&self, op: OpId, index: usize) -> Result<ValueId, Stop> {
        let found = self[op].operands.get(index).copied();
        found.ok_or(Stop::NotRepeated(
            "an operation reads fewer values than is asked of it",
        ))
    }

    /// The types of these values.
    pub(crate) fn types_of(&self, values: &[ValueId]) -> Vec<TypeId> {
        values.iter().map(|value| self[*value].ty).collect()
    }

    /// Whether a value is one bit wide.
    pub(crate) fn is_one_bit(&self, value: ValueId) -> bool {
        self.widths[self[value].ty.index()] == 1
    }

    /// A new `arith.constant` that is true, in no block yet: the one bit, set.
    pub(crate) fn make_true(&mut self) -> OpId {
        let bit = self.type_of_width(1);
        self.make(Upstream::Constant { value: ONE }, &[], bit)
    }

    /// A new region of one block, which takes values of these types. No
    /// operation holds it yet.
    pub(crate) fn new_region_of(&mut self, takes: &[TypeId]) -> (RegionId, BlockId) {
        let region = self.new_region();
        let block = self.new_block();
        for ty in takes {
            self.add_arg(block, *ty);
        }
        self.add_block(region, block);
        (region, block)
    }

    /// Whether an operation is anywhere within a region.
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

/// What an `arith.constant` holds: zero, one, or anything else.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(crate) enum Flag {
    Zero,
    One,
    Other,
}

/// The number a value is when an `arith.constant` makes it. None for any
/// other value.
///
/// Only a number of more bits is `One`, as the flags the lifting makes are.
/// One bit that is set is a truth value, and `Other`.
pub(crate) fn arith_flag(function: &Function, value: ValueId) -> Option<Flag> {
    let Kind::Upstream(Upstream::Constant { value: number }) =
        function[function.maker(value)?].kind
    else {
        return None;
    };
    Some(if number == ZERO {
        Flag::Zero
    } else if number == ONE && !function.is_one_bit(value) {
        Flag::One
    } else {
        Flag::Other
    })
}

/// Whether an operation neither ends a block nor does anything besides making
/// its results. One that holds regions does what the operations in them do.
pub(crate) fn only_computes(function: &Function, op: OpId) -> bool {
    let kind = &function[op].kind;
    if !matches!(kind, Kind::Scf(_)) {
        // Nearly all operations hold no others, and then no list is needed.
        return kind.does() == Does::Computes;
    }
    let mut waiting: SmallVec<[OpId; 8]> = smallvec![op];
    while let Some(next) = waiting.pop() {
        match &function[next].kind {
            Kind::Scf(Scf::If | Scf::While | Scf::IndexSwitch { .. }) => {
                let regions = function[next].regions.iter();
                waiting.extend(regions.flat_map(|region| ops_in(function, *region)));
            }
            // The end of a region does nothing by itself.
            Kind::Scf(Scf::Yield | Scf::Condition) if next != op => {}
            other if other.does() == Does::Computes => {}
            _ => return false,
        }
    }
    true
}

/// Whether nothing reads an operation's results and it does nothing else.
pub(crate) fn is_trivially_dead(function: &Function, op: OpId) -> bool {
    !function.results(op).any(|result| function.is_read(result)) && only_computes(function, op)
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
    use crate::function::testing::{Build, OTHER};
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
        assert!(only_computes(&function, quiet));
        assert!(!only_computes(&function, loud));
        assert!(is_trivially_dead(&function, quiet));
        // The end of a region is no computation, though it is pure.
        let ending = function[function.only_block(function[quiet].regions[0]).unwrap()].last_op;
        assert!(!only_computes(&function, ending.unwrap()));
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
        assert!(!is_trivially_dead(&function, quiet));
    }

    #[test]
    fn a_way_out_inside_a_region_is_more_than_computing() {
        let (mut function, entry, _, flag) = begun();
        let (arm, inside) = region(&mut function, &[]);
        add(&mut function, inside, OTHER, &[], &[], &[]);
        let held = add(&mut function, entry, Scf::If, &[flag], &[], &[arm]);
        assert!(!only_computes(&function, held));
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
    fn how_deep_regions_are_held_is_no_matter() {
        let (mut function, entry, given, flag) = begun();
        let depth = 100_000;
        let (mut block, mut held) = (entry, Vec::new());
        for _ in 0..depth {
            let (arm, inside) = region(&mut function, &[]);
            held.push(add(&mut function, block, Scf::If, &[flag], &[], &[arm]));
            block = inside;
        }
        assert!(only_computes(&function, held[0]));
        assert_eq!(walk(&function, RegionId::TOP, false)[1..], held);
        held.reverse();
        assert_eq!(walk(&function, RegionId::TOP, true)[1..], held);
        add(
            &mut function,
            block,
            Pcode::Store,
            &[given, given],
            &[],
            &[],
        );
        assert!(!only_computes(&function, held[depth - 1]));
    }
}

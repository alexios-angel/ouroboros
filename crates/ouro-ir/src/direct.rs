//! A function in SSA form, straight from what its p-code says.
//!
//! The steps of [`crate::ssa`] make an operation of every read and every
//! write of a register first, and values out of those. Then a clean-up takes
//! most of it away again, as nobody reads what most instructions put into the
//! flags. Here it is worked out first which steps matter, and only those make
//! an operation.
//!
//! | Module      | What it is for                                              |
//! |-------------|-------------------------------------------------------------|
//! | `variables` | which registers and temporaries are parts of one variable   |
//! | `effects`   | what a call does to the variables                           |
//! | `used`      | which variables each step reads and writes                  |
//! | `needed`    | which steps make something that is read later               |
//! | `joins`     | where values of one variable meet                           |
//! | `values`    | the value each variable has, while a walk goes over the function |
//! | `filling`   | the walk, which makes the operations of each block          |
//! | `calling`   | the calls among them                                        |
//! | `returns`   | which registers for results the returns read                |
//!
//! What comes out is what [`crate::ssa::promote`] leaves, without what nothing
//! depends on, and with the rules of `simplify` asked of each computation: half
//! of all that instructions say comes to something simpler at once.

use crate::calls::Calls;
use crate::conventions::Conventions;
use crate::dominance::DominatorTree;
use crate::flow::{Does, Flow, Spot, Step};
use crate::function::{Function, NewOp, RegionId};
use crate::heritage::{Begun, Upto};
use crate::kinds::{Cf, NO_PCODE};
use crate::lift::Making;
use crate::regions::erase_unreachable_blocks;
use crate::repeats::Met;
use crate::rewrite::Apply;
use crate::ssa::{Changes, Overwriting, through_blocks_of_their_own};
use crate::{Group, Stop};

mod calling;
mod effects;
mod filling;
mod joins;
mod needed;
mod returns;
mod used;
mod values;
mod variables;

#[cfg(test)]
mod tests;

use filling::Filling;
use needed::Needed;
use used::Used;
use values::Values;

/// A function in SSA form, which starts at `entry`. None for one with a place
/// that can't be part of a variable, as no program has.
pub(crate) fn of(
    flow: &Flow,
    (conventions, entry): (&Conventions, u64),
    calls: &mut dyn Calls,
) -> Result<Option<Begun>, Stop> {
    asking(&[Group::Simplify], flow, ((conventions, entry), calls))
}

/// The same, with the rules of these groups asked of each computation as it is
/// made. With none it is what [`crate::ssa::promote`] leaves.
fn asking(
    groups: &[Group],
    flow: &Flow,
    ((conventions, entry), calls): ((&Conventions, u64), &mut dyn Calls),
) -> Result<Option<Begun>, Stop> {
    let changes = overwritten(flow, Overwriting::of(conventions, entry), calls)?;
    let mut passes = |target| {
        let called = match target {
            Some(target) => calls.at(target)?,
            None => calls.nobody()?,
        };
        let mut registers = conventions.arguments.clone();
        registers.retain(|register| called.may_take(*register, conventions));
        Ok((registers, called.real_result.is_some()))
    };
    let Some(used) = Used::of((flow, conventions), (&changes, &mut passes))? else {
        return Ok(None);
    };
    let is_pair_read = calls.gives_pair()?;
    Ok(Some(Begun {
        function: filled(used, is_pair_read, Apply::new(groups))?,
        after: Upto::Promote,
        changes,
    }))
}

/// What a call of each function may leave changed.
fn overwritten(
    flow: &Flow,
    mut found: Overwriting,
    calls: &mut dyn Calls,
) -> Result<Changes, Stop> {
    let mut written = vec![false; flow.places.len()];
    for step in &flow.steps {
        match step.does {
            Does::Call(Some(target)) => found.call(target, calls)?,
            Does::Call(None) => found.whole = false,
            Does::Other(name) => found.whole &= &*flow.names[name as usize] != NO_PCODE,
            _ => {}
        }
        if let Some(Spot::Place(place)) = step.output {
            written[place as usize] = true;
        }
    }
    for (place, _) in flow.places.iter().zip(written).filter(|it| it.1) {
        found.write(*place)?;
    }
    Ok(found.done())
}

/// The function that some steps come to. `is_pair_read` says that a caller reads the second
/// register of its result. `rules` are asked of each computation.
fn filled(mut used: Used, is_pair_read: bool, rules: Apply) -> Result<Function, Stop> {
    let first = used.flow.order[0];
    let mut function = outline(&used)?;
    if !is_pair_read {
        used.returned = returns::returned(&function, &used);
    }
    let used = &used;
    // Most of what is made now is thrown away again before anybody asks who reads it.
    function.knows_readers = false;
    let tree = DominatorTree::of(&function, first)?;
    // The rules would take a part out again of what it was joined to. So with them it is
    // only joined where somebody reads what is beside it.
    let needed = Needed::of(&function, used, rules.asks_any());
    let mut takes = joins::joins(&function, &tree, used);
    for (taken, read) in takes.iter_mut().zip(&needed.entering) {
        taken.intersect_with(read);
    }
    let mut met = Met::none_yet(&function, first, tree);
    met.make_room(used.flow.steps.len());
    let making = Making {
        flow: used.flow,
        function,
        registers: Values::of(&used.variables, first, (rules, met)),
    };
    let mut filling = Filling {
        made: vec![making.function.ops.len()],
        ends: Vec::new(),
        making,
        used,
        needed,
        takes,
    };
    filling.enter(first)?;
    filling.walk(first)?;
    filling.done()
}

/// The blocks that can be reached, each with nothing in it but the operation
/// that ends it, which reads nothing yet. All of these are made before
/// anything else, so that the branches to a block are in the order of the
/// blocks they are in.
fn outline(used: &Used) -> Result<Function, Stop> {
    let mut function = Function::new(Vec::new());
    function.stack = Some(used.conventions.pointer);
    for _ in &used.flow.order {
        function.new_block();
    }
    for block in &used.flow.order {
        function.add_block(RegionId::TOP, *block);
    }
    for block in &used.flow.order {
        let last = used.steps.of(*block).last();
        let last = last.ok_or(Stop::NotRepeated("a block with nothing in it"))?;
        end(&mut function, used.flow, &used.flow.steps[*last])?;
    }
    erase_unreachable_blocks(&mut function)?;
    Ok(function)
}

/// Have a block end as its last step says.
fn end(function: &mut Function, flow: &Flow, step: &Step) -> Result<(), Stop> {
    let kind = match step.does {
        Does::Jump(_) => Cf::Branch.into(),
        Does::Split(_) => Cf::CondBranch { handed: [0, 0] }.into(),
        _ => flow.decoded(step),
    };
    let end = NewOp::reading(kind, &[]).leading_to(flow.leads_to(step));
    let end = function.create(end.from(step.at));
    function.add_last(step.block, end);
    if matches!(step.does, Does::Through(_)) {
        through_blocks_of_their_own(function, step.block, end)?;
    }
    Ok(())
}

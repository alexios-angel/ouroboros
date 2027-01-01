//! Finds what the steps that name addresses look for.
//!
//! Most operations have nothing to do with an address. So one walk over all of
//! them lists those that do, and each step goes over the lists it needs.

use std::iter::successors;

use ouro_core::Opcode::IntAdd;

use crate::function::{Function, OpId, ValueId};
use crate::kinds::{High, Kind, Pcode};
use crate::types::{Naming, Slot};

/// What a walk over a function found, each list in the order of the walk.
#[derive(Default)]
pub(crate) struct Sought {
    /// What reads or writes memory, and the calls.
    pub reaching: Vec<OpId>,
    /// The sums with a number.
    pub sums: Vec<OpId>,
    /// The numbers that may be addresses, and the constants they are.
    pub numbers: Vec<(u64, ValueId)>,
    /// When the walk came to each operation, by its number, the first at 1. At
    /// 0 is what it did not come to.
    met: Vec<u32>,
}

impl Sought {
    /// When the walk came to an operation, or to the next that was there, where
    /// this one was put in since. Then it is before that one.
    fn turn(&self, naming: &Naming<'_, '_>, op: OpId) -> (u32, bool) {
        let mut from_here = successors(Some(op), |op| naming.function[*op].next);
        let met = from_here.find_map(|one| Some((*self.met.get(one.index())?, one == op)));
        met.unwrap_or_default()
    }

    /// Where a number as wide as an address is read that may be one, in the
    /// order a walk would come to it now.
    pub(crate) fn slots(&self, naming: &Naming<'_, '_>) -> Vec<Slot> {
        let function = &*naming.function;
        let is_wide = |value| function.size_of(value) == Ok(naming.pointer);
        let wide = self.numbers.iter().filter(|(_, value)| is_wide(*value));
        let readers = wide.flat_map(|(_, value)| function.readers(*value));
        let turns = readers.map(|reader| (self.turn(naming, reader.op), reader.index, reader.op));
        let mut turns: Vec<_> = turns.filter(|((met, _), ..)| *met != 0).collect();
        turns.sort_unstable();
        let slots = turns.into_iter().map(|(_, index, op)| (op, index as usize));
        slots.collect()
    }
}

impl Function {
    /// Whether the last thing an operation reads is a constant.
    fn ends_with_a_number(&self, op: OpId) -> bool {
        let last = self[op].operands.last();
        last.is_some_and(|last| self.constant(*last).is_some())
    }
}

impl Naming<'_, '_> {
    /// Walk over the function. The names it has are noted as well.
    pub(crate) fn look(&mut self) -> Sought {
        let function = &*self.function;
        let mut sought = Sought {
            met: vec![0; function.ops.len()],
            ..Sought::default()
        };
        self.names.clear();
        for (before, op) in function.every_op().enumerate() {
            sought.met[op.index()] = before as u32 + 1;
            match &function[op].kind {
                Kind::Pcode(Pcode::Const { value }) => {
                    let number = u64::try_from(*value).ok();
                    let near = number.filter(|number| self.known.is_near(*number));
                    let near = near.map(|number| (number, function.result(op)));
                    sought.numbers.extend(near);
                }
                Kind::Compute(IntAdd) if function.ends_with_a_number(op) => sought.sums.push(op),
                Kind::High(High::Symbol { .. }) => self.names.push(op),
                Kind::Pcode(Pcode::Load | Pcode::Store) => sought.reaching.push(op),
                other if other.is_call() => sought.reaching.push(op),
                _ => {}
            }
        }
        sought
    }
}

#[cfg(test)]
mod tests {
    use crate::function::OpId;
    use crate::known::Context;
    use crate::testing::{back, x86, x86_function};
    use crate::told::{ENTRY, TABLE, number, part, program, store, sum};
    use crate::types::Naming;

    #[test]
    fn what_was_put_in_since_the_walk_has_its_turn() {
        // The address in `at[at]` is made right before it is written to.
        let lines = [
            number("at", TABLE + 4, 64),
            number("by", 8, 64),
            sum("far", "int_mult", ["at", "by"]),
            sum("item", "int_add", ["far", "at"]),
            store("item", "at", 64),
            part("name", TABLE, ("table", 64)),
            back(&["at"]),
        ];
        let mut function = x86_function(&lines.concat());
        let context = Context {
            known: &program(&[]),
            conventions: &x86(),
            entry: ENTRY,
        };
        let mut naming = Naming::of(&mut function, &context);
        // What was there is found once, however often it is looked for.
        naming.look();
        let sought = naming.look();
        assert_eq!((naming.names.len(), sought.sums.len()), (1, 1));
        naming.name_what_is_reached(&sought.reaching).unwrap();
        let reads = |op: OpId| {
            let read = naming.function[op].operands.iter().enumerate();
            let read = read.filter(|(_, value)| naming.number(**value) == Some(TABLE + 4));
            read.map(|(index, _)| (op, index)).collect::<Vec<_>>()
        };
        let walked: Vec<_> = naming.function.every_op().flat_map(reads).collect();
        assert_eq!(walked.len(), 6);
        assert_eq!(sought.slots(&naming), walked);
    }
}

//! What a function takes and hands back.
//!
//! Its parameters are the argument registers it reads as its caller left
//! them, and its result is what it leaves in a result register. Which
//! registers hold floating-point numbers is worked out in [`crate::reals`].

use std::collections::BTreeMap;
use std::ops::Range;

use ouro_core::Opcode;

use crate::Stop;
use crate::conventions::Conventions;
use crate::function::{Function, ValueId};
use crate::given::{hands_back, result_width};
use crate::kinds::sorts;
use crate::pairs::{Second, is_untouched};
use crate::place::Place;
use crate::reals::{find_real_results, holds_reals, real_parameters, return_reals};

/// What a function takes and hands back.
#[expect(clippy::struct_excessive_bools, reason = "each tells of itself alone")]
#[derive(Clone, PartialEq, Eq, Debug, Default)]
pub struct Signature {
    /// How many parameters it has.
    pub params: u32,
    /// Whether it hands a value back.
    pub returns: bool,
    /// Whether that value is a number with a sign. Lifting cannot tell; who
    /// finds out later says it here.
    pub gives_signed: bool,
    /// Whether it leaves something in the register for a result that is none.
    /// Lifting takes that for one; `results` finds it out.
    pub gives_nothing: bool,
    /// How many bytes that value has, and how it was made as wide as the
    /// register, when it was. A caller may read what a number below zero is
    /// widened to.
    pub widened: Option<(u32, Opcode)>,
    /// Whether what is above those bytes is the rest of something else. Who
    /// hands the value on has no more of it either.
    pub leaves_rest: bool,
    /// How many bytes wide the floating-point number is that it hands back,
    /// when it does.
    pub real_result: Option<u32>,
    /// Which parameters are floating-point numbers, each with how many bytes
    /// wide it is.
    pub reals: Vec<(u32, u32)>,
    /// Which others were found to have how many bytes, in the order they were
    /// found: the function reads no more of their registers.
    pub widths: Vec<(u32, u32)>,
    /// Which parameters point at a structure, or at an array of them, each
    /// with what that is.
    pub structures: Vec<(u32, Structure)>,
    /// What it does with the second register of a result.
    pub second: Second,
    /// The register each parameter comes in, and after them those that more
    /// parameters would come in. Those on the stack come after all registers.
    pub registers: Vec<Place>,
    /// Which parameters are only there because others are on the stack. The
    /// function reads none of them.
    pub idle: Range<u32>,
}

/// A structure, by its layout.
#[derive(Clone, PartialEq, Eq, Debug)]
pub struct Structure {
    /// `s_` and a number made from the rest: the same layout is the same
    /// structure, in this function and in any other.
    pub name: String,
    /// Where each field begins, and how many bytes it has. For what lies in an
    /// array the last has none, and is where the next structure begins.
    pub layout: Vec<(i64, u32)>,
    /// Where those of the fields begin that hold floating-point numbers.
    pub reals: Vec<i64>,
}

impl Signature {
    /// Which parameter comes in just this register.
    pub(crate) fn parameter_in(&self, register: Place) -> Option<u32> {
        let mut registers = self.registers.iter();
        let index = registers.position(|one| *one == register);
        index.map(|index| index as u32)
    }

    /// How many bytes parameter `index` was found to have: 0 until it is
    /// found.
    pub(crate) fn width_of(&mut self, index: u32) -> &mut u32 {
        let of = |list: &[(u32, u32)]| list.iter().position(|(at, _)| *at == index);
        if let Some(at) = of(&self.reals) {
            return &mut self.reals[at].1;
        }
        let at = of(&self.widths).unwrap_or_else(|| {
            self.widths.push((index, 0));
            self.widths.len() - 1
        });
        &mut self.widths[at].1
    }

    /// Count the floating-point parameters `found` among the parameters. Each
    /// is told by the place of its register among those of its kind, with how
    /// many bytes wide it is. They come first, but where an argument's place
    /// decides its register.
    fn with_reals(self, conventions: &Conventions, found: &BTreeMap<usize, u32>) -> Self {
        let (whole, real) = (&conventions.integers, &conventions.reals);
        let count = found.last_key_value().map_or(0, |(index, _)| index + 1);
        if conventions.by_place {
            let kind = |index| [whole, real][usize::from(found.contains_key(&index))];
            let homes = (0..whole.len()).filter_map(|index| kind(index).get(index));
            let reals = found.iter().map(|(index, width)| (*index as u32, *width));
            return Self {
                params: self.params.max(count as u32),
                registers: homes.copied().collect(),
                reals: reals.collect(),
                ..self
            };
        }
        // A register skipped among those read is a parameter nothing reads.
        let width = |index| found.get(&index).copied().unwrap_or(8);
        Self {
            params: self.params + count as u32,
            registers: [&real[..count], whole].concat(),
            reals: (0..count)
                .map(|index| (index as u32, width(index)))
                .collect(),
            ..self
        }
    }
}

/// How many parameters there are if `read`, a register the function reads as
/// its caller left it, holds one: the place of the last of the argument
/// `registers` it lies within, counted from one. Zero when it lies within none.
fn parameters_up_to(registers: &[Place], read: Place) -> usize {
    let last = registers.iter().rposition(|register| register.holds(read));
    last.map_or(0, |index| index + 1)
}

/// How many of `registers`, in their order, there are up to the last one the
/// function reads as its caller left it.
pub(crate) fn registers_read(function: &Function, registers: &[Place]) -> usize {
    let inputs = function.inputs().into_iter();
    let read = inputs.filter(|(op, _)| function.is_read(function.result(*op)));
    let counts = read.map(|(_, place)| parameters_up_to(registers, place));
    counts.max().unwrap_or(0)
}

/// Have what reads a register for arguments that no caller sets read nothing
/// known. `handed` is how many of those for whole numbers some caller sets, and
/// how many of those for floating-point numbers.
pub(crate) fn forget_unset(
    function: &mut Function,
    conventions: &Conventions,
    handed: (usize, usize),
) -> Result<(), Stop> {
    let whole = conventions.integers.iter().skip(handed.0);
    let unset: Vec<_> = whole
        .chain(conventions.reals.iter().skip(handed.1))
        .collect();
    for (op, varnode) in function.inputs() {
        if unset.iter().any(|register| register.overlaps(varnode)) {
            let value = function.result(op);
            let nothing = function.before(op).lost(value)?;
            function.replace_all_uses_with(value, nothing);
        }
    }
    Ok(())
}

/// Leave out what a system call reads last, as far as nothing is known of it.
/// Its operation reads all the registers the service may take, set or not.
pub(crate) fn leave_out_unset(function: &mut Function) {
    for op in function.all_of(sorts::SYSTEM_CALLS) {
        let read = &function[op].operands;
        let last = read
            .iter()
            .rposition(|value| !is_untouched(function, *value, None));
        let count = last.map_or(0, |last| last + 1);
        if count < read.len() {
            let kept = read[..count].to_vec();
            function.set_operands(op, &kept);
        }
    }
}

/// Count the parameters the function reads, see whether it hands a value
/// back, and leave every return with that value or with none. `result` is the
/// register a result comes back in, which hands nothing back as the caller
/// left it, and whether a caller may read one that is not always there.
fn own_signature(
    function: &mut Function,
    conventions: &Conventions,
    result: (Option<Place>, bool),
) -> Result<Signature, Stop> {
    let params = registers_read(function, &conventions.integers);
    let returns = hands_back(function, conventions, result)?;
    for exit in function.exits() {
        let kept = function[exit].operands.first().copied().filter(|_| returns);
        let kept: Vec<ValueId> = kept.into_iter().collect();
        function.before(exit).replace_return(&kept)?;
    }
    Ok(Signature {
        params: params as u32,
        returns,
        ..Signature::default()
    })
}

/// Work out what the function takes and hands back, and have it read and hand
/// back only that. `second` is what it does with the second register of a
/// result, `is_read` whether a caller may read a result that is not there on
/// every way out, and `simplify` tidies up what a step leaves.
pub(crate) fn recover_signature(
    function: &mut Function,
    conventions: &Conventions,
    (second, is_read): (Second, bool),
    simplify: &mut dyn FnMut(&mut Function) -> Result<bool, Stop>,
) -> Result<Signature, Stop> {
    let real_result = result_width(function, conventions)?;
    if let Some(width) = real_result {
        return_reals(function, width)?;
        simplify(function)?;
    }
    // Of a call that gives a number nobody can hand on a whole one.
    find_real_results(function)?;
    let whole_result = conventions.integer_result.filter(|_| real_result.is_none());
    let signature = own_signature(function, conventions, (whole_result, is_read))?;
    let mut found = BTreeMap::new();
    if holds_reals(function, conventions)? {
        // What only the register a result is not in read is no parameter.
        simplify(function)?;
        found = real_parameters(function, conventions)?;
    }
    if real_result.is_some() || !found.is_empty() {
        simplify(function)?;
    }
    // No number in two registers is given where nothing is.
    let is_kept = signature.returns || second != Second::Pair;
    let signature = Signature {
        real_result,
        second: if is_kept { second } else { Second::Unsaid },
        registers: conventions.integers.clone(),
        ..signature
    };
    if found.is_empty() {
        return Ok(signature);
    }
    Ok(signature.with_reals(conventions, &found))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::function::BlockId;
    use crate::function::testing::{Build, text};
    use crate::function::{NewOp, OpId};
    use crate::kinds::Pcode;
    use crate::testing::{conventions, register};
    use ouro_core::Opcode::IntAdd;

    /// The one type these functions have: 64 bits.
    const QUAD: usize = 0;

    /// What a register held when the function was entered.
    fn input(build: &mut Build, block: BlockId, varnode: Place) -> ValueId {
        build.op(block, Pcode::Input { varnode }, &[], QUAD)
    }

    /// What a function takes and gives by the registers of these tests.
    fn sign(function: &mut Function) -> Result<Signature, Stop> {
        own_signature(function, &conventions(), (Some(register(0, 8)), false))
    }

    /// A return of `values`, that came from 0x1009.
    fn ret(build: &mut Build, block: BlockId, values: &[ValueId]) -> OpId {
        build.noted(block, (Pcode::RETURN, Some(0x1009)), values, &[], &[])
    }

    #[test]
    fn a_parameter_is_an_argument_register_the_function_reads() {
        let conventions = conventions();
        let count = |place| parameters_up_to(&conventions.integers, place);
        assert_eq!(count(register(0, 8)), 1);
        assert_eq!(count(register(8, 8)), 2);
        // Part of a register is that register, wherever in it the part lies.
        assert_eq!(count(register(12, 4)), 2);
        assert_eq!(count(register(0, 1)), 1);
        // What reaches past a register's end lies within none.
        assert_eq!(count(register(4, 8)), 0);
        assert_eq!(count(register(16, 8)), 0);
        // The same bytes of another space are no register at all.
        let elsewhere = Place {
            space: 3,
            ..register(0, 8)
        };
        assert_eq!(count(elsewhere), 0);
    }

    #[test]
    fn the_width_of_a_parameter_is_kept_where_it_was_first_said() {
        let mut signature = Signature {
            reals: vec![(0, 8)],
            registers: vec![register(0, 8), register(8, 8)],
            ..Signature::default()
        };
        for width in [2, 4] {
            *signature.width_of(0) = width;
            *signature.width_of(1) = width + 1;
        }
        assert_eq!(signature.reals, [(0, 4)]);
        assert_eq!(signature.widths, [(1, 5)]);
        // A part of a register is no parameter.
        let found = [register(8, 8), register(8, 4)].map(|part| signature.parameter_in(part));
        assert_eq!(found, [Some(1), None]);
    }

    /// A function that reads the registers at `read` as its caller left
    /// them, and one more that it does nothing with, and returns `back` of
    /// what it read.
    fn reading(read: &[Place], back: &[usize]) -> Function {
        let mut build = Build::new(&[64]);
        let block = build.block(&[]);
        input(&mut build, block, register(8, 8));
        let values: Vec<ValueId> = read
            .iter()
            .map(|place| input(&mut build, block, *place))
            .collect();
        for value in &values {
            build.append(block, NewOp::reading(Pcode::Store, &[*value, *value]));
        }
        let back: Vec<ValueId> = back.iter().map(|index| values[*index]).collect();
        ret(&mut build, block, &back);
        build.done()
    }

    #[test]
    fn the_parameters_are_counted_up_to_the_last_register_that_is_read() {
        let found = |read: &[Place]| {
            let mut function = reading(read, &[]);
            sign(&mut function).unwrap().params
        };
        // The second argument register is there, but nothing reads it.
        assert_eq!(found(&[]), 0);
        assert_eq!(found(&[register(0, 8)]), 1);
        assert_eq!(found(&[register(16, 8), register(8, 4)]), 2);
        assert_eq!(found(&[register(8, 8), register(0, 8)]), 2);
    }

    #[test]
    fn a_register_as_the_caller_left_it_is_handed_back_unless_it_is_the_result() {
        let returns = |read: &[Place], back: &[usize]| {
            let mut function = reading(read, back);
            let found = sign(&mut function).unwrap();
            (found.returns, text(&function).remove(0))
        };
        // The result register as the caller left it is no value of the function's.
        let (found, after) = returns(&[register(0, 8)], &[0]);
        assert!(!found);
        assert!(after.ends_with("store(v1, v1); return[@1009]()"), "{after}");
        // Another register is, and the return keeps it and only it.
        let (found, after) = returns(&[register(16, 8), register(0, 8)], &[0, 1]);
        assert!(found);
        assert!(after.ends_with("return[@1009](v1)"), "{after}");
        // A return of nothing hands nothing back.
        let (found, after) = returns(&[register(16, 8)], &[]);
        assert!(!found);
        assert!(after.ends_with("return[@1009]()"), "{after}");
    }

    #[test]
    fn a_value_nothing_is_known_of_is_not_handed_back_and_any_other_is() {
        // Two ways lead to one return, which hands back what it is handed.
        let function = |is_known: bool| {
            let mut build = Build::new(&[64]);
            let first = build.block(&[]);
            let second = build.block(&[QUAD]);
            let unknown = build.op(first, Pcode::Undef, &[], QUAD);
            let made = build.op(first, IntAdd, &[unknown, unknown], QUAD);
            let handed = [if is_known { made } else { unknown }];
            build.split(first, unknown, (second, &handed), (second, &handed));
            let argument = build.argument(second, 0);
            ret(&mut build, second, &[argument, made]);
            build.done()
        };
        let mut unknown = function(false);
        let found = sign(&mut unknown).unwrap();
        assert_eq!((found.params, found.returns), (0, false));
        assert!(text(&unknown)[1].ends_with("return[@1009]()"));

        let mut handed = function(true);
        let found = sign(&mut handed).unwrap();
        assert!(found.returns);
        assert!(text(&handed)[1].ends_with("return[@1009](v0)"));
    }

    #[test]
    fn every_return_keeps_its_first_value_once_one_of_them_hands_one_back() {
        // Of two returns only the second hands a value of the function's own
        // back, and the first keeps what nothing is known of all the same.
        let mut build = Build::new(&[64]);
        let first = build.block(&[]);
        let (one, other) = (build.block(&[]), build.block(&[]));
        let unknown = build.op(first, Pcode::Undef, &[], QUAD);
        let made = build.op(first, IntAdd, &[unknown, unknown], QUAD);
        build.split(first, unknown, (one, &[]), (other, &[]));
        ret(&mut build, one, &[unknown, made]);
        ret(&mut build, other, &[made, unknown]);
        let mut function = build.done();

        let found = sign(&mut function).unwrap();
        assert_eq!((found.params, found.returns), (0, true));
        let after = text(&function);
        assert_eq!(after[1], "^1(): return[@1009](v0)");
        assert_eq!(after[2], "^2(): return[@1009](v1)");
    }
}

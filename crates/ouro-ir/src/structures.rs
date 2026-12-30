//! Works out the layout of what a pointer parameter points at.
//!
//! Each read or write through a parameter, at the parameter itself or a
//! constant number of bytes past it, shows where a field is and how wide it
//! is. When all of that fits together (two fields or more, each always as
//! wide, none running into the next), the parameter points at a structure with
//! those fields, and what is read or written is a member of it: `p->field_8`.
//! A parameter that is only ever added to an index times one size points at an
//! array of structures: `p[i].field_8`.
//!
//! This is constraint-based type recovery in its simplest case: one function,
//! its own parameters.

use std::collections::BTreeMap;

use ouro_core::Opcode::{IntAdd, IntMult, IntSub, PtrAdd, PtrSub};

use crate::accesses::Access;
use crate::function::{Function, OpId, Use, ValueId};
use crate::inputs::two;
use crate::kinds::{High, Kind, Pcode};
use crate::known::Context;
use crate::prototype::{Signature, Structure};
use crate::stop::Stop;
use crate::types::scaled;
use crate::web::{gives_real, makes_real, opcode_of, reads_reals};

/// What shows a field.
#[derive(Default)]
struct Field {
    /// What reads and writes it right at the base, whose first field it is.
    direct: Vec<Access>,
    /// The sums of the base and how far from it the field is, each with what
    /// reads and writes the field there.
    sums: Vec<(OpId, Vec<Access>)>,
}

/// The fields, by how many bytes after the start each begins.
type Fields = BTreeMap<i64, Field>;
/// Where each field begins, and how many bytes it has.
type Layout = Vec<(i64, u32)>;

/// A step along an array of structures: the sum of its address, and an index
/// times the size of a structure.
struct Step {
    sum: OpId,
    index: ValueId,
    size: u32,
}

impl Field {
    /// All that reads and writes it.
    fn uses(&self) -> impl Iterator<Item = &Access> {
        let past = self.sums.iter().flat_map(|(_, uses)| uses);
        self.direct.iter().chain(past)
    }

    /// How many bytes it has, when each use of it reads or writes as many.
    fn width(&self) -> Option<u32> {
        let mut widths = self.uses().map(|one| one.width);
        let first = widths.next()?;
        widths.all(|width| width == first).then_some(first)
    }
}

/// The layout that fields make, when each has one width and none runs into the
/// next.
fn laid_out(fields: &Fields) -> Option<Layout> {
    let mut end = 0;
    let mut layout = Layout::new();
    for (start, field) in fields {
        let width = field.width().filter(|_| *start >= end)?;
        layout.push((*start, width));
        end = start + i64::from(width);
    }
    Some(layout)
}

/// The checksum that zlib makes.
fn crc32(bytes: &[u8]) -> u32 {
    let mut sum = u32::MAX;
    for byte in bytes {
        sum ^= u32::from(*byte);
        for _ in 0..8 {
            let is_odd = sum & 1 == 1;
            sum = (sum >> 1) ^ if is_odd { 0xEDB8_8320 } else { 0 };
        }
    }
    !sum
}

impl Structure {
    /// The structure with this layout. It has the same name in every function.
    fn of(layout: Layout, reals: Vec<i64>) -> Self {
        let shape = if reals.is_empty() {
            format!("{layout:?}")
        } else {
            format!("{:?}", (&layout, &reals))
        };
        Self {
            name: format!("s_{:06x}", crc32(shape.as_bytes()) & 0xFF_FFFF),
            layout,
            reals,
        }
    }
}

/// How the function reads and writes through a pointer.
impl Function {
    /// What reads and writes right at an address.
    fn accesses(&self, address: ValueId) -> Result<Vec<Access>, Stop> {
        let mut found = Vec::new();
        for reader in self.readers(address) {
            let access = Access::of(self, reader.op)?;
            // The address may be what is written.
            found.extend(access.filter(|access| access.value != address));
        }
        Ok(found)
    }

    /// Add to `fields` what is read and written at an address, or a constant
    /// number of bytes past it. Says whether the address is that of one
    /// structure: one that is added to or scaled is walked like an array.
    fn gather(&self, address: ValueId, fields: &mut Fields) -> Result<bool, Stop> {
        let direct = self.accesses(address)?;
        if !direct.is_empty() {
            fields.entry(0).or_default().direct.extend(direct);
        }
        for reader in self.readers(address) {
            match self[reader.op].kind {
                Kind::High(High::FieldAccess { offset }) => {
                    let uses = self.accesses(self.result(reader.op))?;
                    let field = fields.entry(offset).or_default();
                    field.sums.push((reader.op, uses));
                }
                Kind::High(High::ArrayIndex { .. })
                | Kind::Compute(IntAdd | IntSub | IntMult | PtrAdd | PtrSub) => return Ok(false),
                _ => {}
            }
        }
        Ok(true)
    }

    /// Whether an address is only read and written through, at itself or a
    /// constant number of bytes past it.
    fn is_only_reached(&self, address: ValueId) -> Result<bool, Stop> {
        let past = self.readers(address).filter(|reader| {
            let kind = &self[reader.op].kind;
            matches!(kind, Kind::High(High::FieldAccess { .. }))
        });
        let count = self.accesses(address)?.len() + past.count();
        Ok(count == self.readers(address).count())
    }

    /// The step that `reader` makes from the base it reads, when what that
    /// gives is only read and written through.
    fn step(&self, reader: Use) -> Result<Option<Step>, Stop> {
        let sum = reader.op;
        if self[sum].kind != IntAdd || !self.is_only_reached(self.result(sum))? {
            return Ok(None);
        }
        let (left, right) = two(&self[sum].operands)?;
        let added = if reader.index == 0 { right } else { left };
        let scaled = scaled(self, added)?;
        Ok(scaled.map(|(index, size)| Step { sum, index, size }))
    }

    /// The steps along an array that starts at `base`: no step when something
    /// else is done with that, or when they are not all as long.
    fn steps(&self, base: ValueId) -> Result<Vec<Step>, Stop> {
        let mut steps: Vec<Step> = Vec::new();
        for reader in self.readers(base) {
            let step = self.step(reader)?;
            let is_even = |step: &Step| steps.first().is_none_or(|one| one.size == step.size);
            let Some(step) = step.filter(is_even) else {
                return Ok(Vec::new());
            };
            steps.push(step);
        }
        Ok(steps)
    }

    /// The fields of the structures in an array that starts at `base`, and
    /// their layout, which ends with a field of no bytes where the next
    /// structure begins. Each step along the array then becomes an index.
    fn elements_of(&mut self, base: ValueId) -> Result<Option<(Fields, Layout)>, Stop> {
        let steps = self.steps(base)?;
        let mut fields = Fields::new();
        for step in &steps {
            self.gather(self.result(step.sum), &mut fields)?;
        }
        let size = steps.first().map_or(0, |step| i64::from(step.size));
        let Some(mut layout) = laid_out(&fields) else {
            return Ok(None);
        };
        let last = layout.last();
        if last.is_none_or(|(start, width)| start + i64::from(*width) > size) {
            return Ok(None);
        }
        layout.push((size, 0));
        for step in steps {
            let kind = High::ArrayIndex { scale: size };
            let element = self.make(kind, &[base, step.index], self[base].ty);
            self.replace_op(step.sum, element)?;
        }
        Ok(Some((fields, layout)))
    }

    /// The fields a pointer is read and written through, and the layout they
    /// make.
    fn fields_of(&mut self, base: ValueId) -> Result<Option<(Fields, Layout)>, Stop> {
        let mut fields = Fields::new();
        let is_one = self.gather(base, &mut fields)?;
        match laid_out(&fields).filter(|layout| is_one && layout.len() > 1) {
            Some(layout) => Ok(Some((fields, layout))),
            None => self.elements_of(base),
        }
    }
}

/// Which fields hold floating-point numbers.
impl Function {
    /// Whether an operation reads or writes a member that is known to hold
    /// one.
    fn reaches_real(&self, op: OpId) -> bool {
        let Ok(Some(access)) = Access::of(self, op) else {
            return false;
        };
        let maker = self.maker(access.address).map(|maker| &self[maker].kind);
        matches!(maker, Some(Kind::High(High::Member { real: true, .. })))
    }

    fn is_read_as_real(&self, reader: Use) -> bool {
        // What an indirect call goes to stands before the arguments.
        let (reals, first) = match &self[reader.op].kind {
            Kind::Compute(opcode) => return reads_reals(*opcode),
            Kind::Pcode(Pcode::Return { returns_real }) => return *returns_real,
            Kind::Pcode(Pcode::CallInd { reals, .. }) => (reals, 1),
            Kind::Pcode(Pcode::Call { reals, .. }) | Kind::High(High::Call { reals, .. }) => {
                (reals, 0)
            }
            _ => return self.reaches_real(reader.op),
        };
        let mut reals = reals.iter().flatten();
        reals.any(|index| index + first == reader.index)
    }

    fn is_made_real(&self, value: ValueId) -> bool {
        opcode_of(self, value).is_some_and(makes_real)
            || gives_real(self, value)
            || self.maker(value).is_some_and(|op| self.reaches_real(op))
    }

    /// Whether what is read is used as such a number, or what is written was
    /// worked out as one.
    fn moves_real(&self, access: &Access) -> bool {
        if access.is_read {
            let mut readers = self.readers(access.value);
            readers.any(|reader| self.is_read_as_real(reader))
        } else {
            self.is_made_real(access.value)
        }
    }
}

impl Function {
    /// A member of the structure that the first operand of `op` points at.
    fn member(&mut self, op: OpId, kind: High) -> OpId {
        let base = self[op].operands[0];
        self.make(kind, &[base], self[base].ty)
    }

    /// Have what reads and writes the fields do so through members of the
    /// structure they are in.
    fn name_members(&mut self, fields: Fields, reals: &[i64]) -> Result<(), Stop> {
        for (start, field) in fields {
            let kind = High::Member {
                field: format!("field_{start:x}").into(),
                size: field.width().unwrap_or(0).into(),
                alias: "".into(),
                target: "".into(),
                real: reals.contains(&start),
            };
            for Access { op, .. } in field.direct {
                let member = self.member(op, kind.clone());
                self.insert_before(member, op)?;
                self.set_operand(op, 0, self.result(member));
            }
            for (sum, _) in field.sums {
                let member = self.member(sum, kind.clone());
                self.replace_op(sum, member)?;
            }
        }
        Ok(())
    }

    /// The structure a pointer points at, or those in an array of them, once
    /// what is read and written through it is named so.
    fn structure(&mut self, base: ValueId) -> Result<Option<Structure>, Stop> {
        let Some((fields, layout)) = self.fields_of(base)? else {
            return Ok(None);
        };
        let is_real = |field: &Field| field.uses().any(|one| self.moves_real(one));
        let reals = fields.iter().filter(|(_, field)| is_real(field));
        let structure = Structure::of(layout, reals.map(|(start, _)| *start).collect());
        self.name_members(fields, &structure.reals)?;
        Ok(Some(structure))
    }

    /// Find out which parameters point at a structure or at an array of
    /// structures, which `signature` then says, and name the fields that are
    /// read and written through them.
    ///
    /// # Errors
    ///
    /// A [`Stop`], when a step cannot go on. The function is then of no more
    /// use.
    pub fn recover_structures(
        &mut self,
        context: &Context<'_>,
        signature: &mut Signature,
    ) -> Result<(), Stop> {
        // C's standard says what `main` is passed, and that is no structure.
        if context.known.function_at(context.entry) == Some("main") {
            return Ok(());
        }
        for op in self.ops_in_order() {
            let Kind::Pcode(Pcode::Input { varnode }) = self[op].kind else {
                continue;
            };
            if let Some(index) = signature.parameter_in(varnode)
                && let Some(structure) = self.structure(self.result(op))?
            {
                signature.structures.push((index, structure));
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::crc32;
    use crate::known::Context;
    use crate::prototype::{Signature, Structure};
    use crate::testing::{back, printed, x86, x86_function};
    use crate::told::{ENTRY, Told, call, field, item, load, number, store, sum};

    /// `%name = &base->field_8`, for a field that begins so many bytes after
    /// the start and has as many.
    fn member(name: &str, base: &str, (start, size): (i64, u32)) -> String {
        format!(
            "%{name} = \"high.member\"(%{base}) <{{alias = \"\", field = \"field_{start:x}\", \
             size = {size} : i64, target = \"\"}}> : (i64) -> i64\n"
        )
    }

    /// The same for one that holds a floating-point number.
    fn real(name: &str, base: &str, place: (i64, u32)) -> String {
        member(name, base, place).replace("size =", "real, size =")
    }

    /// What is left of the function of these lines, entered where a function
    /// of this name is, and what its parameters point at.
    fn recovered(name: &str, lines: &[String]) -> (String, Vec<(u32, Structure)>) {
        let mut function = x86_function(&lines.concat());
        let mut signature = Signature {
            registers: x86().integers,
            ..Signature::default()
        };
        let known = Told {
            functions: vec![(ENTRY, name)],
            ..Told::default()
        };
        let context = Context {
            known: &known,
            conventions: &x86(),
            entry: ENTRY,
        };
        let done = function.recover_structures(&context, &mut signature);
        done.unwrap();
        (printed(&function), signature.structures)
    }

    /// Check what is left of the function of these lines, and the name and the
    /// layout of what its first parameter points at.
    fn assert_recovered(lines: &[String], wanted: &[String], shape: (&str, &[(i64, u32)])) {
        let (left, structures) = recovered("f", lines);
        let wanted = printed(&x86_function(&wanted.concat()));
        assert!(left == wanted, "it is\n{left}\nand not\n{wanted}");
        let [(0, structure)] = &structures[..] else {
            panic!("they point at {structures:?}");
        };
        assert_eq!((&*structure.name, &structure.layout[..]), shape);
    }

    fn assert_none(lines: &[String]) {
        let (left, structures) = recovered("f", lines);
        assert_eq!(left, printed(&x86_function(&lines.concat())));
        assert_eq!(structures, []);
    }

    #[test]
    fn what_is_read_and_written_at_two_places_are_the_fields_of_a_structure() {
        let given = [
            load("a", "rdi", 32),
            field("at", "rdi", 8),
            store("at", "rsi", 64),
            // This writes the address itself somewhere else.
            store("rsi", "rdi", 64),
            back(&["a: i32"]),
        ];
        let wanted = [
            member("first", "rdi", (0, 4)),
            load("a", "first", 32),
            member("at", "rdi", (8, 8)),
            store("at", "rsi", 64),
            store("rsi", "rdi", 64),
            back(&["a: i32"]),
        ];
        assert_recovered(&given, &wanted, ("s_82ad38", &[(0, 4), (8, 8)]));
        // C's standard says what this one is passed.
        assert_eq!(recovered("main", &given).1, []);
    }

    #[test]
    fn what_does_not_fit_together_is_no_structure() {
        let first = load("a", "rdi", 64);
        let field_at = |start| [field("at", "rdi", start), load("b", "at", 32)].concat();
        let with = |more: String| [first.clone(), more, back(&["a"])];
        assert_none(&with(String::new()));
        // One runs into the next.
        assert_none(&with(field_at(4)));
        // The first is as wide as another says at one time, and not at another.
        assert_none(&with(load("c", "rdi", 32) + &field_at(8)));
        // Nothing says how wide the second is.
        assert_none(&with(field("at", "rdi", 8) + &call("c", "f", "at")));
        // It is walked like an array.
        let walk = sum("c", "int_add", ["rdi", "rsi"]);
        assert_none(&with(field_at(8) + &walk));
        assert_none(&with(walk + &field_at(8)));
        assert_none(&with(field_at(8) + &item("c", ["rdi", "rsi"], 8)));
    }

    /// The address `size` bytes times `%rsi` past `%rdi`.
    fn step(name: &str, size: u64) -> String {
        let by = [
            number("size", size, 64),
            sum("by", "int_mult", ["rsi", "size"]),
        ];
        by.concat() + &sum(name, "int_add", ["rdi", "by"])
    }

    #[test]
    fn what_is_walked_along_is_an_array_of_structures() {
        let field_at = |start| [field("at", "p", start), store("at", "rdx", 64)].concat();
        let given = |at: String| [step("p", 16), load("a", "p", 32), at, back(&["a: i32"])];
        let mut wanted = given(member("at", "p", (8, 8)) + &store("at", "rdx", 64));
        wanted[0] = step("old", 16).replace(
            &sum("old", "int_add", ["rdi", "by"]),
            &item("p", ["rdi", "rsi"], 16),
        );
        wanted[1] = member("first", "p", (0, 4)) + &load("a", "first", 32);
        let shape = ("s_3f6704", &[(0, 4), (8, 8), (16, 0)][..]);
        assert_recovered(&given(field_at(8)), &wanted, shape);
        let mut turned = given(field_at(8));
        turned[0] = turned[0].replace("(%rdi, %by)", "(%by, %rdi)");
        assert_recovered(&turned, &wanted, shape);
        // The next one begins before the field ends.
        assert_none(&given(field_at(12)));
        // The address of an element is handed on.
        assert_none(&given(field_at(8) + &call("c", "f", "p")));
        // Another step is of another length, and all the fields fit into both.
        let other = step("q", 8)
            .replace("%size", "%other")
            .replace("%by", "%far");
        let second = field("at", "p", 4) + &load("b", "at", 32);
        assert_none(&given(second + &other + &load("c", "q", 32)));
    }

    #[test]
    fn a_field_that_is_worked_with_as_a_real_holds_one() {
        let given = [
            load("a", "rdi", 64),
            sum("b", "float_add", ["a", "a"]),
            field("at", "rdi", 8),
            store("at", "b", 64),
            back(&["b"]),
        ];
        let wanted = [
            real("first", "rdi", (0, 8)) + &load("a", "first", 64),
            sum("b", "float_add", ["a", "a"]),
            real("at", "rdi", (8, 8)) + &store("at", "b", 64),
            back(&["b"]),
        ];
        assert_recovered(&given, &wanted, ("s_3bd981", &[(0, 8), (8, 8)]));
    }

    /// Which fields hold floating-point numbers in what each parameter points
    /// at, when these lines come after a read and a write through the first.
    fn reals_after(lines: &[String]) -> Vec<(u32, Vec<i64>)> {
        let before = [
            load("a", "rdi", 64),
            field("at", "rdi", 8),
            store("at", "rdx", 64),
        ];
        let structures = recovered("f", &[&before[..], lines].concat()).1;
        let reals = structures
            .into_iter()
            .map(|(index, one)| (index, one.reals));
        reals.collect()
    }

    #[test]
    fn a_field_holds_a_real_where_a_call_or_the_return_says_so() {
        assert_eq!(reals_after(&[back(&["a"])]), [(0, vec![])]);
        let returned = back(&["a"]).replace(") :", ") <{returns_real}> :");
        assert_eq!(reals_after(&[returned]), [(0, vec![0])]);
        // What is called comes before the arguments.
        let call = "\"pcode.callind\"(%rsi, %a) <{reals = array<i32: 0>}> : (i64, i64) -> ()\n";
        assert_eq!(reals_after(&[call.into(), back(&[])]), [(0, vec![0])]);
        let given = "%c = \"high.call\"() <{callee = \"f\", returns_real}> : () -> i64\n";
        let kept = [
            given.into(),
            field("c_at", "rdi", 16),
            store("c_at", "c", 64),
        ];
        assert_eq!(
            reals_after(&[&kept[..], &[back(&[])]].concat()),
            [(0, vec![16])]
        );
    }

    #[test]
    fn what_is_moved_between_a_real_and_another_field_is_one_as_well() {
        let moved = [
            sum("b", "float_add", ["a", "a"]),
            // From the first structure to the second, and the other way.
            store("rsi", "a", 64),
            field("next", "rsi", 8),
            load("c", "next", 64),
            store("rdi", "c", 64),
            // Neither of these is one.
            field("last", "rsi", 16),
            load("d", "last", 64),
            store("at", "d", 64),
            back(&["b"]),
        ];
        assert_eq!(reals_after(&moved), [(0, vec![0]), (1, vec![0, 8])]);
    }

    #[test]
    fn the_checksum_is_that_of_zlib() {
        assert_eq!(crc32(b"123456789"), 0xCBF4_3926);
    }
}
